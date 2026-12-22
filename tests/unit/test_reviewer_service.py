# tests/unit/test_reviewer_service.py
from __future__ import annotations
import asyncio
import dataclasses
import json
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import pytest
from config.schemas import ProcessPartConfig, ReviewerConfig
from dashboard.events import EventBus
from orchestrator.reviewer import service as service_module
from orchestrator.reviewer.chat import ReviewerChat
from orchestrator.reviewer.clone import CloneError, ReviewClone
from orchestrator.reviewer.db import connect
from orchestrator.reviewer.forge import ReviewersAsked, ReviewersRemoved
from orchestrator.reviewer.forge_github import ForgeError
from orchestrator.reviewer.models import (
    Anchor, BoardRow, BoardSnapshot, Check, JobRun, MergeState, Post, PRDetails, RepoState, SnapshotPR, Turn,
)
from orchestrator.reviewer.readiness import ReadinessError
from orchestrator.reviewer.report import Report, ReportItem, parse_report
from orchestrator.reviewer.service import RepoContext, ReviewerService, _why_not_fixable
from orchestrator.reviewer.store import ReviewerStore
from orchestrator.switches import Switches
from tests.unit.test_reviewer_report import HEAD as RHEAD, REPORT

T0 = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)
A = "a" * 40
DOC = "docs/review/code-review-process.md"
CFG = ReviewerConfig(enabled=True, base_branch="develop", process=ProcessPartConfig(doc=DOC))
DOC_LINE = f"[acme/app] reviews are off: {DOC} is not on develop."
# What GitHub says of merging a PR: nothing blocks it; and blocked with no check on its head (Re-run CI).
CLEAN = MergeState("CLEAN", "develop", "feature/x", A, False, "APPROVED", (Check("build", "passed", "success"),))
NO_CHECKS = dataclasses.replace(CLEAN, status="BLOCKED", checks=None)

class FakeClone:
    def __init__(self, path, doc=True, fail=None):
        self.path, self.doc, self.fail = path, doc, fail
        self.lock = asyncio.Lock()
    async def refresh(self):
        if self.fail: raise self.fail
        return "c" * 40
    def has_file(self, rel): return self.doc

class FakeReadiness:
    def __init__(self, snapshot=None, fail=None): self.snapshot, self.fail = snapshot, fail
    async def board(self, clone_dir):
        if self.fail: raise self.fail
        return self.snapshot

class FakeForge:
    """`states`: a PR's state on GitHub ("open" when not given), or the error reading it raises."""
    name = "GitHub"
    def __init__(self, details): self.d, self.states, self.read = details, {}, []
    async def open_prs(self): return {n: "t" for n in self.d}
    async def pr_full(self, n):
        self.read.append(n)
        state = self.states.get(n, "open")
        if isinstance(state, Exception): raise state
        return SimpleNamespace(state=state)
    async def details(self, n, u): return self.d[n]
    async def reviewed_by(self, n, login, u): return False
    async def merge_state(self, n): return CLEAN

class Untouchable:
    """Records every attribute read: a poll must not reach this part."""
    def __init__(self, name, touched): self._name, self._touched = name, touched
    def __getattr__(self, attr):
        self._touched.append(f"{self._name}.{attr}")
        raise AttributeError(attr)

def snap(*prs, me="octo"):
    return BoardSnapshot(me, tuple(prs))

def spr(n, turns, author="octo-author"):
    return SnapshotPR(n, f"Fix {n} ACME-{n}", f"u{n}", author, False, False, tuple(turns), {})

def det(n, head=A, author="octo-author", assignees=(), requested=("octo",), files=14):
    return PRDetails(n, f"Fix {n} ACME-{n}", f"u{n}", author, "open", head, False, tuple(assignees),
                     tuple(requested), files, "t")

def review_snap():
    return snap(spr(1, [Turn("octo", "review")]))

def review_pr():
    return FakeReadiness(review_snap()), FakeForge({1: det(1)})

def ctx(tmp_path, readiness, forge, clone=None, repo="app"):
    return RepoContext("acme", repo, CFG, clone or FakeClone(tmp_path / repo), readiness, forge)

def untouchable_ctx(repo, touched):
    clone, readiness, forge = (Untouchable(name, touched) for name in ("clone", "readiness", "forge"))
    forge.name = "GitHub"  # the forge's name in texts: configuration, not a read
    return RepoContext("acme", repo, CFG, clone, readiness, forge)

class EndsRound(FakeReadiness):
    """Sets `stop` while its repo is polled: run() finishes that round, then returns."""
    def __init__(self, stop, snapshot): super().__init__(snapshot); self.stop = stop
    async def board(self, clone_dir):
        self.stop.set()
        return await super().board(clone_dir)

class CountingClone(FakeClone):
    refreshes = 0
    async def refresh(self):
        self.refreshes += 1
        return await super().refresh()

class CountingReadiness(FakeReadiness):
    boards = 0
    async def board(self, clone_dir):
        self.boards += 1
        return await super().board(clone_dir)

async def run_briefly(service):
    """run() for 50 ms: its first round, then its wait. Raises if run() itself raises."""
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.05, stop.set)
    await asyncio.wait_for(service.run(stop), 5)

def locked(*args):
    raise sqlite3.OperationalError("database is locked")

class Rig:
    """A service on a real store and switches in tmp_path, a settable clock and recorded lines."""
    def __init__(self, tmp_path, *contexts, failing=lambda key: False, send=None, bus=None, chat=None):
        conn = connect(tmp_path / "rv" / "reviewer.db")
        self.store, self.switches = ReviewerStore(conn), Switches(conn)
        self.lines, self.t = [], T0
        self.service = ReviewerService(list(contexts), self.store, self.switches, failing,
                                       send or self._send,
                                       event_bus=bus, now=lambda: self.t, chat=chat)
    async def _send(self, line, **anchor): self.lines.append(line)
    def state(self, scope="acme/app"): return self.store.repo_state(scope)

async def test_poll_builds_board_and_queues_review(tmp_path):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    assert rig.store.board("acme/app")[1].head_first_seen_at == T0.isoformat()
    assert rig.store.jobs("acme/app") == []
    rig.t = T0 + timedelta(minutes=31)
    await rig.service.poll(c)
    jobs = rig.store.jobs("acme/app")
    assert [(j.number, j.kind, j.state, j.head_sha) for j in jobs] == [(1, "review", "queued", A)]
    s = rig.state()
    assert (s.status, s.reason, s.failures, s.first_poll_done) == ("ok", "", 0, True)
    assert (s.last_poll_at, s.last_ok_at) == (rig.t.isoformat(), rig.t.isoformat())
    assert s.next_poll_at == (rig.t + timedelta(seconds=300)).isoformat()

class LockSeeing(FakeReadiness):
    """Records whether the clone's lock was held when the board was read."""
    def __init__(self, snapshot, clone): super().__init__(snapshot); self.clone, self.held = clone, []
    async def board(self, clone_dir):
        self.held.append(self.clone.lock.locked())
        return await super().board(clone_dir)

class GitLabForge(FakeForge):
    name = "GitLab"

@pytest.mark.parametrize("forge_class, held", [(FakeForge, True), (GitLabForge, False)])
async def test_poll_reads_the_board_in_the_clone_only_on_github(tmp_path, forge_class, held):
    """GitHub's board comes from the repo's command, run from the review clone; GitLab's reads only its API, so
    the poll does not hold the clone (a job's Prepare or a post waits on it) for those reads."""
    clone = FakeClone(tmp_path / "app")
    readiness = LockSeeing(review_snap(), clone)
    c = ctx(tmp_path, readiness, forge_class({1: det(1)}), clone=clone)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    assert readiness.held == [held]
    assert 1 in rig.store.board("acme/app") and rig.state().status == "ok"

async def test_a_pr_titled_with_a_comparison_mark_is_reviewed_like_any(tmp_path):
    c = ctx(tmp_path, FakeReadiness(review_snap()),
            FakeForge({1: dataclasses.replace(det(1), title="ACME-1: Fix 1 [staged]")}))
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    rig.t = T0 + timedelta(minutes=31)
    await rig.service.poll(c)
    assert [j.number for j in rig.store.jobs("acme/app")] == [1]

async def test_first_poll_sends_no_turn_lines(tmp_path):
    merge = snap(spr(2, [Turn("octo", "merge")], author="octo"))
    r = FakeReadiness(merge)
    c = ctx(tmp_path, r, FakeForge({2: det(2, author="octo", requested=())}))
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    assert rig.lines == []
    r.snapshot = snap(spr(2, [], author="octo"))
    await rig.service.poll(c)
    r.snapshot = merge
    await rig.service.poll(c)
    assert rig.lines == ["[acme/app] #2: your turn — merge · u2"]

async def test_token_failing_skips_poll(tmp_path):
    touched, keys = [], []
    c = untouchable_ctx("app", touched)
    rig = Rig(tmp_path, c, failing=lambda key: keys.append(key) or True)
    await rig.service.poll(c)
    s = rig.state()
    assert touched == [] and keys == ["forge:acme/app"] and rig.lines == []
    assert (s.status, s.reason) == ("token_failing", "forge token failing")
    assert s.last_poll_at == T0.isoformat()
    assert s.next_poll_at == (T0 + timedelta(seconds=300)).isoformat()

async def test_readiness_failure_keeps_board_and_backs_off(tmp_path):
    r, forge = review_pr()
    c = ctx(tmp_path, r, forge)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    board = rig.store.board("acme/app")
    r.fail = ReadinessError("exit 3: boom")
    await rig.service.poll(c)
    s = rig.state()
    assert (s.status, s.reason, s.failures) == ("readiness_failed", "exit 3: boom", 1)
    assert s.next_poll_at == (T0 + timedelta(seconds=600)).isoformat()
    rig.t = T0 + timedelta(seconds=600)
    await rig.service.poll(c)
    s = rig.state()
    assert (s.status, s.reason, s.failures) == ("readiness_failed", "exit 3: boom", 2)
    assert s.next_poll_at == (rig.t + timedelta(seconds=1200)).isoformat()
    assert rig.store.board("acme/app") == board and s.first_poll_done
    assert rig.lines == ["[acme/app] readiness command failed: exit 3: boom."
                         " Keeping the last board; next try in 10 min."]

@pytest.mark.parametrize("error,reason", [
    (CloneError("git fetch failed: no route"), "git fetch failed: no route"),
    (ForgeError("GitHub 502"), "GitHub 502"),
    (KeyError("head"), "KeyError"),   # anything unexpected: the class name only
])
async def test_other_failures_are_errors_with_a_poll_failed_line(tmp_path, error, reason):
    r, forge = review_pr()
    clone = FakeClone(tmp_path / "app")
    c = ctx(tmp_path, r, forge, clone=clone)
    rig = Rig(tmp_path, c)
    clone.fail = error   # raised from the clone: the error's class alone decides the status
    await rig.service.poll(c)
    s = rig.state()
    assert (s.status, s.reason, s.failures) == ("error", reason, 1)
    assert s.next_poll_at == (T0 + timedelta(seconds=600)).isoformat()
    assert rig.lines == [f"[acme/app] poll failed: {reason}. Keeping the last board;"
                         " next try in 10 min."]
    clone.fail = None
    await rig.service.poll(c)
    assert (rig.state().status, rig.state().failures) == ("ok", 0)
    clone.fail = error
    await rig.service.poll(c)   # a new streak: one more line
    assert len(rig.lines) == 2

async def test_backoff_is_capped(tmp_path):
    c = ctx(tmp_path, FakeReadiness(fail=ReadinessError("exit 1: no")), FakeForge({}))
    rig = Rig(tmp_path, c)
    rig.store.save_repo_state(RepoState("acme/app", failures=5))
    await rig.service.poll(c)
    assert rig.state().next_poll_at == (T0 + timedelta(seconds=3600)).isoformat()

async def test_backoff_never_below_the_poll_interval(tmp_path):
    c = RepoContext("acme", "app", dataclasses.replace(CFG, poll_interval_seconds=7200),
                    FakeClone(tmp_path / "app"), FakeReadiness(fail=ReadinessError("exit 1: no")),
                    FakeForge({}))
    rig = Rig(tmp_path, c)   # max_backoff_seconds: the default 3600
    await rig.service.poll(c)
    assert rig.state().next_poll_at == (T0 + timedelta(seconds=7200)).isoformat()
    assert rig.lines == ["[acme/app] readiness command failed: exit 1: no."
                         " Keeping the last board; next try in 120 min."]

async def test_without_a_target_notices_stay_unsent(tmp_path, caplog):
    c = ctx(tmp_path, *review_pr(), clone=FakeClone(tmp_path / "app", doc=False))
    rig = Rig(tmp_path, c)
    no_target = ReviewerService([c], rig.store, rig.switches, lambda key: False, None, now=lambda: T0)
    with caplog.at_level(logging.WARNING):
        await no_target.poll(c)
    assert not rig.store.notice_sent("acme/app", 0, "doc_missing", DOC)
    assert "not sent" not in caplog.text
    await rig.service.poll(c)   # a later start that has a target sends it
    assert rig.lines == [DOC_LINE]

async def test_cancelled_poll_propagates(tmp_path):
    c = ctx(tmp_path, FakeReadiness(fail=asyncio.CancelledError()), FakeForge({}))
    rig = Rig(tmp_path, c)
    with pytest.raises(asyncio.CancelledError):
        await rig.service.poll(c)

async def test_doc_missing_no_jobs_one_line(tmp_path):
    clone = FakeClone(tmp_path / "app", doc=False)
    c = ctx(tmp_path, *review_pr(), clone=clone)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    rig.t = T0 + timedelta(minutes=31)
    await rig.service.poll(c)
    s = rig.state()
    assert rig.store.jobs("acme/app") == [] and list(rig.store.board("acme/app")) == [1]
    assert (s.status, s.reason) == ("doc_missing", f"{DOC} not on develop")
    assert rig.lines == [DOC_LINE]
    clone.doc = True   # the doc lands: reviews run, the notice is cleared
    await rig.service.poll(c)
    assert rig.state().status == "ok" and len(rig.store.jobs("acme/app")) == 1
    clone.doc = False  # and goes again: a new line
    await rig.service.poll(c)
    assert rig.lines == [DOC_LINE, DOC_LINE]

async def test_reviews_paused_no_jobs_but_board(tmp_path):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    rig.switches.set("reviews", "paused", "acme/app")
    await rig.service.poll(c)
    rig.t = T0 + timedelta(minutes=31)
    await rig.service.poll(c)
    assert list(rig.store.board("acme/app")) == [1] and rig.store.jobs("acme/app") == []
    assert rig.state().status == "ok"

async def test_review_now_and_skip(tmp_path):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)   # the head was just seen: the quiet window is not over
    assert rig.store.jobs("acme/app") == []
    job = rig.service.review_now("acme/app", 1)
    assert (job.number, job.kind, job.head_sha, job.key, job.state) == (1, "review", A, f"{A}:now", "queued")
    with pytest.raises(ValueError, match="already queued"):
        rig.service.review_now("acme/app", 1)
    rig.service.skip("acme/app", 1)
    [skipped] = rig.store.jobs("acme/app")
    assert (skipped.id, skipped.state, skipped.reason) == (job.id, "skipped", "skipped by operator")
    assert rig.store.is_skipped("acme/app", 1, A)
    rig.switches.set("reviews", "paused", "acme/app")
    assert rig.service.review_now("acme/app", 1).state == "queued"   # skip and switch do not apply
    with pytest.raises(LookupError):
        rig.service.review_now("acme/app", 99)
    with pytest.raises(LookupError):
        rig.service.skip("acme/app", 99)

async def test_review_now_supersedes_done_and_stale_at_head(tmp_path):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    now = T0.isoformat()
    done = rig.store.add_job("acme/app", 1, "review", A, A, now)
    stale = rig.store.add_job("acme/app", 1, "review", A, A, now)
    old = rig.store.add_job("acme/app", 1, "review", "b" * 40, "b" * 40, now)
    recheck = rig.store.add_job("acme/app", 1, "recheck", A, f"{A}:T1", now)
    for j, state in ((done, "done"), (stale, "stale"), (old, "done"), (recheck, "done")):
        rig.store.set_job_state(j.id, state, "", now)
    new = rig.service.review_now("acme/app", 1)
    by_id = {j.id: (j.state, j.reason) for j in rig.store.jobs("acme/app")}
    assert by_id[done.id] == by_id[stale.id] == ("superseded", "new review")
    assert by_id[old.id] == by_id[recheck.id] == ("done", "")
    assert by_id[new.id] == ("queued", "")

async def test_review_now_supersedes_posted(tmp_path):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    now = T0.isoformat()
    posted = rig.store.add_job("acme/app", 1, "review", A, A, now)
    rig.store.set_job_state(posted.id, "posted", "", now)
    new = rig.service.review_now("acme/app", 1)
    got = rig.store.job(posted.id)
    assert (got.state, got.reason) == ("superseded", "new review")
    assert (new.key, new.state) == (f"{A}:now", "queued") and new.id != posted.id

async def test_failing_repo_does_not_block_others(tmp_path):
    stop = asyncio.Event()
    bad = ctx(tmp_path, FakeReadiness(fail=ReadinessError("exit 1: no")), FakeForge({}), repo="web")
    good = ctx(tmp_path, EndsRound(stop, review_snap()), FakeForge({1: det(1)}))
    rig = Rig(tmp_path, bad, good)
    await asyncio.wait_for(rig.service.run(stop), 5)
    assert rig.state("acme/web").status == "readiness_failed"
    assert rig.state("acme/app").status == "ok"

async def test_run_polls_only_due_repos(tmp_path):
    stop, touched = asyncio.Event(), []
    due = ctx(tmp_path, EndsRound(stop, review_snap()), FakeForge({1: det(1)}))
    rig = Rig(tmp_path, untouchable_ctx("web", touched), due)
    later = (T0 + timedelta(seconds=1)).isoformat()
    rig.store.save_repo_state(RepoState("acme/web", next_poll_at=later))
    await asyncio.wait_for(rig.service.run(stop), 5)
    assert touched == [] and rig.state("acme/app").status == "ok"

async def test_send_line_failure_is_harmless(tmp_path, caplog):
    async def broken(line, **anchor): raise RuntimeError("chat 12345 unreachable")
    r = FakeReadiness(snap(spr(2, [], author="octo")))
    c = ctx(tmp_path, r, FakeForge({2: det(2, author="octo", requested=())}))
    rig = Rig(tmp_path, c, send=broken)
    await rig.service.poll(c)
    r.snapshot = snap(spr(2, [Turn("octo", "merge")], author="octo"))
    with caplog.at_level(logging.WARNING):
        await rig.service.poll(c)
    assert rig.state().status == "ok" and rig.store.board("acme/app")[2].my_actions == ["merge"]
    assert "RuntimeError" in caplog.text and "12345" not in caplog.text

async def test_notice_sent_again_after_a_failed_send(tmp_path):
    sent, failures = [], [RuntimeError("down")]
    async def flaky(line, **anchor):
        if failures: raise failures.pop()
        sent.append(line)
    c = ctx(tmp_path, *review_pr(), clone=FakeClone(tmp_path / "app", doc=False))
    rig = Rig(tmp_path, c, send=flaky)
    for _ in range(3):
        await rig.service.poll(c)
    assert sent == [DOC_LINE]

async def test_events(tmp_path):
    bus = EventBus()
    r, forge = review_pr()
    c = ctx(tmp_path, r, forge)
    rig = Rig(tmp_path, c, bus=bus)
    await rig.service.poll(c)
    rig.t = T0 + timedelta(minutes=31)
    await rig.service.poll(c)
    r.snapshot = snap(spr(1, []))   # the turn goes: the queued job is cancelled
    await rig.service.poll(c)
    r.fail = ReadinessError("exit 3: boom")
    await rig.service.poll(c)
    scope = {"scope": "acme/app"}
    assert [(e.event_type, e.project_id, e.data) for e in reversed(bus.recent())] == [
        ("reviewer_poll", "acme", {**scope, "prs": 1}),
        ("reviewer_turn", "acme", {**scope, "number": 1, "action": "review"}),
        ("reviewer_poll", "acme", {**scope, "prs": 1}),
        ("reviewer_job", "acme", {**scope, "number": 1, "kind": "review", "state": "queued"}),
        ("reviewer_poll", "acme", {**scope, "prs": 1}),
        ("reviewer_job", "acme", {**scope, "number": 1, "kind": "review", "state": "cancelled"}),
        ("reviewer_poll_failed", "acme", {**scope, "reason": "exit 3: boom"}),
    ]

async def test_a_gitlab_repos_events_write_its_mr_with_a_bang(tmp_path):
    bus = EventBus()
    r, forge = review_pr()
    forge.name = "GitLab"
    c = ctx(tmp_path, r, forge)
    rig = Rig(tmp_path, c, bus=bus)
    await rig.service.poll(c)
    rig.t = T0 + timedelta(minutes=31)
    await rig.service.poll(c)
    assert [e.message for e in reversed(bus.recent()) if e.event_type != "reviewer_poll"] == [
        "acme/app !1: your turn — review", "acme/app !1: review job queued"]


async def test_the_dashboards_errors_write_a_gitlab_mr_with_a_bang(tmp_path):
    r, forge = review_pr()
    forge.name = "GitLab"
    c = ctx(tmp_path, r, forge)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    with pytest.raises(LookupError, match="^no PR !9 on the acme/app board$"):
        await rig.service.pr_move("acme/app", 9, "ready")
    with pytest.raises(LookupError, match="^no PR !9 in acme/app$"):
        rig.service.detail("acme/app", 9)
    with pytest.raises(LookupError, match="^no PR #9 in gone/repo$"):  # a repo no longer reviewed: GitHub's
        rig.service.detail("gone/repo", 9)


async def test_overview(tmp_path):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    rig.store.add_job("acme/app", 1, "review", A, A, T0.isoformat())
    later = (T0 + timedelta(minutes=1)).isoformat()
    latest = rig.store.add_job("acme/app", 1, "recheck", A, f"{A}:T1", later)
    [repo] = rig.service.overview()
    assert {k: repo[k] for k in ("scope", "status", "reason", "last_poll_at", "next_poll_at")} == {
        "scope": "acme/app", "status": "ok", "reason": "", "last_poll_at": T0.isoformat(),
        "next_poll_at": (T0 + timedelta(seconds=300)).isoformat()}
    assert [r.number for r in repo["rows"]] == [1] and repo["jobs"] == {1: latest}
    assert repo["skipped"] == set()
    rig.service.skip("acme/app", 1)
    assert rig.service.overview()[0]["skipped"] == {1}


def test_overview_names_each_repos_forge(tmp_path):
    gitlab = FakeForge({})
    gitlab.name = "GitLab"
    rig = Rig(tmp_path, ctx(tmp_path, FakeReadiness(snap()), FakeForge({})),
              ctx(tmp_path, FakeReadiness(snap()), gitlab, repo="web"))
    assert [(repo["scope"], repo["forge"]) for repo in rig.service.overview()] == [
        ("acme/app", "GitHub"), ("acme/web", "GitLab")]

# --- Fix round 1 ---

async def test_unrecorded_poll_is_not_repeated_before_max_backoff(tmp_path, monkeypatch):
    clone = CountingClone(tmp_path / "app")
    c = ctx(tmp_path, *review_pr(), clone=clone)
    rig = Rig(tmp_path, c)
    monkeypatch.setattr(rig.store, "save_repo_state", locked)
    await run_briefly(rig.service)
    assert clone.refreshes == 1
    rig.t = T0 + timedelta(seconds=3599)
    await run_briefly(rig.service)
    assert clone.refreshes == 1
    rig.t = T0 + timedelta(seconds=3600)
    await run_briefly(rig.service)
    assert clone.refreshes == 2

async def test_run_survives_a_store_it_cannot_read(tmp_path, monkeypatch):
    reads = []
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    monkeypatch.setattr(rig.store, "repo_state", lambda scope: reads.append(scope) or locked())
    await run_briefly(rig.service)   # run() returns at stop instead of raising
    assert 1 <= len(reads) <= 2      # the due check and one poll: no spin

async def test_store_failure_is_logged_as_not_recorded(tmp_path, monkeypatch, caplog):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    monkeypatch.setattr(rig.store, "repo_state", locked)
    with caplog.at_level(logging.WARNING):
        await rig.service.poll(c)
    assert "Reviewer poll of acme/app not recorded: OperationalError at " in caplog.text
    assert "test_reviewer_service.py:" in caplog.text and "database is locked" not in caplog.text

async def test_interval_is_floored_at_60_s(tmp_path):
    r, forge = review_pr()
    c = RepoContext("acme", "app", dataclasses.replace(CFG, poll_interval_seconds=0),
                    FakeClone(tmp_path / "app"), r, forge)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    assert rig.state().next_poll_at == (T0 + timedelta(seconds=60)).isoformat()
    r.fail = ReadinessError("exit 1: no")
    await rig.service.poll(c)
    assert rig.state().next_poll_at == (T0 + timedelta(seconds=120)).isoformat()   # 60 * 2 ** 1

async def test_store_error_after_the_last_write_keeps_the_poll_ok(tmp_path, monkeypatch):
    c = ctx(tmp_path, FakeReadiness(review_snap()), FakeForge({1: det(1, files=40)}))
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    rig.t = T0 + timedelta(minutes=31)
    monkeypatch.setattr(rig.store, "mark_notice", locked)
    await rig.service.poll(c)
    s = rig.state()
    assert (s.status, s.failures, s.last_ok_at) == ("ok", 0, rig.t.isoformat())
    assert rig.lines == ["[acme/app] #1 is large (40 files) — no automatic review · u1"]

async def test_failed_ok_save_continues_the_failure_streak(tmp_path, monkeypatch):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    streak = RepoState("acme/app", status="error", reason="GitHub 502", failures=2)
    rig.store.save_repo_state(streak)
    save = rig.store.save_repo_state
    def no_ok(state):
        if state.status == "ok":
            locked()
        save(state)
    monkeypatch.setattr(rig.store, "save_repo_state", no_ok)
    await rig.service.poll(c)
    s = rig.state()
    assert (s.status, s.reason, s.failures) == ("error", "OperationalError", 3)
    assert s.next_poll_at == (T0 + timedelta(seconds=2400)).isoformat()   # 300 * 2 ** 3
    assert rig.lines == []   # not the first failure of the streak

class Notifier:
    """A Telegram notifier whose message ids count up from 501."""
    def __init__(self): self.sent = []
    async def send_message(self, chat_id, text, buttons=None, reply_to_message_id=None):
        self.sent.append(text)
        return 500 + len(self.sent)

async def test_large_notice_anchored_with_pr(tmp_path):
    def board(merge_turns):
        return snap(spr(1730, [Turn("octo", "review")]), spr(2, merge_turns, author="octo"))
    r = FakeReadiness(board([]))
    c = ctx(tmp_path, r, FakeForge({1730: det(1730, files=40), 2: det(2, author="octo", requested=())}))
    rig = Rig(tmp_path, c)
    notifier = Notifier()
    chat = ReviewerChat(notifier, "-1001", store=rig.store, now=lambda: rig.t)
    service = ReviewerService([c], rig.store, rig.switches, lambda key: False, chat.send, now=lambda: rig.t)
    await service.poll(c)
    rig.t = T0 + timedelta(minutes=31)   # the large PR's quiet window is over, and a merge turn comes
    r.snapshot = board([Turn("octo", "merge")])
    await service.poll(c)
    assert notifier.sent == ["[acme/app] #2: your turn — merge · u2",
                             "[acme/app] #1730 is large (40 files) — no automatic review · u1730"]
    assert rig.store.anchor("-1001", 501) == Anchor("", "acme/app", 0)   # a turn line: the repo's
    assert rig.store.anchor("-1001", 502) == Anchor("", "acme/app", 1730)

# --- Turns in the PR's live message ---

class FakeChat:
    """Records what a poll asks of the reviewer's chat, which has a live layer; with `fail`, its
    turn raises."""
    def __init__(self, fail=False): self.calls, self.fail, self.live = [], fail, object()
    async def turn(self, scope, number, state, line, *, quiet=False):
        self.calls.append(("turn", scope, number, state, line, quiet))
        if self.fail: raise RuntimeError("chat 12345 unreachable")
    async def clear_turn(self, scope, number): self.calls.append(("clear_turn", scope, number))
    async def close(self, scope, number, state): self.calls.append(("close", scope, number, state))
    async def poll_line(self, scope, line): self.calls.append(("poll_line", scope, line))

def my_prs(*numbers, actions=()):
    """My PRs of `numbers`, each with my turns of `actions`."""
    return snap(*(spr(n, [Turn("octo", a) for a in actions], author="octo") for n in numbers))

async def turn_rig(tmp_path, *actions, chat=None, numbers=(2,)):
    """A rig with a FakeChat, after the first poll of my PRs (`numbers`) with turns of `actions`."""
    r = FakeReadiness(my_prs(*numbers, actions=actions))
    c = ctx(tmp_path, r, FakeForge({n: det(n, author="octo", requested=()) for n in numbers}))
    chat = chat or FakeChat()
    rig = Rig(tmp_path, c, chat=chat)
    await rig.service.poll(c)
    return rig, c, r, chat

async def test_a_new_turn_goes_to_the_chat_and_no_line_is_sent(tmp_path):
    rig, c, r, chat = await turn_rig(tmp_path)
    r.snapshot = my_prs(2, actions=("merge",))
    await rig.service.poll(c)
    assert chat.calls == [("turn", "acme/app", 2, "your turn — merge",
                           "[acme/app] #2: your turn — merge · u2", False)]
    assert rig.lines == []

async def test_a_gone_turn_is_quiet_while_one_stands_and_the_last_one_clears(tmp_path):
    rig, c, r, chat = await turn_rig(tmp_path, "merge", "resolve_conflicts")
    r.snapshot = my_prs(2, actions=("resolve_conflicts",))
    await rig.service.poll(c)
    r.snapshot = my_prs(2)
    await rig.service.poll(c)
    assert chat.calls == [("turn", "acme/app", 2, "your turn — resolve_conflicts",
                           "[acme/app] #2: your turn — resolve_conflicts · u2", True),
                          ("clear_turn", "acme/app", 2)]
    assert rig.lines == []

async def test_a_pr_gone_from_the_board_and_closed_on_github_is_closed(tmp_path):
    rig, c, r, chat = await turn_rig(tmp_path, "merge")
    assert chat.calls == []
    c.forge.states = {2: "closed"}
    r.snapshot = snap()
    await rig.service.poll(c)
    assert chat.calls == [("close", "acme/app", 2, "the PR is no longer on the board")]

@pytest.mark.parametrize("state", ["open", ForgeError("GitHub 502")])
async def test_a_pr_gone_from_the_board_but_maybe_open_only_loses_its_turn(tmp_path, state):
    """The review request removed for a while, a listing that skipped it: its job can come back,
    so its message keeps its buttons; a failed read stops nothing."""
    rig, c, r, chat = await turn_rig(tmp_path, "merge", numbers=(2, 3))
    c.forge.states = {2: state, 3: "closed"}
    r.snapshot = snap()
    await rig.service.poll(c)
    assert chat.calls == [("clear_turn", "acme/app", 2),
                          ("close", "acme/app", 3, "the PR is no longer on the board")]
    assert rig.state().status == "ok"

async def test_a_pr_back_on_the_board_without_a_line_turn_is_cleared(tmp_path):
    """Its message closed when it left must not keep saying so."""
    rig, c, r, chat = await turn_rig(tmp_path, "merge")
    c.forge.states = {2: "closed"}
    r.snapshot = snap()
    await rig.service.poll(c)
    r.snapshot = my_prs(2)
    await rig.service.poll(c)
    assert chat.calls == [("close", "acme/app", 2, "the PR is no longer on the board"),
                          ("clear_turn", "acme/app", 2)]

async def test_the_first_poll_closes_nothing(tmp_path):
    rig, c, r, chat = await turn_rig(tmp_path, "merge")
    # A board stored by a poll whose last write failed: the next poll is the repo's first again.
    rig.store.save_repo_state(dataclasses.replace(rig.state(), first_poll_done=False))
    r.snapshot = snap()
    await rig.service.poll(c)
    assert chat.calls == []

async def test_a_failed_poll_line_goes_to_the_chat(tmp_path):
    rig, c, _, chat = await turn_rig(tmp_path)
    c.clone.fail = ForgeError("GitHub 502")
    await rig.service.poll(c)
    failed = "[acme/app] poll failed: GitHub 502. Keeping the last board; next try in 10 min."
    assert chat.calls == [("poll_line", "acme/app", failed)] and rig.lines == []

async def test_a_chat_that_raises_stops_nothing(tmp_path, caplog):
    rig, c, r, chat = await turn_rig(tmp_path, chat=FakeChat(fail=True), numbers=(2, 3))
    r.snapshot = my_prs(2, 3, actions=("merge",))
    with caplog.at_level(logging.WARNING):
        await rig.service.poll(c)
    assert [call[:3] for call in chat.calls] == [("turn", "acme/app", 2), ("turn", "acme/app", 3)]
    assert rig.state().status == "ok" and rig.lines == []
    assert "RuntimeError" in caplog.text and "12345" not in caplog.text
    assert "Reviewer chat turn failed: RuntimeError" in caplog.text

class ClosingFails(FakeChat):
    async def close(self, scope, number, state): raise OSError("chat 12345 unreachable")

async def test_a_failed_close_is_logged_as_what_it_is(tmp_path, caplog):
    rig, c, r, _ = await turn_rig(tmp_path, chat=ClosingFails())
    c.forge.states = {2: "closed"}
    r.snapshot = snap()
    with caplog.at_level(logging.WARNING):
        await rig.service.poll(c)
    assert "Reviewer chat close failed: OSError" in caplog.text
    assert "line not sent" not in caplog.text

def line_rig(tmp_path, with_chat):
    """A rig whose lines go to a ReviewerChat without a live layer, given to the service as its chat
    too when `with_chat`, and whose readiness shows my PR #2 with no turn; the notifier records."""
    r = FakeReadiness(my_prs(2))
    c = ctx(tmp_path, r, FakeForge({2: det(2, author="octo", requested=())}))
    chat = ReviewerChat(Notifier(), "-1001")
    rig = Rig(tmp_path, c, send=chat.send, chat=chat if with_chat else None)
    return rig, c, r, chat.notifier.sent

@pytest.mark.parametrize("with_chat", [False, True])
async def test_without_a_live_layer_a_standing_turn_line_is_not_sent_again(tmp_path, with_chat):
    """As before live messages: only the new turn's line; a quiet change, a cleared turn and a PR
    gone from the board send nothing; a failed poll sends its line."""
    rig, c, r, sent = line_rig(tmp_path, with_chat)
    r.snapshot = my_prs(2, actions=("merge",))
    await rig.service.poll(c)                                                 # the first poll
    r.snapshot = my_prs(2, actions=("merge", "resolve_conflicts"))
    await rig.service.poll(c)
    assert sent == ["[acme/app] #2: your turn — resolve_conflicts · u2"]
    for actions in (("resolve_conflicts",), ()):
        r.snapshot = my_prs(2, actions=actions)
        await rig.service.poll(c)
    r.snapshot = snap()
    await rig.service.poll(c)
    assert len(sent) == 1
    c.clone.fail = ForgeError("GitHub 502")
    await rig.service.poll(c)
    failed = "[acme/app] poll failed: GitHub 502. Keeping the last board; next try in 10 min."
    assert sent[1:] == [failed]

@pytest.mark.parametrize("with_chat", [False, True])
async def test_without_a_live_layer_two_new_turns_of_a_pr_are_two_messages(tmp_path, with_chat):
    rig, c, r, sent = line_rig(tmp_path, with_chat)
    await rig.service.poll(c)                                                 # the first poll
    r.snapshot = my_prs(2, actions=("merge", "resolve_conflicts"))
    await rig.service.poll(c)
    assert sent == ["[acme/app] #2: your turn — merge · u2",
                    "[acme/app] #2: your turn — resolve_conflicts · u2"]

async def test_next_poll_far_ahead_counts_as_due(tmp_path):
    clone = CountingClone(tmp_path / "app")
    c = ctx(tmp_path, *review_pr(), clone=clone)
    rig = Rig(tmp_path, c)
    ahead = (T0 + timedelta(days=1)).isoformat()   # the clock went back after it was written
    rig.store.save_repo_state(RepoState("acme/app", next_poll_at=ahead))
    await run_briefly(rig.service)
    assert clone.refreshes == 1

async def test_unexpected_error_logs_class_and_frame_only(tmp_path, caplog):
    clone = FakeClone(tmp_path / "app", fail=KeyError("hidden-detail"))
    c = ctx(tmp_path, *review_pr(), clone=clone)
    rig = Rig(tmp_path, c)
    with caplog.at_level(logging.WARNING):
        await rig.service.poll(c)
    assert "KeyError at " in caplog.text and "test_reviewer_service.py:" in caplog.text
    assert "hidden-detail" not in caplog.text

# --- Plan 4: deferred jobs, the clone lock, the operator's login ---

def deferred_review(rig):
    job = rig.store.add_job("acme/app", 1, "review", A, A, T0.isoformat())
    rig.store.set_job_state(job.id, "deferred", "", T0.isoformat())
    return job

async def test_review_now_refuses_with_deferred(tmp_path):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    deferred_review(rig)
    with pytest.raises(ValueError, match="already queued"):
        rig.service.review_now("acme/app", 1)

async def test_skip_drops_deferred(tmp_path):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    job = deferred_review(rig)
    rig.service.skip("acme/app", 1)
    [skipped] = rig.store.jobs("acme/app")
    assert (skipped.id, skipped.state, skipped.reason) == (job.id, "skipped", "skipped by operator")

async def test_poll_waits_for_a_job_preparing(tmp_path):
    """A job holds the review clone only for Prepare's git there: the poll waits for it, then refreshes and reads."""
    clone = CountingClone(tmp_path / "app")
    readiness = CountingReadiness(review_snap())
    c = ctx(tmp_path, readiness, FakeForge({1: det(1)}), clone=clone)
    rig = Rig(tmp_path, c)
    await clone.lock.acquire()   # a job's Prepare
    asyncio.get_running_loop().call_later(0.05, clone.lock.release)
    await asyncio.wait_for(rig.service.poll(c), 5)
    assert (clone.refreshes, readiness.boards) == (1, 1) and rig.state().status == "ok"

async def test_poll_leaves_a_clone_held_past_its_wait(tmp_path, monkeypatch):
    monkeypatch.setattr(service_module, "_CLONE_WAIT_SECONDS", 0.01)
    clone = CountingClone(tmp_path / "app")
    readiness = CountingReadiness(review_snap())
    c = ctx(tmp_path, readiness, FakeForge({1: det(1)}), clone=clone)
    rig = Rig(tmp_path, c)
    async with clone.lock:   # held past the poll's wait (a post's dry run and confirm, say)
        await run_briefly(rig.service)
    assert (clone.refreshes, readiness.boards) == (0, 0)
    assert rig.state().last_poll_at == "" and rig.store.board("acme/app") == {}   # nothing recorded
    rig.t = T0 + timedelta(seconds=4)
    await run_briefly(rig.service)
    assert readiness.boards == 0   # tried again a few seconds later, not at once
    rig.t = T0 + timedelta(seconds=5)
    await run_briefly(rig.service)
    assert (clone.refreshes, readiness.boards) == (1, 1) and rig.state().status == "ok"

async def test_a_post_holding_the_clone_does_not_hold_up_other_repos(tmp_path, monkeypatch):
    """A post holds the review clone through its runs: the poll of that repo waits for it at most a bound and
    leaves the repo for later, and the next repo is polled all the same."""
    monkeypatch.setattr(service_module, "_CLONE_WAIT_SECONDS", 0.05)
    clone = ReviewClone(tmp_path / "app", "file:///nowhere", "develop", "tok")
    inside, done, stop = (asyncio.Event() for _ in range(3))
    async def post():
        async with clone.reader():
            inside.set()
            await done.wait()
    readiness = CountingReadiness(review_snap())
    busy = ctx(tmp_path, readiness, FakeForge({1: det(1)}), clone=clone)
    rig = Rig(tmp_path, busy, ctx(tmp_path, EndsRound(stop, review_snap()), FakeForge({1: det(1)}), repo="web"))
    task = asyncio.create_task(post())
    await inside.wait()
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        await asyncio.wait_for(rig.service.run(stop), 5)
    finally:
        done.set()
        await task
    assert loop.time() - started < 1
    assert readiness.boards == 0 and rig.state("acme/app").last_poll_at == ""   # left for later
    assert rig.state("acme/web").status == "ok"

async def test_poll_waits_at_most_a_bound_on_a_lock_that_looks_free(tmp_path, monkeypatch):
    """locked() reads False while a queued post is about to take the lock: the poll waits for it at most a
    bound, then leaves the repo for later."""
    monkeypatch.setattr(service_module, "_CLONE_WAIT_SECONDS", 0.05)
    clone, readiness = CountingClone(tmp_path / "app"), CountingReadiness(review_snap())
    c = ctx(tmp_path, readiness, FakeForge({1: det(1)}), clone=clone)
    rig = Rig(tmp_path, c)
    queued, inside, done = asyncio.Event(), asyncio.Event(), asyncio.Event()
    async def post():   # a post's lease, queued behind the previous holder
        queued.set()
        async with clone.lock:
            inside.set()
            await done.wait()
    await clone.lock.acquire()
    task = asyncio.create_task(post())
    await queued.wait()
    clone.lock.release()
    assert not clone.lock.locked()   # looks free; the post takes it first
    try:
        await asyncio.wait_for(rig.service.poll(c), 5)
    finally:
        done.set()
        await task
    assert inside.is_set() and (clone.refreshes, readiness.boards) == (0, 0)
    assert rig.state().last_poll_at == ""   # left for later

async def test_poll_records_me(tmp_path):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    assert rig.store.repo_state("acme/app").me == "octo"

# --- Plan 4: the PR detail view ---

DETAIL_KEYS = {"row", "jobs", "report_job", "report", "replies_job", "replies", "tg_lines",
               "report_text", "number_states", "reply_states", "posts", "fix", "fix_patch", "pushed_sha",
               "verdicts_job", "verdicts", "verdicts_review", "fix_job"}
JOB_KEYS = {"id", "kind", "state", "reason", "head", "created_at", "updated_at", "retry_at",
            "started_at", "finished_at", "duration_s", "cost_usd", "turns", "message_ids", "message_sent",
            "notes"}

def finished_job(rig, tmp_path, state, report_text=None, report=None, kind="review", at=T0, **run):
    """A job at RHEAD in `state` with a saved run; its copy holds `report_text` when given."""
    job = rig.store.add_job("acme/app", 1, kind, RHEAD, RHEAD, at.isoformat())
    rig.store.set_job_state(job.id, state, "", at.isoformat())
    job_dir = tmp_path / "jobs" / job.id
    job_dir.mkdir(parents=True)
    if report_text is not None:
        (job_dir / f"report_{RHEAD[:9]}.md").write_text(report_text)
    if run.get("replies"):   # the plan's copy, as the runner keeps it
        (job_dir / "replies_plan.json").write_text(json.dumps(run["replies"]))
    rig.store.save_run(JobRun(job.id, job_dir=str(job_dir), report=report or {}, **run))
    return job

async def test_detail_shapes(tmp_path):
    c = ctx(tmp_path, FakeReadiness(review_snap()), FakeForge({1: det(1, head=RHEAD)}))
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)   # the board row
    job = finished_job(rig, tmp_path, "done", REPORT, parse_report(REPORT, RHEAD).to_dict(),
                       started_at=T0.isoformat(),
                       finished_at=(T0 + timedelta(seconds=120)).isoformat(),
                       cost_usd=2.0, turns=14, message_ids=[501, 502], tg_lines={"1": "npe"})
    d = rig.service.detail("acme/app", 1)
    assert set(d) == DETAIL_KEYS
    assert (d["row"]["number"], d["row"]["head_sha"]) == (1, RHEAD)
    [j] = d["jobs"]
    assert set(j) == JOB_KEYS
    assert j["duration_s"] == 120
    assert (j["id"], j["kind"], j["state"], j["head"], j["cost_usd"], j["turns"]) == (
        job.id, "review", "done", RHEAD[:9], 2.0, 14)
    assert j["message_ids"] == [501, 502]
    assert d["report_job"] == job.id
    assert d["report"]["items"][0]["number"] == 1
    assert d["report_text"].startswith("# Review")
    assert (d["replies_job"], d["replies"], d["tg_lines"]) == (None, [], {"1": "npe"})

async def test_detail_without_report(tmp_path):
    rig = Rig(tmp_path)
    job = rig.store.add_job("acme/app", 1, "review", RHEAD, RHEAD, T0.isoformat())
    d = rig.service.detail("acme/app", 1)   # no board row: its job alone finds the PR
    assert d["row"] is None and [j["id"] for j in d["jobs"]] == [job.id]
    assert (d["jobs"][0]["state"], d["jobs"][0]["duration_s"]) == ("queued", None)
    assert (d["report_job"], d["report"], d["report_text"]) == (None, None, None)

async def test_detail_shows_unreadable_report(tmp_path):
    rig = Rig(tmp_path)
    finished_job(rig, tmp_path, "done", REPORT, parse_report(REPORT, RHEAD).to_dict())
    unreadable = "# Review: no event\n" + "x" * 300_000
    failed = finished_job(rig, tmp_path, "failed", unreadable, at=T0 + timedelta(minutes=5))
    d = rig.service.detail("acme/app", 1)
    assert d["report_job"] == failed.id   # the newest report, parsed or not
    assert d["report"] is None
    assert d["report_text"] == unreadable[:200_000]

async def test_detail_replies_from_newest_recheck(tmp_path):
    rig = Rig(tmp_path)
    old = [{"n": 1, "thread_id": "T1", "body": "Old."}]
    new = [{"n": 2, "thread_id": "T2", "body": "Fixed, thanks."}]
    finished_job(rig, tmp_path, "done", kind="recheck", replies=old)
    newest = finished_job(rig, tmp_path, "done", kind="recheck", replies=new,
                          at=T0 + timedelta(minutes=5))
    d = rig.service.detail("acme/app", 1)
    assert (d["replies_job"], d["replies"]) == (newest.id, new)

# --- Fix round 1 (Task 10) ---

async def test_detail_prefers_the_report_named_by_the_head(tmp_path):
    rig = Rig(tmp_path)
    job = finished_job(rig, tmp_path, "done", REPORT, parse_report(REPORT, RHEAD).to_dict())
    (tmp_path / "jobs" / job.id / "report_0.md").write_text("# Decoy")   # sorts first
    d = rig.service.detail("acme/app", 1)
    assert (d["report_job"], d["report_text"]) == (job.id, REPORT)

async def test_detail_skips_a_directory_named_like_a_report(tmp_path):
    rig = Rig(tmp_path)
    job = finished_job(rig, tmp_path, "failed")   # its copy holds no report_<head9>.md
    job_dir = tmp_path / "jobs" / job.id
    (job_dir / "report_0.md").mkdir()
    (job_dir / "report_0.md" / "inside.md").write_text("# Inside")
    d = rig.service.detail("acme/app", 1)
    assert (d["report_job"], d["report_text"]) == (None, None)
    (job_dir / "report_1.md").write_text("# Review: misnamed")
    d = rig.service.detail("acme/app", 1)
    assert (d["report_job"], d["report_text"]) == (job.id, "# Review: misnamed")

async def test_detail_never_takes_a_recheck_copy_as_the_report(tmp_path):
    rig = Rig(tmp_path)
    review = finished_job(rig, tmp_path, "done", REPORT, parse_report(REPORT, RHEAD).to_dict())
    finished_job(rig, tmp_path, "done", "# Review: in a re-check copy", kind="recheck",
                 at=T0 + timedelta(minutes=5))
    d = rig.service.detail("acme/app", 1)
    assert (d["report_job"], d["report_text"]) == (review.id, REPORT)

async def test_detail_replies_survive_a_running_recheck(tmp_path):
    rig = Rig(tmp_path)
    drafted = [{"n": 1, "thread_id": "T1", "body": "Fixed, thanks."}]
    done = finished_job(rig, tmp_path, "done", kind="recheck", replies=drafted)
    finished_job(rig, tmp_path, "running", kind="recheck", at=T0 + timedelta(minutes=5),
                 started_at=(T0 + timedelta(minutes=5)).isoformat())
    d = rig.service.detail("acme/app", 1)
    assert (d["replies_job"], d["replies"]) == (done.id, drafted)

async def test_detail_unknown_pr(tmp_path):
    rig = Rig(tmp_path)
    with pytest.raises(LookupError):
        rig.service.detail("acme/app", 1)

# --- Final fix wave ---

async def test_review_now_is_still_a_review_at_its_head_for_the_poll(tmp_path):
    """Its key marks it (Review now), but plan 3's rules see a review at that head: done, it keeps the poll
    from queueing another; queued, a new head supersedes it."""
    r, forge = review_pr()
    c = ctx(tmp_path, r, forge)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    job = rig.service.review_now("acme/app", 1)
    rig.store.set_job_state(job.id, "done", "", T0.isoformat())
    rig.t = T0 + timedelta(minutes=31)
    await rig.service.poll(c)
    assert [j.id for j in rig.store.jobs("acme/app")] == [job.id]
    rig.store.set_job_state(job.id, "queued", "", T0.isoformat())
    forge.d[1] = det(1, head="b" * 40)
    await rig.service.poll(c)
    assert (rig.store.job(job.id).state, rig.store.job(job.id).reason) == ("superseded", "new head")

def recheck_with_plan(rig, tmp_path, state, plan=True, at=T0):
    job = finished_job(rig, tmp_path, state, kind="recheck", at=at)
    if plan:
        (tmp_path / "jobs" / job.id / "replies_plan.json").write_text("[]")
    return job

@pytest.mark.parametrize("state", ["superseded", "cancelled", "deferred", "stale", "queued"])
async def test_detail_replies_only_from_a_run_with_a_plan(tmp_path, state):
    """A re-check superseded or cancelled at Prepare, or deferred by the usage limit, has a stored run but
    no plan: it never hides the last drafted replies."""
    rig = Rig(tmp_path)
    drafted = [{"n": 1, "thread_id": "T1", "body": "Fixed, thanks."}]
    done = finished_job(rig, tmp_path, "done", kind="recheck", replies=drafted)
    recheck_with_plan(rig, tmp_path, state, plan=False, at=T0 + timedelta(minutes=5))
    d = rig.service.detail("acme/app", 1)
    assert (d["replies_job"], d["replies"]) == (done.id, drafted)

async def test_detail_replies_never_from_a_failed_run(tmp_path):
    rig = Rig(tmp_path)
    done = recheck_with_plan(rig, tmp_path, "done")
    recheck_with_plan(rig, tmp_path, "failed", at=T0 + timedelta(minutes=5))   # a plan it could not read
    assert rig.service.detail("acme/app", 1)["replies_job"] == done.id

async def test_detail_survives_an_unreadable_report(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    job = finished_job(rig, tmp_path, "done", REPORT, parse_report(REPORT, RHEAD).to_dict())
    real_open = type(tmp_path).open
    def refusing(path, *args, **kwargs):
        if path.name.startswith("report_"):
            raise PermissionError(13, "Permission denied")
        return real_open(path, *args, **kwargs)
    monkeypatch.setattr(type(tmp_path), "open", refusing)
    d = rig.service.detail("acme/app", 1)
    assert (d["report_job"], d["report_text"]) == (job.id, None)
    assert d["report"]["items"][0]["number"] == 1   # the parsed report still shows

@pytest.mark.parametrize("started_at, finished_at", [
    ("not a time", T0.isoformat()), (T0.isoformat(), "2026-13-40T99:00:00"), (T0.isoformat(), 5)])
async def test_detail_survives_malformed_run_times(tmp_path, started_at, finished_at):
    rig = Rig(tmp_path)
    finished_job(rig, tmp_path, "done", started_at=started_at, finished_at=finished_at)
    [j] = rig.service.detail("acme/app", 1)["jobs"]
    assert j["duration_s"] is None

# --- Task 12: the Reviews tab redesign ---

async def test_overview_job_info(tmp_path):
    """The latest job of each PR as the board shows it: its run's start and delivery, its next try and
    reason, and a review's findings counted by kind."""
    three = snap(*(spr(n, [Turn("octo", "review")]) for n in (1, 2, 3)))
    c = ctx(tmp_path, FakeReadiness(three), FakeForge({n: det(n) for n in (1, 2, 3)}))
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)   # the board rows; the quiet window keeps it from queueing
    done = finished_job(rig, tmp_path, "done", REPORT, parse_report(REPORT, RHEAD).to_dict(),
                        started_at=T0.isoformat(), message_ids=[501, 502], message_sent=True)
    retry = (T0 + timedelta(minutes=48)).isoformat()
    deferred = rig.store.add_job("acme/app", 2, "review", A, A, T0.isoformat())
    rig.store.set_job_state(deferred.id, "deferred", "usage limit reached", T0.isoformat(), retry_at=retry)
    rig.store.add_job("acme/app", 3, "review", A, A, T0.isoformat())   # queued, no run yet
    [repo] = rig.service.overview()
    assert repo["jobs"][1].id == done.id
    assert repo["job_info"][1] == {
        "retry_at": "", "started_at": T0.isoformat(), "reason": "", "message_sent": True,
        "findings": {"critical": 1, "major": 1, "minor": 1, "question": 2, "preexisting": 1,
                     "dropped": 3}, "fix": False,
    }
    assert repo["job_info"][2] == {
        "retry_at": retry, "started_at": "", "reason": "usage limit reached", "message_sent": False,
        "findings": None, "fix": False,
    }
    assert repo["job_info"][3]["findings"] is None

async def test_overview_findings_only_for_a_review_with_a_parsed_report(tmp_path):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)   # the board row
    finished_job(rig, tmp_path, "failed", "# Review: no event")   # a report that did not parse
    assert rig.service.overview()[0]["job_info"][1]["findings"] is None
    finished_job(rig, tmp_path, "done", kind="recheck", replies=[{"n": 1, "thread_id": "T1", "body": "x"}],
                 report=parse_report(REPORT, RHEAD).to_dict(), at=T0 + timedelta(minutes=5))
    assert rig.service.overview()[0]["job_info"][1]["findings"] is None

async def test_overview_flags_large_prs(tmp_path):
    snapshot = snap(spr(1, [Turn("octo", "review")]), spr(2, [Turn("octo", "review")]))
    c = ctx(tmp_path, FakeReadiness(snapshot), FakeForge({1: det(1, files=40), 2: det(2, files=39)}))
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    assert rig.service.overview()[0]["large"] == {1}   # CFG.max_files_auto is 40

async def test_detail_jobs_carry_message_sent(tmp_path):
    rig = Rig(tmp_path)
    finished_job(rig, tmp_path, "done", message_ids=[501], message_sent=True)
    finished_job(rig, tmp_path, "done", message_ids=[502], at=T0 + timedelta(minutes=5))
    assert [j["message_sent"] for j in rig.service.detail("acme/app", 1)["jobs"]] == [False, True]

# --- Code-review fix wave 2 ---

async def test_review_now_survives_the_turn_going(tmp_path):
    r, forge = review_pr()
    c = ctx(tmp_path, r, forge)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    job = rig.service.review_now("acme/app", 1)
    r.snapshot = snap(spr(1, []))   # the PR now waits on others: the review turn is gone
    await rig.service.poll(c)
    assert (rig.store.job(job.id).state, rig.store.job(job.id).reason) == ("queued", "")
    rig.service.skip("acme/app", 1)   # a skip still drops it
    assert rig.store.job(job.id).state == "skipped"

async def test_overview_reads_runs_only_for_prs_on_the_board(tmp_path, monkeypatch):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)   # PR 1 on the board
    on_board = finished_job(rig, tmp_path, "done", REPORT, parse_report(REPORT, RHEAD).to_dict())
    rig.store.add_job("acme/app", 9, "review", A, A, T0.isoformat())   # a PR closed since: off the board
    read, real = [], rig.store.run
    monkeypatch.setattr(rig.store, "run", lambda job_id: read.append(job_id) or real(job_id))
    [repo] = rig.service.overview()
    assert read == [on_board.id] and set(repo["job_info"]) == {1}

# --- Plan 5 Task 17: number states and posts ---

def landed(item, where="inline"):
    """A report item as a Post records it once it landed."""
    return {"n": item["number"], "path": item["path"], "line": item["line"], "title": item["title"], "where": where}

def post(rig, post_id, job, state, at=T0, kind="review", **fields):
    p = Post(post_id, job.id, job.scope, job.number, job.head_sha, kind, state, at.isoformat(), **fields)
    rig.store.save_post(p)
    return p

async def test_detail_number_states(tmp_path):
    rig = Rig(tmp_path)
    report = parse_report(REPORT, RHEAD).to_dict()
    review = finished_job(rig, tmp_path, "posted", REPORT, report)
    post(rig, "p1", review, "posted", numbers=[1], landed=[landed(report["items"][0])], comments=1)
    post(rig, "p2", review, "failed", at=T0 + timedelta(minutes=1), numbers=[1, 4], error="GitHub head moved")
    replies = [{"n": 1, "thread_id": "T1", "body": "Fixed, thanks."}, {"n": 3, "thread_id": "T3", "body": "Done."}]
    recheck = finished_job(rig, tmp_path, "done", kind="recheck", replies=replies, at=T0 + timedelta(minutes=5))
    post(rig, "p3", recheck, "posted", at=T0 + timedelta(minutes=6), kind="replies", numbers=[1],
         landed=[{"n": 1, "path": "", "line": None, "title": "", "where": "reply"}])
    d = rig.service.detail("acme/app", 1)
    assert d["number_states"] == {"1": "posted", "2": "open", "3": "open", "4": "ticked", "5": "open", "6": "open"}
    assert d["reply_states"] == {"1": "posted", "3": "open"}

async def test_detail_reads_the_posts_once(tmp_path, monkeypatch):
    """The posts detail() loads are the ones the number states come from (/code-review C15)."""
    rig = Rig(tmp_path)
    report = parse_report(REPORT, RHEAD).to_dict()
    review = finished_job(rig, tmp_path, "posted", REPORT, report)
    post(rig, "p1", review, "posted", numbers=[1], landed=[landed(report["items"][0])], comments=1)
    replies = [{"n": 1, "thread_id": "T1", "body": "Fixed, thanks."}]
    recheck = finished_job(rig, tmp_path, "done", kind="recheck", replies=replies, at=T0 + timedelta(minutes=5))
    post(rig, "p2", recheck, "posted", at=T0 + timedelta(minutes=6), kind="replies", numbers=[1],
         landed=[{"n": 1, "path": "", "line": None, "title": "", "where": "reply"}])
    reads, real = [], rig.store.posts
    monkeypatch.setattr(rig.store, "posts", lambda scope, number: reads.append((scope, number)) or real(scope, number))
    d = rig.service.detail("acme/app", 1)
    assert reads == [("acme/app", 1)]
    assert (d["number_states"]["1"], d["number_states"]["2"], d["reply_states"]) == ("posted", "open", {"1": "posted"})

@pytest.mark.parametrize("state", ["posting", "failed", "partial", "unverified", "interrupted"])
async def test_detail_ticked_in_a_post_of_that_job_that_did_not_land(tmp_path, state):
    rig = Rig(tmp_path)
    report = parse_report(REPORT, RHEAD).to_dict()
    older = finished_job(rig, tmp_path, "superseded", REPORT, report)
    review = finished_job(rig, tmp_path, "posted", REPORT, report, at=T0 + timedelta(minutes=5))
    post(rig, "p1", older, "failed", numbers=[3])   # another job's post: no tick here
    post(rig, "p2", review, state, at=T0 + timedelta(minutes=6), numbers=[1, 2],
         landed=[landed(report["items"][0])] if state == "partial" else [])
    states = rig.service.detail("acme/app", 1)["number_states"]
    assert (states["1"], states["2"], states["3"]) == ("posted" if state == "partial" else "ticked", "ticked", "open")

async def test_detail_posted_at_the_report_head_only(tmp_path):
    rig = Rig(tmp_path)
    report = parse_report(REPORT, RHEAD).to_dict()
    review = finished_job(rig, tmp_path, "posted", REPORT, report)
    elsewhere = dataclasses.replace(review, head_sha="b" * 40)   # the same finding, landed at another head
    post(rig, "p1", elsewhere, "posted", numbers=[2], landed=[landed(report["items"][1], "moved")])
    assert rig.service.detail("acme/app", 1)["number_states"]["2"] == "open"

async def test_detail_without_report_or_replies_has_no_states(tmp_path):
    rig = Rig(tmp_path)
    rig.store.add_job("acme/app", 1, "review", RHEAD, RHEAD, T0.isoformat())
    d = rig.service.detail("acme/app", 1)
    assert (d["number_states"], d["reply_states"], d["posts"]) == ({}, {}, [])

async def test_detail_posts(tmp_path):
    rig = Rig(tmp_path)
    review = finished_job(rig, tmp_path, "posted", REPORT, parse_report(REPORT, RHEAD).to_dict())
    url = "https://github.com/acme-org/acme-app/pull/1#pullrequestreview-9"
    post(rig, "p1", review, "failed", numbers=[4], error="GitHub head moved")
    post(rig, "p2", review, "posted", at=T0 + timedelta(minutes=1), numbers=[1, 2], event="REQUEST_CHANGES",
         urls=[url], comments=2, review_ids=[9], summary_posted=True)
    post(rig, "p3", dataclasses.replace(review, number=2), "posted")   # another PR's
    assert rig.service.detail("acme/app", 1)["posts"] == [
        {"id": "p2", "kind": "review", "state": "posted", "job_id": review.id, "head": RHEAD[:9],
         "created_at": (T0 + timedelta(minutes=1)).isoformat(), "numbers": [1, 2], "event": "REQUEST_CHANGES",
         "urls": [url], "comments": 2, "error": ""},
        {"id": "p1", "kind": "review", "state": "failed", "job_id": review.id, "head": RHEAD[:9],
         "created_at": T0.isoformat(), "numbers": [4], "event": "", "urls": [], "comments": 0,
         "error": "GitHub head moved"},
    ]

async def test_overview_latest_ignores_small_jobs(tmp_path):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)   # the board row
    review = finished_job(rig, tmp_path, "done", REPORT, parse_report(REPORT, RHEAD).to_dict())
    for n, kind in enumerate(("edit", "draft"), start=1):
        at = (T0 + timedelta(minutes=n)).isoformat()   # newer than the review
        small = rig.store.add_job("acme/app", 1, kind, RHEAD, f"{RHEAD}:{kind}", at)
        rig.store.set_job_state(small.id, "done", "", at)
    [repo] = rig.service.overview()
    assert repo["jobs"][1].id == review.id
    assert repo["job_info"][1]["findings"]["critical"] == 1

async def test_report_text_prefers_base(tmp_path):
    rig = Rig(tmp_path)
    job = finished_job(rig, tmp_path, "done", REPORT, parse_report(REPORT, RHEAD).to_dict())
    base = tmp_path / "jobs" / job.id / "posting" / "report.base.md"
    base.parent.mkdir()
    edited = REPORT.replace("NPE on an empty list", "NPE on an empty cart")
    base.write_text(edited)
    d = rig.service.detail("acme/app", 1)
    assert (d["report_job"], d["report_text"]) == (job.id, edited)


# --- Address jobs ---

ADDR_CFG = dataclasses.replace(CFG, process=ProcessPartConfig(doc=DOC, address_doc="docs/threads.md"))

async def test_answered_threads_are_the_threads_of_the_landed_replies(tmp_path):
    rig = Rig(tmp_path)
    replies = [{"n": 1, "thread_id": "T1", "body": "x"}, {"n": 2, "thread_id": "T2", "body": "y"},
               {"n": 3, "review_id": 7, "body": "z"}]
    job = finished_job(rig, tmp_path, "posted", kind="address", replies=replies)
    post(rig, "p1", job, "posted", kind="replies", numbers=[1, 3],
         landed=[{"n": 1, "path": "", "line": None, "title": "", "where": "reply"},
                 {"n": 3, "path": "", "line": None, "title": "", "where": "comment"}])
    assert rig.service._answered_threads(job) == frozenset({"T1"})
    assert rig.service._answered_threads(rig.store.add_job("acme/app", 1, "address", A, f"{A}:", T0.isoformat())) \
        == frozenset()

async def test_poll_queues_an_address_job_on_the_operators_pr(tmp_path):
    mine = snap(spr(1, [Turn("octo", "answer_threads", ("T2", "T1"))], author="octo"))
    c = RepoContext("acme", "app", ADDR_CFG, FakeClone(tmp_path / "app"), FakeReadiness(mine),
                    FakeForge({1: det(1, author="octo", requested=())}))
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    rig.t = T0 + timedelta(minutes=31)
    await rig.service.poll(c)
    assert [(j.kind, j.key) for j in rig.store.jobs("acme/app")] == [("address", f"{A}:T1,T2")]
    await rig.service.poll(c)
    assert len(rig.store.jobs("acme/app")) == 1

async def test_address_again_supersedes_and_queues_with_the_instruction(tmp_path):
    turns = [Turn("octo", "answer_threads", ("T2",)), Turn("octo", "resolve_threads", ("T1",))]
    c = RepoContext("acme", "app", ADDR_CFG, FakeClone(tmp_path / "app"),
                    FakeReadiness(snap(spr(1, turns, author="octo"))), FakeForge({1: det(1, author="octo", requested=())}))
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)   # the board row
    now = T0.isoformat()
    done = rig.store.add_job("acme/app", 1, "address", A, f"{A}:T1", now)
    rig.store.set_job_state(done.id, "done", "", now)
    failed = rig.store.add_job("acme/app", 1, "address", A, f"{A}:T2", now)
    rig.store.set_job_state(failed.id, "failed", "boom", now)
    new = rig.service.address_again("acme/app", 1, "leave 2 as it is")
    assert (rig.store.job(done.id).state, rig.store.job(done.id).reason) == ("superseded", "new address")
    assert rig.store.job(failed.id).state == "failed"
    assert (new.kind, new.head_sha, new.key, new.state) == ("address", A, f"{A}:T1,T2", "queued")
    assert rig.store.run(new.id).request == {"instruction": "leave 2 as it is"}
    with pytest.raises(ValueError, match="already queued"):
        rig.service.address_again("acme/app", 1, "")
    with pytest.raises(LookupError):
        rig.service.address_again("acme/app", 99, "")

ADDRESS_REPLIES = [{"n": 1, "thread_id": "T1", "body": "Fixed in {fix_sha}: x.", "resolve": True, "fixed": True}]
ADDRESS_FIX = {"files": [{"path": "a.kt", "added": 1, "deleted": 1}], "protected": [], "bytes": 9}

async def test_detail_of_an_address_job(tmp_path):
    rig = Rig(tmp_path)
    job = finished_job(rig, tmp_path, "done", kind="address", replies=ADDRESS_REPLIES, fix=ADDRESS_FIX)
    (tmp_path / "jobs" / job.id / "fix.patch").write_text("diff --git a/a.kt b/a.kt\n")
    d = rig.service.detail("acme/app", 1)
    assert (d["replies_job"], d["replies"], d["reply_states"]) == (job.id, ADDRESS_REPLIES, {"1": "open"})
    assert (d["fix"], d["fix_patch"], d["pushed_sha"]) == (ADDRESS_FIX, "diff --git a/a.kt b/a.kt\n", None)
    post(rig, "p1", job, "posted", kind="push", sha="b" * 40)
    assert rig.service.detail("acme/app", 1)["pushed_sha"] == "b" * 40

async def test_detail_of_an_address_job_without_a_fix_and_of_a_newer_recheck(tmp_path):
    rig = Rig(tmp_path)
    job = finished_job(rig, tmp_path, "done", kind="address", replies=ADDRESS_REPLIES)
    d = rig.service.detail("acme/app", 1)
    assert (d["replies_job"], d["fix"], d["fix_patch"], d["pushed_sha"]) == (job.id, None, None, None)
    newer = finished_job(rig, tmp_path, "done", kind="recheck", replies=[{"n": 1, "thread_id": "T1", "body": "x"}],
                         at=T0 + timedelta(minutes=5))
    d = rig.service.detail("acme/app", 1)
    assert (d["replies_job"], d["fix"], d["fix_patch"], d["pushed_sha"]) == (newer.id, None, None, None)

async def test_overview_shows_an_address_job(tmp_path):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)   # the board row
    job = finished_job(rig, tmp_path, "done", kind="address", replies=ADDRESS_REPLIES, fix=ADDRESS_FIX)
    [repo] = rig.service.overview()
    assert repo["jobs"][1].id == job.id
    assert (repo["job_info"][1]["fix"], repo["job_info"][1]["findings"]) == (True, None)

async def test_address_again_needs_an_address_turn(tmp_path):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    with pytest.raises(LookupError, match="no address turn"):
        rig.service.address_again("acme/app", 1, "")
    assert rig.store.jobs("acme/app") == []


# --- The Reviews board: the newest review, the login, Fix now ---

REVIEW_INFO_KEYS = {"id", "state", "head", "started_at", "finished_at", "duration_s", "cost_usd",
                    "message_sent", "findings"}


async def test_overview_carries_me_project_and_the_newest_review(tmp_path):
    c = ctx(tmp_path, FakeReadiness(review_snap()), FakeForge({1: det(1, head=RHEAD)}))
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    review = finished_job(rig, tmp_path, "done", started_at=T0.isoformat(),
                          finished_at=(T0 + timedelta(seconds=3610)).isoformat(), cost_usd=28.93)
    rig.store.add_job("acme/app", 1, "recheck", RHEAD, f"{RHEAD}:T1", (T0 + timedelta(minutes=5)).isoformat())
    [repo] = rig.service.overview()
    assert (repo["me"], repo["project_id"]) == ("octo", "acme")
    info = repo["reviews"][1]
    assert set(info) == REVIEW_INFO_KEYS
    assert (info["id"], info["state"], info["head"], info["duration_s"], info["cost_usd"]) == (
        review.id, "done", RHEAD[:9], 3610, 28.93)
    assert repo["jobs"][1].kind == "recheck"   # the row's job is still the newest of any kind


async def test_overview_has_no_review_for_a_pr_without_one(tmp_path):
    c = ctx(tmp_path, *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    assert rig.service.overview()[0]["reviews"] == {}


def fix_row(**changes):
    row = BoardRow(number=1, title="Fix 1 ACME-1", url="u1", author="octo", roles=["author"], head_sha=A,
                   head_first_seen_at=T0.isoformat(), draft=False, changed_files=3,
                   my_turns=[{"action": "answer_threads", "threads": ["T1"]}], other_turns=[],
                   threads_truncated=False, ticket_key="ACME-1",
                   updated_at=T0.isoformat(), last_change=T0.isoformat())
    return dataclasses.replace(row, **changes)


@pytest.mark.parametrize("cfg, changes, why", [
    (ADDR_CFG, {}, ""),
    (ADDR_CFG, {"my_turns": [{"action": "resolve_threads", "threads": ["T1"]}]}, ""),
    (ADDR_CFG, {"my_turns": [{"action": "address_review", "threads": []}]}, ""),
    (CFG, {}, "no address_doc"),
    (ADDR_CFG, {"roles": ["reviewer"]}, "not your PR"),
    (ADDR_CFG, {"my_turns": [{"action": "request_review", "threads": []}]}, "no thread turn"),
])
def test_why_not_fixable(cfg, changes, why):
    assert _why_not_fixable(cfg, fix_row(**changes)) == why


@pytest.mark.parametrize("turns, why", [
    ([{"action": "address_review", "threads": []}], "no thread turn"),
    ([{"action": "address_review", "threads": []}, {"action": "answer_threads", "threads": ["T1"]}], ""),
    ([{"action": "answer_threads", "threads": ["T1"]}], ""),
])
def test_why_not_fixable_without_review_bodies(turns, why):
    """GitLab has no review bodies: a turn that names no thread leaves Fix now's job nothing to answer."""
    assert _why_not_fixable(ADDR_CFG, fix_row(my_turns=turns), review_bodies=False) == why


@pytest.mark.parametrize("forge_class, jobs, fixable", [(FakeForge, [("address", f"{A}:")], {1}),
                                                        (GitLabForge, [], set())])
async def test_requested_changes_alone_start_no_fix_on_gitlab(tmp_path, forge_class, jobs, fixable):
    """A reviewer's requested changes with no thread waiting on me: on GitHub the job answers the review body; on
    GitLab neither the poll nor Fix now starts one. The board keeps the turn."""
    mine = snap(spr(1, [Turn("octo", "address_review", reviewer="carol")], author="octo"))
    c = RepoContext("acme", "app", ADDR_CFG, FakeClone(tmp_path / "app"), FakeReadiness(mine),
                    forge_class({1: det(1, author="octo", requested=())}))
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    rig.t = T0 + timedelta(minutes=31)
    await rig.service.poll(c)
    assert [(j.kind, j.key) for j in rig.store.jobs("acme/app")] == jobs
    assert rig.store.board("acme/app")[1].my_actions == ["address_review"]
    assert rig.service.overview()[0]["fixable"] == fixable
    if not fixable:
        with pytest.raises(ValueError, match="^not fixable: no thread turn$"):
            rig.service.address_now("acme/app", 1)


def address_ctx(tmp_path, cfg):
    turns = [Turn("octo", "answer_threads", ("T2",)), Turn("octo", "resolve_threads", ("T1",))]
    return RepoContext("acme", "app", cfg, FakeClone(tmp_path / "app"),
                       FakeReadiness(snap(spr(1, turns, author="octo"))),
                       FakeForge({1: det(1, author="octo", requested=())}))


@pytest.mark.parametrize("cfg, fixable", [(ADDR_CFG, {1}), (CFG, set())])
async def test_overview_fixable_follows_the_rule(tmp_path, cfg, fixable):
    c = address_ctx(tmp_path, cfg)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    assert rig.service.overview()[0]["fixable"] == fixable


async def test_address_now_queues_without_an_instruction(tmp_path):
    c = address_ctx(tmp_path, ADDR_CFG)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    now = T0.isoformat()
    done = rig.store.add_job("acme/app", 1, "address", A, f"{A}:T1", now)
    rig.store.set_job_state(done.id, "done", "", now)
    failed = rig.store.add_job("acme/app", 1, "address", A, f"{A}:T2", now)
    rig.store.set_job_state(failed.id, "failed", "boom", now)
    new = rig.service.address_now("acme/app", 1)
    assert (rig.store.job(done.id).state, rig.store.job(done.id).reason) == ("superseded", "new address")
    assert rig.store.job(failed.id).state == "failed"
    assert (new.kind, new.head_sha, new.key, new.state) == ("address", A, f"{A}:T1,T2", "queued")
    assert rig.store.run(new.id) is None   # no instruction


async def test_address_now_refuses(tmp_path):
    c = address_ctx(tmp_path / "addr", ADDR_CFG)
    rig = Rig(tmp_path / "addr", c)
    await rig.service.poll(c)
    rig.service.address_now("acme/app", 1)
    with pytest.raises(ValueError, match="already queued"):
        rig.service.address_now("acme/app", 1)
    with pytest.raises(LookupError):
        rig.service.address_now("acme/app", 99)
    plain = address_ctx(tmp_path / "plain", CFG)
    rig = Rig(tmp_path / "plain", plain)
    await rig.service.poll(plain)
    with pytest.raises(ValueError, match="not fixable: no address_doc"):
        rig.service.address_now("acme/app", 1)
    assert rig.store.jobs("acme/app") == []


async def test_overview_carries_the_newest_address_job_whatever_job_is_newer(tmp_path):
    c = address_ctx(tmp_path, ADDR_CFG)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    now = T0.isoformat()
    fix = rig.store.add_job("acme/app", 1, "address", A, f"{A}:T1,T2", now)
    rig.store.set_job_state(fix.id, "done", "", now)
    rig.store.save_run(JobRun(fix.id, started_at=now, fix={"files": [], "protected": [], "bytes": 9}))
    rig.service.review_now("acme/app", 1)   # a self-review after the fix: the row's job is the review now
    [repo] = rig.service.overview()
    assert repo["jobs"][1].kind == "review"
    assert repo["fixes"][1] == {"id": fix.id, "kind": "address", "state": "done", "head": A[:9], "started_at": now,
                                "fix": True, "pushed": False, "posting": False, "protected": False,
                                "needs_anyway": False, "lint": None}
    post(rig, "p1", fix, "posted", kind="push")
    post(rig, "p2", fix, "posting", kind="replies")
    assert {k: rig.service.overview()[0]["fixes"][1][k] for k in ("pushed", "posting")} == {
        "pushed": True, "posting": True}


async def test_overview_says_whether_the_newest_fix_touches_protected_files(tmp_path):
    c = address_ctx(tmp_path, ADDR_CFG)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    now = T0.isoformat()
    fix = rig.store.add_job("acme/app", 1, "address", A, f"{A}:T1,T2", now)
    rig.store.set_job_state(fix.id, "done", "", now)
    rig.store.save_run(JobRun(fix.id, started_at=now, fix={"files": [], "protected": ["build.gradle"], "bytes": 9}))
    assert rig.service.overview()[0]["fixes"][1]["protected"] is True
    assert rig.service.overview()[0]["fixes"][1]["needs_anyway"] is True


@pytest.mark.parametrize("lint, needs_anyway", [
    ({"result": "failed", "reason": "the lint found problems", "lines": ["a.kt:1:1: too long"]}, True),
    ({"result": "not run", "reason": "the lint timed out", "lines": []}, False),
    ({"result": "passed"}, False),
], ids=["failed", "not-run", "passed"])
async def test_overview_carries_the_newest_fixs_lint(tmp_path, lint, needs_anyway):
    c = address_ctx(tmp_path, ADDR_CFG)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    now = T0.isoformat()
    fix = rig.store.add_job("acme/app", 1, "address", A, f"{A}:T1,T2", now)
    rig.store.set_job_state(fix.id, "done", "", now)
    rig.store.save_run(JobRun(fix.id, started_at=now, fix={"files": [], "protected": [], "bytes": 9, "lint": lint}))
    info = rig.service.overview()[0]["fixes"][1]
    assert (info["protected"], info["needs_anyway"], info["lint"]) == (False, needs_anyway, lint)


async def test_address_now_refuses_while_a_post_of_its_fix_is_under_way(tmp_path):
    c = address_ctx(tmp_path, ADDR_CFG)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    now = T0.isoformat()
    fix = rig.store.add_job("acme/app", 1, "address", A, f"{A}:T1,T2", now)
    rig.store.set_job_state(fix.id, "done", "", now)
    post(rig, "p1", fix, "posting", kind="replies")
    with pytest.raises(ValueError, match="a post is under way"):
        rig.service.address_now("acme/app", 1)
    assert rig.store.job(fix.id).state == "done"


async def test_address_now_refuses_a_repo_no_longer_configured(tmp_path):
    c = address_ctx(tmp_path, ADDR_CFG)
    await Rig(tmp_path, c).service.poll(c)   # its board stays in the store
    with pytest.raises(LookupError):
        Rig(tmp_path).service.address_now("acme/app", 1)


# --- Findings jobs: Fix findings… and "fix" ---

B = "b" * 40


def self_review(rig, *kinds, head=A, state="done", stamp=None):
    """A review job of PR 1 at `head` with a report of these item kinds (see test_reviewer_report._report_dict)."""
    stamp = stamp or T0.isoformat()
    job = rig.store.add_job("acme/app", 1, "review", head, f"{head}:now", stamp)
    rig.store.set_job_state(job.id, state, "", stamp)
    items = tuple(ReportItem(i, k, f"t{i}", "a.kt", i, "", f"b{i}") for i, k in enumerate(kinds, 1))
    rig.store.save_run(JobRun(job.id, report=Report("T", head, "", None, "COMMENT", "", items, (), "", "").to_dict()))
    return job


async def findings_rig(tmp_path, cfg=ADDR_CFG, **kw):
    """Rig with the operator's own PR 1 at head A on the board (address_ctx), polled once."""
    c = address_ctx(tmp_path, cfg)
    rig = Rig(tmp_path, c, **kw)
    await rig.service.poll(c)
    return rig


async def test_fix_findings_queues_a_findings_job(tmp_path):
    rig = await findings_rig(tmp_path)
    review = self_review(rig, "red", "question", "yellow")
    old = rig.store.add_job("acme/app", 1, "findings", A, f"{A}:{review.id}", T0.isoformat())
    rig.store.set_job_state(old.id, "done", "", T0.isoformat())
    failed = rig.store.add_job("acme/app", 1, "findings", A, f"{A}:{review.id}", T0.isoformat())
    rig.store.set_job_state(failed.id, "failed", "boom", T0.isoformat())
    address = rig.store.add_job("acme/app", 1, "address", A, f"{A}:T1,T2", T0.isoformat())
    rig.store.set_job_state(address.id, "done", "", T0.isoformat())
    job = rig.service.fix_findings("acme/app", 1, instruction="leave 3 as it is")
    assert (job.kind, job.head_sha, job.key, job.state) == ("findings", A, f"{A}:{review.id}", "queued")
    assert rig.store.run(job.id).request == {"review": review.id, "instruction": "leave 3 as it is"}
    assert (rig.store.job(old.id).state, rig.store.job(old.id).reason) == ("superseded", "new findings fix")
    assert rig.store.job(failed.id).state == "failed"
    assert rig.store.job(address.id).state == "done"      # the other fix kind is not superseded


async def test_fix_findings_without_an_instruction_and_with_the_reviews_id(tmp_path):
    rig = await findings_rig(tmp_path)
    review = self_review(rig, "orange", state="posted")
    job = rig.service.fix_findings("acme/app", 1, review_id=review.id)
    assert rig.store.run(job.id).request == {"review": review.id}


@pytest.mark.parametrize("setup, why", [
    ("no_address_doc", "no address_doc"),
    ("not_author", "not your PR"),
    ("no_review", "no finished self-review at this head"),
    ("review_running", "no finished self-review at this head"),
    ("review_failed", "no finished self-review at this head"),
    ("review_of_old_head", "no finished self-review at this head"),
    ("questions_only", "no confirmed findings"),
    ("no_report", "no confirmed findings"),
])
async def test_fix_findings_refuses_what_is_not_fixable(tmp_path, setup, why):
    rig = await findings_rig(tmp_path, CFG if setup == "no_address_doc" else ADDR_CFG)
    row = rig.store.board("acme/app")[1]
    changes = {"not_author": {"roles": ["reviewer"]}}.get(setup)
    if changes:
        rig.store.replace_board("acme/app", {1: dataclasses.replace(row, **changes)})
    if setup == "review_running":
        self_review(rig, "red", state="running")
    elif setup == "review_failed":
        self_review(rig, "red", state="failed")
    elif setup == "review_of_old_head":
        self_review(rig, "red", head=B)
    elif setup == "questions_only":
        self_review(rig, "question", "preexisting")
    elif setup == "no_report":
        review = rig.store.add_job("acme/app", 1, "review", A, f"{A}:now", T0.isoformat())
        rig.store.set_job_state(review.id, "done", "", T0.isoformat())
    elif setup != "no_review":
        self_review(rig, "red")
    with pytest.raises(ValueError, match=f"^not fixable: {why}$"):
        rig.service.fix_findings("acme/app", 1)
    assert [j.kind for j in rig.store.jobs("acme/app", 1) if j.kind == "findings"] == []
    assert (1 in rig.service.overview()[0]["findings_fixable"]) is False


async def test_fix_findings_refuses_a_review_that_is_not_the_newest(tmp_path):
    rig = await findings_rig(tmp_path)
    older = self_review(rig, "red", stamp=T0.isoformat())
    newer = self_review(rig, "red", stamp=(T0 + timedelta(minutes=1)).isoformat())
    with pytest.raises(ValueError, match="^not the newest self-review$"):
        rig.service.fix_findings("acme/app", 1, review_id=older.id)
    assert [j for j in rig.store.jobs("acme/app", 1) if j.kind == "findings"] == []
    assert rig.service.fix_findings("acme/app", 1, review_id=newer.id).key == f"{A}:{newer.id}"


async def test_one_fix_of_a_pr_at_a_time(tmp_path):
    rig = await findings_rig(tmp_path)
    self_review(rig, "red")
    address = rig.service.address_now("acme/app", 1)                    # an address job pending
    with pytest.raises(ValueError, match="^already queued$"):
        rig.service.fix_findings("acme/app", 1)
    rig.store.set_job_state(address.id, "failed", "boom", T0.isoformat())
    findings = rig.service.fix_findings("acme/app", 1)                 # a findings job pending
    for state in ("queued", "running", "deferred"):
        rig.store.set_job_state(findings.id, state, "", T0.isoformat())
        for call in (lambda: rig.service.address_now("acme/app", 1),
                     lambda: rig.service.address_again("acme/app", 1, "x"),
                     lambda: rig.service.fix_findings("acme/app", 1)):
            with pytest.raises(ValueError, match="^already queued$"):
                call()
    assert [j.state for j in rig.store.jobs("acme/app", 1) if j.kind in ("address", "findings")] == [
        "deferred", "failed"]


@pytest.mark.parametrize("kind", ["address", "findings"])
async def test_no_fix_is_queued_while_a_push_is_under_way(tmp_path, kind):
    rig = await findings_rig(tmp_path)
    review = self_review(rig, "red")
    fix = rig.store.add_job("acme/app", 1, kind, A, f"{A}:{review.id}", T0.isoformat())
    rig.store.set_job_state(fix.id, "done", "", T0.isoformat())
    post(rig, "p1", fix, "posting", kind="push")
    for call in (lambda: rig.service.fix_findings("acme/app", 1),
                 lambda: rig.service.address_now("acme/app", 1),
                 lambda: rig.service.address_again("acme/app", 1, "x")):
        with pytest.raises(ValueError, match="^a post is under way$"):
            call()
    assert rig.store.job(fix.id).state == "done"
    assert len(rig.store.jobs("acme/app", 1)) == 2


async def test_fix_findings_lookup_errors(tmp_path):
    rig = await findings_rig(tmp_path)
    self_review(rig, "red")
    with pytest.raises(LookupError):
        rig.service.fix_findings("acme/app", 999)
    with pytest.raises(LookupError):     # its board outlived its configuration
        Rig(tmp_path).service.fix_findings("acme/app", 1)


async def test_overview_shows_findings_fixable_and_the_newest_fix_of_either_kind(tmp_path):
    rig = await findings_rig(tmp_path)
    assert rig.service.overview()[0]["findings_fixable"] == set()
    self_review(rig, "red")
    [repo] = rig.service.overview()
    assert repo["findings_fixable"] == {1}
    address = rig.store.add_job("acme/app", 1, "address", A, f"{A}:T1,T2", T0.isoformat())
    rig.store.set_job_state(address.id, "failed", "boom", T0.isoformat())
    job = rig.service.fix_findings("acme/app", 1)
    [repo] = rig.service.overview()
    assert (repo["fixes"][1]["id"], repo["fixes"][1]["kind"]) == (job.id, "findings")
    assert repo["findings_fixable"] == {1}         # a pending fix is the button's state, not the rule's


VERDICTS = [{"n": 1, "verdict": "FIXED", "why": "null check added"}]
FINDINGS_FIX = {"files": [{"path": "b.kt", "added": 2, "deleted": 0}], "protected": [], "bytes": 12}


async def test_detail_of_a_findings_job(tmp_path):
    rig = Rig(tmp_path)
    address = finished_job(rig, tmp_path, "done", kind="address", replies=ADDRESS_REPLIES, fix=ADDRESS_FIX)
    (tmp_path / "jobs" / address.id / "fix.patch").write_text("diff --git a/a.kt b/a.kt\n")
    job = finished_job(rig, tmp_path, "done", kind="findings", verdicts=VERDICTS, fix=FINDINGS_FIX,
                       at=T0 + timedelta(minutes=5))
    (tmp_path / "jobs" / job.id / "fix.patch").write_text("diff --git a/b.kt b/b.kt\n")
    d = rig.service.detail("acme/app", 1)
    assert (d["verdicts_job"], d["verdicts"]) == (job.id, VERDICTS)
    assert (d["fix"], d["fix_patch"], d["pushed_sha"]) == (FINDINGS_FIX, "diff --git a/b.kt b/b.kt\n", None)
    assert d["replies_job"] == address.id                      # the threads' replies still show
    post(rig, "p1", job, "posted", kind="push", sha="c" * 40)
    assert rig.service.detail("acme/app", 1)["pushed_sha"] == "c" * 40


async def test_detail_names_whose_fix_and_which_review_the_verdicts_fix(tmp_path):
    """The panel shows a fix beside the job it belongs to, and verdicts under the report they fix."""
    rig = Rig(tmp_path)
    address = finished_job(rig, tmp_path, "done", kind="address", replies=ADDRESS_REPLIES, fix=ADDRESS_FIX)
    d = rig.service.detail("acme/app", 1)
    assert (d["fix_job"], d["verdicts_review"]) == (address.id, None)
    job = finished_job(rig, tmp_path, "done", kind="findings", verdicts=VERDICTS, fix=FINDINGS_FIX,
                       request={"review": "r1"}, at=T0 + timedelta(minutes=5))
    d = rig.service.detail("acme/app", 1)
    assert (d["fix_job"], d["verdicts_review"], d["replies_job"]) == (job.id, "r1", address.id)


async def test_detail_takes_the_fix_of_the_newer_kind(tmp_path):
    rig = Rig(tmp_path)
    job = finished_job(rig, tmp_path, "done", kind="findings", verdicts=VERDICTS, fix=FINDINGS_FIX)
    address = finished_job(rig, tmp_path, "done", kind="address", replies=ADDRESS_REPLIES, fix=ADDRESS_FIX,
                           at=T0 + timedelta(minutes=5))
    d = rig.service.detail("acme/app", 1)
    assert (d["verdicts_job"], d["verdicts"], d["fix"]) == (job.id, VERDICTS, ADDRESS_FIX)
    post(rig, "p1", address, "posted", kind="push", sha="d" * 40)
    assert rig.service.detail("acme/app", 1)["pushed_sha"] == "d" * 40


async def test_detail_without_a_findings_job(tmp_path):
    rig = Rig(tmp_path)
    finished_job(rig, tmp_path, "failed", kind="findings", verdicts=VERDICTS, fix=FINDINGS_FIX)
    d = rig.service.detail("acme/app", 1)
    assert (d["verdicts_job"], d["verdicts"], d["fix"]) == (None, [], None)


class MovesForge(FakeForge):
    """FakeForge with the board's GitHub moves: each call recorded, `fail` raised by the next write; the merge state
    is `state` (`state_fail` raised instead), each read's PR in `reads`."""
    def __init__(self, details, fail=None, methods=("merge", "squash", "rebase"), state=CLEAN, state_fail=None):
        super().__init__(details)
        self.calls, self.fail, self.methods = [], fail, list(methods)
        self.state, self.state_fail, self.reads = state, state_fail, []
    async def merge_state(self, n):
        self.reads.append(n)
        if self.state_fail:
            raise self.state_fail
        return self.state
    async def empty_commit(self, branch, head, message):
        await self._write("empty_commit", branch, head, message)
        self.state = dataclasses.replace(self.state, head_sha="c" * 40)  # GitHub's head is the new commit
        return "c" * 40
    async def _write(self, *call):
        self.calls.append(call)
        if self.fail:
            raise self.fail
    async def request_reviewers(self, n, logins): await self._write("request_reviewers", n, logins)
    async def mark_ready(self, n): await self._write("mark_ready", n)
    async def merge(self, n, head, method): await self._write("merge", n, head, method)
    async def merge_methods(self): return self.methods
    async def review_candidates(self, n, author):
        self.calls.append(("review_candidates", n, author))
        return [{"login": "rev1", "reason": "suggested by GitHub"}]


async def moves_rig(tmp_path, *turns, fail=None, failing=None, methods=("merge", "squash", "rebase"), state=CLEAN,
                    state_fail=None, forge_class=None):
    """My PR #1 on the board with my `turns` (a request_review turn by default)."""
    forge = (forge_class or MovesForge)({1: det(1, author="octo", requested=())}, fail=fail, methods=methods,
                                        state=state, state_fail=state_fail)
    c = ctx(tmp_path, FakeReadiness(snap(spr(1, turns or [Turn("octo", "request_review")], author="octo"))), forge)
    keys = failing if failing is not None else set()
    rig = Rig(tmp_path, c, failing=lambda key: key in keys)
    await rig.service.poll(c)
    rig.t = T0 + timedelta(seconds=30)
    return rig, c, forge


async def test_pr_move_requests_reviewers_and_polls_soon(tmp_path):
    rig, c, forge = await moves_rig(tmp_path)
    assert rig.service._seconds_to_due(c, rig.t) > 0  # polled: next due after the interval
    answer = await rig.service.pr_move("acme/app", 1, "request_review", reviewers=["rev1", "rev2"])
    assert answer == ("done", "Asked rev1, rev2 to review #1.")
    assert forge.calls == [("request_reviewers", 1, ["rev1", "rev2"])]
    assert rig.service._seconds_to_due(c, rig.t) == 0  # the board catches up at once


async def test_pr_move_ready_and_unknown_move(tmp_path):
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "finish_draft"))
    assert await rig.service.pr_move("acme/app", 1, "ready") == ("done", "#1 is ready for review.")
    assert forge.calls == [("mark_ready", 1)]
    with pytest.raises(ValueError):
        await rig.service.pr_move("acme/app", 1, "close")
    with pytest.raises(LookupError):
        await rig.service.pr_move("acme/app", 2, "ready")
    with pytest.raises(LookupError):
        await rig.service.pr_move("acme/other", 1, "ready")


async def test_pr_move_refuses_a_move_the_row_no_longer_names(tmp_path):
    rig, c, forge = await moves_rig(tmp_path)  # request_review only
    refused = ("refused", "The board no longer shows this move for #1: refresh it.")
    assert await rig.service.pr_move("acme/app", 1, "ready") == refused
    assert await rig.service.pr_move("acme/app", 1, "merge", method="merge", head=A[:9]) == refused
    assert forge.calls == [] and rig.service._seconds_to_due(c, rig.t) > 0


@pytest.mark.parametrize("reviewers, text", [
    ([], "Pick at least one reviewer."),
    (["bad login"], "Not a GitHub login: bad login"),
    (["-dash"], "Not a GitHub login: -dash"),
    ([f"r{i}" for i in range(11)], "At most 10 reviewers at once."),
    (["rev1", "octo"], "The PR's author cannot review it."),
    (["Octo"], "The PR's author cannot review it."),  # GitHub logins ignore case
    ("rev1", "Pick at least one reviewer."),
])
async def test_pr_move_refuses_bad_logins_and_the_author(tmp_path, reviewers, text):
    rig, _, forge = await moves_rig(tmp_path)
    assert await rig.service.pr_move("acme/app", 1, "request_review", reviewers=reviewers) == ("refused", text)
    assert forge.calls == []


async def test_pr_move_merge_checks_the_head_and_method(tmp_path):
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "merge"))
    moved = ("refused", "The PR's head moved since the board showed it: refresh it.")
    assert await rig.service.pr_move("acme/app", 1, "merge", method="merge", head="b" * 9) == moved
    assert await rig.service.pr_move("acme/app", 1, "merge", method="merge", head=A[:6]) == moved
    assert await rig.service.pr_move("acme/app", 1, "merge", method="fast", head=A[:9]) == (
        "refused", "Not a merge method: fast")
    assert forge.calls == []
    assert await rig.service.pr_move("acme/app", 1, "merge", method="squash", head=A[:9]) == (
        "done", "Merged #1 (squash).")
    assert forge.calls == [("merge", 1, A, "squash")]  # the row's full head: GitHub checks it again


@pytest.mark.parametrize("error, answer", [
    (ForgeError("GitHub 405"), ("failed", "GitHub refused the merge (GitHub 405): checks, reviews or conflicts block it.")),
    (ForgeError("GitHub 409"), ("failed", "The PR's head moved on GitHub: refresh the board.")),
    (ForgeError("GitHub 403"), ("failed", "GitHub refused it (GitHub 403).")),
    # It may have landed: not a failure, a check (Review Focus 3)
    (ForgeError("ReadTimeout", unavailable=True),
     ("unverified", "GitHub did not answer: check #1 on GitHub before trying again.")),
])
async def test_pr_move_merge_refused_or_unanswered(tmp_path, error, answer):
    # The merge state unread: a 405 keeps the generic text.
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "merge"), fail=error, state_fail=ForgeError("GitHub 502"))
    assert await rig.service.pr_move("acme/app", 1, "merge", method="merge", head=A[:9]) == answer


async def test_pr_move_request_refused_by_github(tmp_path):
    rig, _, _ = await moves_rig(tmp_path, fail=ForgeError("GitHub 422"))
    assert await rig.service.pr_move("acme/app", 1, "request_review", reviewers=["x"]) == (
        "failed", "GitHub refused it (GitHub 422).")


async def test_a_second_merge_is_answered_until_a_poll_shows_it(tmp_path):
    """The row names merge until the next poll: a second Merge… is answered here, not by GitHub's 405 (which
    would read as blocked right after "Merged")."""
    rig, c, forge = await moves_rig(tmp_path, Turn("octo", "merge"))
    assert (await rig.service.pr_move("acme/app", 1, "merge", method="merge", head=A[:9]))[0] == "done"
    assert await rig.service.pr_move("acme/app", 1, "merge", method="merge", head=A[:9]) == (
        "refused", "Already merged: the board shows it within a minute.")
    assert len(forge.calls) == 1
    rig.t += timedelta(seconds=5)
    await rig.service.poll(c)  # a poll after the merge: GitHub's answer is the board's again
    assert (await rig.service.pr_move("acme/app", 1, "merge", method="merge", head=A[:9]))[0] == "done"
    assert len(forge.calls) == 2


class HeldReadiness(FakeReadiness):
    """Its board() waits for `release`: a poll that runs while the test acts."""
    def __init__(self, snapshot):
        super().__init__(snapshot)
        self.entered, self.release = asyncio.Event(), asyncio.Event()
    async def board(self, clone_dir):
        self.entered.set()
        await self.release.wait()
        return await super().board(clone_dir)


async def test_poll_soon_during_a_poll_keeps_the_repo_due(tmp_path):
    """A move made while a poll runs: that poll's snapshot may predate it, so the repo stays due after it."""
    readiness = HeldReadiness(snap(spr(1, [Turn("octo", "merge")], author="octo")))
    c = ctx(tmp_path, readiness, MovesForge({1: det(1, author="octo", requested=())}))
    rig = Rig(tmp_path, c)
    readiness.release.set()
    rig.service.poll_soon("acme/app")  # before a poll: that poll shows the move
    await rig.service.poll(c)
    assert rig.service._seconds_to_due(c, rig.t) > 0
    readiness.release.clear()
    readiness.entered.clear()
    rig.t += timedelta(seconds=10)
    running = asyncio.create_task(rig.service.poll(c))
    await readiness.entered.wait()
    rig.t += timedelta(seconds=1)
    rig.service.poll_soon("acme/app")
    readiness.release.set()
    await running
    assert rig.service._seconds_to_due(c, rig.t) == 0


async def test_pr_move_refused_while_the_forge_credential_fails(tmp_path):
    failing = set()
    rig, _, forge = await moves_rig(tmp_path, failing=failing)
    failing.add("forge:acme/app")
    assert await rig.service.pr_move("acme/app", 1, "request_review", reviewers=["rev1"]) == (
        "refused", "The GitHub token of acme/app is failing (see the dashboard): nothing was done.")
    assert forge.calls == []


async def test_a_gitlab_repos_moves_name_gitlab_and_write_its_mr_with_a_bang(tmp_path):
    failing = set()
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "finish_draft"), failing=failing)
    forge.name = "GitLab"
    assert await rig.service.pr_move("acme/app", 1, "request_review", reviewers=["x"]) == (
        "refused", "The board no longer shows this move for !1: refresh it.")
    assert await rig.service.pr_move("acme/app", 1, "ready") == ("done", "!1 is ready for review.")
    forge.fail = ForgeError("GitLab 422")
    assert await rig.service.pr_move("acme/app", 1, "ready") == ("failed", "GitLab refused it (GitLab 422).")
    forge.fail = ForgeError("ReadTimeout", unavailable=True)
    assert await rig.service.pr_move("acme/app", 1, "ready") == (
        "unverified", "GitLab did not answer: check !1 on GitLab before trying again.")
    failing.add("forge:acme/app")
    assert await rig.service.pr_move("acme/app", 1, "ready") == (
        "refused", "The GitLab token of acme/app is failing (see the dashboard): nothing was done.")


async def test_a_gitlab_repos_merge_refusals_name_gitlab(tmp_path):
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "merge"), Turn("octo", "request_review"),
                                    fail=ForgeError("GitLab 405"), state=dataclasses.replace(CLEAN, status="DIRTY"))
    forge.name = "GitLab"
    assert await rig.service.pr_move("acme/app", 1, "merge", method="merge", head=A[:9]) == (
        "failed", "GitLab refused the merge: !1 has conflicts with develop.")
    forge.fail = ForgeError("GitLab 409")
    assert await rig.service.pr_move("acme/app", 1, "merge", method="merge", head=A[:9]) == (
        "failed", "The PR's head moved on GitLab: refresh the board.")
    assert await rig.service.pr_move("acme/app", 1, "request_review", reviewers=["bad login"]) == (
        "refused", "Not a GitLab login: bad login")


async def test_a_gitlab_repos_poll_lines_write_its_mr_with_a_bang(tmp_path):
    merge = snap(spr(2, [Turn("octo", "merge")], author="octo"))
    r, forge = FakeReadiness(snap(spr(2, [], author="octo"))), FakeForge({2: det(2, author="octo", requested=())})
    forge.name = "GitLab"
    c = ctx(tmp_path, r, forge)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    r.snapshot = merge
    await rig.service.poll(c)
    assert rig.lines == ["[acme/app] !2: your turn — merge · u2"]


async def test_review_candidates_and_merge_options(tmp_path):
    rig, _, forge = await moves_rig(tmp_path, methods=("squash", "rebase"))
    assert await rig.service.review_candidates("acme/app", 1) == [{"login": "rev1", "reason": "suggested by GitHub"}]
    assert forge.calls == [("review_candidates", 1, "octo")]  # the row's author
    assert await rig.service.merge_options("acme/app") == {"methods": ["squash", "rebase"], "default": "squash"}
    with pytest.raises(LookupError):
        await rig.service.review_candidates("acme/app", 2)
    with pytest.raises(LookupError):
        await rig.service.merge_options("acme/other")


async def test_a_refused_merge_says_what_blocks_it_and_polls_soon(tmp_path):
    running = dataclasses.replace(CLEAN, status="BLOCKED", checks=(Check("build", "pending", "queued"),))
    rig, c, forge = await moves_rig(tmp_path, Turn("octo", "merge"), fail=ForgeError("GitHub 405"), state=running)
    assert await rig.service.pr_move("acme/app", 1, "merge", method="merge", head=A[:9]) == (
        "failed", "GitHub refused the merge: checks still run on aaaaaaaaa: build (queued). Merge once they pass.")
    assert rig.service._seconds_to_due(c, rig.t) == 0  # the board catches up: Re-run CI shows if no check ran


async def test_a_poll_flags_my_blocked_merge_with_no_checks(tmp_path):
    rig, c, forge = await moves_rig(tmp_path, Turn("octo", "merge"), state=NO_CHECKS)
    assert rig.store.board("acme/app")[1].no_checks is True
    assert forge.reads == [1]
    forge.state = CLEAN
    rig.t += timedelta(minutes=10)
    await rig.service.poll(c)
    assert rig.store.board("acme/app")[1].no_checks is False


async def test_a_poll_reads_the_merge_state_of_merge_rows_only(tmp_path):
    rig, _, forge = await moves_rig(tmp_path, state=NO_CHECKS)  # a request_review turn
    assert forge.reads == [] and rig.store.board("acme/app")[1].no_checks is False


async def test_a_failed_merge_state_read_leaves_the_flag_false(tmp_path):
    rig, _, _ = await moves_rig(tmp_path, Turn("octo", "merge"), state=NO_CHECKS,
                                state_fail=ForgeError("GitHub 502", unavailable=True))
    assert rig.store.board("acme/app")[1].no_checks is False
    assert rig.state().status == "ok"


async def test_a_row_stored_before_no_checks_reads_false(tmp_path):
    rig, _, _ = await moves_rig(tmp_path, Turn("octo", "merge"), state=NO_CHECKS)
    data = json.loads(rig.store.board("acme/app")[1].to_json())
    del data["no_checks"]
    assert BoardRow.from_json(json.dumps(data)).no_checks is False


async def test_rerun_ci_pushes_an_empty_commit_and_polls_soon(tmp_path):
    rig, c, forge = await moves_rig(tmp_path, Turn("octo", "merge"), state=NO_CHECKS)
    assert await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]) == (
        "done", "Pushed an empty commit ccccccccc to #1: its checks start now; merge once they pass.")
    assert forge.calls == [("empty_commit", "feature/x", A, "ACME-1: re-run CI (no checks ran on aaaaaaaaa)")]
    assert forge.reads == [1, 1]  # the poll's, then the press's own: GitHub's state at the press
    assert rig.service._seconds_to_due(c, rig.t) == 0


async def test_a_second_rerun_ci_before_a_poll_is_refused(tmp_path):
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "merge"), state=NO_CHECKS)
    assert (await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]))[0] == "done"
    assert await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]) == (
        "refused", "The PR's head moved on GitHub: refresh the board.")
    assert len(forge.calls) == 1


async def test_rerun_ci_only_while_the_board_offers_it(tmp_path):
    refused = ("refused", "The board no longer shows this move for #1: refresh it.")
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "merge"))  # nothing blocks the merge
    assert await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]) == refused
    assert forge.calls == []


async def test_rerun_ci_needs_my_merge_turn(tmp_path):
    rig, _, forge = await moves_rig(tmp_path, state=NO_CHECKS)  # a request_review turn
    assert await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]) == (
        "refused", "The board no longer shows this move for #1: refresh it.")
    assert forge.calls == []


@pytest.mark.parametrize("head, live, text", [
    ("b" * 9, NO_CHECKS, "The PR's head moved since the board showed it: refresh it."),
    (A[:6], NO_CHECKS, "The PR's head moved since the board showed it: refresh it."),
    (A[:9], dataclasses.replace(NO_CHECKS, head_sha="b" * 40), "The PR's head moved on GitHub: refresh the board."),
    (A[:9], dataclasses.replace(NO_CHECKS, checks=(Check("build", "pending", "queued"),)),
     "Checks run on aaaaaaaaa now: nothing pushed. Refresh the board."),
    (A[:9], dataclasses.replace(NO_CHECKS, cross_repo=True), "#1's branch is in another repo: Cleave cannot push to it."),
    # Retargeted to a branch nothing protects since the poll: nothing to start.
    (A[:9], dataclasses.replace(NO_CHECKS, status="CLEAN"),
     "GitHub's merge state of #1 is CLEAN now: nothing pushed. Refresh the board."),
    (A[:9], dataclasses.replace(NO_CHECKS, review="REVIEW_REQUIRED"),
     "A review blocks the merge of #1, not its checks: nothing pushed."),
])
async def test_rerun_ci_refusals(tmp_path, head, live, text):
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "merge"), state=NO_CHECKS)
    forge.state = live
    assert await rig.service.pr_move("acme/app", 1, "rerun_ci", head=head) == ("refused", text)
    assert forge.calls == []


@pytest.mark.parametrize("error, answer", [
    (ForgeError("GitHub 422"), ("failed", "The PR's branch moved on GitHub: nothing pushed. Refresh the board.")),
    (ForgeError("branch moved"), ("failed", "The PR's branch moved on GitHub: nothing pushed. Refresh the board.")),
    (ForgeError("GitHub 403"), ("failed", "GitHub refused it (GitHub 403).")),
    (ForgeError("ReadTimeout", unavailable=True),
     ("unverified", "GitHub did not answer: check #1 on GitHub before trying again.")),
])
async def test_rerun_ci_refused_or_unanswered(tmp_path, error, answer):
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "merge"), state=NO_CHECKS)
    forge.fail = error
    assert await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]) == answer


async def test_rerun_ci_when_the_state_cannot_be_read(tmp_path):
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "merge"), state=NO_CHECKS)
    forge.state_fail = ForgeError("GitHub 502", unavailable=True)
    assert await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]) == (
        "failed", "Could not read #1 on GitHub (GitHub 502): nothing pushed.")
    assert forge.calls == []


async def test_re_run_ci_is_never_offered_on_a_head_cleave_pushed(tmp_path):
    """An empty commit whose checks still did not start: a second one would start nothing either."""
    rig, c, forge = await moves_rig(tmp_path, Turn("octo", "merge"), state=NO_CHECKS)
    assert (await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]))[0] == "done"
    forge.d[1] = det(1, head="c" * 40, author="octo", requested=())  # the PR's head is the empty commit
    rig.t += timedelta(minutes=10)
    await rig.service.poll(c)
    row = rig.store.board("acme/app")[1]
    assert (row.head_sha, row.no_checks) == ("c" * 40, False)


async def test_a_refused_merge_on_a_head_cleave_pushed_does_not_point_to_re_run_ci(tmp_path):
    rig, c, forge = await moves_rig(tmp_path, Turn("octo", "merge"), state=NO_CHECKS)
    assert (await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]))[0] == "done"
    forge.d[1] = det(1, head="c" * 40, author="octo", requested=())
    rig.t += timedelta(minutes=10)
    await rig.service.poll(c)
    forge.fail = ForgeError("GitHub 405")
    state, text = await rig.service.pr_move("acme/app", 1, "merge", method="merge", head="c" * 9)
    assert (state, text.endswith("push a commit to start them.")) == ("failed", True)


async def test_a_refused_merge_with_no_checks_points_to_re_run_ci(tmp_path):
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "merge"), state=NO_CHECKS, fail=ForgeError("GitHub 405"))
    state, text = await rig.service.pr_move("acme/app", 1, "merge", method="merge", head=A[:9])
    assert (state, text.endswith("Re-run CI on its card starts them.")) == ("failed", True)

class GitLabMovesForge(MovesForge):
    """MovesForge as a GitLab repo's: Re-run CI is its rerun_ci, and request_reviewers answers whom it asked again
    (the asked logins among the MR's `reviewers`, which GitLab removes and adds back) and `shown`: who GitLab shows
    after the request when that is not who was asked and who was there, else None."""
    name = "GitLab"
    def __init__(self, *args, shown=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.shown, self.reviewers = shown, set()
    async def rerun_ci(self, n, head):
        await self._write("rerun_ci", n, head)
        return "Retried the failed jobs of pipeline 31."
    async def request_reviewers(self, n, logins):
        await self._write("request_reviewers", n, logins)
        return ReviewersAsked(again=tuple(login for login in logins if login in self.reviewers),
                              shown=None if self.shown is None else tuple(self.shown))


# A GitLab MR's merge state: its head pipeline failed; and no pipeline ran on its head.
PIPELINE_FAILED = dataclasses.replace(CLEAN, status="BLOCKED", review="", checks=(Check("test", "failed", "failed"),),
                                      detail="ci_must_pass")
NO_PIPELINE = dataclasses.replace(PIPELINE_FAILED, checks=None)


async def test_gitlab_rerun_ci_offered_on_fix_checks(tmp_path):
    rig, c, forge = await moves_rig(tmp_path, Turn("octo", "fix_checks"), state=PIPELINE_FAILED,
                                    forge_class=GitLabMovesForge)
    assert rig.store.board("acme/app")[1].no_checks is True
    assert forge.reads == [1]
    assert await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]) == (
        "done", "Retried the failed jobs of pipeline 31.")
    assert forge.calls == [("rerun_ci", 1, A)]  # the row's full head: GitLab checks it again
    assert rig.service._seconds_to_due(c, rig.t) == 0


@pytest.mark.parametrize("turn, state, offered", [
    ("fix_checks", NO_PIPELINE, True),
    ("fix_checks", dataclasses.replace(PIPELINE_FAILED, checks=(Check("test", "passed", "success"),)), False),
    ("fix_checks", dataclasses.replace(NO_PIPELINE, head_sha="b" * 40), False),  # a newer head than the board's
    ("merge", NO_PIPELINE, False),  # GitHub's rule: a GitLab merge turn never offers it
])
async def test_gitlab_rerun_ci_needs_fix_checks_and_a_failed_or_missing_pipeline(tmp_path, turn, state, offered):
    rig, _, _ = await moves_rig(tmp_path, Turn("octo", turn), state=state, forge_class=GitLabMovesForge)
    assert rig.store.board("acme/app")[1].no_checks is offered
    assert (await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]))[0] == (
        "done" if offered else "refused")


async def test_github_rerun_ci_never_reads_a_fix_checks_turn(tmp_path):
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "fix_checks"), state=NO_CHECKS)
    assert forge.reads == [] and rig.store.board("acme/app")[1].no_checks is False


@pytest.mark.parametrize("head, error, answer", [
    ("b" * 9, None, ("refused", "The PR's head moved since the board showed it: refresh it.")),
    (A[:6], None, ("refused", "The PR's head moved since the board showed it: refresh it.")),
    (A[:9], ForgeError("head moved"), ("refused", "The PR's head moved on GitLab: refresh the board.")),
    (A[:9], ForgeError("pipeline not failed"),
     ("refused", "The pipeline of !1's head did not fail: nothing started. Refresh the board.")),
    (A[:9], ForgeError("GitLab 403"), ("failed", "GitLab refused it (GitLab 403).")),
    (A[:9], ForgeError("ReadTimeout", unavailable=True),
     ("unverified", "GitLab did not answer: check !1 on GitLab before trying again.")),
])
async def test_gitlab_rerun_ci_refused_or_unanswered(tmp_path, head, error, answer):
    rig, c, forge = await moves_rig(tmp_path, Turn("octo", "fix_checks"), state=PIPELINE_FAILED,
                                    forge_class=GitLabMovesForge, fail=error)
    assert await rig.service.pr_move("acme/app", 1, "rerun_ci", head=head) == answer
    assert forge.calls == ([("rerun_ci", 1, A)] if error else [])
    assert rig.service._seconds_to_due(c, rig.t) > 0


class SlowGitLabMovesForge(GitLabMovesForge):
    """GitLab answers Re-run CI only after another task ran: a second press can come meanwhile."""
    async def rerun_ci(self, n, head):
        await asyncio.sleep(0)
        return await super().rerun_ci(n, head)


async def test_gitlab_overlapping_rerun_ci_presses_send_one_request(tmp_path):
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "fix_checks"), state=PIPELINE_FAILED,
                                    forge_class=SlowGitLabMovesForge)
    answers = await asyncio.gather(*(rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]) for _ in range(2)))
    assert answers == [("done", "Retried the failed jobs of pipeline 31."),
                       ("refused", "Re-run CI of !1 is starting already: nothing more was sent.")]
    assert forge.calls == [("rerun_ci", 1, A)]


async def test_gitlab_rerun_ci_that_started_nothing_may_be_pressed_again(tmp_path):
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "fix_checks"), state=PIPELINE_FAILED,
                                    forge_class=SlowGitLabMovesForge, fail=ForgeError("GitLab 403"))
    assert (await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]))[0] == "failed"
    forge.fail = None
    assert (await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]))[0] == "done"
    assert forge.calls == [("rerun_ci", 1, A)] * 2


class HeldGitLabMovesForge(GitLabMovesForge):
    """Once `held` is armed, the second merge state a poll reads waits for `held` (`reading` set meanwhile)."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.held, self.reading, self.polled = None, asyncio.Event(), []
    async def merge_state(self, n):
        if self.held is not None:
            self.polled.append(n)
            if len(self.polled) == 2:
                self.reading.set()
                await self.held.wait()
        return await super().merge_state(n)


async def test_gitlab_poll_that_read_an_mr_before_its_rerun_ci_does_not_offer_it_again(tmp_path):
    # A poll reads MR A's pipeline (failed: Re-run CI applies), then waits on MR B's; Re-run CI of A starts its
    # pipeline meanwhile. The poll's read of A predates it: the board must not offer Re-run CI of A again.
    forge = HeldGitLabMovesForge({1: det(1, author="octo", requested=()), 2: det(2, author="octo", requested=())},
                                 state=PIPELINE_FAILED)
    turns = [Turn("octo", "fix_checks")]
    c = ctx(tmp_path, FakeReadiness(snap(spr(1, turns, author="octo"), spr(2, turns, author="octo"))), forge)
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    assert {n: row.no_checks for n, row in rig.store.board("acme/app").items()} == {1: True, 2: True}
    forge.held = asyncio.Event()
    poll = asyncio.ensure_future(rig.service.poll(c))
    await asyncio.wait_for(forge.reading.wait(), 5)
    first, second = forge.polled
    assert await rig.service.pr_move("acme/app", first, "rerun_ci", head=A[:9]) == (
        "done", "Retried the failed jobs of pipeline 31.")
    forge.held.set()
    await asyncio.wait_for(poll, 5)
    assert {n: row.no_checks for n, row in rig.store.board("acme/app").items()} == {first: False, second: True}
    assert await rig.service.pr_move("acme/app", first, "rerun_ci", head=A[:9]) == (
        "refused", f"The board no longer shows this move for !{first}: refresh it.")
    assert forge.calls == [("rerun_ci", first, A)]


async def test_gitlab_move_refused_when_token_failing(tmp_path):
    failing = set()
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "fix_checks"), state=PIPELINE_FAILED, failing=failing,
                                    forge_class=GitLabMovesForge)
    failing.add("forge:acme/app")
    assert await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]) == (
        "refused", "The GitLab token of acme/app is failing (see the dashboard): nothing was done.")
    assert forge.calls == []


@pytest.mark.parametrize("shown, text", [
    (None, "Asked rev1, first.last to review !1."),  # GitLab shows who was asked and who was there
    (["first.last"], "GitLab shows reviewers: first.last on !1 (asked rev1, first.last)."),  # one per MR: replaced
    ([], "GitLab shows reviewers: none on !1 (asked rev1, first.last)."),
])
async def test_gitlab_request_review_reports_readback(tmp_path, shown, text):
    rig, c, forge = await moves_rig(tmp_path, forge_class=GitLabMovesForge)
    forge.shown = shown
    assert await rig.service.pr_move("acme/app", 1, "request_review", reviewers=["rev1", "first.last"]) == (
        "done", text)
    assert forge.calls == [("request_reviewers", 1, ["rev1", "first.last"])]
    assert rig.service._seconds_to_due(c, rig.t) == 0


@pytest.mark.parametrize("reviewers, text", [
    (["rev1"], "Asked rev1 again on !1 (GitLab: removed and re-added as reviewer)."),
    (["rev1", "rev2"], "Asked rev1, rev2 again on !1 (GitLab: removed and re-added as reviewers)."),
    (["rev3", "rev1"], "Asked rev3 to review !1 and rev1 again (GitLab: removed and re-added as reviewer)."),
    (["rev3"], "Asked rev3 to review !1."),
])
async def test_gitlab_rerequest_says_the_reviewer_was_removed_and_added_back(tmp_path, reviewers, text):
    """Re-request asks the reviewers who asked for changes (the row's request_review turns name them) again, which
    GitLab does by removing and adding them back: the answer says so."""
    turns = [Turn("octo", "request_review", (), "rev1"), Turn("octo", "request_review", (), "rev2")]
    rig, _, forge = await moves_rig(tmp_path, *turns, forge_class=GitLabMovesForge)
    forge.reviewers = {"rev1", "rev2"}
    assert await rig.service.pr_move("acme/app", 1, "request_review", reviewers=reviewers) == ("done", text)
    assert forge.calls == [("request_reviewers", 1, reviewers)]


async def test_gitlab_request_review_says_again_as_gitlab_did_it(tmp_path):
    """Whom GitLab asked again is whom it removed and added back: the asked logins among the MR's reviewers, not
    the row's re-request turns."""
    rig, _, forge = await moves_rig(tmp_path, forge_class=GitLabMovesForge)  # no re-request turn
    forge.reviewers = {"rev1"}
    assert await rig.service.pr_move("acme/app", 1, "request_review", reviewers=["rev1"]) == (
        "done", "Asked rev1 again on !1 (GitLab: removed and re-added as reviewer).")
    rig, _, forge = await moves_rig(tmp_path / "2", Turn("octo", "request_review", (), "rev1"),
                                    forge_class=GitLabMovesForge)  # rev1 asked for changes, is no reviewer now
    assert await rig.service.pr_move("acme/app", 1, "request_review", reviewers=["rev1"]) == (
        "done", "Asked rev1 to review !1.")


async def test_github_rerequest_text_unchanged(tmp_path):
    rig, _, _ = await moves_rig(tmp_path, Turn("octo", "request_review", (), "rev1"))
    assert await rig.service.pr_move("acme/app", 1, "request_review", reviewers=["rev1"]) == (
        "done", "Asked rev1 to review #1.")


async def test_a_gitlab_rerequest_refused_after_the_removal_names_who_was_removed(tmp_path):
    """The re-request removed the reviewer, then GitLab refused adding them back: said so, and the board catches up."""
    removed = ReviewersRemoved("GitLab 422", ["rev1"], status=422)
    rig, c, forge = await moves_rig(tmp_path, forge_class=GitLabMovesForge, fail=removed)
    assert await rig.service.pr_move("acme/app", 1, "request_review", reviewers=["rev1"]) == (
        "failed", "GitLab removed rev1 from !1's reviewers but refused adding them back (GitLab 422): add them on "
                  "GitLab.")
    assert forge.calls == [("request_reviewers", 1, ["rev1"])]
    assert rig.service._seconds_to_due(c, rig.t) == 0


async def test_a_second_gitlab_rerun_ci_before_a_poll_is_refused(tmp_path):
    """The first press started CI: the row no longer offers Re-run CI until a poll reads the pipeline again."""
    rig, c, forge = await moves_rig(tmp_path, Turn("octo", "fix_checks"), state=NO_PIPELINE,
                                    forge_class=GitLabMovesForge)
    assert (await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]))[0] == "done"
    assert await rig.service.pr_move("acme/app", 1, "rerun_ci", head=A[:9]) == (
        "refused", "The board no longer shows this move for !1: refresh it.")
    assert len(forge.calls) == 1
    forge.state = dataclasses.replace(NO_PIPELINE, checks=(Check("test", "pending", "running"),))
    rig.t += timedelta(minutes=10)
    await rig.service.poll(c)
    assert rig.store.board("acme/app")[1].no_checks is False


@pytest.mark.parametrize("login, gitlab, github", [
    ("first.last", "", "Not a GitHub login: first.last"),  # GitLab usernames take dots and underscores
    ("under_score", "", "Not a GitHub login: under_score"),
    ("-dash", "Not a GitLab login: -dash", "Not a GitHub login: -dash"),
    ("bad login", "Not a GitLab login: bad login", "Not a GitHub login: bad login"),
])
async def test_the_login_rule_is_the_forges(tmp_path, login, gitlab, github):
    rig, _, _ = await moves_rig(tmp_path, forge_class=GitLabMovesForge)
    assert await rig.service.pr_move("acme/app", 1, "request_review", reviewers=[login]) == (
        ("refused", gitlab) if gitlab else ("done", f"Asked {login} to review !1."))
    rig, _, _ = await moves_rig(tmp_path / "github")
    assert await rig.service.pr_move("acme/app", 1, "request_review", reviewers=[login]) == ("refused", github)


async def test_a_gitlab_merge_has_no_rebase(tmp_path):
    rig, _, forge = await moves_rig(tmp_path, Turn("octo", "merge"), methods=("merge", "squash"),
                                    forge_class=GitLabMovesForge)
    assert await rig.service.pr_move("acme/app", 1, "merge", method="rebase", head=A[:9]) == (
        "refused", "Not a merge method: rebase")
    assert forge.calls == []
    assert await rig.service.pr_move("acme/app", 1, "merge", method="squash", head=A[:9]) == (
        "done", "Merged !1 (squash).")
    assert forge.calls == [("merge", 1, A, "squash")]


async def test_a_refused_gitlab_merge_with_no_pipeline_points_to_re_run_ci(tmp_path):
    rig, _, _ = await moves_rig(tmp_path, Turn("octo", "merge"), state=NO_PIPELINE, fail=ForgeError("GitLab 405"),
                                forge_class=GitLabMovesForge)
    assert await rig.service.pr_move("acme/app", 1, "merge", method="merge", head=A[:9]) == (
        "failed", "GitLab refused the merge: no pipeline ran on aaaaaaaaa, and develop needs one to pass: Re-run CI "
                  "on its card starts one.")


async def test_a_refused_gitlab_merge_with_no_pipeline_it_does_not_wait_for_blames_no_pipeline(tmp_path):
    checking = dataclasses.replace(NO_PIPELINE, status="UNKNOWN", detail="checking")
    rig, _, _ = await moves_rig(tmp_path, Turn("octo", "merge"), state=checking, fail=ForgeError("GitLab 405"),
                                forge_class=GitLabMovesForge)
    assert await rig.service.pr_move("acme/app", 1, "merge", method="merge", head=A[:9]) == (
        "failed", "GitLab refused the merge: GitLab is still working out whether !1 can merge: try again in a minute.")


async def test_gitlab_merge_options(tmp_path):
    rig, _, _ = await moves_rig(tmp_path, methods=("squash",), forge_class=GitLabMovesForge)
    assert await rig.service.merge_options("acme/app") == {"methods": ["squash"], "default": "squash"}


async def test_poll_doc_file_never_doc_missing(tmp_path):
    process = ProcessPartConfig(doc="", doc_file="process.md")
    process.doc_path = str(tmp_path / "process.md")
    cfg = dataclasses.replace(CFG, process=process)
    c = RepoContext("acme", "app", cfg, FakeClone(tmp_path / "app", doc=False), *review_pr())
    rig = Rig(tmp_path, c)
    await rig.service.poll(c)
    assert rig.state().status == "ok" and rig.lines == []
