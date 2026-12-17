"""RunsBoard: the dashboard's read-only view of the skill runs, one card of facts per run.

It changes no run: a press goes through SkillActions, whose offers() say which actions a card shows.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import datetime, timedelta

from orchestrator.reviewer.service import utcnow
from orchestrator.skillflow.actions import MOVED_REASON, UNSORTED_REASON, SkillActions, version_of
from orchestrator.skillflow.assigned_store import AssignedStore
from orchestrator.skillflow.models import DONE_STATES, ENDED_STATES, RUN_STATES, SkillRun
from orchestrator.skillflow.store import SkillStore

logger = logging.getLogger(__name__)

DONE_WINDOW = timedelta(days=7)
DONE_LIMIT, OLDER_LIMIT = 50, 200
_WAITS_FOR = {"waiting": "you", "stopped": "you", "interrupted": "you", "no_change": "you",
              "queued": "cleave", "running": "cleave", "gates": "cleave", "deferred": "cleave"}
# The layer's typed reply is the card's reply box.
_OFFER_NAMES = {"text": "reply"}
# A Jira key: the board's take (dashboard/runs_api.py) takes no other (Trello's cards are not taken from the
# board), so Take again is offered only for one.
TAKE_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_]*-[0-9]+")
# A clean move's reason, for any repo.
_MOVED = re.compile(re.escape(MOVED_REASON).replace(re.escape("{repo}"), ".+"))


class RunsBoard:
    def __init__(self, store: SkillStore, actions: SkillActions, *,
                 ticket_url: Callable[[str, str], str] = lambda scope, key: "",
                 in_reviews: Callable[[str], bool] = lambda scope: False,
                 take_scopes: frozenset[str] = frozenset(),
                 notes_dir: Callable[[SkillRun], str] = lambda run: "",
                 assigned: AssignedStore | None = None,
                 now: Callable[[], datetime] = utcnow) -> None:
        self._store = store
        self._actions = actions
        self._ticket_url = ticket_url
        self._in_reviews = in_reviews    # (scope): reviewer mode serves the repo, so a PR opens in Reviews
        self._take_scopes = take_scopes  # the scopes the board's take serves: a dropped or failed run is taken again
        self._notes_dir = notes_dir
        self._assigned = assigned        # the To do column's stored lists; None: no column
        self._now = now

    def overview(self, older: bool = False) -> dict:
        if older:
            runs = self._store.board(None, OLDER_LIMIT)
        else:
            runs = self._store.board(self._now() - DONE_WINDOW, DONE_LIMIT)
        cards = (self._built(run, self._card) for run in runs)
        return {"runs": [card for card in cards if card is not None], "take": bool(self._take_scopes),
                "todo": self._todo()}

    def _todo(self) -> list[dict]:
        if self._assigned is None:
            return []
        active = {(run.scope.split("/", 1)[0], run.ticket_id)
                  for run in self._store.in_states(tuple(s for s in RUN_STATES if s not in ENDED_STATES))}
        todo = []
        for project in self._assigned.projects():
            read = self._assigned.read_of(project)
            # A ticket taken since the poll (its run is In progress now) is not shown twice.
            cards = [{"key": t.key, "url": t.url, "summary": t.summary, "status": t.status, "priority": t.priority,
                      "issue_type": t.issue_type, "offers": list(t.offers), "blocked": t.blocked}
                     for t in self._assigned.listed(project) if (project, t.key) not in active]
            # Hidden from Unsorted by the operator: shown apart, to be put back.
            hidden = [{"key": t.key, "url": t.url, "summary": t.summary, "status": t.status}
                      for t in self._assigned.hidden(project)]
            todo.append({"project": project, "read_at": read.read_at if read else "",
                         "error": read.error if read else "", "cards": cards, "hidden": hidden})
        return todo

    def card(self, run_id: str) -> dict | None:
        """The run's card with the panel's detail; None for a run not known or not read."""
        run = self._store.run(run_id)
        return None if run is None else self._built(run, self._detail)

    def _detail(self, run: SkillRun) -> dict:
        return {
            **self._card(run),
            "text": run.shown.get("text", ""), "shown_at": run.shown.get("at", ""), "model": run.model,
            "turns": run.turns, "tokens_in": run.tokens_in, "tokens_out": run.tokens_out,
            "started_at": run.started_at, "notes_dir": self._notes_dir(run),
        }

    def _card(self, run: SkillRun) -> dict:
        done = run.state in DONE_STATES
        offers = [_OFFER_NAMES.get(what, what) for what in self._actions.offers(run)]
        if self._takes_again(run):
            offers.append("take")
        return {
            "id": run.id, "scope": run.scope, "ticket_id": run.ticket_id, "summary": run.summary,
            "ticket_url": self._ticket_url(run.scope, run.ticket_id), "skill": run.skill, "state": run.state,
            "phase": run.phase, "column": "done" if done else "progress",
            "waits_for": "" if done else _WAITS_FOR.get(run.state, ""),
            "since": version_of(run), "version": version_of(run), "reason": run.reason, "outcome": run.outcome,
            "retry_at": run.retry_at, "review_step": run.review.get("step", "") if run.phase == "review" else "",
            # A card message still on its way to Telegram: the card shows what is older than it.
            "sending": any(entry.get("card", True) for entry in run.outbox),
            "pr_number": run.pr_number, "pr_url": run.pr_url, "pr_in_reviews": self._in_reviews(run.scope),
            "offers": offers, "has_text": bool(run.shown.get("text")),
            "targets": self._actions.targets(run),
        }

    def _built(self, run: SkillRun, build: Callable[[SkillRun], dict]) -> dict | None:
        # A row the store read but whose card cannot be built (a `shown` or `review` stored as null or a list) is
        # skipped as the store skips a damaged row: one run must not take the page down.
        try:
            return build(run)
        except (ValueError, TypeError, AttributeError) as e:
            logger.warning("Skill run %s not read: %s", run.id, type(e).__name__)
            return None

    def _takes_again(self, run: SkillRun) -> bool:
        """A dropped or failed run whose ticket the board may take again: its scope is served, its key is one the
        take accepts, no run of the ticket still holds it, and the operator did not send it back to Unsorted or move
        it to another repo (a take into this repo would undo that). Only the clean outcomes' reasons: a move or
        unsort that failed, or was cut short, may have left the ticket labelled for this repo."""
        moved = run.reason == UNSORTED_REASON or _MOVED.fullmatch(run.reason) is not None
        return (run.state in ENDED_STATES and not moved and run.scope in self._take_scopes
                and TAKE_KEY.fullmatch(run.ticket_id) is not None
                and all(other.state in ENDED_STATES
                        for other in self._store.runs_for_ticket(run.scope, run.ticket_id)))
