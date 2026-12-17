"""Dashboard routes for the Tickets view: the skill runs' cards, a press on one (Approve, Drop, a reply, Close) and the
take of tickets by key. A press goes through SkillActions, the layer Telegram's replies call; after one that did
something, the run's live message in Telegram gets one line, sent after the answer."""
from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from dashboard.reviews_api import _body
from orchestrator.reviewer.service import utcnow
from orchestrator.skillflow.actions import outcome_text
from orchestrator.skillflow.runs_board import TAKE_KEY
from orchestrator.tg_i18n import ENGLISH, telegram_language

logger = logging.getLogger(__name__)

# A card's button names, and the layer's name of each: the reply box is the layer's typed text.
_PRESSES = {"approve": "approve", "drop": "drop", "reply": "text", "close": "close",
           "unsort": "unsort", "move": "move"}
_REPLY_LIMIT = 4000   # Telegram's message limit: a reply typed there is never longer
_MAX_KEYS = 20
# Done (the run is dropped, its Telegram line goes out) but the ticket did not move: the card answers it as refused,
# as it does an unsort with a write that failed (it may be the label's).
_NOT_MOVED = ("move_fell_back", "move_not_done")
# A run's id (SkillStore.add_run: 12 lowercase hex characters); anything else is no run's, and never reaches a log.
_RUN_ID = re.compile(r"[0-9a-f]{1,32}")


def build_run_routes(board: Any, actions: Any,
                     take: Callable[..., Awaitable[dict[str, list[str]]]] | None = None,
                     take_assigned: Any | None = None, assigned: Any | None = None) -> list[Route]:
    async def get_runs(request: Request) -> JSONResponse:
        return JSONResponse(board.overview(request.query_params.get("older") == "1"))

    async def get_run(request: Request) -> JSONResponse:
        run_id = request.query_params.get("id", "")
        card = board.card(run_id) if _RUN_ID.fullmatch(run_id) else None
        if card is None:
            return JSONResponse({"error": "run not known"}, status_code=404)
        return JSONResponse(card)

    async def act(request: Request) -> JSONResponse:
        body = await _body(request)
        if isinstance(body, JSONResponse):
            return body
        run_id, pressed, version, text = body.get("id"), body.get("what"), body.get("version"), body.get("text")
        if not (isinstance(run_id, str) and _RUN_ID.fullmatch(run_id) and isinstance(pressed, str)
                and pressed in _PRESSES and isinstance(version, str)):
            return JSONResponse({"error": "a press needs the run's id, what (approve, drop, reply, close, unsort or"
                                          " move) and the card's version"}, status_code=400)
        if pressed == "reply":
            if not isinstance(text, str) or not text.strip():
                return JSONResponse({"error": "a reply needs a text"}, status_code=400)
            if len(text) > _REPLY_LIMIT:
                return JSONResponse({"error": f"a reply is at most {_REPLY_LIMIT} characters"}, status_code=400)
        repo = body.get("repo")
        if pressed == "move" and not (isinstance(repo, str) and repo):
            return JSONResponse({"error": "a move needs the repo to move the ticket to"}, status_code=400)
        what = _PRESSES[pressed]
        outcome = await actions.act(run_id, what, text=text if what == "text" else "", version=version,
                                    target=repo if what == "move" else "")
        with telegram_language(ENGLISH):
            answer = outcome_text(outcome)
        try:
            card = board.card(run_id)
        except Exception as e:   # the layer has answered: the answer and the line go out without the card
            logger.warning("Skill run %s: its card not built: %s", run_id, type(e).__name__)
            card = None
        known = card or (outcome.run and {"scope": outcome.run.scope, "ticket_id": outcome.run.ticket_id})
        where = f"{known['scope']} {known['ticket_id']}" if known else "not known"
        done = outcome.done and outcome.code not in _NOT_MOVED and not (
            outcome.code == "unsorted" and outcome.values.get("problems"))
        result = "done" if done else f"refused {answer[:300]!r}"
        # Never the reply's text: only the press, the run and Cleave's own answer to a refusal.
        logger.info("Dashboard %s on run %s (%s): %s", pressed, run_id, where, result)
        return JSONResponse(
            {"state": "done" if done else "refused", "text": answer, "card": card},
            # The line in Telegram goes out after the answer: a slow Telegram never holds the card.
            background=BackgroundTask(actions.announce, what, outcome) if outcome.done else None,
        )

    async def take_keys(request: Request) -> JSONResponse:
        body = await _body(request)
        if isinstance(body, JSONResponse):
            return body
        keys = body.get("keys")
        # The count on the list as sent, before duplicates are dropped.
        if not (isinstance(keys, list) and 1 <= len(keys) <= _MAX_KEYS
                and all(isinstance(key, str) and TAKE_KEY.fullmatch(key.strip()) for key in keys)):
            return JSONResponse({"error": f"keys: 1 to {_MAX_KEYS} ticket keys, as ACME-1"}, status_code=400)
        # Take again's: the run's scope ("<project>/<repo>"), with its one key.
        scope = body.get("scope")
        if scope is not None and not isinstance(scope, str):
            return JSONResponse({"error": "scope: a project's repo, as acme/app"}, status_code=400)
        if scope is not None and len(keys) != 1:
            return JSONResponse({"error": "scope goes with one key"}, status_code=400)
        keys = list(dict.fromkeys(key.strip().upper() for key in keys))
        answer = await (take(keys) if scope is None else take(keys, scope=scope))
        logger.info("Dashboard take of %d key(s): %d taken, %d refused", len(keys), len(answer["valid"]),
                    len(answer["invalid"]))
        return JSONResponse({"taken": answer["valid"], "refused": answer["invalid"]})

    async def take_from_todo(request: Request) -> JSONResponse:
        body = await _body(request)
        if isinstance(body, JSONResponse):
            return body
        project, key, repo = body.get("project"), body.get("key"), body.get("repo")
        if not (isinstance(project, str) and project and isinstance(repo, str) and repo
                and isinstance(key, str) and TAKE_KEY.fullmatch(key)):
            return JSONResponse({"error": "a take from To do needs the project, the ticket's key (as ACME-1) and the"
                                          " repo"}, status_code=400)
        answer = await take_assigned(project, key, repo)
        result = "not listed" if answer is None else answer.state
        logger.info("Dashboard take-assigned %s %s → %s: %s", project, key, repo, result)
        if answer is None:
            return JSONResponse({"error": f"{key} is not in the To do list of {project}."}, status_code=400)
        return JSONResponse({"state": answer.state, "text": answer.text})

    async def hide_or_unhide(request: Request, hide: bool) -> JSONResponse:
        body = await _body(request)
        if isinstance(body, JSONResponse):
            return body
        project, key = body.get("project"), body.get("key")
        if not (isinstance(project, str) and project and isinstance(key, str) and TAKE_KEY.fullmatch(key)):
            return JSONResponse({"error": "needs the project and the ticket's key (as ACME-1)"}, status_code=400)
        if hide:
            done = assigned.hide(project, key, utcnow().isoformat())
            text = "Hidden." if done else f"Not in the Unsorted list of {project}."
        else:
            done = assigned.unhide(project, key)
            text = "Back in Unsorted after the next read." if done else "Not hidden."
        logger.info("Dashboard %s %s %s: %s", "hide" if hide else "unhide", project, key,
                    "done" if done else "refused")
        return JSONResponse({"state": "done" if done else "refused", "text": text})

    async def hide(request: Request) -> JSONResponse:
        return await hide_or_unhide(request, True)

    async def unhide(request: Request) -> JSONResponse:
        return await hide_or_unhide(request, False)

    routes = [
        Route("/api/runs", get_runs, methods=["GET"]),
        Route("/api/runs/run", get_run, methods=["GET"]),
        Route("/api/runs/act", act, methods=["POST"]),
    ]
    if take is not None:
        routes.append(Route("/api/runs/take", take_keys, methods=["POST"]))
    if take_assigned is not None:
        routes.append(Route("/api/runs/take-assigned", take_from_todo, methods=["POST"]))
    if assigned is not None:
        routes.append(Route("/api/runs/hide", hide, methods=["POST"]))
        routes.append(Route("/api/runs/unhide", unhide, methods=["POST"]))
    return routes
