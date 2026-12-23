# tests/unit/test_skillflow_intake.py
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import shutil
import sqlite3
from types import SimpleNamespace

import pytest

from config.schemas import RepoConfig, RepoInfo, SkillFlowConfig, TelegramConfig
from integrations.base.tracker import TicketComment, TicketData
from orchestrator.reviewer.db import connect
from orchestrator.skillflow import intake as intake_module
from orchestrator.skillflow.intake import SkillIntake, Taken, choose_skill
from orchestrator.pr_writes import PR_COMMENTS, tracker_writes_for_pr
from orchestrator.skillflow.store import SkillStore

NOW = "2026-11-16T10:00:00+00:00"
T0 = datetime(2026, 11, 16, 10, 0, tzinfo=timezone.utc)


def raising(error):
    def call(*args, **kwargs):
        raise error
    return call


def test_choose_skill():
    cfg = SkillFlowConfig(bug_skill="fix-this", task_skill="implement-this", bug_types=["Bug", "Defect"])
    assert [choose_skill(cfg, t) for t in ("Bug", "defect", "Story", "")] == ["fix-this", "fix-this", "implement-this", "implement-this"]


class FakeTracker:
    """Answers for the tickets it holds, none while `down`; records every call in order."""

    def __init__(self):
        self.tickets: dict[str, TicketData] = {}
        self.comments: dict[str, list[TicketComment]] = {}
        self.down = False
        self.calls: list[tuple] = []

    async def get_ticket(self, key):
        self.calls.append(("get_ticket", key))
        await asyncio.sleep(0)          # a real tracker answers over the network: another take runs meanwhile
        if self.down or key not in self.tickets:
            raise ConnectionError(key)
        return self.tickets[key]

    async def get_comments(self, key):
        self.calls.append(("get_comments", key))
        return self.comments.get(key, [])

    async def get_status_history(self, key):
        self.calls.append(("get_status_history", key))
        return []

    async def add_comment(self, key, text):
        self.calls.append(("add_comment", key, text))

    async def transition_ticket(self, key, status):
        self.calls.append(("transition_ticket", key, status))

    def calls_to(self, name):
        return [call[1:] for call in self.calls if call[0] == name]

    @property
    def transitions(self):
        return self.calls_to("transition_ticket")


@pytest.fixture
def standalone_rig(tmp_path):
    repo_cfg = RepoConfig(repo=RepoInfo(id="app"), ticket_flow="skill",
                          telegram=TelegramConfig(default_chat_id="-100"),
                          skill_flow=SkillFlowConfig(bug_skill="fix-this", task_skill="implement-this"))
    conn = connect(tmp_path / "reviewer.db")
    r = SimpleNamespace(repo_cfg=repo_cfg, conn=conn, store=SkillStore(conn),
                        runs_dir=tmp_path / "runs", tracker=FakeTracker(), woken=0, served=True, repos={"acme": ["app"]},
                        co_readers={})

    def wake():
        r.woken += 1

    r.intake = SkillIntake(r.store, r.runs_dir, lambda cfg: cfg.telegram.default_chat_id, wake, now=lambda: T0,
                           serves=lambda scope: r.served,
                           default_model=lambda: "claude-haiku-5-5", project_repos=lambda project_id: r.repos.get(project_id, []),
                           co_readers=lambda project_id: r.co_readers.get(project_id, []))

    async def take(*, explicit, repo_id="app", held_ok=False, **ticket_fields):
        """A take of ACME-1, routed to `repo_id` of project acme."""
        ticket = TicketData(id="ACME-1", url="https://acme.example/browse/ACME-1", summary="Login crashes",
                            description="", assignee="Ann", status="To Do", **ticket_fields)
        r.tracker.tickets[ticket.id] = ticket
        return await r.intake.take(ticket, "acme", repo_id, repo_cfg, r.tracker, explicit=explicit, held_ok=held_ok)

    def add_run(state, scope="acme/app", now=NOW):
        run = r.store.add_run(scope, "ACME-1", now, skill="fix-this")
        run.state = state
        r.store.save(run, now)

    r.take = take
    r.add_run = add_run
    return r


def runs_of(rig):
    return rig.store.runs_for_ticket("acme/app", "ACME-1")


# --- a ticket held while Back to Unsorted or Move writes to it ---

@pytest.mark.parametrize("explicit", [True, False])
async def test_a_held_ticket_is_not_taken(standalone_rig, explicit):
    """Its run is dropped already, and the unsort's writes would undo the new take's."""
    rig = standalone_rig
    with rig.intake.hold("acme", "ACME-1"):
        assert await rig.take(explicit=explicit) == Taken(None, "being moved back or to another repo")
    assert runs_of(rig) == [] and rig.tracker.calls == []
    assert (await rig.take(explicit=True)).run is not None    # released


async def test_moves_own_take_passes_the_hold(standalone_rig):
    rig = standalone_rig
    with rig.intake.hold("acme", "ACME-1"):
        assert (await rig.take(explicit=True, held_ok=True)).run is not None


async def test_a_hold_in_an_organization_on_the_same_jira_project_refuses_the_take(standalone_rig):
    """beta's unsort or move writes to the ticket acme would take."""
    rig = standalone_rig
    _beta_reads_it_too(rig)
    with rig.intake.hold("beta", "ACME-1"):
        assert await rig.take(explicit=True) == Taken(None, "being moved back or to another repo")
        assert (await rig.take(explicit=True, held_ok=True)).run is not None


async def test_a_hold_is_of_its_project_and_key(standalone_rig):
    rig = standalone_rig
    with rig.intake.hold("beta", "ACME-1"), rig.intake.hold("acme", "ACME-2"):
        assert (await rig.take(explicit=True)).run is not None


async def test_a_hold_is_released_when_its_block_raises(standalone_rig):
    rig = standalone_rig
    with pytest.raises(RuntimeError), rig.intake.hold("acme", "ACME-1"):
        raise RuntimeError("cut")
    assert (await rig.take(explicit=True)).run is not None


# --- two organizations on one Jira project: one run between them ---

def _beta_reads_it_too(rig):
    """beta (repo pos) reads acme's Jira project, and acme beta's."""
    rig.repos["beta"] = ["pos"]
    rig.co_readers.update(acme=[("beta", "Beta")], beta=[("acme", "Acme")])


@pytest.mark.parametrize("explicit", [True, False])
async def test_a_run_of_an_organization_on_the_same_jira_project_refuses_the_take(standalone_rig, explicit):
    rig = standalone_rig
    _beta_reads_it_too(rig)
    rig.add_run("waiting", scope="beta/pos")
    assert await rig.take(explicit=explicit) == Taken(None, "Beta already has a run for it")
    assert runs_of(rig) == [] and rig.tracker.calls == []


@pytest.mark.parametrize("explicit", [True, False])
@pytest.mark.parametrize("state", ["dropped", "failed"])
async def test_an_ended_run_of_the_other_organization_does_not_refuse(standalone_rig, explicit, state):
    rig = standalone_rig
    _beta_reads_it_too(rig)
    rig.add_run(state, scope="beta/pos")
    assert (await rig.take(explicit=explicit)).run is not None


async def test_a_run_of_a_project_that_does_not_read_the_jira_project_is_not_looked_at(standalone_rig):
    rig = standalone_rig
    rig.repos["beta"] = ["pos"]          # beta is not one of acme's co-readers
    rig.add_run("waiting", scope="beta/pos")
    assert (await rig.take(explicit=True)).run is not None


async def test_two_takes_in_two_organizations_at_once_make_one_run(standalone_rig):
    rig = standalone_rig
    _beta_reads_it_too(rig)
    ticket = TicketData(id="ACME-1", url="https://acme.example/browse/ACME-1", summary="Login crashes", description="")
    rig.tracker.tickets[ticket.id] = ticket
    taken = await asyncio.gather(rig.intake.take(ticket, "acme", "app", rig.repo_cfg, rig.tracker, explicit=True),
                                 rig.intake.take(ticket, "beta", "pos", rig.repo_cfg, rig.tracker, explicit=True))
    assert sorted(t.reason for t in taken) == ["", "Acme already has a run for it"]
    assert len(runs_of(rig) + rig.store.runs_for_ticket("beta/pos", "ACME-1")) == 1


async def test_a_take_stores_a_standalone_run_with_the_tickets_files(standalone_rig):
    rig = standalone_rig
    rig.tracker.tickets["ACME-9"] = TicketData(id="ACME-9", url="https://acme.example/browse/ACME-9",
                                               summary="Sign-in", description="")
    taken = await rig.take(issue_type="Bug", linked_issues=[{"key": "ACME-9", "type": "Parent"}], explicit=False)
    run = taken.run
    assert taken.reason == ""
    assert (run.state, run.skill, run.standalone, run.scope) == ("queued", "fix-this", True, "acme/app")
    assert (run.summary, run.chat_id) == ("Login crashes", "-100")
    assert run.facts == {"assignee": "Ann", "status": "To Do"}          # no staged_branch
    assert [(stored.id, stored.standalone) for stored in runs_of(rig)] == [(run.id, True)]
    files = rig.runs_dir / run.id / "ticket"
    assert (files / "ticket.md").exists() and (files / "parent.md").exists()
    assert [path.name for path in rig.runs_dir.iterdir()] == [run.id]  # no staging directory left
    assert rig.woken == 1

async def test_carried_facts_and_the_handoff_are_in_place_when_the_run_is_stored(standalone_rig):
    """Move's take: the old run's status and the handoff are there before the run is, so the runner never starts a run
    without them, and nothing writes to the run after its take."""
    rig = standalone_rig
    seen = []
    add_run = rig.store.add_run

    def stored(scope, ticket_id, now, **data):
        staging = [path for path in rig.runs_dir.iterdir() if path.name.startswith(".intake-")]
        seen.append((data["facts"], [(path / "ticket" / "handoff.md").read_text() for path in staging]))
        return add_run(scope, ticket_id, now, **data)
    rig.store.add_run = stored
    ticket = TicketData(id="ACME-1", url="https://acme.example/browse/ACME-1", summary="Login crashes",
                        description="", assignee="Ann", status="In Progress")
    rig.tracker.tickets[ticket.id] = ticket
    taken = await rig.intake.take(ticket, "acme", "app", rig.repo_cfg, rig.tracker, explicit=True,
                                  carry={"status": "Open"}, handoff="# Handoff from web\n")
    assert seen == [({"assignee": "Ann", "status": "Open"}, ["# Handoff from web\n"])]
    assert (rig.runs_dir / taken.run.id / "ticket" / "handoff.md").read_text() == "# Handoff from web\n"
    assert taken.run.facts["status"] == "Open"

async def test_a_take_without_a_handoff_writes_none(standalone_rig):
    taken = await standalone_rig.take(explicit=True)
    assert not (standalone_rig.runs_dir / taken.run.id / "ticket" / "handoff.md").exists()

@pytest.mark.parametrize("provider, status", [("jira", "In Development"), ("trello", "in_progress")])
async def test_the_ticket_moves_to_in_progress_only_after_the_run_is_stored(standalone_rig, provider, status):
    rig = standalone_rig
    rig.repo_cfg.tracker.provider = provider
    rig.repo_cfg.tracker.jira.statuses.in_progress = "In Development"
    seen = []

    async def transition_ticket(key, to):
        seen.append((key, to, [(run.state, (rig.runs_dir / run.id / "ticket" / "ticket.md").exists())
                               for run in runs_of(rig)]))
    rig.tracker.transition_ticket = transition_ticket
    await rig.take(explicit=False)
    assert seen == [("ACME-1", status, [("queued", True)])]

async def test_a_move_that_fails_keeps_the_run(standalone_rig, caplog):
    rig = standalone_rig
    rig.tracker.transition_ticket = raising(ValueError("no transition to In Progress"))
    taken = await rig.take(explicit=False)
    [run] = runs_of(rig)
    assert (taken.run.id, run.state, rig.woken) == (run.id, "queued", 1)
    assert "Failed to transition ACME-1" in caplog.text

@pytest.mark.parametrize("failing", ["tracker", "disk"])
async def test_a_ticket_that_cannot_be_fetched_stores_nothing(standalone_rig, monkeypatch, failing):
    rig = standalone_rig
    if failing == "tracker":
        rig.tracker.down = True
    else:                               # the tracker answers, ticket.md cannot be written
        monkeypatch.setattr(intake_module.Path, "write_text", raising(OSError("disk full")))
    taken = await rig.take(explicit=False)
    monkeypatch.undo()
    assert taken == Taken(None, "ticket not fetched") and runs_of(rig) == []
    assert not any(rig.runs_dir.iterdir()) and rig.tracker.transitions == [] and rig.woken == 0

@pytest.mark.parametrize("labels, model, warning", [
    (["model-opus"], "claude-opus-5-5", None),
    ([], "claude-haiku-5-5", None),
    (["model-gpt"], "claude-haiku-5-5", "Unknown model label `model-gpt`"),
])
async def test_the_model_is_the_labels_else_the_default(standalone_rig, labels, model, warning):
    rig = standalone_rig
    taken = await rig.take(labels=labels, explicit=False)
    assert taken.run.model == model
    comments = rig.tracker.calls_to("add_comment")
    if warning is None:
        assert comments == []
    else:
        [(key, text)] = comments
        assert key == "ACME-1" and warning in text

async def test_a_model_warning_that_cannot_be_posted_is_only_logged(standalone_rig, caplog):
    rig = standalone_rig
    rig.tracker.add_comment = raising(ConnectionError("tracker down"))
    assert (await rig.take(labels=["model-gpt"], explicit=False)).run.model == "claude-haiku-5-5"
    assert "Failed to post model-label warning to ACME-1" in caplog.text

@pytest.mark.parametrize("state", ["queued", "pr_open", "dropped", "failed"])
async def test_the_scan_takes_a_ticket_once(standalone_rig, state):
    rig = standalone_rig
    rig.add_run(state)
    assert await rig.take(explicit=False) == Taken(None, f"already has a run ({state})")
    assert len(runs_of(rig)) == 1 and rig.tracker.calls == [] and rig.woken == 0

@pytest.mark.parametrize("state, taken", [("dropped", True), ("failed", True), ("pr_open", False), ("waiting", False)])
async def test_an_explicit_take_runs_an_ended_ticket_again(standalone_rig, state, taken):
    rig = standalone_rig
    rig.add_run(state)
    result = await rig.take(explicit=True)
    assert (result.run is not None, result.reason) == (taken, "" if taken else f"already has a run ({state})")
    assert len(runs_of(rig)) == (2 if taken else 1)

async def test_the_reason_names_the_newest_run_the_rule_looks_at(standalone_rig):
    rig = standalone_rig
    for state in ("pr_open", "waiting", "dropped"):
        rig.add_run(state)
    assert (await rig.take(explicit=False)).reason == "already has a run (dropped)"      # every run
    assert (await rig.take(explicit=True)).reason == "already has a run (waiting)"       # the runs not ended

async def test_a_skip_row_from_the_staged_flow_holds_and_an_explicit_take_ignores_it(standalone_rig):
    rig = standalone_rig
    rig.store.add_skip("acme/app", "ACME-1", "worked by the staged flow", NOW)
    assert (await rig.take(explicit=False)) == Taken(None, "skipped: worked by the staged flow")
    assert rig.tracker.calls == []
    assert (await rig.take(explicit=True)).run is not None

async def test_a_staged_directory_on_disk_no_longer_keeps_a_ticket_out(standalone_rig, tmp_path):
    rig = standalone_rig
    (tmp_path / "workspaces" / "acme" / "app" / "tickets" / "ACME-1").mkdir(parents=True)
    assert (await rig.take(explicit=False)).run is not None
    assert skips(rig) == []

async def test_two_takes_at_once_make_one_run(standalone_rig):
    rig = standalone_rig
    a, b = await asyncio.gather(rig.take(explicit=True), rig.take(explicit=True))
    assert sorted(t.run is not None for t in (a, b)) == [False, True]
    assert [t.reason for t in (a, b) if t.run is None] == ["already has a run (queued)"]
    assert len(runs_of(rig)) == 1

async def test_a_take_for_a_repo_no_runner_serves_gets_no_run(standalone_rig):
    rig = standalone_rig
    rig.served = False
    assert await rig.take(explicit=True) == Taken(None, "no skill runner serves acme/app")
    assert runs_of(rig) == [] and rig.tracker.calls == [] and rig.woken == 0
    assert not (rig.runs_dir.exists() and any(rig.runs_dir.iterdir()))

@pytest.mark.parametrize("failing", ["store", "rename"])
async def test_a_take_that_fails_half_way_leaves_no_queued_run_and_no_move(standalone_rig, monkeypatch, failing):
    rig = standalone_rig
    if failing == "store":
        monkeypatch.setattr(rig.store, "add_run", raising(OSError("disk full")))
    else:
        monkeypatch.setattr(intake_module.Path, "rename", raising(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        await rig.take(explicit=True)
    monkeypatch.undo()
    assert [(run.state, run.reason) for run in runs_of(rig)] == (
        [] if failing == "store" else [("failed", "ticket copy not stored: OSError")])
    assert not any(rig.runs_dir.iterdir()) and rig.tracker.transitions == [] and rig.woken == 0


# --- one ticket is worked once inside a project: android (label mobile) and backend (label api); ACME-1 carries both
# labels, so one take may route it to android and another to backend ---

def skips(rig):
    return rig.conn.execute("SELECT scope, ticket_id, reason FROM skill_skips").fetchall()

async def test_a_skip_under_another_repo_holds(standalone_rig):
    rig = standalone_rig
    rig.repos["acme"] = ["android", "backend"]
    rig.store.add_skip("acme/android", "ACME-1", "worked by the staged flow", NOW)
    assert await rig.take(explicit=False, repo_id="backend") == Taken(None, "skipped: worked by the staged flow")
    assert skips(rig) == [("acme/android", "ACME-1", "worked by the staged flow")] and rig.tracker.calls == []

@pytest.mark.parametrize("state", ["queued", "failed"])
async def test_the_scan_leaves_a_ticket_with_a_run_under_another_repo(standalone_rig, state):
    rig = standalone_rig
    rig.repos["acme"] = ["android", "backend"]
    rig.add_run(state, scope="acme/android")
    assert await rig.take(explicit=False, repo_id="backend") == Taken(None, f"already has a run ({state})")
    assert rig.store.runs_for_ticket("acme/backend", "ACME-1") == [] and rig.tracker.calls == []

@pytest.mark.parametrize("state, taken", [("failed", True), ("waiting", False)])
async def test_an_explicit_take_looks_at_the_runs_under_every_repo(standalone_rig, state, taken):
    rig = standalone_rig
    rig.repos["acme"] = ["android", "backend"]
    rig.add_run(state, scope="acme/android")
    result = await rig.take(explicit=True, repo_id="backend")
    assert (result.run is not None, result.reason) == (taken, "" if taken else f"already has a run ({state})")

async def test_the_reason_names_the_newest_run_of_any_repo(standalone_rig):
    rig = standalone_rig
    rig.repos["acme"] = ["android", "backend"]
    rig.add_run("pr_open", scope="acme/backend", now="2026-11-16T09:00:00+00:00")
    rig.add_run("dropped", scope="acme/android", now="2026-11-16T09:30:00+00:00")
    assert (await rig.take(explicit=False, repo_id="backend")).reason == "already has a run (dropped)"

async def test_another_projects_run_or_skip_of_the_same_key_does_not_refuse(standalone_rig):
    rig = standalone_rig
    rig.repos.update({"acme": ["android", "backend"], "beta": ["android"]})
    rig.add_run("queued", scope="beta/android")
    rig.store.add_skip("beta/android", "ACME-1", "worked by the staged flow", NOW)
    taken = await rig.take(explicit=False, repo_id="backend")
    assert (taken.reason, taken.run.scope) == ("", "acme/backend")


# --- a ticket with Cleave's PR comment: the staged flow opened its PR, and its workspace may be gone ---

PR_7 = "https://github.com/acme/app/pull/7"


def comment(body, comment_id="10001", author="Cleave Bot"):
    return TicketComment(id=comment_id, author=author, created="2026-11-02", body=body)

@pytest.mark.parametrize("body", [f"PR opened: {PR_7}", f"Pipeline complete. PR ready for merge: {PR_7}"])
async def test_a_ticket_with_cleaves_pr_comment_is_skipped_by_the_scan(standalone_rig, body, caplog):
    rig = standalone_rig
    rig.tracker.comments["ACME-1"] = [comment("Can we also cover the tablet?", "10000", "Ann"), comment(body)]
    with caplog.at_level(logging.INFO, logger="orchestrator.skillflow.intake"):
        taken = await rig.take(labels=["model-gpt"], explicit=False)      # a label that would get a warning comment
    assert taken == Taken(None, "skipped: the ticket has Cleave's PR comment")
    assert runs_of(rig) == [] and skips(rig) == [("acme/app", "ACME-1", "the ticket has Cleave's PR comment")]
    assert rig.tracker.transitions == [] and rig.tracker.calls_to("add_comment") == [] and rig.woken == 0
    assert not any(rig.runs_dir.iterdir())                              # the fetched files are gone
    assert "Skill scan: ACME-1 skipped (acme/app): the ticket has Cleave's PR comment" in caplog.text
    assert (await rig.take(explicit=False)).reason == "skipped: worked by the staged flow"   # the skip holds

@pytest.mark.parametrize("body", [
    f"The bot wrote PR opened: {PR_7} but nothing came of it",
    f"Two things.\n\nPR opened: {PR_7} was closed by hand.",
    f"## Notes\n\nPR opened: {PR_7}",
    f"## Release notes (draft)\n\nPR opened: {PR_7}",
    f"Two things.\n\n## Release notes (draft)\n\nPR opened: {PR_7}",
])
async def test_a_human_comment_that_quotes_it_is_not_cleaves(standalone_rig, body):
    rig = standalone_rig
    rig.tracker.comments["ACME-1"] = [comment(body, author="Ann")]
    taken = await rig.take(explicit=False)
    assert taken.reason == "" and taken.run is not None and skips(rig) == []

async def test_an_explicit_take_of_a_ticket_with_cleaves_pr_comment_makes_a_run(standalone_rig):
    rig = standalone_rig
    rig.tracker.comments["ACME-1"] = [comment(f"PR opened: {PR_7}")]
    taken = await rig.take(explicit=True)
    assert taken.reason == "" and [run.id for run in runs_of(rig)] == [taken.run.id] and skips(rig) == []

async def test_the_texts_matched_are_the_ones_cleave_posts_once_a_pr_stands():
    """The skill flow's own comment, and the one the deleted staged flow posted when it finished: an old staged
    ticket still carries it."""
    tracker = FakeTracker()
    await tracker_writes_for_pr(tracker, RepoConfig(), "ACME-1", PR_7)
    [posted] = [text for _, text in tracker.calls_to("add_comment")]
    assert posted.startswith(PR_COMMENTS[0])
    assert PR_COMMENTS[1] == "Pipeline complete. PR ready for merge: "
