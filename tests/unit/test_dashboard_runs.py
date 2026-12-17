# tests/unit/test_dashboard_runs.py
from __future__ import annotations

import logging

import pytest
from starlette.testclient import TestClient

from dashboard.event_store import EventStore
from dashboard.events import EventBus
from dashboard.web import create_app
from orchestrator.reviewer.db import connect
from orchestrator.skillflow.actions import Outcome, SkillActions, version_of
from orchestrator.skillflow.assigned import TakeAnswer
from orchestrator.skillflow.runs_board import RunsBoard
from orchestrator.skillflow.store import SkillStore
from orchestrator.tg_i18n import ENGLISH, telegram_language
from tests.unit.test_skillflow_actions import T0, FakeChat, waiting_run

MOVED_ON = "The run has moved on since this card was drawn; nothing was done."


@pytest.fixture
async def events(tmp_path):
    s = EventStore(str(tmp_path / "e.db"))
    await s.initialize()
    yield s
    await s.close()


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "reviewer.db")


@pytest.fixture
def store(conn):
    return SkillStore(conn)


@pytest.fixture
def chat():
    return FakeChat()


@pytest.fixture
def language():
    """The run's language, as the layer's language_of gives it; a test sets ["uk"]."""
    return [ENGLISH]


@pytest.fixture
def actions(store, conn, chat, language):
    return SkillActions(store, chat, lambda: None, now=lambda: T0,
                        language_of=lambda scope: language[0])


@pytest.fixture
def board(store, actions):
    return RunsBoard(store, actions, now=lambda: T0)


@pytest.fixture
def client(events, board, actions):
    return TestClient(create_app(EventBus(), events, runs=board, run_actions=actions))


class FakeTake:
    def __init__(self, answer=None):
        self.calls: list[list[str]] = []
        self.answer = answer or {"valid": ["ACME-1"], "invalid": ["ACME-2: already has a run (waiting)"]}

    async def __call__(self, keys):
        self.calls.append(keys)
        return self.answer


@pytest.fixture
def take():
    return FakeTake()


class FakeTakeAssigned:
    def __init__(self):
        self.calls: list[tuple[str, str, str]] = []

    async def __call__(self, project, key, repo):
        self.calls.append((project, key, repo))
        if key == "ACME-9":
            return None
        return TakeAnswer("done", "Labelled and taken.")


@pytest.fixture
def take_assigned():
    return FakeTakeAssigned()


@pytest.fixture
def client_with_take(events, board, actions, take, take_assigned):
    return TestClient(create_app(EventBus(), events, runs=board, run_actions=actions, run_take=take,
                                 run_take_assigned=take_assigned))


def _in_ukrainian(app):
    """The app with every request served under Ukrainian, as a Telegram-language context might leave it."""
    async def run(scope, receive, send):
        with telegram_language("uk"):
            await app(scope, receive, send)
    return run


@pytest.fixture
def client_uk(events, board, actions, language):
    language[0] = "uk"
    return TestClient(_in_ukrainian(create_app(EventBus(), events, runs=board, run_actions=actions)))


def press(client, run, what, **extra):
    return client.post("/api/runs/act", json={"id": run.id, "what": what, "version": version_of(run), **extra})


def test_the_runs_route_returns_the_cards(client, store):
    run = waiting_run(store)
    r = client.get("/api/runs")
    assert r.status_code == 200 and r.json()["take"] is False
    assert [(card["id"], card["state"], card["version"]) for card in r.json()["runs"]] == [
        (run.id, "waiting", version_of(run))]
    assert client.get("/api/runs?older=1").json()["runs"][0]["id"] == run.id
    detail = client.get(f"/api/runs/run?id={run.id}")
    assert detail.status_code == 200 and detail.json()["id"] == run.id and "text" in detail.json()


def test_a_run_not_known_is_404(client):
    r = client.get("/api/runs/run?id=nope")
    assert r.status_code == 404 and r.json() == {"error": "run not known"}


def test_without_a_board_the_route_is_absent(events):
    c = TestClient(create_app(EventBus(), events))
    assert c.get("/api/runs").status_code == 404
    assert c.post("/api/runs/act", json={}).status_code in (404, 405)


def test_a_press_is_answered_and_the_run_moves(client, store, chat):
    run = waiting_run(store)
    r = client.post("/api/runs/act", json={"id": run.id, "what": "approve", "version": version_of(run)})
    assert r.json()["state"] == "done" and r.json()["text"] == "Approved — the session goes on."
    assert store.run(run.id).state == "queued" and r.json()["card"]["state"] == "queued"
    # Sent after the answer (a background task; the test client runs it).
    assert chat.notes == [(run.id, "🖥 Dashboard: Approve — Approved — the session goes on.")]


def test_the_answer_on_the_card_is_english_and_the_line_the_runs_language(client_uk, store, chat):
    run = waiting_run(store)
    r = press(client_uk, run, "approve")
    assert r.json()["text"] == "Approved — the session goes on."
    assert chat.notes == [(run.id, "🖥 Дашборд: Схвалити — Схвалено — сесія продовжується.")]


def test_a_stale_card_is_refused_and_redrawn(client, store, chat):
    run = waiting_run(store)
    r = client.post("/api/runs/act", json={"id": run.id, "what": "approve", "version": "2026-01-01T00:00:00+00:00"})
    assert r.status_code == 200
    assert r.json()["state"] == "refused" and r.json()["text"] == MOVED_ON
    assert r.json()["card"]["state"] == "waiting" and r.json()["card"]["version"] == version_of(run)
    assert store.run(run.id).state == "waiting"


def test_a_refusal_is_not_announced(client, store, chat):
    run = waiting_run(store, state="running")
    r = press(client, run, "approve")
    assert r.json()["state"] == "refused" and r.json()["text"]
    assert chat.notes == [] and store.run(run.id).state == "running"


def test_a_press_on_a_run_not_known_is_refused_without_a_card(client, chat):
    r = client.post("/api/runs/act", json={"id": "0123456789ab", "what": "drop", "version": "v"})
    assert r.json() == {"state": "refused", "text": "This skill run is not known; nothing was done.", "card": None}
    assert chat.notes == []


def test_a_reply_goes_to_the_session_and_ok_is_a_reply(client, store, chat):
    """Review Focus 3: "ok" typed in the box is a reply; the approval is the button."""
    run = waiting_run(store)
    r = press(client, run, "reply", text="ok")
    assert r.json()["state"] == "done" and r.json()["text"] == "Got it — the session continues with your reply."
    taken = store.run(run.id)
    assert (taken.state, taken.pending, taken.approved) == ("queued", "ok", False)
    assert chat.notes == [(run.id, "🖥 Dashboard: Reply — Got it — the session continues with your reply.")]


@pytest.mark.parametrize("text", ["", "   ", None])
def test_a_reply_needs_a_text(client, store, chat, text):
    run = waiting_run(store)
    r = press(client, run, "reply", text=text)
    assert r.status_code == 400 and r.json() == {"error": "a reply needs a text"}
    assert store.run(run.id) == run and chat.notes == []


def test_a_reply_without_a_text_field_needs_a_text(client, store):
    run = waiting_run(store)
    r = press(client, run, "reply")
    assert r.status_code == 400 and r.json() == {"error": "a reply needs a text"}


def test_a_reply_over_4000_characters_is_400(client, store):
    run = waiting_run(store)
    r = press(client, run, "reply", text="x" * 4001)
    assert r.status_code == 400 and r.json() == {"error": "a reply is at most 4000 characters"}
    assert store.run(run.id) == run
    assert press(client, run, "reply", text="x" * 4000).json()["state"] == "done"   # Telegram's limit is taken


def test_close_and_drop_through_the_route(client, store, chat):
    alone = waiting_run(store, state="no_change", standalone=True)
    r = press(client, alone, "close")
    assert r.json()["state"] == "done" and r.json()["text"] == "Closed. Nothing was pushed."
    assert store.run(alone.id).state == "dropped" and store.run(alone.id).reason == "closed by the operator"
    other = store.add_run("acme/app", "ACME-2", T0.isoformat(), skill="fix-this", chat_id="-100")
    other.state = "waiting"
    store.save(other, T0.isoformat())
    store.drop_sent(other.id, 0, T0.isoformat(), ask_message_ids=[101])
    other = store.run(other.id)
    r = press(client, other, "drop")
    assert r.json()["state"] == "done" and r.json()["text"] == "Dropped. Nothing was pushed."
    assert r.json()["card"]["state"] == "dropped"
    assert [line for _, line in chat.notes] == ["🖥 Dashboard: Close — Closed. Nothing was pushed.",
                                                "🖥 Dashboard: Drop — Dropped. Nothing was pushed."]


def test_close_of_a_run_stored_as_compared_is_done(client, store):
    compared = waiting_run(store, state="no_change", standalone=False)
    r = press(client, compared, "close")
    assert r.json()["state"] == "done" and r.json()["text"] == "Closed. Nothing was pushed."


@pytest.mark.parametrize("body", [{}, {"id": 1}, {"id": "x", "what": "merge", "version": "v"},
                                  {"id": "x", "what": "approve"}, {"id": "x", "what": "text", "version": "v"},
                                  {"id": "x", "what": "approve", "version": 3}, [],
                                  {"id": "x", "what": ["approve"], "version": "v"},
                                  {"id": "x", "what": {"a": 1}, "version": "v"},
                                  {"id": "ABC", "what": "approve", "version": "v"},
                                  {"id": "a" * 33, "what": "approve", "version": "v"}])
def test_a_malformed_press_is_400(client, body):
    r = client.post("/api/runs/act", json=body)
    assert r.status_code == 400 and r.json()["error"]


@pytest.mark.parametrize("headers", [
    {"Content-Type": "text/plain"},
    {"Content-Type": "application/json", "Origin": "http://evil.example"},
    {"Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"},
])
@pytest.mark.parametrize("path", ["/api/runs/act", "/api/runs/take", "/api/runs/take-assigned"])
def test_a_cross_site_write_is_refused(client_with_take, store, chat, take, take_assigned, headers, path):
    run = waiting_run(store)
    body = (f'{{"id": "{run.id}", "what": "approve", "version": "{version_of(run)}", "keys": ["ACME-1"]}}').encode()
    r = client_with_take.post(path, content=body, headers=headers)
    assert r.status_code == 403 and r.json() == {"error": "cross-site request refused"}
    assert store.run(run.id) == run and chat.notes == [] and take.calls == []
    assert take_assigned.calls == []


def test_the_log_line_never_holds_the_reply(client, store, caplog):
    run = waiting_run(store)
    with caplog.at_level(logging.DEBUG):   # every logger, at every level
        press(client, run, "reply", text="the secret word is swordfish")
        press(client, run, "reply", text="swordfish again")    # the run is queued now: refused
    lines = [r.getMessage() for r in caplog.records if r.name == "dashboard.runs_api"]
    assert lines == [
        f"Dashboard reply on run {run.id} (acme/app ACME-1): done",
        (f"Dashboard reply on run {run.id} (acme/app ACME-1): refused"
         " 'The run is working (queued); nothing was done. Reply again when it stops.'"),
    ]
    assert "swordfish" not in caplog.text


def test_take_takes_keys_and_says_why_not(client_with_take, take, caplog):
    with caplog.at_level(logging.INFO, logger="dashboard.runs_api"):
        r = client_with_take.post("/api/runs/take", json={"keys": ["ACME-1", "ACME-2"]})
    assert r.status_code == 200
    assert r.json() == {"taken": ["ACME-1"], "refused": ["ACME-2: already has a run (waiting)"]}
    assert take.calls == [["ACME-1", "ACME-2"]]
    assert "Dashboard take of 2 key(s): 1 taken, 1 refused" in caplog.text


def test_take_cleans_its_keys(client_with_take, take):
    r = client_with_take.post("/api/runs/take", json={"keys": [" acme-1", " ACME-1 ", "acme-2"]})
    assert r.status_code == 200 and take.calls == [["ACME-1", "ACME-2"]]


class ScopedTake(FakeTake):
    async def __call__(self, keys, *, scope=None):
        self.calls.append((keys, scope))
        return self.answer


def test_take_passes_one_scope(events, board, actions):
    """Take again sends its card's scope with the key; the take gets it only when one was sent."""
    take = ScopedTake()
    c = TestClient(create_app(EventBus(), events, runs=board, run_actions=actions, run_take=take))
    r = c.post("/api/runs/take", json={"keys": ["shop-1"], "scope": "initech/kds"})
    assert r.status_code == 200 and take.calls == [(["SHOP-1"], "initech/kds")]


def test_a_scope_with_two_keys_is_refused(client_with_take, take):
    r = client_with_take.post("/api/runs/take", json={"keys": ["SHOP-1", "SHOP-2"], "scope": "initech/kds"})
    assert r.status_code == 400 and r.json() == {"error": "scope goes with one key"} and take.calls == []


@pytest.mark.parametrize("scope", [5, ["initech/kds"], {"project": "initech"}])
def test_a_scope_that_is_no_text_is_refused(client_with_take, take, scope):
    r = client_with_take.post("/api/runs/take", json={"keys": ["SHOP-1"], "scope": scope})
    assert r.status_code == 400 and r.json() == {"error": "scope: a project's repo, as acme/app"} and take.calls == []


def test_the_overview_says_whether_the_board_takes(events, store, actions):
    board = RunsBoard(store, actions, take_scopes=frozenset({"acme/app"}), now=lambda: T0)
    c = TestClient(create_app(EventBus(), events, runs=board, run_actions=actions, run_take=FakeTake()))
    assert c.get("/api/runs").json()["take"] is True


# 21 entries: refused before duplicates are dropped.
@pytest.mark.parametrize("keys", [[], ["x"], ["ACME-1"] * 21, "ACME-1", [1], ["ACME-1 ACME-2"], ["ACME-"],
                                  ["1ACME-1"], None])
def test_take_refuses_what_are_no_keys(client_with_take, take, keys):
    r = client_with_take.post("/api/runs/take", json={"keys": keys})
    assert r.status_code == 400 and r.json()["error"] and take.calls == []


def test_without_a_take_callback_the_route_is_404(client):
    r = client.post("/api/runs/take", json={"keys": ["ACME-1"]})
    assert r.status_code == 404


def test_a_line_that_fails_does_not_fail_the_press(client, store, chat):
    """Review Focus 4: a note that raises or returns False; the press still answers on the card."""
    chat.note_result = RuntimeError("telegram said no")
    run = waiting_run(store)
    r = press(client, run, "approve")
    assert r.status_code == 200 and r.json()["state"] == "done" and r.json()["card"]["state"] == "queued"
    chat.note_result = False
    run = waiting_run(store, ask=(200,))
    r = press(client, run, "approve")
    assert r.status_code == 200 and r.json()["state"] == "done"


def test_a_press_whose_id_holds_a_line_break_is_400_and_logs_nothing(client, caplog):
    with caplog.at_level(logging.INFO):
        r = client.post("/api/runs/act", json={"id": "abc\nDashboard approve on run forged", "what": "approve",
                                               "version": "v"})
    assert r.status_code == 400 and r.json()["error"]
    assert not any("forged" in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("run_id", ["abc%0Aforged", "ABC", "a" * 33])
def test_a_run_id_of_another_shape_is_not_known(client, run_id):
    r = client.get(f"/api/runs/run?id={run_id}")
    assert r.status_code == 404 and r.json() == {"error": "run not known"}


class BrokenCards:
    """A board whose cards cannot be built: the press is answered anyway."""

    def __init__(self, board):
        self.overview = board.overview

    def card(self, run_id):
        raise RuntimeError("no card")


def test_a_press_whose_card_cannot_be_built_still_answers_and_announces(events, store, actions, chat, caplog):
    c = TestClient(create_app(EventBus(), events, runs=BrokenCards(RunsBoard(store, actions, now=lambda: T0)),
                              run_actions=actions))
    run = waiting_run(store)
    with caplog.at_level(logging.INFO, logger="dashboard.runs_api"):
        r = press(c, run, "approve")
    assert r.status_code == 200
    assert r.json() == {"state": "done", "text": "Approved — the session goes on.", "card": None}
    assert store.run(run.id).state == "queued"
    assert chat.notes == [(run.id, "🖥 Dashboard: Approve — Approved — the session goes on.")]
    lines = [r.getMessage() for r in caplog.records if r.name == "dashboard.runs_api"]
    assert lines == [f"Skill run {run.id}: its card not built: RuntimeError",
                     f"Dashboard approve on run {run.id} (acme/app ACME-1): done"]


def test_a_press_on_a_damaged_run_answers_without_its_card(client, store, conn, chat):
    run = waiting_run(store)
    conn.execute("UPDATE skill_runs SET data = json_set(data, '$.shown', json('null')) WHERE id = ?", (run.id,))
    r = press(client, run, "approve")
    assert r.status_code == 200 and r.json()["state"] == "done" and r.json()["card"] is None
    assert chat.notes == [(run.id, "🖥 Dashboard: Approve — Approved — the session goes on.")]


def test_take_assigned_answers_the_take(client_with_take, take_assigned, caplog):
    with caplog.at_level(logging.INFO, logger="dashboard.runs_api"):
        r = client_with_take.post("/api/runs/take-assigned", json={"project": "acme", "key": "ACME-1", "repo": "app"})
    assert r.status_code == 200 and r.json() == {"state": "done", "text": "Labelled and taken."}
    assert take_assigned.calls == [("acme", "ACME-1", "app")]
    assert "Dashboard take-assigned acme ACME-1 → app: done" in caplog.text


def test_take_assigned_of_a_key_not_listed_is_400(client_with_take):
    r = client_with_take.post("/api/runs/take-assigned", json={"project": "acme", "key": "ACME-9", "repo": "app"})
    assert r.status_code == 400 and r.json() == {"error": "ACME-9 is not in the To do list of acme."}


@pytest.mark.parametrize("body", [{}, {"project": "acme", "key": "ACME-1"}, {"project": "acme", "repo": "app"},
                                  {"project": 1, "key": "ACME-1", "repo": "app"},
                                  {"project": "acme", "key": "nope", "repo": "app"}])
def test_take_assigned_needs_project_key_and_repo(client_with_take, take_assigned, body):
    r = client_with_take.post("/api/runs/take-assigned", json=body)
    assert r.status_code == 400 and r.json()["error"] and take_assigned.calls == []


def test_take_assigned_is_absent_without_its_take(client):
    r = client.post("/api/runs/take-assigned", json={"project": "acme", "key": "ACME-1", "repo": "app"})
    assert r.status_code == 404


class FakeStore:
    def __init__(self):
        self.calls = []
        self.listed = {("acme", "ACME-1")}

    def hide(self, project, key, now):
        self.calls.append(("hide", project, key))
        return (project, key) in self.listed

    def unhide(self, project, key):
        self.calls.append(("unhide", project, key))
        return (project, key) in self.listed


def test_act_move_needs_repo(client, store):
    run = waiting_run(store)
    for extra in ({}, {"repo": 3}, {"repo": ""}):
        r = press(client, run, "move", **extra)
        assert r.status_code == 400 and r.json()["error"]


def test_act_move_passes_target(events, board, store):
    class Actions:
        def __init__(self):
            self.calls = []

        async def act(self, run_id, what, *, text="", version=None, target=""):
            self.calls.append((what, target))
            return Outcome(False, "not_known")

    actions = Actions()
    client = TestClient(create_app(EventBus(), events, runs=board, run_actions=actions))
    run = waiting_run(store)
    press(client, run, "move", repo="web")
    press(client, run, "unsort")
    assert actions.calls == [("move", "web"), ("unsort", "")]


def test_hide_and_unhide_routes(events, board, actions, caplog):
    assigned = FakeStore()
    client = TestClient(create_app(EventBus(), events, runs=board, run_actions=actions, run_assigned=assigned))
    body = {"project": "acme", "key": "ACME-1"}
    with caplog.at_level(logging.INFO, logger="dashboard.runs_api"):
        assert client.post("/api/runs/hide", json=body).json() == {"state": "done", "text": "Hidden."}
        assert client.post("/api/runs/hide", json={"project": "acme", "key": "ACME-2"}).json() == {
            "state": "refused", "text": "Not in the Unsorted list of acme."}
        assert client.post("/api/runs/unhide", json=body).json() == {
            "state": "done", "text": "Back in Unsorted after the next read."}
        assert client.post("/api/runs/unhide", json={"project": "acme", "key": "ACME-2"}).json() == {
            "state": "refused", "text": "Not hidden."}
    assert "Dashboard hide acme ACME-1: done" in caplog.text
    for path, bad in (("hide", {"project": "acme", "key": "nope"}), ("unhide", {"key": "ACME-1"}),
                      ("hide", {"project": "", "key": "ACME-1"})):
        assert client.post(f"/api/runs/{path}", json=bad).status_code == 400


def test_hide_routes_are_absent_without_a_store(client):
    assert client.post("/api/runs/hide", json={"project": "acme", "key": "ACME-1"}).status_code in (404, 405)


@pytest.mark.parametrize("code, values, state", [
    ("moved", {"repo": "web", "problems": ""}, "done"),
    ("move_fell_back", {"repo": "web", "reason": "paused", "problems": ""}, "refused"),
    ("move_not_done", {"repo": "web", "reason": "the old label stayed; move the ticket by hand", "problems": ""},
     "refused"),
    ("unsorted", {"problems": ""}, "done"),
    ("unsorted", {"problems": "label not removed: RuntimeError"}, "refused"),
])
def test_a_move_that_did_not_move_is_answered_refused_and_still_announced(events, board, store, code, values,
                                                                          state):
    """The run is dropped all the same (outcome.done): its Telegram line goes out, but the card says the ticket did
    not move."""
    class Actions:
        def __init__(self):
            self.announced = []

        async def act(self, run_id, what, *, text="", version=None, target=""):
            return Outcome(True, code, values, store.run(run_id))

        async def announce(self, what, outcome):
            self.announced.append((what, outcome.code))

    actions = Actions()
    client = TestClient(create_app(EventBus(), events, runs=board, run_actions=actions))
    run = waiting_run(store)
    r = press(client, run, "move", repo="web")
    assert r.json()["state"] == state and r.json()["text"].startswith(("Moved", "Not moved", "Back in", "Not all"))
    assert actions.announced == [("move", code)]
