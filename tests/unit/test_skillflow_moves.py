"""TicketMoves: Back to Unsorted and Move to <repo>, the tracker writes and Move's take."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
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
    """ManualTake's take_placed: a run in the asked repo (in `scope` when set) unless `refusal` is set. As the intake
    does, the carried facts and the handoff are in place when the run is stored; `stored` records, for every run it
    stores, its facts and its handoff.md then. `holds`: the holds in place."""

    def __init__(self, store: SkillStore, calls: list[tuple], runs_dir):
        self.store = store
        self.calls = calls
        self.runs_dir = runs_dir
        self.refusal = ""
        self.error: Exception | None = None
        self.scope = ""   # where a take lands, when not the asked repo
        self.stored: list[tuple] = []
        self.holds: set[tuple[str, str]] = set()

    @contextmanager
    def hold(self, project_id, key):
        self.holds.add((project_id, key))
        try:
            yield
        finally:
            self.holds.discard((project_id, key))

    async def take_placed(self, key, project_id, repo_id, *, carry=None, handoff="", held_ok=False):
        self.calls.append(("take_placed", key, project_id, repo_id, held_ok))
        if self.error is not None:
            raise self.error
        if self.refusal:
            return {"valid": [], "invalid": [f"{key}: {self.refusal}"]}
        facts = {"assignee": "", "status": "In Progress", **(carry or {})}
        run = self.store.add_run(self.scope or scope_of(project_id, repo_id), key, NOW, facts=facts)
        if handoff:
            files = self.runs_dir / run.id / "ticket"
            files.mkdir(parents=True)
            (files / "handoff.md").write_text(handoff)
        self.stored.append((run.id, facts, handoff))
        return {"valid": [key], "invalid": []}


def repo(repo_id: str, served: bool = True) -> RepoConfig:
    return RepoConfig(repo=RepoInfo(id=repo_id), tracker_label=repo_id, skill_flow_set=served)


@pytest.fixture
def rig(tmp_path):
    conn = connect(tmp_path / "reviewer.db")
    r = SimpleNamespace(store=SkillStore(conn), projects={}, trackers={}, served=set(), paused=set(),
                        runs_dir=tmp_path / "runs")
    r.tracker = FakeTracker()
    r.take = FakeTake(r.store, r.tracker.calls, r.runs_dir)

    def add(project_id, *repos, label_free=False, provider="jira"):
        config = ProjectConfig(project=ProjectInfo(id=project_id))
        config.tracker.provider = provider
        config.tracker.jira.trigger_labels = [] if label_free else ["ai-pipeline"]
        config.tracker.jira.project_key = "ACME"
        for cfg in repos:
            cfg.tracker = config.tracker   # as the loader gives each repo its project's tracker
        r.projects[project_id] = LoadedProject(config=config, repos={cfg.repo.id: cfg for cfg in repos})
        r.served |= {scope_of(project_id, cfg.repo.id) for cfg in repos if cfg.skill_flow_set}
        r.trackers[project_id] = r.tracker

    def moves():
        return TicketMoves(r.projects, r.trackers.get, r.store, r.take, served=frozenset(r.served),
                           is_running=lambda p, rp: scope_of(p, rp) not in r.paused)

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


def test_hold_holds_the_runs_ticket_under_its_project(rig):
    rig.add("acme", repo("app"), repo("parent"))
    with rig.moves().hold(rig.run()):
        assert rig.take.holds == {("acme", "ACME-1")}
    assert rig.take.holds == set()


def test_knows_a_run_whose_repo_is_still_its_projects(rig):
    rig.add("acme", repo("app"), repo("parent"))
    moves = rig.moves()
    assert moves.knows(rig.run())
    assert not moves.knows(rig.run(scope="acme/gone"))
    assert not moves.knows(rig.run(scope="initech/app"))


async def test_unsort_labelled_removes_repo_and_trigger_labels_restores_status_comments(rig):
    """The trigger labels go too: on a ticket with no repo label they would leave it to no list but the label scan's
    refusal; the Unsorted Take writes them again."""
    rig.add("acme", repo("app"), repo("parent"))
    result = await rig.moves().unsort(rig.run(facts={"status": "Open"}, outcome="no app fix"))
    names = [call[0] for call in rig.tracker.calls]
    assert names == ["remove_labels", "transition_ticket", "add_comment"]
    assert rig.tracker.calls[0] == ("remove_labels", "ACME-1", ["app", "ai-pipeline"])
    assert rig.tracker.calls[1] == ("transition_ticket", "ACME-1", "Open")
    assert rig.tracker.calls[2][2].startswith("Cleave: ")
    assert rig.tracker.calls[2][2].endswith("The ticket is back in its earlier status.")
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
    assert [call[0] for call in rig.tracker.calls] == ["transition_ticket", "add_comment"]
    assert result.problems == ()


async def test_unsort_status_falls_back_to_todo(rig):
    rig.add("acme", repo("app"))
    statuses = rig.projects["acme"].config.tracker.jira.statuses
    statuses.todo, statuses.in_progress = "Backlog", "Doing"
    result = await rig.moves().unsort(rig.run(facts={"status": "doing"}))
    assert ("transition_ticket", "ACME-1", "Backlog") in rig.tracker.calls
    assert result.status == "Backlog"


async def test_unsort_without_status_fact_skips_transition(rig):
    rig.add("acme", repo("app"))
    for facts in ({}, {"status": ""}):
        rig.tracker.calls.clear()
        result = await rig.moves().unsort(rig.run(facts=facts))
        assert "transition_ticket" not in [call[0] for call in rig.tracker.calls]
        assert (result.status, result.problems) == ("", ("status not restored: no earlier status recorded",))
        assert comments(rig)[0].endswith("The ticket's status was not changed.")


async def test_unsort_comment_says_the_status_was_not_restored_when_its_transition_failed(rig):
    """The transition may have moved the ticket part of the way (transition_via) before it raised: its status is not
    said to be unchanged."""
    rig.add("acme", repo("app"))
    rig.tracker.errors["transition_ticket"] = RuntimeError("down")
    result = await rig.moves().unsort(rig.run(state="stopped", facts={"status": "Open"}))
    assert comments(rig) == ["Cleave stopped work on this ticket in app. "
                             "The ticket's earlier status could not be restored."]
    assert (result.status, result.problems) == ("", ("status not restored: RuntimeError",))


async def test_unsort_keeps_going_after_a_failed_write(rig, caplog):
    rig.add("acme", repo("app"))
    response = httpx.Response(403, request=httpx.Request("PUT", "https://acme.example"))
    rig.tracker.errors["remove_labels"] = httpx.HTTPStatusError("tracker-said-this", request=response.request, response=response)
    result = await rig.moves().unsort(rig.run(facts={"status": "Open"}))
    assert [call[0] for call in rig.tracker.calls] == ["transition_ticket", "add_comment"]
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
                                 ("take_placed", "ACME-1", "acme", "parent", True)]
    assert (result.taken, result.fell_back, result.reason, result.problems) == (True, False, "", ())
    [new] = rig.store.runs_for_ticket("acme/parent", "ACME-1")
    # Handed to the take: in place when the run was stored, and nothing written to the run after.
    [(run_id, facts, handoff)] = rig.take.stored
    assert run_id == new.id and facts["status"] == "Open" and new.facts == facts
    assert "The fix belongs in the parent repo." in handoff
    assert "## Cleave's last message about this run (as relayed to the operator)" in handoff
    assert "app" in handoff and "no app fix" in handoff
    assert new.updated_at == new.created_at


async def test_move_label_free_takes_into_the_chosen_repo(rig):
    rig.add("acme", repo("app"), repo("parent"), label_free=True)
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "parent", "text")
    assert rig.tracker.calls == [("take_placed", "ACME-1", "acme", "parent", True)]
    assert result.taken


async def test_move_takes_into_the_chosen_repo_not_by_the_labels(rig):
    """A ticket that also carries a third repo's label: the take is bound to the repo chosen, never routed by the
    labels."""
    rig.add("acme", repo("app"), repo("parent"), repo("ios"))
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "parent", "text")
    assert rig.tracker.calls[-1] == ("take_placed", "ACME-1", "acme", "parent", True)
    assert result.taken and len(rig.store.runs_for_ticket("acme/parent", "ACME-1")) == 1


async def test_move_refused_falls_back_to_unsorted(rig):
    rig.add("acme", repo("app"), repo("parent"))
    rig.take.refusal = "paused"
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "parent", "text")
    names = [call[0] for call in rig.tracker.calls]
    assert names == ["remove_labels", "add_labels", "take_placed", "remove_labels", "transition_ticket", "add_comment"]
    # Back in Unsorted as unsort leaves it: the target's label and the trigger labels, in one write.
    assert rig.tracker.calls[3] == ("remove_labels", "ACME-1", ["parent", "ai-pipeline"])
    assert (result.taken, result.fell_back, result.reason, result.status) == (False, True, "paused", "Open")
    assert rig.store.runs_for_ticket("acme/parent", "ACME-1") == []


async def test_move_does_not_take_when_the_old_label_stayed(rig):
    """A ticket still labelled for its old repo would be routed back there by the take."""
    rig.add("acme", repo("app"), repo("parent"))
    rig.tracker.errors["remove_labels"] = RuntimeError("down")
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "parent", "text")
    # Still labelled for app: no further write, not the target's label, no comment, no status.
    assert rig.tracker.calls == []
    assert (result.taken, result.fell_back, result.reason) == (False, False,
                                                               "the old label stayed; move the ticket by hand")
    assert result.problems == ("label not removed: RuntimeError",)


async def test_move_take_that_raises_falls_back(rig):
    rig.add("acme", repo("app"), repo("parent"))
    rig.take.error = RuntimeError("boom")
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "parent", "text")
    assert (result.taken, result.fell_back, result.reason, result.status) == (False, True, "RuntimeError", "Open")
    assert [call[0] for call in rig.tracker.calls][-3:] == ["remove_labels", "transition_ticket", "add_comment"]


async def test_move_does_not_take_when_the_new_label_was_not_added(rig):
    rig.add("acme", repo("app"), repo("parent"))
    rig.tracker.errors["add_labels"] = RuntimeError("down")
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "parent", "text")
    assert "take_placed" not in [call[0] for call in rig.tracker.calls]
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
    assert (result.taken, result.fell_back, result.problems) == (False, False, ("no tracker",))
    assert result.reason == "the old label stayed; move the ticket by hand"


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
    assert [call[0] for call in rig.tracker.calls] == ["remove_labels", "add_labels", "take_placed"]


def test_a_labelled_projects_targets_are_its_labelled_repos(rig):
    """A labelled project's take routes by the repo label: a served repo with none cannot take the ticket."""
    rig.add("acme", repo("app"), repo("parent"), RepoConfig(repo=RepoInfo(id="nolabel"), skill_flow_set=True))
    assert rig.moves().targets(rig.run()) == ["parent"]


def test_a_label_free_projects_targets_need_no_label(rig):
    rig.add("acme", repo("app"), RepoConfig(repo=RepoInfo(id="nolabel"), skill_flow_set=True), label_free=True)
    assert rig.moves().targets(rig.run()) == ["nolabel"]


def test_knows_only_a_jira_project_with_its_tracker(rig):
    rig.add("acme", repo("app"), repo("parent"))
    rig.add("board", repo("app"), repo("parent"), provider="trello")
    moves = rig.moves()
    assert moves.knows(rig.run()) and not moves.knows(rig.run(scope="board/app"))
    rig.trackers.pop("acme")
    assert not moves.knows(rig.run())


async def test_move_label_free_hands_the_status_and_handoff_to_the_take(rig):
    rig.add("acme", repo("app"), repo("parent"), label_free=True)
    result = await rig.moves().move(rig.run(facts={"status": "Open"}), "parent", "Belongs in parent.")
    [new] = rig.store.runs_for_ticket("acme/parent", "ACME-1")
    [(run_id, facts, handoff)] = rig.take.stored
    assert result.taken and run_id == new.id and facts["status"] == "Open" and "Belongs in parent." in handoff


async def test_move_without_status_fact_carries_none(rig):
    rig.add("acme", repo("app"), repo("parent"), label_free=True)
    await rig.moves().move(rig.run(), "parent", "text")
    [(_, facts, _)] = rig.take.stored
    assert facts["status"] == "In Progress"


async def test_move_that_fails_after_the_take_still_says_taken(rig, monkeypatch):
    """The take answered valid: the ticket is in the target, whatever reading the new run back does."""
    rig.add("acme", repo("app"), repo("parent"))
    rig.take.scope = "acme/parent"
    moves = rig.moves()
    old = rig.run(facts={"status": "Open"})
    reads = []
    real = rig.store.runs_for_ticket

    def runs_for_ticket(scope, key):
        reads.append(scope)
        if len(reads) > 1:
            raise OSError("disk")
        return real(scope, key)
    monkeypatch.setattr(rig.store, "runs_for_ticket", runs_for_ticket)
    result = await moves.move(old, "parent", "text")
    assert (result.taken, result.fell_back, result.reason) == (True, False, "")
    assert result.problems == ("new run not read back: OSError",)
    assert [call[0] for call in rig.tracker.calls] == ["remove_labels", "add_labels", "take_placed"]
