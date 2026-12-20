"""Back to Unsorted and Move to <repo>: the tracker writes that undo a take (the repo label, the status), with Cleave's
own English comment, and Move's new take into another repo of the same organization. The caller has already claimed the
run as dropped; every write here is best effort, and one that fails is named in the result, never tried again. Move's
take gets the old run's status and the handoff with it, so nothing writes to the new run after its take."""
from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from config.schemas import LoadedProject
from integrations.base.tracker import TrackerInterface
from orchestrator.skillflow.assigned import _said, offered_repos
from orchestrator.skillflow.labelfree import is_label_free
from orchestrator.skillflow.manual import ManualTake
from orchestrator.skillflow.models import SkillRun
from orchestrator.skillflow.store import SkillStore
from orchestrator.switches import scope_of

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MoveResult:
    taken: bool                 # move: the new run exists; unsort: always False
    problems: tuple[str, ...]   # one short English line per failed write, e.g. "label not removed: HTTPStatusError 403"
    status: str                 # the status restored, "" when skipped
    fell_back: bool             # move only: the take failed and the ticket went back to Unsorted
    reason: str                 # move only: the take's refusal, "" when taken


class TicketMoves:
    def __init__(self, projects: Mapping[str, LoadedProject], tracker_for: Callable[[str], TrackerInterface | None],
                 store: SkillStore, take: ManualTake, *, served: frozenset[str],
                 is_running: Callable[[str, str], bool]):
        self._projects = projects
        self._tracker_for = tracker_for
        self._store = store
        self._take = take
        self._served = served
        self._is_running = is_running   # (project, repo) -> whether its tickets are not paused

    def targets(self, run: SkillRun) -> list[str]:
        """The repos, in project order, Move can take the run's ticket into: those a To do card offers (served, and in a
        labelled project labelled: the take routes by the label), not paused, not its own."""
        project_id, _, repo_id = run.scope.partition("/")
        project = self._projects.get(project_id)
        if project is None:
            return []
        return [each for each in offered_repos(project, project_id, self._served)
                if each != repo_id and self._is_running(project_id, each)]

    def knows(self, run: SkillRun) -> bool:
        """Whether unsort and move can act on the run's ticket: its repo is still in its project (they read the repo's
        label and statuses), the project is on Jira (the board's take, Move's, takes no other ticket) and has its
        tracker."""
        project_id, _, repo_id = run.scope.partition("/")
        project = self._projects.get(project_id)
        return (project is not None and repo_id in project.repos and project.config.tracker.provider == "jira"
                and self._tracker_for(project_id) is not None)

    def hold(self, run: SkillRun):
        """The run's ticket refused by every take but Move's own while the block runs (SkillIntake.hold): the caller
        holds it from its claim until unsort's or move's writes end. Under the run's project: a co-reader's take is
        refused by the intake only while a run has not ended."""
        return self._take.hold(run.scope.partition("/")[0], run.ticket_id)

    async def unsort(self, run: SkillRun) -> MoveResult:
        project_id, _, repo_id = run.scope.partition("/")
        problems: list[str] = []
        status = await self._restore(run, project_id, self._unsorted(project_id, self._label(project_id, repo_id)),
                                     problems)
        return MoveResult(False, tuple(problems), status, False, "")

    async def move(self, run: SkillRun, repo_id: str, text: str) -> MoveResult:
        """`text`: the session's last text, handed to the new run in handoff.md."""
        project_id, _, old_repo = run.scope.partition("/")
        if repo_id not in self.targets(run):
            return MoveResult(False, (), "", False, "not a target")
        tracker = self._tracker_for(project_id)
        project = self._projects[project_id]
        old_label, new_label = self._label(project_id, old_repo), self._label(project_id, repo_id)
        problems: list[str] = []
        free = is_label_free(project)
        # Every later take of a labelled ticket (the label scan's, Take again's) routes by its first repo label: with
        # the old one still on, or the new one missing, it would go back to the old repo, or nowhere.
        removed = added = True
        if not free and tracker is None:
            problems.append("no tracker")
            removed = False
        elif old_label:
            removed = await _write(problems, run.ticket_id, "label not removed",
                                   tracker.remove_labels(run.ticket_id, [old_label]))
        if not removed:
            # Still labelled for the old repo, as the take left it: any write more would leave it half undone.
            return MoveResult(False, tuple(problems), "", False, "the old label stayed; move the ticket by hand")
        if tracker is not None and new_label:
            added = await _write(problems, run.ticket_id, "label not added",
                                 tracker.add_labels(run.ticket_id, [new_label]))
        scope = scope_of(project_id, repo_id)
        before = {each.id for each in self._store.runs_for_ticket(scope, run.ticket_id)}
        if not free and not added:
            reason = "the labels were not swapped"
        else:
            carry = {"status": run.facts["status"]} if "status" in run.facts else None
            handoff = _handoff(run, old_repo, text)
            try:
                # Into the repo chosen, never by the labels: a third repo label would route the ticket elsewhere. Past
                # the hold SkillActions keeps on the ticket meanwhile.
                answer = await self._take.take_placed(run.ticket_id, project_id, repo_id, carry=carry,
                                                      handoff=handoff, held_ok=True)
            except Exception as e:
                logger.warning("Move of %s to %s failed: %s", run.ticket_id, repo_id, _said(e))
                answer = {"valid": [], "invalid": [_said(e)]}
            reason = ""
            if not answer["valid"]:
                reason = answer["invalid"][0] if answer["invalid"] else "no answer"
                reason = reason.removeprefix(f"{run.ticket_id}: ")
            else:
                # Only a run the take made: a valid answer that left the target's runs as they were is not a move
                # into it.
                try:
                    made = any(each.id not in before
                               for each in self._store.runs_for_ticket(scope, run.ticket_id))
                except Exception as e:
                    # The take answered valid: the ticket is taken, only the check that it went to the target is not
                    # made.
                    logger.warning("Move of %s to %s: new run not read back: %s", run.ticket_id, repo_id, _said(e))
                    problems.append(f"new run not read back: {_said(e)}")
                    made = True
                if not made:
                    # A run elsewhere is about to work on the ticket: undoing the take's writes would fight it.
                    return MoveResult(False, tuple(problems), "", False, f"taken into another repo, not {repo_id}")
        if reason:
            # In neither repo otherwise: the label scan refuses a ticket that has any run, even an ended one.
            status = await self._restore(run, project_id, self._unsorted(project_id, new_label), problems)
            return MoveResult(False, tuple(problems), status, True, reason)
        return MoveResult(True, tuple(problems), "", False, "")

    def _label(self, project_id: str, repo_id: str) -> str:
        """The repo's label on the tracker; "" in a label-free organization, which writes none."""
        project = self._projects[project_id]
        return "" if is_label_free(project) else project.repos[repo_id].tracker_label

    def _unsorted(self, project_id: str, label: str) -> list[str]:
        """The labels that leave the ticket on its way back to Unsorted: the repo's `label` and the trigger labels (a
        ticket with them and no repo label is taken by nothing but Unsorted's Take, which writes them again); none in
        a label-free organization."""
        return [label, *self._projects[project_id].config.tracker.jira.trigger_labels] if label else []

    async def _restore(self, run: SkillRun, project_id: str, labels: list[str], problems: list[str]) -> str:
        """Back to Unsorted's writes: `labels` removed, the status from before the take, then the comment, which says
        whether the status came back. Answers the status restored, "" when none was."""
        tracker = self._tracker_for(project_id)
        if tracker is None:
            problems.append("no tracker")
            return ""
        if labels:
            await _write(problems, run.ticket_id, "label not removed", tracker.remove_labels(run.ticket_id, labels))
        status = tried = self._status(run)
        if not status:
            problems.append("status not restored: no earlier status recorded")
        elif not await _write(problems, run.ticket_id, "status not restored",
                              tracker.transition_ticket(run.ticket_id, status)):
            status = ""
        await _write(problems, run.ticket_id, "comment not posted",
                     tracker.add_comment(run.ticket_id, _comment(run, restored=bool(status), tried=bool(tried))))
        return status

    def _status(self, run: SkillRun) -> str:
        """The status the intake recorded before its move to in progress; todo when that was the in-progress status
        (a re-take), which list_assigned_todo would never list. The statuses are the run's repo's, as the intake's."""
        status = run.facts.get("status", "")
        project_id, _, repo_id = run.scope.partition("/")
        tracker_cfg = self._projects[project_id].repos[repo_id].tracker
        if tracker_cfg.provider == "jira":
            todo, in_progress = tracker_cfg.jira.statuses.todo, tracker_cfg.jira.statuses.in_progress
        else:
            todo, in_progress = "todo", "in_progress"
        return todo if status and status.casefold() == in_progress.casefold() else status


def _handoff(run: SkillRun, old_repo: str, text: str) -> str:
    """handoff.md of Move's new run, beside its ticket files: where the ticket came from, the old run's outcome and its
    last message about it, as relayed to the operator."""
    outcome = f"\n\nIts outcome there: {run.outcome}" if run.outcome else ""
    return (f"# Handoff from {old_repo}\n\nThis ticket was moved here from the repo {old_repo}.{outcome}\n\n"
            f"## Cleave's last message about this run (as relayed to the operator)\n\n{text}\n")


def _comment(run: SkillRun, *, restored: bool, tried: bool) -> str:
    """Cleave's own words, in English: the session's text is in the operator's language. `restored`: whether the
    ticket's earlier status was written back; `tried`: whether its transition was made at all (one that raised may
    have moved the ticket part of the way)."""
    repo_id = run.scope.partition("/")[2]
    if run.state == "no_change":
        outcome = f" ({run.outcome})" if run.outcome else ""
        text = f"Cleave: {repo_id} has nothing to change for this ticket{outcome}."
    else:
        text = f"Cleave stopped work on this ticket in {repo_id}."
    if restored:
        text += " The ticket is back in its earlier status."
    elif tried:
        text += " The ticket's earlier status could not be restored."
    else:
        text += " The ticket's status was not changed."
    return f"{text}\n\n{run.status_line}" if run.status_line else text


async def _write(problems: list[str], key: str, what: str, write) -> bool:
    """Whether the write landed; a failure is one line in `problems`, and logged by its class only."""
    try:
        await write
    except Exception as e:
        logger.warning("Ticket move of %s: %s: %s", key, what, _said(e))
        problems.append(f"{what}: {_said(e)}")
        return False
    return True
