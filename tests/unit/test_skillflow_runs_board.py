# tests/unit/test_skillflow_runs_board.py
from __future__ import annotations

import dataclasses
import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from orchestrator.reviewer.db import connect
from orchestrator.skillflow.actions import SkillActions
from orchestrator.skillflow.runs_board import RunsBoard
from orchestrator.skillflow.store import SkillStore

T0 = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
NOW = T0.isoformat()
SCOPE = "acme/app"
CARD_KEYS = {
    "id", "scope", "ticket_id", "summary", "ticket_url", "skill", "state", "phase", "column", "waits_for", "since",
    "version", "reason", "outcome", "retry_at", "review_step", "sending", "pr_number",
    "pr_url", "pr_in_reviews", "offers", "has_text", "targets",
}
DETAIL_KEYS = {"text", "shown_at", "model", "turns", "tokens_in", "tokens_out", "started_at", "notes_dir"}


class Chat:
    async def settle(self, run):
        pass

    async def note(self, run, text):
        return True


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "reviewer.db")


@pytest.fixture
def store(conn):
    return SkillStore(conn)


@pytest.fixture
def board(store):
    actions = SkillActions(store, Chat(), lambda: None, now=lambda: T0)
    return RunsBoard(store, actions,
                     ticket_url=lambda scope, key: f"https://tracker.example.com/browse/{key}",
                     in_reviews=lambda scope: scope == SCOPE, take_scopes=frozenset({SCOPE}),
                     notes_dir=lambda run: f"/notes/{run.ticket_id}", now=lambda: T0)


def run_in(store, state, ticket="ACME-1", scope=SCOPE, at=NOW, ask=(100,), **data):
    """A run of `ticket` that entered `state` at `at`, its asking message gone out as `ask`."""
    run = store.add_run(scope, ticket, at, skill="fix-this", summary=f"{ticket} title", **data)
    if state != "queued":
        store.claim(run.id, ("queued",), at, state)
    store.drop_sent(run.id, 0, at, ask_message_ids=list(ask))
    return store.run(run.id)


def queue(store, run, **entry):
    """An entry waiting in the run's outbox."""
    run = store.run(run.id)
    store.save(dataclasses.replace(run, outbox=[*run.outbox, {"text": "ACME-1 · skill run", **entry}]), NOW)
    return store.run(run.id)


def by_ticket(board, older=False):
    return {card["ticket_id"]: card for card in board.overview(older)["runs"]}


def test_columns_follow_the_state(board, store):
    waits = {"queued": "cleave", "running": "cleave", "gates": "cleave", "deferred": "cleave", "waiting": "you",
             "stopped": "you", "interrupted": "you", "no_change": "you", "pr_open": "", "dropped": "",
             "failed": ""}
    for n, state in enumerate(waits):
        run_in(store, state, ticket=f"ACME-{n}")
    cards = by_ticket(board)
    assert {card["state"]: (card["column"], card["waits_for"]) for card in cards.values()} == {
        state: ("done" if state in ("pr_open", "dropped", "failed") else "progress", whose)
        for state, whose in waits.items()
    }
    assert all(set(card) == CARD_KEYS for card in cards.values())


def test_a_card_offers_what_the_layer_takes(board, store):
    waiting = run_in(store, "waiting", ticket="ACME-1")
    alone = run_in(store, "no_change", ticket="ACME-2", standalone=True)
    running = run_in(store, "running", ticket="ACME-3")
    assert board.card(waiting.id)["offers"] == ["approve", "reply", "drop"]
    assert board.card(alone.id)["offers"] == ["reply", "close"]
    assert board.card(running.id)["offers"] == []


def test_a_done_card_offers_take_again_only_where_the_board_takes(board, store):
    dropped = run_in(store, "dropped", ticket="ACME-1")
    assert board.card(dropped.id)["offers"] == ["take"]
    failed = run_in(store, "failed", ticket="ACME-2")
    run_in(store, "waiting", ticket="ACME-2")
    assert board.card(failed.id)["offers"] == []
    elsewhere = run_in(store, "dropped", ticket="ACME-3", scope="acme/other")
    assert board.card(elsewhere.id)["offers"] == []
    with_pr = run_in(store, "pr_open", ticket="ACME-4")
    assert board.card(with_pr.id)["offers"] == []


def test_a_message_still_going_out_is_said_and_offers_no_approval(board, store):
    run = queue(store, run_in(store, "waiting"), buttons=True)
    card = board.card(run.id)
    assert card["sending"] is True and card["offers"] == ["reply"]
    line = queue(store, run_in(store, "waiting", ticket="ACME-2"), buttons=False, card=False)
    assert board.card(line.id)["sending"] is False


def test_the_plan_review_step_is_on_the_card(board, store):
    run = run_in(store, "running", phase="review", review={"step": "answer"})
    assert board.card(run.id)["review_step"] == "answer"
    after = run_in(store, "running", ticket="ACME-2", phase="work", review={"step": "answer"})
    assert board.card(after.id)["review_step"] == ""


def test_a_run_from_before_draws(board, store):
    run = run_in(store, "waiting")
    store.save(dataclasses.replace(run, state_at="", shown={}), "2026-12-05T11:00:00+00:00")
    card = board.card(run.id)
    assert card["has_text"] is False and card["text"] == "" and card["shown_at"] == ""
    assert card["version"] == card["since"] == "2026-12-05T11:00:00+00:00"
    assert card["offers"] == ["approve", "reply", "drop"]
    assert [c["id"] for c in board.overview()["runs"]] == [run.id]


def test_the_detail_carries_the_text_as_sent(board, store):
    run = run_in(store, "waiting", model="opus", turns=4, tokens_in=1000, tokens_out=200, started_at=NOW)
    store.drop_sent(run.id, 0, "2026-12-05T10:05:00+00:00", shown="Which login? <b>staging</b>")
    card = board.card(run.id)
    assert set(card) == CARD_KEYS | DETAIL_KEYS
    assert card["has_text"] is True and card["text"] == "Which login? <b>staging</b>"
    assert (card["shown_at"], card["model"], card["turns"], card["tokens_in"], card["tokens_out"],
            card["started_at"], card["notes_dir"]) == ("2026-12-05T10:05:00+00:00", "opus", 4, 1000, 200, NOW,
                                                       "/notes/ACME-1")
    assert card["ticket_url"] == "https://tracker.example.com/browse/ACME-1" and card["summary"] == "ACME-1 title"
    assert set(board.overview()["runs"][0]) == CARD_KEYS


def test_the_pr_link_knows_reviews(board, store):
    here = run_in(store, "pr_open", ticket="ACME-1", pr_number=13, pr_url="https://forge.example.com/pr/13")
    there = run_in(store, "pr_open", ticket="ACME-2", scope="acme/other", pr_number=14)
    assert (board.card(here.id)["pr_in_reviews"], board.card(here.id)["pr_number"],
            board.card(here.id)["pr_url"]) == (True, 13, "https://forge.example.com/pr/13")
    assert board.card(there.id)["pr_in_reviews"] is False


def test_older_lifts_the_window(board, store):
    old = run_in(store, "dropped", ticket="ACME-1", at=(T0 - timedelta(days=8)).isoformat())
    new = run_in(store, "dropped", ticket="ACME-2")
    assert [c["id"] for c in board.overview()["runs"]] == [new.id]
    assert [c["id"] for c in board.overview(older=True)["runs"]] == [new.id, old.id]
    assert board.overview()["take"] is True


def test_the_board_offers_take_only_with_scopes_to_take(store):
    board = RunsBoard(store, SkillActions(store, Chat(), lambda: None), now=lambda: T0)
    run = run_in(store, "dropped")
    data = board.overview()
    assert data["take"] is False and [c["id"] for c in data["runs"]] == [run.id]
    card = board.card(run.id)
    assert (card["offers"], card["ticket_url"], card["notes_dir"]) == ([], "", "")


def test_an_unknown_run_has_no_card(board):
    assert board.card("nope") is None


@pytest.mark.parametrize("field, value", [("shown", None), ("shown", [1]), ("review", None), ("review", ["step"])])
def test_a_run_whose_card_cannot_be_built_is_skipped_with_a_warning(board, store, conn, caplog, field, value):
    good = run_in(store, "waiting", ticket="ACME-1")
    damaged = run_in(store, "running", ticket="ACME-2", phase="review", review={"step": "read"})
    data = json.loads(conn.execute("SELECT data FROM skill_runs WHERE id = ?", (damaged.id,)).fetchone()[0])
    conn.execute("UPDATE skill_runs SET data = ? WHERE id = ?", (json.dumps({**data, field: value}), damaged.id))
    with caplog.at_level(logging.WARNING, logger="orchestrator.skillflow.runs_board"):
        assert [card["id"] for card in board.overview()["runs"]] == [good.id]
        assert board.card(damaged.id) is None
        assert board.card(good.id)["id"] == good.id
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == [f"Skill run {damaged.id} not read: AttributeError"] * 2


@pytest.mark.parametrize("reason", ["back to unsorted by the operator", "moved to parent by the operator"])
def test_no_take_again_for_a_ticket_sent_back_to_unsorted_or_moved(board, store, reason):
    """Its ticket is in Unsorted, or another repo's run has it: a take into this repo would undo the operator's
    choice."""
    run = run_in(store, "dropped", reason=reason)
    assert board.card(run.id)["offers"] == []
    assert board.card(run_in(store, "dropped", ticket="ACME-2", reason="dropped by the operator").id)["offers"] == [
        "take"]


@pytest.mark.parametrize("reason", [
    "returning to unsorted by the operator", "moving to parent by the operator",   # a take cut while it wrote
    "back to unsorted by the operator; not all done", "move to parent failed; back to unsorted",
    "move to parent failed; not all done",
    "move to parent not done",
])
def test_take_again_after_an_unsort_or_move_that_did_not_end_clean(board, store, reason):
    """The ticket may still be labelled for this repo, or its writes were cut: Take again is the way back."""
    assert board.card(run_in(store, "dropped", reason=reason).id)["offers"] == ["take"]


def test_take_again_only_for_a_key_the_take_accepts(board, store):
    jira = run_in(store, "dropped", ticket="ACME-1")
    assert board.card(jira.id)["offers"] == ["take"]
    for key in ("a1b2c3", "ACME-1x", "#12"):     # a card of another tracker: the take route would refuse it
        assert board.card(run_in(store, "dropped", ticket=key).id)["offers"] == []


# --- the To do column ---

from orchestrator.skillflow.assigned_store import AssignedStore, AssignedTicket  # noqa: E402


def test_overview_has_no_todo_without_a_store(board):
    assert board.overview()["todo"] == []


def test_overview_lists_each_projects_todo_in_order_with_its_read(store, conn):
    assigned = AssignedStore(conn)
    assigned.replace("octo", [AssignedTicket("OCTO-1", "Fix", "Open", "High", "Bug", "https://o.example/OCTO-1",
                                             (), ("app",))], NOW)
    assigned.replace("acme", [AssignedTicket("ACME-2", "Two", "Open", "", "Task", "https://a.example/ACME-2",
                                             ("x",), ("app", "web")),
                              AssignedTicket("ACME-1", "One", "Reopened", "Low", "Bug", "", (), (), "web")], NOW)
    assigned.failed("acme", "ConnectTimeout", NOW)
    actions = SkillActions(store, Chat(), lambda: None, now=lambda: T0)
    board = RunsBoard(store, actions, assigned=assigned, now=lambda: T0)
    assert board.overview()["todo"] == [
        {"project": "acme", "read_at": NOW, "error": "ConnectTimeout", "cards": [
            {"key": "ACME-2", "url": "https://a.example/ACME-2", "summary": "Two", "status": "Open", "priority": "",
             "issue_type": "Task", "offers": ["app", "web"], "blocked": ""},
            {"key": "ACME-1", "url": "", "summary": "One", "status": "Reopened", "priority": "Low",
             "issue_type": "Bug", "offers": [], "blocked": "web"}], "hidden": []},
        {"project": "octo", "read_at": NOW, "error": "", "cards": [
            {"key": "OCTO-1", "url": "https://o.example/OCTO-1", "summary": "Fix", "status": "Open",
             "priority": "High", "issue_type": "Bug", "offers": ["app"], "blocked": ""}], "hidden": []},
    ]


def test_todo_hides_a_ticket_that_got_a_run_since_the_poll(store, conn):
    assigned = AssignedStore(conn)
    assigned.replace("acme", [AssignedTicket("ACME-1", "One", "Open", "", "", "", (), ("app",)),
                              AssignedTicket("ACME-2", "Two", "Open", "", "", "", (), ("app",))], NOW)
    run_in(store, "waiting", ticket="ACME-1")
    run_in(store, "dropped", ticket="ACME-2")
    actions = SkillActions(store, Chat(), lambda: None, now=lambda: T0)
    board = RunsBoard(store, actions, assigned=assigned, now=lambda: T0)
    assert [c["key"] for c in board.overview()["todo"][0]["cards"]] == ["ACME-2"]


def test_a_run_stored_as_compared_draws_like_any_pr_open_run(board, store):
    old = run_in(store, "pr_open", ticket="ACME-7", standalone=False, released=True,
                 facts={"staged_branch": "feature/ACME-7"})
    new = run_in(store, "pr_open", ticket="ACME-8", standalone=True, released=True)
    strip = lambda card: {k: v for k, v in card.items() if k not in ("id", "ticket_id", "ticket_url", "summary", "notes_dir")}
    assert strip(board.card(old.id)) == strip(board.card(new.id))
    assert "compared" not in board.card(old.id) and "comparison" not in board.card(old.id)


def test_card_has_targets(store):
    class Moves:
        def targets(self, run):
            return ["web", "api"]

        def knows(self, run):
            return True

    run = run_in(store, "waiting")
    plain = RunsBoard(store, SkillActions(store, Chat(), lambda: None, now=lambda: T0), now=lambda: T0)
    assert plain.card(run.id)["targets"] == []
    moved = RunsBoard(store, SkillActions(store, Chat(), lambda: None, now=lambda: T0, moves=Moves()), now=lambda: T0)
    assert moved.card(run.id)["targets"] == ["web", "api"]


def test_todo_lists_hidden(store, conn):
    assigned = AssignedStore(conn)
    assigned.replace("acme", [AssignedTicket("ACME-1", "One", "Open", "", "", "https://a.example/ACME-1", (), ("app",)),
                              AssignedTicket("ACME-2", "Two", "Reopened", "", "", "", (), ("app",))], NOW)
    assert assigned.hide("acme", "ACME-2", NOW)
    actions = SkillActions(store, Chat(), lambda: None, now=lambda: T0)
    board = RunsBoard(store, actions, assigned=assigned, now=lambda: T0)
    project = board.overview()["todo"][0]
    assert [c["key"] for c in project["cards"]] == ["ACME-1"]
    assert project["hidden"] == [{"key": "ACME-2", "url": "", "summary": "Two", "status": "Reopened"}]
