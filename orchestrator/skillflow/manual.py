"""The explicit take: the tickets an operator names ("analyze KEY") that are routed to a repo go to the skill flow's
entrance (SkillIntake.take) as explicit takes, which refuses a repo no runner serves. A ticket no repo label routes that
a label-free project owns (labelfree.owners) is taken into one of that project's repos, or refused; every other key
(one no tracker knows, or of no repo) goes to the staged path unchanged. The lookup and routing live here, not in
orchestrator/ingest.py, so the staged path can be deleted without touching them."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping

from config.schemas import LoadedProject, RepoConfig
from config.url_host import url_host
from integrations.base.tracker import TicketData, TrackerInterface
from orchestrator.reviewer.service import _where
from orchestrator.skillflow.intake import SkillIntake
from orchestrator.skillflow.labelfree import (
    is_label_free,
    key_prefix,
    owners,
    served_repo_ids,
)
from orchestrator.skillflow.store import SkillStore
from orchestrator.switches import scope_of

logger = logging.getLogger(__name__)


class ManualTake:
    """The daemon's analyze callback. Answers {"valid": [taken keys], "invalid": ["KEY: reason", ...]}, the skill
    flow's answers before the staged path's."""

    def __init__(self, projects: Mapping[str, LoadedProject], trackers: Mapping[str, TrackerInterface],
                 intake: SkillIntake, *, staged: Callable[[list[str]], Awaitable[dict[str, list[str]]]],
                 is_running: Callable[[str, str], bool], paused_globally: Callable[[], bool],
                 runs: SkillStore | None = None, served: frozenset[str] = frozenset()):
        self._projects = projects
        self._trackers = trackers                # by project id
        self._intake = intake
        self._staged = staged                    # the staged path's analyze callback
        self._is_running = is_running            # (project, repo) -> whether its tickets are not paused
        self._paused_globally = paused_globally  # whether the global tickets switch is paused
        self._runs = runs                        # the skill runs: a label-free ticket goes to its latest run's repo
        self._served = served                    # the scopes a skill runner serves

    async def __call__(self, ticket_ids: list[str], *, scope: str | None = None, carry: dict | None = None,
                       handoff: str = "") -> dict[str, list[str]]:
        """`scope` ("<project>/<repo>", sent by Take again) takes one key into that repo when the project is label-free
        (a repo no runner serves is refused, not swapped for another); otherwise it is not used. `carry` and `handoff`
        (Move's, SkillIntake.take's) go with one key only."""
        if len(ticket_ids) != 1:
            carry, handoff = None, ""
        if scope is not None and len(ticket_ids) == 1:
            project_id, _, repo_id = scope.partition("/")
            project = self._projects.get(project_id)
            if project is not None and is_label_free(project):
                return await self.take_into(ticket_ids[0], project_id, repo_id, carry=carry, handoff=handoff)
        valid: list[str] = []
        invalid: list[str] = []
        rest: list[str] = []    # the staged path's: unknown to every tracker, or of no repo
        for key in ticket_ids:
            found = await self._find(key)
            placed = self._place(*found) if found else None
            if placed is None:
                rest.append(key)
                continue
            ticket = found[0]
            reason = placed if isinstance(placed, str) else await self._take(ticket, *placed, carry=carry,
                                                                             handoff=handoff)
            if reason:
                invalid.append(f"{ticket.id}: {reason}")
            else:
                valid.append(ticket.id)
        if rest:
            staged = await self._staged(rest)
            valid += staged["valid"]
            invalid += staged["invalid"]
        return {"valid": valid, "invalid": invalid}

    async def take_into(self, key: str, project_id: str, repo_id: str, *, carry: dict | None = None,
                        handoff: str = "") -> dict[str, list[str]]:
        """The ticket taken into the repo named, for a label-free project (To do's Take, Take again): no label is
        read or written. Answers as a call does."""
        project = self._projects.get(project_id)
        name = (project.config.project.name if project else "") or project_id
        if project is None:
            reason = f"organization '{project_id}' is not known to this daemon"
        elif not is_label_free(project):
            reason = f"{name} takes its tickets by label"
        elif repo_id not in served_repo_ids(project, project_id, self._served):
            reason = f"no skill runner serves {scope_of(project_id, repo_id)}"
        elif key_prefix(key) != (project.config.tracker.jira.project_key or "").upper():
            reason = f"not a ticket of {name}"
        else:
            tracker = self._trackers.get(project_id)
            ticket = None if tracker is None else await _ticket(tracker, key)
            if ticket is None:
                return {"valid": [], "invalid": [f"{key}: not found"]}
            key = ticket.id
            if key_prefix(key) != (project.config.tracker.jira.project_key or "").upper():
                reason = f"not a ticket of {name}"      # Jira answered a moved ticket under its new key
            else:
                reason = await self._take(ticket, project_id, repo_id, project.repos[repo_id], tracker, carry=carry,
                                          handoff=handoff)
        return {"valid": [], "invalid": [f"{key}: {reason}"]} if reason else {"valid": [key], "invalid": []}

    async def take_placed(self, key: str, project_id: str, repo_id: str, *, carry: dict | None = None,
                          handoff: str = "", held_ok: bool = False) -> dict[str, list[str]]:
        """Move's take: the ticket taken into the repo named, in a labelled project as in a label-free one; no label
        is read, so another repo label the ticket carries does not route it elsewhere. Under the pauses and the
        intake's rules, as a call's take; `held_ok`: the intake's hold (Move's own) does not refuse it. Answers as a
        call does."""
        project = self._projects.get(project_id)
        tracker = self._trackers.get(project_id)
        if project is None or repo_id not in project.repos:
            return {"valid": [], "invalid": [f"{key}: {scope_of(project_id, repo_id)} is not known to this daemon"]}
        ticket = None if tracker is None else await _ticket(tracker, key)
        if ticket is None:
            return {"valid": [], "invalid": [f"{key}: not found"]}
        if ticket.id.upper() != key.upper():
            # Jira answered a moved ticket under its new key, as take_into refuses it.
            reason = f"not a ticket of {project.config.project.name or project_id}"
        else:
            reason = await self._take(ticket, project_id, repo_id, project.repos[repo_id], tracker, carry=carry,
                                      handoff=handoff, held_ok=held_ok)
        return {"valid": [], "invalid": [f"{ticket.id}: {reason}"]} if reason else {"valid": [ticket.id], "invalid": []}

    def hold(self, project_id: str, key: str):
        """The intake's hold of the ticket (SkillIntake.hold)."""
        return self._intake.hold(project_id, key)

    async def _find(self, key: str) -> tuple[TicketData, TrackerInterface, str] | None:
        """The ticket from the first tracker that returns it, that tracker, and its project."""
        for project_id, tracker in self._trackers.items():
            ticket = await _ticket(tracker, key)
            if ticket is not None:
                return ticket, tracker, project_id
        return None

    def _place(self, ticket: TicketData, tracker: TrackerInterface,
               finder: str) -> tuple[str, str, RepoConfig, TrackerInterface] | str | None:
        """The project, repo and tracker of the take; or why it is refused; None for the staged path. A labelled
        project's repo label places the ticket, with the tracker that found it, as before. Else the label-free project
        that owns the key on that tracker's Jira does, with its own tracker, whose workflow then moves the ticket; without
        one, as in take_into, the ticket is not found."""
        routed = self._route(ticket)
        if routed is not None:
            return *routed, tracker
        ids = owners(self._projects, ticket.id, url_host(self._projects[finder].config.tracker.jira.url))
        if not ids:
            return None
        repo_id = self._repo_for(ticket.id, ids[0]) if len(ids) == 1 else ""
        if not repo_id:
            names = ", ".join(self._projects[each].config.project.name or each for each in ids)
            return f"{names} works without labels — take it from To do, where you pick the repo."
        own = self._trackers.get(ids[0])
        if own is None:
            return "not found"
        return ids[0], repo_id, self._projects[ids[0]].repos[repo_id], own

    def _repo_for(self, key: str, project_id: str) -> str:
        """The label-free project's repo for the ticket: the repo of its latest run when still served, else the only
        served repo; "" when neither."""
        project = self._projects[project_id]
        served = served_repo_ids(project, project_id, self._served)
        latest = ""
        if self._runs is not None:
            latest = max(((run.created_at, repo_id) for repo_id in project.repos
                          for run in self._runs.runs_for_ticket(scope_of(project_id, repo_id), key)),
                         default=("", ""))[1]
        if latest in served:
            return latest
        return served[0] if len(served) == 1 else ""

    def _route(self, ticket: TicketData) -> tuple[str, str, RepoConfig] | None:
        """The first project, of those not label-free, with a repo the ticket's labels name, and in it the repo the
        first such label names: the rule of route_tickets, by which the label scan routes the ticket, so a ticket with
        two repo labels goes to one repo either way. Written out rather than called: route_tickets warns for every
        project the ticket has no label of."""
        for project_id, project in self._projects.items():
            if is_label_free(project):
                continue
            labels = {cfg.tracker_label: repo_id for repo_id, cfg in project.repos.items() if cfg.tracker_label}
            for label in ticket.labels:
                if label in labels:
                    return project_id, labels[label], project.repos[labels[label]]
        return None

    async def _take(self, ticket: TicketData, project_id: str, repo_id: str, repo_cfg: RepoConfig,
                    tracker: TrackerInterface, *, carry: dict | None = None, handoff: str = "",
                    held_ok: bool = False) -> str:
        """Why no run was made; "" when one was. The pauses refuse in the staged path's own words."""
        if not self._is_running(project_id, repo_id):
            if self._paused_globally():
                return 'tickets are paused globally — send "tickets start"'
            return f'tickets are paused for {project_id}/{repo_id} — send "tickets start {project_id}/{repo_id}"'
        scope = scope_of(project_id, repo_id)
        try:
            taken = await self._intake.take(ticket, project_id, repo_id, repo_cfg, tracker, explicit=True,
                                            carry=carry, handoff=handoff, held_ok=held_ok)
        except Exception as e:
            # Its class only: the text may carry a path or the tracker's words, and the answer goes to the chat.
            logger.warning("Skill run not taken for %s (%s): %s", ticket.id, scope, _where(e))
            return f"internal error ({type(e).__name__})"
        if taken.run is None:
            return taken.reason
        logger.info("Skill run queued for %s (%s)", ticket.id, scope)
        return ""


async def _ticket(tracker: TrackerInterface, key: str) -> TicketData | None:
    """The ticket the tracker returns; None when it raises: not this tracker's key."""
    try:
        return await tracker.get_ticket(key)
    except Exception:
        return None
