"""The skill runner: works the queued skill runs, each project's up to its parallelism.max_concurrent_tickets at
once and never two of one ticket, from the checkout's prepare through the session's turns to how each turn ended,
and sends every run's messages from its outbox. A change is committed by the session, checked, gated, pushed and
opened as a PR (the steps in publish.py); a dropped or released run's worktree is removed. A run parks where the
operator moves it on, is deferred over a usage limit or a failing login, and is interrupted by a restart. A manual
run's stop before code of a Cleave skill is held for its plan review (the step in review.py): a reader reads the
plan before the operator gets the stop. Every message it builds is in the language of the run's project
(language_of)."""
from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from config.schemas import ParallelismConfig, RepoConfig
from config.skill_forge import clone_target
from health.validators import host_git_identity, identity_missing
from integrations.base.notifier import Button
from integrations.base.tracker import TrackerInterface
from orchestrator.reviewer.service import _where, utcnow
from orchestrator.skillflow.actions import SkillActions
from orchestrator.skillflow.base_rules import BaseNotOnForge, BaseRefused, choose_base, mr_link, refusal
from orchestrator.skillflow.build_slot import SLOTTED_BASH_TIMEOUTS, BuildSlotServer, build_tools, hook_command
from orchestrator.skillflow.chat import SendError, SkillChat
from orchestrator.skillflow.checkout import CheckoutError, SkillCheckout
from orchestrator.skillflow.gates import gate_commands
from orchestrator.skillflow.messages import (
    WROTE_CODE,
    base_line,
    cleave_stop_message,
    deferred_line,
    failed_line,
    interrupted_message,
    no_change_message,
    result_note,
    review_already,
    review_held_stop,
    review_none,
    run_buttons,
    stop_condition,
    stop_message,
    stopped_with_change,
    waiting_message,
    worktree_left_line,
    wrote_code_message,
)
from orchestrator.skillflow.models import ENDED_STATES, PARKED_STATES, SkillRun
from orchestrator.skillflow.planreview import is_plan_stop, plan_hash
from orchestrator.skillflow.plugin import PLUGIN_SOURCE, assemble, plugin_dir
from orchestrator.skillflow.prompts import CONTINUE, CUT_PREFIX, HostFacts, first_prompt, resume_prompt
from orchestrator.skillflow.publish import PublishSteps
from orchestrator.skillflow.review import ReviewSteps
from orchestrator.skillflow.session import MissingBuildVariable, TurnOutcome, run_turn, skill_env
from orchestrator.skillflow.status import read_turn_end
from orchestrator.skillflow.steps import Deferred, Stop, fill, session_failed
from orchestrator.skillflow.store import SkillStore
from orchestrator.switches import scope_of
from orchestrator.tg_i18n import ENGLISH, telegram_language

logger = logging.getLogger(__name__)

LOGIN_BACKOFF = timedelta(minutes=15)
QUOTA_RETRY = timedelta(hours=1)    # when the CLI gives no reset time, or one already past
# The third deferral in a row stops the run: session output that fakes a usage limit or a login failure cannot loop.
MAX_DEFERRALS = 3
WORKING = ("running", "gates")      # no reply takes a run in these states: the runner alone saves it
_DEFERRED_TOO_OFTEN = f"deferred {MAX_DEFERRALS} times (usage limit or claude login)"
_INTERRUPTED = "daemon restarted"
# A run's base, as the base rules chose it, and the sha of origin/<base> at its prepare.
_BASE_FACTS = ("base_branch", "base_reason", "branch_name", "base_sha")


@dataclass(frozen=True)
class SkillRepo:
    project_id: str
    repo_id: str          # the key of project.repos
    cfg: RepoConfig
    checkout: SkillCheckout
    vcs: Any              # the repo's GitHubAdapter
    reviewed: bool = False  # reviewer mode is on for the repo

    @property
    def scope(self) -> str:
        return scope_of(self.project_id, self.repo_id)


class SkillRunner(PublishSteps, ReviewSteps):
    """Works each skill run as a task of its own (a job), up to limit_of(project) jobs of a project at once and
    one of a ticket (the ticket's worktree is shared by its runs). A reply handler shares the store: the runner
    takes a run only with a claim, saves it freely while it is running or in its gates (no reply takes it there),
    and saves it for the last time when it moves it on; from then on a reply may have it. The build slot is held
    while the gates run and while a session's build runs (build_slot); where the sessions' builds cannot take it
    themselves, while a whole turn runs."""

    def __init__(
        self,
        repos: list[SkillRepo],
        store: SkillStore,
        chat: SkillChat,
        llm,
        *,
        slot: asyncio.Semaphore,
        switches,
        credential_failing: Callable[[str], bool],
        get_mode: Callable[[], str],
        runs_dir: Path,
        secret_paths: list[Path],
        event_bus=None,
        now: Callable[[], datetime] = utcnow,
        environ: Mapping[str, str] = os.environ,
        idle_seconds: float = 30.0,
        language_of: Callable[[str], str] = lambda scope: ENGLISH,
        tracker_for: Callable[[str], TrackerInterface | None] = lambda project_id: None,
        plugin_source: Path = PLUGIN_SOURCE,
        limit_of: Callable[[str], int] = lambda project_id: ParallelismConfig().max_concurrent_tickets,
        build_slot: BuildSlotServer | None = None,
    ) -> None:
        self._repos = {repo.scope: repo for repo in repos}
        self._store = store
        self._chat = chat
        self._llm = llm
        self._slot = slot
        self._switches = switches
        self._credential_failing = credential_failing
        self._get_mode = get_mode
        self._runs_dir = runs_dir
        self._secret_paths = secret_paths
        self._event_bus = event_bus
        self._now = now
        self._environ = environ
        self._idle = idle_seconds
        self._language_of = language_of  # (scope): the Telegram language of the run's project
        self._tracker_for = tracker_for  # (project_id): the project's tracker, None when it has none
        self._plugin_source = plugin_source  # what a run of a Cleave skill gets its own copy of
        self._limit_of = limit_of        # (project_id): how many of the project's runs may work at once
        self._build_slot = build_slot    # what serves `slot` to the sessions' builds, started and closed by main
        self._woken = asyncio.Event()
        self._actions: SkillActions | None = None  # what a message's buttons offer: set_actions
        # The jobs at work, by run id: each its task and the run as it was taken.
        self._jobs: dict[str, tuple[asyncio.Task, SkillRun]] = {}
        # The jobs whose run has its session (taken with it, or preparing it): its session may read and run git in
        # the skill checkout, so another run's prepare does not move it.
        self._in_checkout: set[str] = set()
        # Runs whose job raised before it took them, and when they may be tried again: one idle wait on, not at
        # once. next_run drops an entry once its time is past, whatever became of its run.
        self._held: dict[str, datetime] = {}
        # The end of the current usage-limit or login wait: no run starts before it.
        self._wait_until: datetime | None = None
        # The runs whose job took them from deferred and that have ended no turn ok since: the operator already
        # knows of their wait.
        self._from_deferred: set[str] = set()

    def wake(self) -> None:
        self._woken.set()

    async def start(self) -> None:
        """recover() once, at start-up; the loop sends what it queued. Never raises."""
        try:
            self.recover()
        except Exception as e:
            logger.warning("Skill runs not recovered: %s", _where(e))

    async def loop(self, stop: asyncio.Event) -> None:
        """The outboxes of the runs no job works, then a job for each run next_run gives, then the dropped runs'
        worktrees; then it waits for wake() (a job that ends wakes it too), idle_seconds or `stop`. Once `stop` is
        set it starts no job and waits for the jobs at work to end; cancelled, it cancels them (recover()
        interrupts their runs at the next start). Never raises (cancellation aside)."""
        try:
            while not stop.is_set():
                self._woken.clear()  # before the read: a run queued from here on wakes the wait below
                try:
                    await self.flush_outbox()
                    if stop.is_set():  # a restart's stop, set while the outbox went out: no run is taken to be cut
                        break
                    self._start_jobs()
                    await self.sweep_dropped()
                except Exception as e:
                    logger.warning("Skill-run cycle failed: %s", _where(e))
                await self._idle_wait(stop)
            if self._jobs:
                await asyncio.wait([job for job, _ in self._jobs.values()])
        finally:
            jobs = [job for job, _ in self._jobs.values()]
            for job in jobs:
                job.cancel()
            if jobs:
                await asyncio.wait(jobs)

    def _start_jobs(self) -> None:
        """A job for each run next_run gives, until it gives none."""
        while (run := self.next_run()) is not None:
            job = asyncio.ensure_future(self.run_job(run))
            self._jobs[run.id] = (job, run)
            job.add_done_callback(lambda done, run_id=run.id: self._job_done(run_id, done))

    def _job_done(self, run_id: str, job: asyncio.Task) -> None:
        self._jobs.pop(run_id, None)
        self._in_checkout.discard(run_id)
        self._from_deferred.discard(run_id)
        if not job.cancelled() and (e := job.exception()) is not None:
            # run_job fails what it took: only a raise before the take (the claim's save) gets here.
            logger.warning("Skill run %s not taken: %s", run_id, _where(e))
            self._held[run_id] = self._now() + timedelta(seconds=self._idle)
        self.wake()  # its place is free: the loop takes the next run

    async def _idle_wait(self, stop: asyncio.Event) -> None:
        waits = [asyncio.ensure_future(stop.wait()), asyncio.ensure_future(self._woken.wait())]
        try:
            await asyncio.wait(waits, timeout=self._idle, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for wait in waits:
                wait.cancel()

    def recover(self) -> None:
        """A run still running or in its gates at start-up was interrupted: it parks, Approve continuing it at the
        same step. A run that cannot be moved holds back only itself."""
        stamp = self._stamp()
        for run in self._store.in_states(WORKING):
            try:
                with telegram_language(self._language_of(run.scope)):
                    message = {"text": interrupted_message(run), "buttons": True}
                    moved = self._store.claim(run.id, (run.state,), stamp, "interrupted", reason=_INTERRUPTED,
                                              retry_at="", outbox=[*run.outbox, message])
                    if moved is not None:
                        self._emit(moved)
            except Exception as e:  # a field of a wrong shape
                logger.warning("Skill run %s not recovered: %s", run.id, type(e).__name__)

    def next_run(self) -> SkillRun | None:
        """The oldest run that is queued, or deferred and due, no job works, whose repo is configured, has tickets
        running and its forge credential not failing, of a ticket no job works and of a project with fewer jobs
        than its limit; None while the claude login fails or a usage-limit or login wait is on."""
        now = self._now()
        self._held = {run_id: until for run_id, until in self._held.items() if now < until}
        if self._credential_failing("claude_login"):
            return None
        if self._wait_until is not None and now < self._wait_until:
            return None
        for run in self._store.in_states(("queued", "deferred")):
            try:
                if self._runnable(run, now):
                    return run
            except Exception as e:  # a field of a wrong shape holds back only its own run
                logger.warning("Skill run %s not read for running: %s", run.id, type(e).__name__)
        return None

    def _runnable(self, run: SkillRun, now: datetime) -> bool:
        if run.id in self._jobs or run.id in self._held:
            return False
        if run.state == "deferred" and datetime.fromisoformat(run.retry_at) > now:
            return False
        repo = self._repos.get(run.scope)
        if repo is None:
            return False
        working = [taken for _, taken in self._jobs.values()]
        if any((taken.scope, taken.ticket_id) == (run.scope, run.ticket_id) for taken in working):
            return False
        in_project = sum(1 for taken in working if self._project_of(taken) == repo.project_id)
        return (in_project < self._limit_of(repo.project_id)
                and self._switches.is_running("tickets", repo.project_id, repo.repo_id)
                and not self._credential_failing(f"forge:{run.scope}"))

    def _project_of(self, run: SkillRun) -> str | None:
        repo = self._repos.get(run.scope)
        return repo.project_id if repo else None

    async def run_job(self, run: SkillRun) -> None:
        """Take the run and work it from its phase until it parks or ends. It never stays running: anything
        unexpected fails it (cancellation aside: recover() interrupts it then)."""
        with telegram_language(self._language_of(run.scope)):
            repo = self._repos[run.scope]
            # Only the runner moves a run into or out of deferred, so the state next_run read is the one it is taken
            # from (or the claim finds it dropped).
            if run.state == "deferred":
                self._from_deferred.add(run.id)
            else:
                self._from_deferred.discard(run.id)
            taken = self._store.claim(run.id, ("queued", "deferred"), self._stamp(), "running", reason="", retry_at="")
            if taken is None:  # a reply or a drop has it
                return
            if taken.session_id:
                self._in_checkout.add(taken.id)
            self._emit(taken)
            try:
                await self._job(repo, taken)
            except Deferred:
                pass
            except Exception as e:
                logger.warning("Skill run %s (%s %s): %s", taken.id, taken.scope, taken.ticket_id, _where(e))
                await self._fail(taken, f"internal error: {type(e).__name__}")

    async def _job(self, repo: SkillRepo, run: SkillRun) -> None:
        """The run from its phase on. Cleave's own stop parks here, inside run_job's try: a save that raises while
        parking leaves the run to _fail, not running."""
        try:
            if run.phase == "work":
                await self._work(repo, run)
            elif run.phase == "review":
                await self._review(repo, run)
            else:
                await self._publish(repo, run)
        except Stop as e:
            detail = e.detail
            await self._park(run, "stopped", str(e), lambda r: cleave_stop_message(r, detail), buttons=True)

    async def flush_outbox(self, run_id: str | None = None) -> None:
        """Send the outboxes in order, each entry dropped from the store once it is out; a failed send leaves that
        run's rest for the next call. With `run_id`, that run's only: its job's call, the one caller for its run
        while it works (another would drop entries the job's run object still holds, and its next save would bring
        them back). Without, every run no job works: the loop's call. Two flushes of one run at once would both
        send an entry before either dropped it."""
        for listed in self._store.unsent_runs():
            if (listed.id != run_id) if run_id is not None else (listed.id in self._jobs):
                continue
            # As stored now, not as listed: a job that ended while earlier runs' messages went out may have sent
            # what the list holds.
            run = self._store.run(listed.id) if run_id is None else listed
            if run is None or not run.unsent:
                continue
            try:
                # The buttons are built here, for whichever run's outbox this is: in that run's language.
                with telegram_language(self._language_of(run.scope)):
                    await self._send_outbox(run)
            except Exception as e:  # an outbox of a wrong shape holds back only its own run
                logger.warning("Skill run %s: outbox not sent: %s", run.id, type(e).__name__)

    async def _send_outbox(self, run: SkillRun) -> None:
        for n, entry in enumerate(run.outbox):
            buttons = self._buttons(run, run.outbox[n + 1:]) if entry["buttons"] else None
            # The parts of this entry an earlier flush got out before a later part failed: not sent again.
            earlier = entry.get("ids", [])
            text = entry["text"]
            if not earlier:
                # Translated once, before its first part goes out, and kept with the run: a send again sends the
                # same parts.
                translated = await self._chat.localize(text)
                if translated != text:
                    self._store.keep_translation(run.id, text, translated, self._stamp())
                    text = translated
            try:
                ids = [*earlier, *await self._chat.send(run, text, buttons, skip=len(earlier))]
            except SendError as e:
                logger.warning("Skill run %s: message not sent: %s", run.id, e)
                if e.ids:   # on the stored row: the runner saves no run object here
                    self._store.mark_parts(run.id, e.ids, self._stamp())
                return
            # An approval counts only on the message that asked for it, on any of its parts.
            asked = ids if buttons and ids else None
            shown = text if entry.get("card", True) else None
            self._store.drop_sent(run.id, 1, self._stamp(), ask_message_ids=asked, shown=shown)
            if entry.get("live", True):
                await self._chat.adopt(run, ids, text, buttons)

    def set_actions(self, actions: SkillActions) -> None:
        """The rules of a run's actions, which its message's buttons offer: built after the runner (main)."""
        self._actions = actions

    def _buttons(self, run: SkillRun, rest: list[dict]) -> list[Button] | None:
        """The buttons of the run's message that asks, as the run is once that message is out: `rest` still to go,
        and the message the one that asked (its ids are not known yet). Without the actions, Approve and Drop on a
        parked run."""
        return run_buttons(run, *self._offered(run, rest)) or None

    def _offered(self, run: SkillRun, rest: list[dict]) -> tuple[tuple[str, ...], list[str]]:
        """What a message of the run that asks offers, and Move's targets, as the run is once that message is out
        (see _buttons)."""
        if self._actions is None:
            return ("approve", "drop") if run.state in PARKED_STATES else (), []
        sent = replace(run, outbox=rest, ask_message_ids=[0])
        return self._actions.offers(sent), self._actions.targets(sent)

    async def sweep_dropped(self) -> None:
        """Remove the worktree of each dropped run, and of each released open PR, not cleaned yet,
        once; a worktree git refuses to remove is left as it is and the operator told. It runs in the runner's own
        task, as all of Cleave's git in the checkout does; a run that cannot be handled holds back only itself."""
        for run in self._store.in_states(("dropped", "pr_open")):
            if run.cleaned or not (run.state == "dropped" or run.released):
                continue
            try:
                await self._clean(run)
            except Exception as e:
                logger.warning("Skill run %s: worktree not cleaned: %s", run.id, type(e).__name__)

    async def _clean(self, run: SkillRun) -> None:
        with telegram_language(self._language_of(run.scope)):
            repo = self._repos.get(run.scope)
            if repo is None:  # its repo runs no skill flow on this daemon now
                return
            changes: dict[str, Any] = {"cleaned": True}
            # The worktree is the ticket's, not the run's: another run of the ticket that has not ended works in it.
            if not any(other.id != run.id and other.state not in ENDED_STATES
                       for other in self._store.runs_for_ticket(run.scope, run.ticket_id)):
                worktree = self._worktree(repo, run)
                if why := await repo.checkout.remove_worktree(worktree):
                    # The outbox as it is after the removal's await: an entry sent meanwhile must not come back.
                    outbox = self._store.run(run.id).outbox
                    # No live message: it would delete the run's last one, a PR's with its link.
                    line = worktree_left_line(run, worktree, why)
                    changes["outbox"] = [*outbox, {"text": line, "buttons": False, "live": False, "card": False}]
            # A dropped run and a released open PR are final for the replies: this claim can take it from no one.
            self._store.claim(run.id, (run.state,), self._stamp(), run.state, **changes)

    async def _work(self, repo: SkillRepo, run: SkillRun) -> None:
        """The work phase: a run without a session is prepared, one with a session has its base checked; then a turn,
        and what its end means."""
        if not run.session_id:
            await self._prepare(repo, run)
        else:
            await self._check_base(repo, run)
        cold_if_failed = run.cut and not run.session_started
        prompt, resume = self._prompt(repo, run)
        outcome = await self._turn(repo, run, prompt, resume)
        if outcome.kind == "failed" and cold_if_failed and outcome.no_session:
            run.session_id = str(uuid4())
            outcome = await self._turn(repo, run, self._first_prompt(repo, run), resume=False)
        if outcome.kind == "failed":
            raise session_failed(repo.checkout, outcome)
        await self._read_turn(repo, run, outcome.text)

    async def _prepare(self, repo: SkillRepo, run: SkillRun) -> None:
        """Move the checkout to the base, check it and the build's variables, copy the ticket in, give a run of a
        Cleave skill its own copy of the plugin and read the host facts; then give the run its session. A failure
        stops the run with none of it kept but the base: Approve prepares again. While another run of the repo is
        at work its session reads and runs git in the checkout: the base is fetched, the checkout not moved (the
        ticket's worktree starts from origin/<base> all the same). The checkout moves to the default branch only,
        whatever the run's base: that is the worktree's. In a repo with base rules a run without a base has one
        chosen from the branches the fetch brought, and the operator is told which and why. A base kept from an
        earlier prepare that Cleave would not choose now (gone from the forge, or no plain branch name) is chosen
        again; in a repo without base rules now, the run goes back to the default branch. A run whose base is not
        the default branch keeps the sha of origin/<base> as fetched: the commit check wants the change built on
        it."""
        checkout, flow, key = repo.checkout, repo.cfg.skill_flow, run.ticket_id
        busy = any(self._jobs[run_id][1].scope == run.scope
                   for run_id in self._in_checkout if run_id != run.id and run_id in self._jobs)
        # Reserved before the first await: a run prepared meanwhile must not move the checkout under this run's
        # session, which starts once this prepare and the host facts are done.
        self._in_checkout.add(run.id)
        try:
            await checkout.prepare(move=not busy)
            stale = await self._stale_base(repo, run)
            kept = {name: value for name, value in run.facts.items() if name not in _BASE_FACTS}
            if flow.base_rules and (stale or "base_branch" not in run.facts):
                # The stored base goes only once a choice stands: a failed one keeps it, and the next says why.
                facts = await self._choose_base(repo, run)
                run.facts = {**kept, **facts, "base_reason": stale + facts["base_reason"]}
                await self._say(run, base_line(run))
            elif stale:
                told = {"base_branch": checkout.base_branch, "base_reason": f"{stale}the repo has no base rules"}
                await self._say(run, base_line(replace(run, facts={**kept, **told})))
                run.facts = kept
            run.facts = {name: value for name, value in run.facts.items() if name != "base_sha"}
            if (base := self._base(repo, run)) != checkout.base_branch:
                run.facts = {**run.facts, "base_sha": await checkout.fetched_sha(base)}
            if missing := checkout.missing_files(flow.required_files):
                raise Stop(f"required file missing in the skill checkout: {', '.join(missing)}")
            await self._env(repo)
            checkout.write_ticket(self._runs_dir / run.id / "ticket", self._notes_rel(repo, run))
        except CheckoutError as e:
            raise Stop(str(e)) from None
        if (plugin := plugin_dir(self._runs_dir, run)) is not None:
            if not flow.environment_path:
                raise Stop(f"no environment_file in the repo's config for the skill {run.skill}")
            try:
                found = Path(flow.environment_path).is_file()
            except OSError as e:
                # is_file raises, rather than answering False, when a directory on the path cannot be searched.
                raise Stop(f"environment file not read: {flow.environment_file} ({type(e).__name__})") from None
            if not found:
                raise Stop(f"environment file not found: {flow.environment_file}")
            try:
                assemble(Path(flow.environment_path), plugin, source=self._plugin_source)
            except OSError as e:
                # The repo's file is there, but the copy failed: the plugin's own files, the run's directory, or the
                # file itself when it cannot be read. Which one is not told apart, so the reason names no file; the
                # class only, as its text holds paths.
                raise Stop(f"Cleave's skills not copied for the run: {type(e).__name__}") from None
        # Cleave's own staged branch and its PR are not someone else's work on the ticket, nor is the run's base
        # (feature/<KEY> carries the key).
        own = {run.facts.get("staged_branch", ""), self._base(repo, run)}
        try:
            branches = [name for name in await checkout.branches_with(key) if name not in own]
            prs = [f"#{number} {title} ({head})"
                   for number, title, head in await repo.vcs.open_prs_for_key(key) if head not in own]
        except Exception as e:
            # The class only: a git or forge error's text is not Cleave's.
            raise Stop(f"host facts not read: {type(e).__name__}") from None
        run.facts = {**run.facts, "other_branches": branches, "other_prs": prs}
        run.session_id, run.unattended, run.started_at = str(uuid4()), self._get_mode() == "auto", self._stamp()
        self._save(run)

    async def _choose_base(self, repo: SkillRepo, run: SkillRun) -> dict[str, str]:
        """The run's base facts by the repo's base rules: base_branch, base_reason, and branch_name when the rule
        fixes it. A tracker or forge error, a matched base not on the forge, or a base or branch name that is not a
        plain branch name, stops the run."""
        tracker = self._tracker_for(repo.project_id)
        if tracker is None:
            raise Stop("base branch not chosen: skill_flow.base_rules need the project's tracker")
        key, vcs, rules = run.ticket_id, repo.cfg.vcs, repo.cfg.skill_flow.base_rules
        try:
            ticket = await tracker.get_ticket(key)
            # Only mr_in_ticket reads the comments.
            comments = await tracker.get_comments(key) if any(rule.get("mr_in_ticket") for rule in rules) else []
            # The branches the ticket's runs worked on and pushed: an MR from one is Cleave's own.
            own = {name for other in self._store.runs_for_ticket(run.scope, key)
                   for name in (other.branch, other.push_branch) if name}
            base = await choose_base(
                rules, key=key, default=repo.checkout.base_branch, ticket=ticket, comments=comments,
                on_forge=repo.checkout.on_forge, open_mr_branch=repo.vcs.open_pr_source_branch,
                link=mr_link(clone_target(vcs, repo.cfg.git)[0], vcs.provider), own_branches=own)
        except BaseNotOnForge as e:
            raise Stop(f"base branch not found: {e}") from None
        except BaseRefused as e:
            raise Stop(f"base branch refused: {e}") from None
        except Exception as e:  # noqa: BLE001 - whatever the tracker or forge raises, as for the host facts
            # The class only: a tracker's or forge's text is not Cleave's.
            raise Stop(f"base branch not chosen: {type(e).__name__}") from None
        facts = {"base_branch": base.branch, "base_reason": base.reason}
        return {**facts, "branch_name": base.branch_name} if base.branch_name else facts

    async def _stale_base(self, repo: SkillRepo, run: SkillRun) -> str:
        """Why the run's stored base is not kept, as the start of the next base reason; "" when it is kept or there is
        none. A base or branch name Cleave would not choose now (stored before it checked them), or a base gone from
        the forge. A refused name is not repeated: the reason reaches the prompt, the PR and Telegram. Raises
        CheckoutError when the refs are not read."""
        stored, branch_name = run.facts.get("base_branch", ""), run.facts.get("branch_name", "")
        if stored and refusal(stored):
            return "the stored base is not a plain branch name; "
        if branch_name and refusal(branch_name):
            return "the stored branch name is not a plain branch name; "
        if branch_name and branch_name in (stored, repo.checkout.base_branch):
            return f"the stored branch name is {'its base' if branch_name == stored else 'the default branch'}; "
        if stored and not await repo.checkout.on_forge(stored):
            return f"{stored} is gone from the forge; "
        return ""

    def _refused_base(self, run: SkillRun) -> str:
        """The stop reason of a run whose stored base or branch name is not a plain branch name (stored before Cleave
        checked them), once it has its session: both reach the gate commands or the prompt. "" when there is none."""
        for name in (run.facts.get("base_branch", ""), run.facts.get("branch_name", "")):
            if name and (refused := refusal(name)):
                return f"base branch refused: {refused}"
        return ""

    async def _check_base(self, repo: SkillRepo, run: SkillRun) -> None:
        """Stop a run that has its session, before its next turn or reader, whose stored base or branch name is not a
        plain branch name, or whose base is gone from the forge: none of it reaches a prompt, and no paid turn runs
        only to stop after it. Raises Stop."""
        if refused := self._refused_base(run):
            raise Stop(refused)
        try:
            gone = await self._base_gone(repo, run)
        except CheckoutError as e:
            raise Stop(str(e)) from None
        if gone:
            raise Stop(gone)

    async def _base_gone(self, repo: SkillRepo, run: SkillRun) -> str:
        """Why a run with its session cannot go on: its base chosen by the rules is gone from the forge since (at the
        last fetch), and its change can no longer be read against it, nor opened into it; "" when it is there.
        Raises CheckoutError when the refs are not read."""
        base = run.facts.get("base_branch")
        if base and not await repo.checkout.on_forge(base):
            return f"base branch {base} is gone from the forge: Drop the run and take the ticket again"
        return ""

    def _base(self, repo: SkillRepo, run: SkillRun) -> str:
        """The run's base: chosen by the repo's base rules; a run of a repo without them, or stored before them, has
        the default branch."""
        return run.facts.get("base_branch") or repo.checkout.base_branch

    def _prompt(self, repo: SkillRepo, run: SkillRun) -> tuple[str, bool]:
        """The work turn's prompt, and whether it resumes the session."""
        if not run.session_started:
            if run.cut:
                # A cut first turn may or may not have made the session: _work starts cold if the CLI knows none.
                # The operator's reply to the cut turn goes with it; the bare CONTINUE would drop it.
                return (CUT_PREFIX + resume_prompt(run.pending, run.approved) if run.pending else CONTINUE), True
            return self._first_prompt(repo, run), False
        prompt = resume_prompt(run.pending, run.approved)
        return (CUT_PREFIX + prompt if run.cut else prompt), True

    def _first_prompt(self, repo: SkillRepo, run: SkillRun) -> str:
        facts = HostFacts(self._base(repo, run), self._notes_rel(repo, run),
                          run.facts.get("other_branches", []), run.facts.get("other_prs", []),
                          run.facts.get("base_reason", ""), run.facts.get("branch_name", ""), repo.checkout.base_branch)
        return first_prompt(run, repo.cfg.skill_flow, facts)

    async def _turn(self, repo: SkillRepo, run: SkillRun, prompt: str, resume: bool) -> TurnOutcome:
        """One session turn, its usage counted in the run; an ok or failed outcome. A usage limit or a failing
        login defers the run (Deferred). The turn's builds take the slot themselves (build_slot); a turn whose
        builds cannot (the slot not served, or no build tool known from the gate commands) holds it throughout.
        Builds that wait get longer Bash timeouts (SLOTTED_BASH_TIMEOUTS): the wait counts against them."""
        env = await self._env(repo)
        tools = build_tools(gate_commands(repo.cfg).values())
        served = self._build_slot is not None and self._build_slot.serving
        hook = hook_command(self._build_slot.path, tools) if served and tools else ""
        if hook:
            env = {**env, **SLOTTED_BASH_TIMEOUTS}
        async with nullcontext() if hook else self._slot:
            # Saved right before the CLI starts (once the slot is held, where the turn holds it): whatever ends this
            # turn other than ok (a limit, a login, a failure, a restart), the session may hold it half-done, and
            # the next turn must continue it, not start it again. A restart while the run only waited for the slot
            # cut no turn.
            run.cut = True
            run.turn_count += 1
            self._save(run)
            outcome = await run_turn(
                self._llm, checkout_dir=repo.checkout.path, session_dir=self._runs_dir / run.id / "session",
                prompt=prompt, session_id=run.session_id, resume=resume, model=run.model, cfg=repo.cfg.skill_flow,
                secret_paths=self._secret_paths, env=env, turn=run.turn_count, interactive=not run.unattended,
                plugin_dir=plugin_dir(self._runs_dir, run), slot_hook=hook,
                cleave_attribution=repo.cfg.git.cleave_attribution,
            )
        # The CLI's total_cost_usd counts from the session's start, its resumed turns included; a failed turn
        # reports none. A run has one session that reports a cost: the cold start replaces only a session none of
        # whose turns ended ok. The readers' cost is kept apart; a run stored before that has its author's in
        # cost_usd alone.
        run.session_cost_usd = max(run.session_cost_usd, run.cost_usd - run.reader_cost_usd, outcome.cost_usd)
        run.cost_usd = run.session_cost_usd + run.reader_cost_usd
        run.turns += outcome.turns
        run.tokens_in += outcome.tokens_in
        run.tokens_out += outcome.tokens_out
        if outcome.kind in ("quota", "login"):
            await self._defer(run, outcome)
        if outcome.kind == "ok":
            run.session_started, run.cut, run.deferrals = True, False, 0
            run.pending, run.approved = "", False
            # The wait the operator was told of is over: a new deferral in this job is a new one to tell.
            self._from_deferred.discard(run.id)
        self._save(run)
        return outcome

    async def _defer(self, run: SkillRun, outcome: TurnOutcome) -> None:
        """Defer the run past the usage limit's reset or the login backoff, with its line unless the run was taken
        from deferred (a wait the operator was told of); the third deferral in a row stops it instead. Raises
        Deferred or Stop."""
        now = self._now()
        if outcome.kind == "quota":
            retry_at, reason = outcome.retry_at, "usage limit reached"
            if retry_at is None or retry_at <= now:  # never runnable at once
                retry_at = now + QUOTA_RETRY
        else:
            retry_at, reason = now + LOGIN_BACKOFF, "claude login failing"
        retry_at = retry_at.astimezone(timezone.utc)
        # Every run would meet the same limit or login; a shorter wait another job meets later cuts none short.
        if self._wait_until is None or self._wait_until <= now or retry_at > self._wait_until:
            self._wait_until = retry_at
        run.deferrals += 1
        if run.deferrals >= MAX_DEFERRALS:
            raise Stop(_DEFERRED_TOO_OFTEN)
        # No live message: it would replace the question the operator may still want to drop; and no card message,
        # the question stays what the run shows.
        await self._park(run, "deferred", reason, None if run.id in self._from_deferred else deferred_line,
                         retry_at=retry_at.isoformat(), live=False, card=False)
        raise Deferred

    async def _read_turn(self, repo: SkillRepo, run: SkillRun, text: str, *, review: str | None = None) -> None:
        """What the turn's end means: a question parks the run as waiting, the skill's stop as stopped (in its commit
        step when the worktree holds a change); a result without a change ends it as no_change, one with a change
        goes on to the commit. On a reviewable run the stop before code of a plan not yet reviewed is held for its
        review instead. `review`: None for an ordinary turn; for the message of the author's answer to a plan review,
        the review's block, which the operator's message carries. The review then ends with the park, and a change
        stops the run instead of going on to the commit: the session wrote code before the plan was approved, and a
        wait that is no stop before code is followed by the stop held before the review."""
        end = read_turn_end(text, run.ticket_id)
        notes = repo.checkout.path / self._notes_rel(repo, run)
        if end.kind == "waiting":
            block = ""
            if review is not None:
                block = review
                if not is_plan_stop(text):
                    # The operator always gets a stop before code to approve: the one held before the review follows
                    # what the session sent instead.
                    text, block = f"{text}\n---\n{run.review['held']}", f"{review}\n{review_held_stop()}"
                self._review_relayed(run, notes, "work")
            elif self._reviewable(repo, run):
                if not is_plan_stop(text):
                    # Until the first stop before code has gone out: a stop the review missed is told as such.
                    block = "" if run.review.get("stop_sent") else review_none()
                elif (digest := plan_hash(notes, run.skill)) != run.review.get("reviewed"):
                    run.review = {**run.review, "held": text, "hash": digest, "step": "read", "attempts": 0,
                                  "titles": [], "text": "", "answer": ""}
                    run.phase = "review"
                    self._save(run)
                    await self._review(repo, run)
                    return
                else:
                    block = review_already()
                    run.review = {**run.review, "stop_sent": True}
            await self._park(run, "waiting", "", lambda r: waiting_message(r, text, notes, block), buttons=True)
            return
        run.outcome, run.status_line, run.needs_user = end.status.outcome, end.status.line, end.status.needs_user
        if end.kind == "stop":
            # In the work step Approve only says ok to a stop: a change the skill stopped with would never be
            # published (seen live: a finished, committed change got "ok" turn after turn). A change that cannot be
            # read against its base, or whose worktree cannot be looked at (OSError), counts as none: the skill's
            # stop still reaches the operator.
            try:
                worktree = self._worktree(repo, run)
                changed = (not self._refused_base(run) and not await self._base_gone(repo, run)
                           and await repo.checkout.has_change(worktree, self._base(repo, run)))
            except (CheckoutError, OSError):
                changed = False
            if changed:
                if review is not None:
                    # As for a result with a change: the warning that code came before the plan's approval wins.
                    self._review_relayed(run, notes, "commit")
                    reason = WROTE_CODE
                else:
                    run.phase, reason = "commit", stopped_with_change(stop_condition(run.outcome))
                await self._park(run, "stopped", reason, lambda r: wrote_code_message(r, text, notes, review or ""),
                                 buttons=True)
                return
            if review is not None:
                self._review_relayed(run, notes, "work")
            await self._park(run, "stopped", "", lambda r: stop_message(r, text, notes, review or ""), buttons=True)
            return
        try:
            worktree = self._worktree(repo, run)
            if refused := self._refused_base(run):
                raise Stop(refused)
            if gone := await self._base_gone(repo, run):
                raise Stop(gone)
            changed = await repo.checkout.has_change(worktree, self._base(repo, run))
        except CheckoutError as e:
            raise Stop(f"worktree state not read: {e}") from None
        if not changed:
            # A worktree_dir that is not where the skill makes its worktree reads as no change: the message says so.
            missing = None if worktree.is_dir() else worktree
            if review is not None:
                self._review_relayed(run, notes, "work")
            # Back to Unsorted and Move: Approve has nothing to move on.
            await self._park(run, "no_change", "", lambda r: no_change_message(r, text, notes, missing,
                                                                                review=review or "",
                                                                                offers=self._offered(r, [])[0]),
                             buttons=True)
            return
        if review is not None:
            # Nothing is published and no note says it will be: Approve publishes the change from the commit step,
            # a reply takes it back to the session.
            self._review_relayed(run, notes, "commit")
            await self._park(run, "stopped", WROTE_CODE, lambda r: wrote_code_message(r, text, notes, review),
                             buttons=True)
            return
        if run.needs_user:
            await self._say(run, result_note(run, text, notes))
        run.phase = "commit"
        self._save(run)
        await self._publish(repo, run)

    def _change(self, run: SkillRun, state: str, reason: str, retry_at: str = "",
                message: Callable[[SkillRun], str] | None = None, buttons: bool = False,
                live: bool = True, card: bool = True) -> None:
        """Move the run to `state`, its message (built from the run as it now is) in its outbox, saved together;
        and the event. A message not `live` is sent and not adopted as the run's live message; one not `card` does
        not become what the run shows."""
        stamp = self._stamp()
        if state != run.state:
            run.state_at = stamp
        run.state, run.reason, run.retry_at = state, reason, retry_at
        run.updated_at = stamp  # deferred_line reads it
        if message is not None:
            entry = {"text": message(run), "buttons": buttons}
            if not live:
                entry["live"] = False
            if not card:
                entry["card"] = False
            run.outbox.append(entry)
        self._store.save(run, run.updated_at)
        self._emit(run)

    async def _park(self, run: SkillRun, state: str, reason: str, message: Callable[[SkillRun], str] | None = None,
                    *, buttons: bool = False, retry_at: str = "", live: bool = True, card: bool = True) -> None:
        """Move the run out of running (parked, deferred or ended) and send its message. This is the object's last
        save: a reply may take the run from here on."""
        self._change(run, state, reason, retry_at, message, buttons, live, card)
        await self._flush(run)

    async def _say(self, run: SkillRun, text: str) -> None:
        """A line for the operator while the run goes on. It is no live message: the run's next
        message would delete it unread; and no card message."""
        run.outbox.append({"text": text, "buttons": False, "live": False, "card": False})
        self._save(run)
        await self._flush(run)

    async def _flush(self, run: SkillRun) -> None:
        await self.flush_outbox(run.id)
        # What went out is gone from the stored outbox, and is what the run shows: a later save of this object must
        # not undo either.
        if (stored := self._store.run(run.id)) is not None:
            run.outbox, run.unsent, run.ask_message_ids = stored.outbox, stored.unsent, stored.ask_message_ids
            run.shown = stored.shown

    async def _fail(self, run: SkillRun, reason: str) -> None:
        """Fail the run as the store has it: the object may be ahead of its row (a save that raised half-way)."""
        stored = self._store.run(run.id)
        if stored is None or stored.state not in WORKING:  # parked already: a reply may have taken it since
            return
        await self._park(stored, "failed", reason, failed_line)

    async def _env(self, repo: SkillRepo) -> dict[str, str]:
        """The session's environment (skill_env). With git.cleave_attribution off its commits carry the host's own
        git identity, read now: a host without one stops the run before its git would fail."""
        git = repo.cfg.git
        name, email = git.commit_author_name, git.commit_author_email
        if not git.cleave_attribution:
            name, email = await host_git_identity()
            if missing := identity_missing(name, email):
                raise Stop(f"git.cleave_attribution is off, and the host's git has no {missing}: run git config "
                           "--global on the host")
        try:
            return skill_env(self._environ, repo.cfg.skill_flow.build_env, name, email,
                             cleave_attribution=git.cleave_attribution)
        except MissingBuildVariable as e:
            raise Stop(f"build variable {e} is not set in the daemon's environment") from None

    def _notes_rel(self, repo: SkillRepo, run: SkillRun) -> str:
        return fill(repo.cfg.skill_flow.notes_dir, run.ticket_id)

    def _worktree(self, repo: SkillRepo, run: SkillRun) -> Path:
        return repo.checkout.worktree(fill(repo.cfg.skill_flow.worktree_dir, run.ticket_id))

    def _emit(self, run: SkillRun) -> None:
        if self._event_bus is None:
            return
        repo = self._repos.get(run.scope)
        self._event_bus.emit(
            "skill_run_state", f"{run.ticket_id}: skill run {run.state}",
            project_id=repo.project_id if repo else None, ticket_id=run.ticket_id,
            data={"run_id": run.id, "state": run.state, "reason": run.reason, "phase": run.phase},
        )

    def _save(self, run: SkillRun) -> None:
        self._store.save(run, self._stamp())

    def _stamp(self) -> str:
        return self._now().isoformat()
