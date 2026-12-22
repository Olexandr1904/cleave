# tests/unit/test_skillflow_chat.py
from __future__ import annotations
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
import pytest
from integrations.base.notifier import Button
from orchestrator.reviewer.db import connect
from orchestrator.reviewer.messages import MESSAGE_LIMIT, split_message
from orchestrator.skillflow.chat import SendError, SkillChat, run_subject
from orchestrator.skillflow.messages import run_buttons
from orchestrator.skillflow.models import SkillRun
from orchestrator.skillflow.store import SkillStore
from orchestrator.tg_i18n import model_text, telegram_language
from tests.unit.live_rig import live_rig

PARKED = ("approve", "drop")     # what a parked run with no moves offers
T0 = datetime(2026, 11, 16, 10, 0, tzinfo=timezone.utc)
TOKEN_TEXT = "Unauthorized: bot0000:not-a-real-token"


@dataclass
class Sent:
    chat_id: str
    text: str
    buttons: list | None
    reply_to: int | None
    message_id: int


@dataclass
class FakeNotifier:
    """Records each send and returns 500, 501, …, and each delete; with `fail` (`fail_delete`) set a send (a
    delete) raises an error whose text holds a token."""
    fail: bool = False
    fail_delete: bool = False
    sent: list[Sent] = field(default_factory=list)
    deleted: list[tuple[str, int]] = field(default_factory=list)

    async def send_message(self, chat_id, text, buttons=None, reply_to_message_id=None):
        if self.fail:
            raise RuntimeError(TOKEN_TEXT)
        self.sent.append(Sent(chat_id, text, buttons, reply_to_message_id, 500 + len(self.sent)))
        return self.sent[-1].message_id

    async def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))
        if self.fail_delete:
            raise RuntimeError(TOKEN_TEXT)


@dataclass
class Rig:
    chat: SkillChat
    notifier: FakeNotifier
    store: SkillStore
    run: SkillRun
    sleeps: list[float]


@pytest.fixture
def rig(tmp_path):
    store = SkillStore(connect(tmp_path / "reviewer.db"))
    run = store.add_run("acme/app", "ACME-1", T0.isoformat(), skill="fix-this", chat_id="-100")
    notifier, sleeps = FakeNotifier(), []

    async def sleep(seconds):
        sleeps.append(seconds)

    return Rig(SkillChat(notifier, store, now=lambda: T0, sleep=sleep), notifier, store, run, sleeps)


def boom(*args, **kwargs):
    raise sqlite3.OperationalError("database is locked")


async def test_send_anchors_every_part_and_buttons_go_on_the_last(rig):
    ids = await rig.chat.send(rig.run, "a\n" * 5000, run_buttons(rig.run, PARKED, []))
    assert len(rig.notifier.sent) >= 2
    assert [m.buttons is not None for m in rig.notifier.sent] == [False] * (len(rig.notifier.sent) - 1) + [True]
    assert all(rig.store.anchor("-100", m.message_id) == rig.run.id for m in rig.notifier.sent)
    assert ids == [m.message_id for m in rig.notifier.sent]
    assert {m.chat_id for m in rig.notifier.sent} == {"-100"}

async def test_a_failed_send_raises(rig):
    rig.notifier.fail = True
    with pytest.raises(SendError) as raised:
        await rig.chat.send(rig.run, "hi")
    assert "RuntimeError" in str(raised.value) and "not-a-real-token" not in str(raised.value)

async def test_a_message_that_is_not_anchored_raises(rig, monkeypatch):
    monkeypatch.setattr(rig.store, "add_anchor", boom)
    with pytest.raises(SendError, match="not anchored") as raised:
        await rig.chat.send(rig.run, "hi")
    assert rig.sleeps == [0.2, 0.2]                    # three tries
    assert "OperationalError" in str(raised.value) and "locked" not in str(raised.value)

async def test_an_anchor_write_that_fails_once_is_tried_again(rig, monkeypatch):
    real, failures = rig.store.add_anchor, [sqlite3.OperationalError("database is locked")]

    def flaky(*args, **kwargs):
        if failures:
            raise failures.pop()
        return real(*args, **kwargs)

    monkeypatch.setattr(rig.store, "add_anchor", flaky)
    [message_id] = await rig.chat.send(rig.run, "hi")
    assert rig.sleeps == [0.2] and rig.store.anchor("-100", message_id) == rig.run.id
    assert rig.notifier.deleted == []

async def test_a_part_that_is_not_anchored_is_deleted_and_the_anchored_ones_stay(rig, monkeypatch):
    real = rig.store.add_anchor

    def only_the_first(*args, **kwargs):
        if rig.notifier.sent[-1].message_id != 500:
            boom()
        return real(*args, **kwargs)

    monkeypatch.setattr(rig.store, "add_anchor", only_the_first)
    with pytest.raises(SendError, match="not anchored"):
        await rig.chat.send(rig.run, "a\n" * 5000)
    first, second = rig.notifier.sent                  # the third part is not sent
    assert rig.notifier.deleted == [("-100", second.message_id)]
    assert rig.store.anchor("-100", first.message_id) == rig.run.id

async def test_a_failed_delete_is_logged_and_the_send_still_raises(rig, monkeypatch, caplog):
    monkeypatch.setattr(rig.store, "add_anchor", boom)
    rig.notifier.fail_delete = True
    with caplog.at_level(logging.WARNING, logger="orchestrator.skillflow.chat"):
        with pytest.raises(SendError, match="not anchored"):
            await rig.chat.send(rig.run, "hi")
    [sent] = rig.notifier.sent
    assert rig.notifier.deleted == [("-100", sent.message_id)]
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1 and str(sent.message_id) in errors[0] and "RuntimeError" in errors[0]
    # What is true of a reply to it, and what to do.
    assert ("a reply to it is not the skill flow's and reaches the ticket pipeline's commands: delete the message "
            "by hand") in errors[0] and "not recognised" not in errors[0]
    assert "not-a-real-token" not in caplog.text

async def test_a_blank_part_is_not_sent(rig):
    ids = await rig.chat.send(rig.run, "a" + "\n" * 8000 + "b", run_buttons(rig.run, PARKED, []))
    assert [m.text.strip() for m in rig.notifier.sent] == ["a", "b"]
    assert [m.buttons is not None for m in rig.notifier.sent] == [False, True]
    assert ids == [m.message_id for m in rig.notifier.sent]

async def test_a_text_of_blank_parts_sends_nothing(rig):
    assert await rig.chat.send(rig.run, "\n" * 8000 + " " * 5000, run_buttons(rig.run, PARKED, [])) == []
    assert rig.notifier.sent == []

THREE_PARTS = "a\n" * 5000

async def test_send_skips_the_parts_already_sent(rig):
    parts = split_message(THREE_PARTS, MESSAGE_LIMIT)
    assert len(parts) == 3
    ids = await rig.chat.send(rig.run, THREE_PARTS, run_buttons(rig.run, PARKED, []), skip=1)
    assert [m.text for m in rig.notifier.sent] == parts[1:] and ids == [m.message_id for m in rig.notifier.sent]
    assert [m.buttons is not None for m in rig.notifier.sent] == [False, True]

async def test_a_failure_on_a_later_part_names_the_parts_this_send_sent(rig, monkeypatch):
    real = rig.notifier.send_message

    async def the_third_fails(chat_id, text, **kwargs):
        if len(rig.notifier.sent) == 2:
            raise RuntimeError(TOKEN_TEXT)
        return await real(chat_id, text, **kwargs)

    monkeypatch.setattr(rig.notifier, "send_message", the_third_fails)
    with pytest.raises(SendError) as raised:
        await rig.chat.send(rig.run, THREE_PARTS, skip=0)
    assert raised.value.ids == [500, 501]

async def test_a_part_not_anchored_is_not_among_the_parts_sent(rig, monkeypatch):
    real = rig.store.add_anchor

    def only_the_first(*args, **kwargs):
        if rig.notifier.sent[-1].message_id != 500:
            boom()
        return real(*args, **kwargs)

    monkeypatch.setattr(rig.store, "add_anchor", only_the_first)
    with pytest.raises(SendError, match="not anchored") as raised:
        await rig.chat.send(rig.run, THREE_PARTS)
    assert raised.value.ids == [500] and rig.notifier.deleted == [("-100", 501)]

async def test_answer_replies_and_anchors(rig):
    await rig.chat.answer(rig.run, "-100", 7, "Dropped. Nothing was pushed.")
    sent = rig.notifier.sent[0]
    assert sent.reply_to == 7 and rig.store.anchor("-100", sent.message_id) == rig.run.id

async def test_answer_without_a_run_is_a_dead_end_anchor(rig):
    """A reply to it is the skill flow's, never the intent parser's: its anchor names no run."""
    await rig.chat.answer(None, "-100", 7, "This skill run is not known; nothing was done.")
    sent = rig.notifier.sent[0]
    assert (sent.chat_id, sent.reply_to, sent.buttons) == ("-100", 7, None)
    assert rig.store.anchor("-100", sent.message_id) == "" and rig.notifier.deleted == []


async def test_a_dead_end_answer_whose_anchor_fails_stays(rig, monkeypatch, caplog):
    """The operator needs to read it: it is kept, and the failed write is one line with the class only."""
    monkeypatch.setattr(rig.store, "add_anchor", boom)
    with caplog.at_level(logging.WARNING, logger="orchestrator.skillflow.chat"):
        await rig.chat.answer(None, "-100", 7, "This skill run is not known; nothing was done.")
    sent = rig.notifier.sent[0]
    assert rig.notifier.deleted == [] and rig.store.anchor("-100", sent.message_id) is None
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 1 and "OperationalError" in lines[0] and str(sent.message_id) in lines[0]
    assert "locked" not in caplog.text

async def test_an_answer_that_is_not_anchored_is_deleted(rig, monkeypatch, caplog):
    monkeypatch.setattr(rig.store, "add_anchor", boom)
    await rig.chat.answer(rig.run, "-100", 7, "Approved — the session goes on.")
    assert rig.notifier.deleted == [("-100", rig.notifier.sent[0].message_id)]
    rig.notifier.fail_delete = True
    with caplog.at_level(logging.WARNING, logger="orchestrator.skillflow.chat"):
        await rig.chat.answer(rig.run, "-100", 7, "Approved — the session goes on.")
    second = rig.notifier.sent[1]
    assert rig.notifier.deleted[1:] == [("-100", second.message_id)]
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(errors) == 1 and str(second.message_id) in errors[0] and "RuntimeError" in errors[0]
    assert "not-a-real-token" not in caplog.text and "locked" not in caplog.text

async def test_answer_logs_its_failures_and_never_raises(rig, monkeypatch, caplog):
    monkeypatch.setattr(rig.store, "add_anchor", boom)
    with caplog.at_level(logging.WARNING, logger="orchestrator.skillflow.chat"):
        await rig.chat.answer(rig.run, "-100", 7, "Approved — the session goes on.")
        rig.notifier.fail = True
        await rig.chat.answer(rig.run, "-100", 7, "Approved — the session goes on.")
    assert "not anchored: OperationalError" in caplog.text and "RuntimeError" in caplog.text
    assert "locked" not in caplog.text and "not-a-real-token" not in caplog.text


class FakeTranslator:
    """Prefixes each text with the language it was asked for."""

    def __init__(self):
        self.asked: list[tuple[list[str], str]] = []

    async def translations(self, texts, language):
        self.asked.append((list(texts), language))
        return {text: f"[{language}] {text}" for text in texts}


async def test_a_long_model_text_is_translated_whole_before_it_is_split(rig):
    # Split first, a mark would be cut in two and neither part translated.
    translator = FakeTranslator()
    chat = SkillChat(rig.notifier, rig.store, now=lambda: T0, sleep=rig.chat._sleep, translator=translator)
    skill_text = "line of the skill's plan\n" * 400
    with telegram_language("uk"):
        await chat.send(rig.run, f"ACME-1 · header\n\n{model_text(skill_text)}\n\nNotes: /x")
    assert len(rig.notifier.sent) >= 2
    assert translator.asked == [([skill_text], "uk")]
    joined = "".join(m.text for m in rig.notifier.sent)
    assert "[uk] line of the skill's plan" in joined
    assert not any(ch in m.text for m in rig.notifier.sent for ch in "\ue000\ue001")


async def test_without_a_translator_the_marks_are_dropped(rig):
    with telegram_language("uk"):
        await rig.chat.send(rig.run, f"head\n\n{model_text('plan')}")
    assert rig.notifier.sent[0].text == "head\n\nplan"


# --- the live message ---

def run(**data) -> SkillRun:
    """A run of ACME-512 on acme/app in chat 7."""
    stamp = T0.isoformat()
    return SkillRun("r1", "acme/app", "ACME-512", "waiting", "", stamp, stamp, chat_id="7", **data)


def test_run_subject():
    assert run_subject(run(pr_url="")) == "acme/app:ACME-512"
    github = "https://github.com/acme-org/acme-app/pull/412"
    gitlab = "https://gitlab.example.test/acme/app/-/merge_requests/7/"
    assert run_subject(run(pr_url=github)) == "acme/app#412"
    assert run_subject(run(pr_url=gitlab)) == "acme/app#7"


@dataclass
class LiveRig:
    chat: SkillChat
    live: object
    tg: object
    store: SkillStore
    run: SkillRun


@pytest.fixture
def lrig(tmp_path):
    """A SkillChat with the live layer over its fake notifier; a run of ACME-512 in chat 7."""
    live, tg, _ = live_rig(tmp_path)
    store = SkillStore(connect(tmp_path / "reviewer.db"))
    stored = store.add_run("acme/app", "ACME-512", T0.isoformat(), skill="fix-this", chat_id="7")
    return LiveRig(SkillChat(tg, store, now=lambda: T0, live=live), live, tg, store, stored)


async def test_a_runs_question_then_its_pr_message_are_one_chain(lrig):
    chat, live, tg, run = lrig.chat, lrig.live, lrig.tg, lrig.run
    await chat.adopt(run, [1001], "question", run_buttons(run, PARKED, []))
    assert await chat.note(run, "Approved — the session goes on.")
    run.pr_url = "https://github.com/acme-org/acme-app/pull/412"
    await chat.adopt(run, [1002], "PR opened", None)
    assert tg.deleted == [1001]
    assert tg.edits[-1][:2] == (1002, "PR opened\n\n— 12:22 Approved — the session goes on.")
    assert live.row("7", "acme/app:ACME-512") is None
    assert live.row("7", "acme/app#412").owner == f"run:{run.id}"


async def test_a_message_is_adopted_in_the_parts_send_sends(lrig):
    ids = await lrig.chat.send(lrig.run, THREE_PARTS, run_buttons(lrig.run, PARKED, []))
    await lrig.chat.adopt(lrig.run, ids, THREE_PARTS, run_buttons(lrig.run, PARKED, []))
    row = lrig.live.row("7", "acme/app:ACME-512")
    assert row.parts == [text for _, text, _ in lrig.tg.sent] and row.message_ids == ids
    assert row.buttons == run_buttons(lrig.run, PARKED, []) and lrig.tg.edits == []


async def test_a_note_with_a_line_break_or_too_long_is_refused(lrig):
    chat, run = lrig.chat, lrig.run
    await chat.adopt(run, [1001], "question", run_buttons(run, PARKED, []))
    assert not await chat.note(run, "Dropped.\nNothing was pushed.")
    assert not await chat.note(run, "x" * 201)
    assert lrig.tg.edits == [] and lrig.live.row("7", "acme/app:ACME-512").log == []
    assert await chat.note(run, "x" * 200)


async def test_a_note_never_lands_in_a_jobs_message(lrig):
    await lrig.live.adopt("7", "acme/app#412", [900], ["review"], None, owner="job:j1")
    lrig.run.pr_url = "https://github.com/acme-org/acme-app/pull/412"
    assert not await lrig.chat.note(lrig.run, "Approved — the session goes on.")
    assert lrig.tg.edits == [] and lrig.live.row("7", "acme/app#412").log == []


async def test_settle_keeps_drop_alone_until_the_run_cannot_be_dropped(lrig):
    chat, run = lrig.chat, lrig.run
    run.ask_message_ids = [1001]
    await chat.adopt(run, [1001], "question", run_buttons(run, PARKED, []))
    other = lrig.store.add_run("acme/app", "ACME-512", T0.isoformat(), chat_id="7")
    await chat.settle(other)                     # another run's: the live message is not its own
    assert lrig.tg.edits == []
    run.state = "queued"                         # approved or replied to
    await chat.settle(run)
    drop = [Button("Drop", f"sk_drop:{run.id}")]
    assert lrig.live.row("7", "acme/app:ACME-512").buttons == drop
    assert lrig.tg.edits[-1] == (1001, "question", {"buttons": drop, "links": []})
    run.state = "dropped"
    await chat.settle(run)
    assert lrig.live.row("7", "acme/app:ACME-512").buttons == []
    assert lrig.tg.edits[-1] == (1001, "question", {"buttons": None, "links": []})


async def test_settle_gives_no_button_to_a_message_that_did_not_ask(lrig):
    """A Drop there would be refused: Drop counts only on the message that asked."""
    run = lrig.run
    run.ask_message_ids, run.state = [1001], "queued"
    await lrig.chat.adopt(run, [1002], "no change", None)
    await lrig.chat.settle(run)
    assert lrig.live.row("7", "acme/app:ACME-512").buttons == [] and lrig.tg.edits == []


async def test_without_a_layer_nothing_is_live(lrig):
    chat = SkillChat(lrig.tg, lrig.store, now=lambda: T0)
    await chat.adopt(lrig.run, [1001], "question", run_buttons(lrig.run, PARKED, []))
    assert not await chat.note(lrig.run, "Approved — the session goes on.")
    await chat.settle(lrig.run)
    assert lrig.live.row("7", "acme/app:ACME-512") is None and lrig.tg.edits == []


async def test_moved_keeps_the_asking_message(lrig):
    run, store = lrig.run, lrig.store
    store.drop_sent(run.id, 0, T0.isoformat(), ask_message_ids=[1001])
    lrig.chat.moved("7", f"run:{run.id}", [1001], [2001])
    assert store.run(run.id).ask_message_ids == [2001] and store.anchor("7", 2001) == run.id


async def test_moved_of_a_message_that_did_not_ask_leaves_the_ask_ids(lrig):
    run, store = lrig.run, lrig.store
    store.drop_sent(run.id, 0, T0.isoformat(), ask_message_ids=[1001])
    lrig.chat.moved("7", f"run:{run.id}", [1005, 1006], [2005, 2006])
    assert store.run(run.id).ask_message_ids == [1001]
    assert store.anchor("7", 2005) == store.anchor("7", 2006) == run.id


def test_moved_raises_for_a_run_that_is_gone_or_an_anchor_not_written(lrig, monkeypatch):
    with pytest.raises(LookupError):
        lrig.chat.moved("7", "run:gone", [1001], [2001])
    monkeypatch.setattr(lrig.store, "add_anchor", boom)
    with pytest.raises(sqlite3.OperationalError):
        lrig.chat.moved("7", f"run:{lrig.run.id}", [1001], [2001])
