"""SkillIntake: a skill run for a ticket, with its own copy of the ticket's files fetched from the tracker (take)."""
from __future__ import annotations

import asyncio
import logging
import re
import shutil
import tempfile
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from config.schemas import RepoConfig, SkillFlowConfig
from integrations.base.tracker import TicketData, TrackerInterface
from orchestrator.model_resolver import resolve_ticket_model
from orchestrator.pr_writes import PR_COMMENTS
from orchestrator.reviewer.service import utcnow
from orchestrator.skillflow.models import ENDED_STATES, SkillRun
from orchestrator.skillflow.store import SkillStore
from orchestrator.switches import scope_of
from orchestrator.ticket_files import write_parent_file, write_ticket_files

logger = logging.getLogger(__name__)

# A comment in comments.md as write_ticket_files writes it (orchestrator/ticket_files.py): the marker of its id, then
# "## <author> (<date>)", a blank line and its body; the group is the body's first line. A comment without an id has
# no marker and is not looked at.
_COMMENT = re.compile(r"^<!-- comment:\S+ -->\n## .* \([^()\n]*\)\n\n(.*)", re.MULTILINE)


def choose_skill(cfg: SkillFlowConfig, issue_type: str) -> str:
    bug = issue_type.casefold() in {t.casefold() for t in cfg.bug_types}
    return cfg.bug_skill if bug else cfg.task_skill


def _has_pr_comment(comments: Path) -> bool:
    """Whether a comment of the ticket begins as Cleave's comments do once its PR stands (PR_COMMENTS). A human comment
    that quotes one further down does not."""
    if not comments.exists():   # no comments
        return False
    return any(found.group(1).startswith(PR_COMMENTS)
               for found in _COMMENT.finditer(comments.read_text(encoding="utf-8")))


@dataclass(frozen=True)
class Taken:
    run: SkillRun | None
    reason: str = ""          # why no run was made; "" when one was


class SkillIntake:
    def __init__(self, store: SkillStore, runs_dir: Path, chat_id_for: Callable[[RepoConfig], str],
                 wake: Callable[[], None], now: Callable[[], datetime] = utcnow, *,
                 serves: Callable[[str], bool] = lambda scope: True,
                 default_model: Callable[[], str] = lambda: "",
                 project_repos: Callable[[str], Iterable[str]] = lambda project_id: (),
                 co_readers: Callable[[str], Iterable[tuple[str, str]]] = lambda project_id: ()):
        self._store = store
        self._runs_dir = runs_dir
        self._chat_id_for = chat_id_for
        self._wake = wake
        self._now = now
        self._serves = serves   # whether the runner takes this scope's runs
        self._default_model = default_model
        self._project_repos = project_repos     # (project) -> its repo ids
        self._co_readers = co_readers           # (project) -> (other project, its name): labelfree.co_readers
        # One take at a time: a second take of a ticket sees the run the first one stored.
        self._lock = asyncio.Lock()
        self._held: set[tuple[str, str]] = set()   # (project, key) of the tickets Back to Unsorted or Move writes to

    async def take(self, ticket: TicketData, project_id: str, repo_id: str, repo_cfg: RepoConfig,
                   tracker: TrackerInterface, *, explicit: bool, carry: dict | None = None,
                   handoff: str = "", held_ok: bool = False) -> Taken:
        """A queued standalone run with the ticket's files fetched into runs_dir/<run id>/ticket/, the ticket then
        moved to in progress; or no run and why. The scan's take acts on a ticket once and leaves one the staged
        flow worked; an explicit take (a person named the ticket) runs a ticket whose runs all ended again. The
        rules look at the ticket under every repo of the project: a ticket with two repo labels may have been routed
        to the other one before. A run that has not ended in a project that reads the same Jira project (a co-reader)
        refuses every take: the ticket gets one run between them. Move's take hands over `carry`, facts that replace the
        intake's own, and `handoff`, written as ticket/handoff.md: both are in place before the run is stored. A ticket
        held (hold) is refused, but by Move's own take (`held_ok`)."""
        scope = scope_of(project_id, repo_id)
        repo_ids = list(dict.fromkeys([repo_id, *self._project_repos(project_id)]))
        scopes = [scope_of(project_id, other) for other in repo_ids]
        async with self._lock:
            # Held in its project, or in one on the same Jira project, whose writes would undo this take as well.
            holders = [project_id, *(other for other, _ in self._co_readers(project_id))]
            if not held_ok and any((each, ticket.id) in self._held for each in holders):
                return Taken(None, "being moved back or to another repo")
            if not self._serves(scope):
                return Taken(None, f"no skill runner serves {scope}")
            runs = sorted((run for each in scopes for run in self._store.runs_for_ticket(each, ticket.id)),
                          key=lambda run: run.created_at)    # oldest first
            if explicit:
                runs = [run for run in runs if run.state not in ENDED_STATES]
            if runs:
                return Taken(None, f"already has a run ({runs[-1].state})")
            for other, name in self._co_readers(project_id):
                if any(run.state not in ENDED_STATES for each in self._project_repos(other)
                       for run in self._store.runs_for_ticket(scope_of(other, each), ticket.id)):
                    return Taken(None, f"{name} already has a run for it")
            if not explicit:
                if any(self._store.has_skip(each, ticket.id) for each in scopes):
                    return Taken(None, "skipped: worked by the staged flow")
            with self._staging() as staging:
                files = staging / "ticket"
                files.mkdir()
                await write_ticket_files(files, ticket.id, tracker)
                # The file, not the answer, says the ticket arrived: the ticket comes back even when ticket.md could
                # not be written.
                if not (files / "ticket.md").exists():
                    return Taken(None, "ticket not fetched")
                await write_parent_file(files, ticket, tracker)
                if handoff:
                    (files / "handoff.md").write_text(handoff, encoding="utf-8")
                # The staged flow opened its PR, and the age cleanup may have removed its workspace since: no directory
                # says so then. Before anything is written to the tracker.
                if not explicit and _has_pr_comment(files / "comments.md"):
                    self._skip(scope, ticket.id, "the ticket has Cleave's PR comment")
                    return Taken(None, "skipped: the ticket has Cleave's PR comment")
                resolution = resolve_ticket_model(ticket.labels)
                if resolution.warning:
                    try:
                        await tracker.add_comment(ticket.id, resolution.warning)
                    except Exception as e:
                        logger.warning("Failed to post model-label warning to %s: %s", ticket.id, e)
                run = self._add_run(staging, scope, ticket.id,
                                    skill=choose_skill(repo_cfg.skill_flow, ticket.issue_type), summary=ticket.summary,
                                    model=resolution.model or self._default_model(),
                                    chat_id=self._chat_id_for(repo_cfg),
                                    facts={"assignee": ticket.assignee or "", "status": ticket.status,
                                           **(carry or {})},
                                    standalone=True)
            # Only now: a ticket in progress always has its run, and the run its files.
            tracker_cfg = repo_cfg.tracker
            in_progress = tracker_cfg.jira.statuses.in_progress if tracker_cfg.provider == "jira" else "in_progress"
            try:
                await tracker.transition_ticket(ticket.id, in_progress)
            except Exception as e:
                logger.warning("Failed to transition %s: %s", ticket.id, e)
            self._wake()
            return Taken(run)

    @contextmanager
    def hold(self, project_id: str, key: str) -> Iterator[None]:
        """The ticket refused by every take but Move's own while the block runs: Back to Unsorted's and Move's writes,
        after the claim dropped its run, which would undo a new take's. Entered and left with no await."""
        self._held.add((project_id, key))
        try:
            yield
        finally:
            self._held.discard((project_id, key))

    def _skip(self, scope: str, ticket_id: str, reason: str) -> None:
        """Record the scan's skip of a ticket that has none, and say so once: the log is where the operator reads
        which tickets a scan left."""
        self._store.add_skip(scope, ticket_id, reason, self._now().isoformat())
        logger.info("Skill scan: %s skipped (%s): %s", ticket_id, scope, reason)

    @contextmanager
    def _staging(self) -> Iterator[Path]:
        """A new directory under runs_dir for a run's ticket files, removed on the way out unless _add_run gave it
        the run's name."""
        self._runs_dir.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".intake-", dir=self._runs_dir))
        try:
            yield staging
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _add_run(self, staging: Path, scope: str, ticket_id: str, **data) -> SkillRun:
        """The queued run, with `staging` renamed to runs_dir/<run id>/."""
        # The files are in place before the run is stored, so no queued run is ever without them; the run's id names
        # the directory only once the store has given it.
        run = self._store.add_run(scope, ticket_id, self._now().isoformat(), **data)
        try:
            staging.rename(self._runs_dir / run.id)
        except BaseException as e:
            # The run is stored by now: it ends, or it would stay queued without its ticket files.
            self._store.claim(run.id, ("queued",), self._now().isoformat(), "failed",
                              reason=f"ticket copy not stored: {type(e).__name__}")
            raise
        return run
