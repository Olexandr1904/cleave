"""TicketMoves: Back to Unsorted and Move to <repo>, the tracker writes and Move's take."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from config.schemas import LoadedProject, ProjectConfig, ProjectInfo, RepoConfig, RepoInfo
from orchestrator.reviewer.db import connect
from orchestrator.skillflow.moves import MoveResult, TicketMoves
from orchestrator.skillflow.store import SkillStore
from orchestrator.switches import scope_of

NOW = "2026-12-17T10:00:00+00:00"


class FakeTracker:
    """Records every write in order; `errors[method]` makes that method raise."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.errors: dict[str, Exception] = {}

    async def _write(self, name, *args):
        await asyncio.sleep(0)
        if name in self.errors:
            raise self.errors[name]
        self.calls.append((name, *args))

    async def remove_labels(self, ticket_id, labels):
        await self._write("remove_labels", ticket_id, labels)

    async def add_labels(self, ticket_id, labels):
        await self._write("add_labels", ticket_id, labels)

    async def add_comment(self, ticket_id, comment):
        await self._write("add_comment", ticket_id, comment)

    async def transition_ticket(self, ticket_id, status):
        await self._write("transition_ticket", ticket_id, status)


class FakeTake:
    """ManualTake's two calls: a run in the asked repo (the first repo label's, for a call) unless `refusal` is set."""

    def __init__(self, store: SkillStore, calls: list[tuple]):
        self.store = store
        self.calls = calls
        self.refusal = ""
        self.error: Exception | None = None
        self.scope = ""   # where a call takes the ticket

    def _answer(self, key, scope):
        if self.error is not None:
            raise self.error
        if self.refusal:
            return {"valid": [], "invalid": [f"{key}: {self.refusal}"]}
        self.store.add_run(scope, key, NOW, facts={"assignee": "", "status": "In Progress"})
        return {"valid": [key], "invalid": []}

    async def __call__(self, keys):
        self.calls.append(("take", keys))
        return self._answer(keys[0], self.scope)

    async def take_into(self, key, project_id, repo_id):
        self.calls.append(("take_into", key, project_id, repo_id))
        return self._answer(key, self.scope or scope_of(project_id, repo_id))


def repo(repo_id: str, served: bool = True) -> RepoConfig:
    return RepoConfig(repo=RepoInfo(id=repo_id), tracker_label=repo_id, skill_flow_set=served)


@pytest.fixture
def rig(tmp_path):
    conn = connect(tmp_path / "reviewer.db")
    r = SimpleNamespace(store=SkillStore(conn), projects={}, trackers={}, served=set(), paused=set(),
                        runs_dir=tmp_path / "runs")
    r.tracker = FakeTracker()
    r.take = FakeTake(r.store, r.tracker.calls)

    def add(project_id, *repos, label_free=False):
        config = ProjectConfig(project=ProjectInfo(id=project_id))
        config.tracker.provider = "jira"
        config.tracker.jira.trigger_labels = [] if label_free else ["ai-pipeline"]
        config.tracker.jira.project_key = "ACME"
        for cfg in repos:
            cfg.tracker = config.tracker   # as the loader gives each repo its project's tracker
        r.projects[project_id] = LoadedProject(config=config, repos={cfg.repo.id: cfg for cfg in repos})
        r.served |= {scope_of(project_id, cfg.repo.id) for cfg in repos if cfg.skill_flow_set}
        r.trackers[project_id] = r.tracker

    def moves():
        return TicketMoves(r.projects, r.trackers.get, r.store, r.take, served=frozenset(r.served),
                           is_running=lambda p, rp: scope_of(p, rp) not in r.paused, runs_dir=r.runs_dir)

    def run(scope="acme/app", state="no_change", **data):
        made = r.store.add_run(scope, "ACME-1", NOW, **data)
        made.state = state
        r.store.save(made, NOW)
        return made

    r.add, r.moves, r.run = add, moves, run
    return r


def comments(rig):
    return [call[2] for call in rig.tracker.calls if call[0] == "add_comment"]


def test_targets_exclude_own_paused_and_unserved(rig):
    rig.add("acme", repo("app"), repo("parent"), repo("ios"), repo("web", served=False))
    rig.paused.add("acme/ios")
    assert rig.moves().targets(rig.run()) == ["parent"]
    rig.add("solo", repo("app"))
    assert rig.moves().targets(rig.run(scope="solo/app")) == []


def test_knows_a_run_whose_repo_is_still_its_projects(rig):
    rig.add("acme", repo("app"), repo("parent"))
    moves = rig.moves()
    assert moves.knows(rig.run())
    assert not moves.knows(rig.run(scope="acme/gone"))
    assert not moves.knows(rig.run(scope="initech/app"))


async def test_unsort_labelled_removes_repo_label_comments_restores_status(rig):
    rig.add("acme", repo("app"), repo("parent"))
    result = await rig.moves().unsort(rig.run(facts={"status": "Open"}, outcome="no app fix"))
    names = [call[0] for call in rig.tracker.calls]
    assert names == ["remove_labels", "add_comment", "transition_ticket"]
    assert rig.tracker.calls[0] == ("remove_labels", "ACME-1", ["app"])
    assert rig.tracker.calls[1][2].startswith("Cleave: ")
    assert rig.tracker.calls[2] == ("transition_ticket", "ACME-1", "Open")
    assert (result.status, result.problems, result.taken, result.fell_back, result.reason) == (
        "Open", (), False, False, "")


async def test_unsort_comment_by_state(rig):
    rig.add("acme", repo("app"))
    await rig.moves().unsort(rig.run(facts={"status": "Open"}, outcome="no app fix", status_line="Looked at it"))
    await rig.moves().unsort(rig.run(state="stopped", facts={"status": "Open"}))
    first, second = comments(rig)
    assert first == ("Cleave: app has nothing to change for this ticket (no app fix). "
                     "The ticket is back in its earlier status.\n\nLooked at it")
    assert "Cleave stopped work on this ticket in app." in second
    assert "()" not in second


async def test_unsort_label_free_writes_no_label(rig):
    rig.add("acme", repo("app"), label_free=True)
    result = await rig.moves().unsort(rig.run(facts={"status": "Open"}))
    assert [call[0] for call in rig.tracker.calls] == ["add_comment", "transition_ticket"]
    assert result.problems == ()


async def test_unsort_status_falls_back_to_todo(rig):
    rig.add("acme", repo("app"))
    statuses = rig.projects["acme"].config.tracker.jira.statuses
    statuses.todo, statuses.in_progress = "Backlog", "Doing"
    result = await rig.moves().unsort(rig.run(facts={"status": "doing"}))
    assert rig.tracker.calls[-1] == ("transition_ticket", "ACME-1", "Backlog")
    assert result.status == "Backlog"


async def test_unsort_without_status_fact_skips_transition(rig):
    rig.add("acme", repo("app"))
    result = await rig.moves().unsort(rig.run())
    assert "transition_ticket" not in [call[0] for call in rig.tracker.calls]
    assert result.status == ""


async def test_unsort_keeps_going_after_a_failed_write(rig, caplog):
    rig.add("acme", repo("app"))
    response = httpx.Response(403, request=httpx.Request("PUT", "https://acme.example"))
    rig.tracker.errors["remove_labels"] = httpx.HTTPStatusError("tracker-said-this", request=response.request, response=response)
    result = await rig.moves().unsort(rig.run(facts={"status": "Open"}))
    assert [call[0] for call in rig.tracker.calls] == ["add_comment", "transition_ticket"]
    assert result.problems == ("label not removed: HTTPStatusError 403",)
    assert "ACME-1: label not removed: HTTPStatusError 403" in caplog.text
    assert "tracker-said-this" not in caplog.text   # never the error's own message


async def test_unsort_without_a_tracker_records_one_problem(rig):
    rig.add("acme", repo("app"))
    rig.trackers.clear()
    result = await rig.moves().unsort(rig.run(facts={"status": "Open"}))
    assert (result.problems, result.status, rig.tracker.calls) == (("no tracker",), "", [])


async def test_move_labelled_swaps_labels_and_takes(rig):
    rig.add("acme", repo("app"), repo("parent"))
    rig.take.scope = "acme/parent"
    old = rig.run(facts={"status": "Open"}, outcome="no app fix")
    result = await rig.moves().move(old, "parent", "The fix belongs in the parent repo.")
    assert rig.tracker.calls == [("remove_labels", "ACME-1", ["app"]), ("add_labels", "ACME-1", ["parent"]),
                                 ("take", ["ACME-1"])]
    assert (result.taken, result.fell_back, result.reason, result.problems) == (True, False, "", ())
    [new] = rig.store.runs_for_ticket("acme/parent", "ACME-1")
    assert new.facts["status"] == "Open"
    handoff = (rig.runs_dir / new.id / "ticket" / "handoff.md").read_text()
    assert "The fix belongs in the parent repo." in handoff
    assert "app" in handoff and "no app fix" in handoff


async def test_move_label_free_uses_take_into(rig):
    rig.add("acme", repo("app"), repo("parent"), label_free=True)
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "parent", "text")
    assert rig.tracker.calls == [("take_into", "ACME-1", "acme", "parent")]
    assert result.taken


async def test_move_refused_falls_back_to_unsorted(rig):
    rig.add("acme", repo("app"), repo("parent"))
    rig.take.refusal = "paused"
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "parent", "text")
    names = [call[0] for call in rig.tracker.calls]
    assert names == ["remove_labels", "add_labels", "take", "remove_labels", "add_comment", "transition_ticket"]
    assert rig.tracker.calls[3] == ("remove_labels", "ACME-1", ["parent"])
    assert (result.taken, result.fell_back, result.reason, result.status) == (False, True, "paused", "Open")
    assert rig.store.runs_for_ticket("acme/parent", "ACME-1") == []


async def test_move_does_not_take_when_the_old_label_stayed(rig):
    """A ticket still labelled for its old repo would be routed back there by the take."""
    rig.add("acme", repo("app"), repo("parent"))
    rig.tracker.errors["remove_labels"] = RuntimeError("down")
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "parent", "text")
    assert "take" not in [call[0] for call in rig.tracker.calls]
    assert (result.taken, result.fell_back) == (False, True)
    assert result.problems[0] == "label not removed: RuntimeError"


async def test_move_take_that_raises_falls_back(rig):
    rig.add("acme", repo("app"), repo("parent"))
    rig.take.error = RuntimeError("boom")
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "parent", "text")
    assert (result.taken, result.fell_back, result.reason, result.status) == (False, True, "RuntimeError", "Open")
    assert [call[0] for call in rig.tracker.calls][-3:] == ["remove_labels", "add_comment", "transition_ticket"]


async def test_move_does_not_take_when_the_new_label_was_not_added(rig):
    rig.add("acme", repo("app"), repo("parent"))
    rig.tracker.errors["add_labels"] = RuntimeError("down")
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "parent", "text")
    assert "take" not in [call[0] for call in rig.tracker.calls]
    assert (result.taken, result.fell_back, result.reason) == (False, True, "the labels were not swapped")
    assert result.problems == ("label not added: RuntimeError",)


async def test_move_without_status_fact_keeps_the_intakes_status(rig):
    rig.add("acme", repo("app"), repo("parent"))
    rig.take.scope = "acme/parent"
    result = await rig.moves().move(rig.run(), "parent", "text")
    [new] = rig.store.runs_for_ticket("acme/parent", "ACME-1")
    assert result.taken and new.facts["status"] == "In Progress"


async def test_move_without_a_tracker_falls_back_without_a_take(rig):
    rig.add("acme", repo("app"), repo("parent"))
    rig.trackers.clear()
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "parent", "text")
    assert rig.tracker.calls == []
    assert (result.taken, result.fell_back, result.problems) == (False, True, ("no tracker",))


async def test_move_to_a_non_target_writes_nothing(rig):
    rig.add("acme", repo("app"), repo("parent"), repo("web", served=False))
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "web", "text")
    assert rig.tracker.calls == []
    assert result == MoveResult(False, (), "", False, "not a target")


async def test_move_answered_valid_without_a_new_run_in_the_target_leaves_the_ticket_alone(rig):
    """The take landed elsewhere (here the old repo): an older run of the target is not taken for the new one, and no
    write undoes the take the other run works from."""
    rig.add("acme", repo("app"), repo("parent"))
    older = rig.run(scope="acme/parent", state="dropped", facts={"status": "Open"})
    rig.take.scope = "acme/app"
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "parent", "text")
    assert result == MoveResult(False, (), "", False, "taken into another repo, not parent")
    assert not (rig.runs_dir / older.id / "ticket" / "handoff.md").exists()
    assert [call[0] for call in rig.tracker.calls] == ["remove_labels", "add_labels", "take"]
