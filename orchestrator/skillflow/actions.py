"""SkillActions: the operator's actions on a skill run (Approve, a typed reply, Drop, Close), each one compare-and-set
on the run, for every place a run is acted on: Telegram's replies and taps (SkillReplies) and the dashboard's board.

The layer decides whether the run, as read, takes the action (check), and takes it (take): one SkillStore.claim, so a
second press finds nothing to take; then the runner's wake and SkillChat.settle on the run's message. It returns an
Outcome, a code with the values its text needs and never a rendered text: each caller renders it (outcome_text) in
the language it answers in. What touches the run's Telegram message (settle's buttons, the dashboard's line) is built
in the run's language (language_of), also when the press came from the dashboard, whose requests run in English.

Close ends a run that changed nothing (no_change). Back to Unsorted (unsort) and Move take a parked run that never
pushed: the claim drops it, then TicketMoves undoes the ticket's take, and Move takes the ticket into another repo.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from orchestrator.reviewer.service import utcnow
from orchestrator.skillflow.chat import SkillChat
from orchestrator.skillflow.models import (
    DROPPABLE_STATES,
    FINAL_STATES,
    MOVABLE_STATES,
    PARKED_STATES,
    REPLY_STATES,
    SkillRun,
)
from orchestrator.skillflow.moves import MoveResult, TicketMoves
from orchestrator.skillflow.store import SkillStore
from orchestrator.tg_i18n import ENGLISH, N_, telegram_language, tr

logger = logging.getLogger(__name__)

ACTIONS = ("approve", "text", "drop", "close", "unsort", "move")
# The states each action moves on.
_TAKES = {"approve": PARKED_STATES, "text": REPLY_STATES, "drop": DROPPABLE_STATES, "close": ("no_change",),
          "unsort": MOVABLE_STATES, "move": MOVABLE_STATES}
# Literal N_() arguments: the catalogue's test finds msgids only as literals.
_LABELS = {"approve": N_("Approve"), "drop": N_("Drop"), "text": N_("Reply"), "close": N_("Close"),
           "unsort": N_("Back to Unsorted"), "move": N_("Move")}
# The reasons of a run unsort or move dropped: the claim's while the ticket's writes are under way (left as they are
# by a press cut short), then the outcome's. Only the two clean ones say the ticket left its repo for good.
UNSORTING_REASON = "returning to unsorted by the operator"
MOVING_REASON = "moving to {repo} by the operator"
UNSORTED_REASON = "back to unsorted by the operator"
MOVED_REASON = "moved to {repo} by the operator"


@dataclass(frozen=True)
class Outcome:
    done: bool
    code: str    # a done code or a refusal code
    values: dict[str, str] = field(default_factory=dict)   # what the text needs: branch, phase or state
    run: SkillRun | None = None   # the run as taken, when done


def version_of(run: SkillRun) -> str:
    """What a card drawn from the run holds it by: the time it entered its state, or, for a run stored before
    state_at, its updated_at."""
    return run.state_at or run.updated_at


def outcome_text(outcome: Outcome) -> str:
    """The outcome's answer, in the current Telegram language."""
    code, values = outcome.code, outcome.values
    if code == "not_known":
        return tr("This skill run is not known; nothing was done.")
    if code == "unreadable":
        return tr("This skill run cannot be read; nothing was done.")
    if code == "moved_on":
        return tr("The run has moved on since this card was drawn; nothing was done.")
    if code == "state":
        return _state_line(values["state"])
    if code == "unsent":
        return tr("This run's newest message has not gone out yet; nothing was done. Wait for it.")
    if code == "dropped":
        return tr("Dropped. Nothing was pushed.")
    if code == "dropped_pushed":
        return tr("Dropped. The branch {branch} is on the forge; Cleave pushes nothing more.", branch=values["branch"])
    if code == "dropped_push_started":
        return tr("Dropped. A push of {branch} was started and may have reached the forge; Cleave pushes nothing"
                  " more.", branch=values["branch"])
    if code == "closed":
        return tr("Closed. Nothing was pushed.")
    if code == "closed_pushed":
        return tr("Closed. The branch {branch} is on the forge; Cleave pushes nothing more.", branch=values["branch"])
    if code == "closed_push_started":
        return tr("Closed. A push of {branch} was started and may have reached the forge; Cleave pushes nothing"
                  " more.", branch=values["branch"])
    if code == "review_reply":
        return tr("The plan review continues; your reply was not passed to the session. Reply to the stop before code"
                  " when it comes.")
    if code == "review_continues":
        return tr("The plan review continues; the stop before code comes next.")
    if code == "replied":
        return tr("Got it — the session continues with your reply.")
    if code == "approved":
        return tr("Approved — the session goes on.")
    if code == "continuing":
        return tr("Continuing from the {phase} step.", phase=values["phase"])
    if code == "unsorted":
        # A write that failed may be the label's removal: then the ticket is not back in Unsorted.
        return _not_done(tr("Not all of it is done.") if values.get("problems") else tr("Back in Unsorted."), values)
    if code == "moved":
        return _not_done(tr("Moved to {repo}; a new run is queued.", repo=values["repo"]), values)
    if code == "move_fell_back":
        # As unsort's: a write that failed may be a label's, so the ticket is not said to be back in Unsorted.
        if values.get("problems"):
            return _not_done(tr("Not moved to {repo}: {reason}. Not all of it is done.", repo=values["repo"],
                                reason=values["reason"]), values)
        return tr("Not moved to {repo}: {reason}. The ticket is back in Unsorted.", repo=values["repo"],
                  reason=values["reason"])
    if code == "move_not_done":
        return _not_done(tr("Not moved to {repo}: {reason}.", repo=values["repo"], reason=values["reason"]), values)
    if code == "no_target":
        return tr("{repo} cannot take this ticket now; nothing was done.", repo=values["repo"])
    if code == "no_target_given":
        return tr("Pick a repo to move the ticket to; nothing was done.")
    if code == "pushed":
        return tr("This run pushed {branch}; it cannot go back to Unsorted or move; nothing was done.",
                  branch=values["branch"])
    if code == "unmovable":
        return tr("This ticket cannot leave {repo} from here; nothing was done.", repo=values["repo"])
    raise ValueError(f"unknown outcome code {code!r}")


class SkillActions:
    def __init__(self, store: SkillStore, chat: SkillChat, wake: Callable[[], None],
                 now: Callable[[], datetime] = utcnow, *,
                 language_of: Callable[[str], str] = lambda scope: ENGLISH,
                 moves: TicketMoves | None = None) -> None:
        self._store = store
        self._chat = chat
        self._wake = wake  # the runner's: a run queued here starts without waiting out the runner's idle wait
        self._now = now
        self._language_of = language_of  # (scope): the run's language, for what touches its Telegram message
        self._moves = moves  # Back to Unsorted and Move: neither is taken without it

    def check(self, run: SkillRun, what: str) -> Outcome | None:
        """Why the run as read does not take `what`, or None when it does. No await: see take."""
        if run.state not in _TAKES[what]:
            return Outcome(False, "state", {"state": run.state})
        if what in ("approve", "drop") and any(entry.get("buttons") for entry in run.outbox):
            # The run's newest question or stop is still to go out, and ask_message_ids name the one before it.
            return Outcome(False, "unsent")
        if what in ("unsort", "move") and (run.pushed or run.push_branch):
            # The branch may be on the forge: the ticket is not handed back as if nothing happened.
            return Outcome(False, "pushed", {"branch": run.branch or run.push_branch})
        if what in ("close", "unsort", "move") and any(entry.get("card", True) for entry in run.outbox):
            # These are pressed on what the card shows: not while a newer message of the run is still to go out.
            return Outcome(False, "unsent")
        return None

    async def take(self, run: SkillRun, what: str, text: str = "", target: str = "") -> Outcome:
        """`what` on the run as read, which check() let through: the claim, for unsort and move the ticket's moves,
        the runner's wake and the settle of the run's message; or, when the claim is lost, the run as it is now.
        `target`: move's repo."""
        # Correct only because no await falls between the caller's read and check and the claim below: the daemon's
        # one event loop runs no tap or keeper cycle in between. Keep it that way, or the verdict can be claimed
        # meanwhile.
        state, changes, code, values = _move(run, what, text, target)
        # From the state read, not any of _TAKES: the changes were chosen for that state alone.
        taken = self._store.claim(run.id, (run.state,), self._now().isoformat(), state, **changes)
        if taken is None:  # another reply, a tap, a press or the runner moved it since the read
            current = self._store.run(run.id)
            return Outcome(False, "unreadable") if current is None else Outcome(False, "state",
                                                                                {"state": current.state})
        try:
            if what in ("unsort", "move"):
                # Held from the claim, with no await between: the run is dropped now, and a take of the ticket before
                # the writes end would be undone by them. Move's own take passes the hold.
                with self._moves.hold(run):
                    code, values = await self._moved(run, what, target)
                # The claim's reason named no outcome: the run's now says how the ticket's writes ended.
                taken = self._store.claim(run.id, ("dropped",), self._now().isoformat(), "dropped",
                                          reason=_outcome_reason(code, values)) or taken
        finally:
            # The run is dropped whatever the ticket's writes did: its message loses its buttons all the same.
            self._wake()
            # The buttons settle leaves are labelled in the run's language, whoever pressed.
            with telegram_language(self._language_of(run.scope)):
                await self._chat.settle(taken)
        return Outcome(True, code, values, taken)

    async def _moved(self, run: SkillRun, what: str, target: str) -> tuple[str, dict[str, str]]:
        """Unsort's or move's writes on the claimed run's ticket, and the outcome's code and values; a write that
        raises is one problem, never the press's failure."""
        try:
            if what == "unsort":
                # The run as read, not as taken: the ticket's comment is worded by the state it stopped in.
                result = await self._moves.unsort(run)
            else:
                result = await self._moves.move(run, target, run.shown.get("text", ""))
        except Exception as e:
            logger.warning("Skill run %s: %s of its ticket failed: %s", run.id, what, type(e).__name__)
            result = MoveResult(False, (f"internal error: {type(e).__name__}",), "", False, "internal error")
        return _moved(what, result, target)

    async def act(self, run_id: str, what: str, *, text: str = "", version: str | None = None,
                  target: str = "") -> Outcome:
        """`what` on the run `run_id`, held by `version` (version_of the run the press was made on) when given;
        `target`: move's repo."""
        # No await before take's claim: the read, the version and check are synchronous.
        run = self._store.run(run_id)
        if run is None:
            return Outcome(False, "not_known")
        if version is not None and version != version_of(run):
            return Outcome(False, "moved_on")
        refusal = self._refusal(run, what, target or "")
        if refusal is not None:
            return refusal
        return await self.take(run, what, text, target)

    def refusal(self, run: SkillRun, what: str, target: str = "") -> Outcome | None:
        """Why the run as read does not take `what` pressed on one of its messages (`target`: move's repo), or None
        when it does: check(), and unsort's and move's own refusals. An Approve with no asking message out is the
        caller's to answer, by the message pressed. No await: see take."""
        return self.check(run, what) if what == "approve" else self._refusal(run, what, target)

    def offers(self, run: SkillRun) -> tuple[str, ...]:
        """The actions, of ACTIONS, that act would not refuse on the run as read: move with one of its targets."""
        return tuple(what for what in ACTIONS if self._refusal(run, what, offering=True) is None)

    def targets(self, run: SkillRun) -> list[str]:
        """The repos move takes the run's ticket into."""
        return [] if self._moves is None else self._moves.targets(run)

    async def announce(self, what: str, outcome: Outcome) -> None:
        """The line of the run's live message after a dashboard press that did something, in the run's language.
        Never raises: the press is done."""
        if not outcome.done:
            return
        run = outcome.run
        try:
            with telegram_language(self._language_of(run.scope)):
                line = tr("🖥 Dashboard: {command} — {outcome}", command=tr(_LABELS[what]),
                          outcome=outcome_text(outcome))
            if not await self._chat.note(run, line):
                logger.warning("Skill run %s: the dashboard's line is not in its live message", run.id)
        except Exception as e:
            logger.warning("Skill run %s: the dashboard's line not sent: %s", run.id, type(e).__name__)

    def _refusal(self, run: SkillRun, what: str, target: str = "", *, offering: bool = False) -> Outcome | None:
        """check(), and an Approve by the run's id on a run with no asking message out (a row of an older version):
        Telegram cannot approve it either. Not check's: SkillReplies answers that case by the message tapped.
        For unsort and move, a layer without TicketMoves or a run whose repo left its project, and for move a
        `target` not given or not among the targets (`offering`: any target, as offers asks)."""
        refusal = self.check(run, what)
        if refusal is None and what == "approve" and not run.ask_message_ids:
            return Outcome(False, "unsent")
        if refusal is None and what in ("unsort", "move") and (self._moves is None or not self._moves.knows(run)):
            return Outcome(False, "unmovable", {"repo": run.scope.partition("/")[2]})
        if refusal is None and what == "move":
            targets = self._moves.targets(run)
            if offering:
                if not targets:
                    return Outcome(False, "no_target", {"repo": ""})
            elif not target:
                return Outcome(False, "no_target_given")
            elif target not in targets:
                return Outcome(False, "no_target", {"repo": target})
        return refusal


def _move(run: SkillRun, what: str, text: str, target: str) -> tuple[str, dict, str, dict[str, str]]:
    """The run's new state, the changes that go with it, and the outcome's code and values, for `what` on the run
    in its state. Unsort's and move's code and values are take's, from the ticket's moves."""
    if what == "unsort":
        return "dropped", {"reason": UNSORTING_REASON}, "", {}
    if what == "move":
        return "dropped", {"reason": MOVING_REASON.format(repo=target)}, "", {}
    if what in ("drop", "close"):
        name = "dropped" if what == "drop" else "closed"
        changes = {"reason": f"{name} by the operator"}
        # By what happened, not the phase: a reply sends a run stopped after its push back to the work step.
        if run.pushed:
            return "dropped", changes, f"{name}_pushed", {"branch": run.branch}
        if run.push_branch:   # a push that raised, or was cut by a restart
            return "dropped", changes, f"{name}_push_started", {"branch": run.push_branch}
        return "dropped", changes, name, {}
    # A fresh deferral count, on a reply as on Approve: a run stopped after its third deferral in a row would stop
    # again at the first new limit.
    if run.phase == "review":
        # The stop held for its plan review has not reached the operator: until its message, the author's session
        # gets nothing but the reader's findings, so neither an approval nor a reply is kept for it.
        return "queued", {"deferrals": 0}, "review_reply" if what == "text" else "review_continues", {}
    if what == "text":
        # Back to the work step: the publish steps never read `pending`, so a reply kept for a later step would be
        # lost; and the reply, not an earlier approval, is what the next turn says.
        return "queued", {"pending": text, "approved": False, "phase": "work", "deferrals": 0}, "replied", {}
    if run.state == "waiting" or _skills_stop(run):
        # The skill waits for an "ok" at its stops as at its questions (seen live: the bare "Continue where you
        # stopped." on a stop was taken as consent to implement a plan the operator had not seen).
        return "queued", {"approved": True, "pending": ""}, "approved", {}
    return "queued", {"deferrals": 0}, "continuing", {"phase": run.phase}


def _moved(what: str, result: MoveResult, target: str) -> tuple[str, dict[str, str]]:
    """The outcome's code and values for what TicketMoves did; the run is dropped in every case."""
    problems = "; ".join(result.problems)
    if what == "unsort":
        return "unsorted", {"problems": problems}
    if result.taken:
        return "moved", {"repo": target, "problems": problems}
    code = "move_fell_back" if result.fell_back else "move_not_done"
    return code, {"repo": target, "reason": result.reason, "problems": problems}


def _outcome_reason(code: str, values: dict[str, str]) -> str:
    """The dropped run's reason by how unsort's or move's writes ended."""
    if code == "unsorted":
        return f"{UNSORTED_REASON}; not all done" if values["problems"] else UNSORTED_REASON
    if code == "moved":
        return MOVED_REASON.format(repo=values["repo"])
    if code == "move_fell_back":
        # As unsort's: a write that failed may be a label's, so the ticket is not said to be back in Unsorted.
        return f"move to {values['repo']} failed; " + ("not all done" if values["problems"] else "back to unsorted")
    return f"move to {values['repo']} not done"


def _not_done(text: str, values: dict[str, str]) -> str:
    """`text`, and the writes that failed, when any: moves.py's English lines, inserted as they are."""
    if not values.get("problems"):
        return text
    return f'{text} {tr("Not done: {problems}.", problems=values["problems"])}'


def _skills_stop(run: SkillRun) -> bool:
    """The skill's stop that takes an ok: it parks the run in its work step with no reason. A skill's stop with a
    change parks in the commit step with a reason, as Cleave's own stops do."""
    return run.state == "stopped" and run.phase == "work" and not run.reason


def _state_line(state: str) -> str:
    if state in FINAL_STATES:
        return tr("The run is finished ({state}); nothing was done.", state=state)
    return tr("The run is working ({state}); nothing was done. Reply again when it stops.", state=state)
