"""Embedded web server for the Cleave dashboard."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import aiosqlite
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route
from starlette.staticfiles import StaticFiles

from dashboard.event_store import EventStore
from dashboard.events import EventBus
from dashboard.web_guard import GuardMiddleware

logger = logging.getLogger(__name__)




class _RevalidatedStaticFiles(StaticFiles):
    """Static files the browser revalidates each time (their ETag keeps that cheap): the dashboard's ES modules
    change together, and a heuristically cached old module linked to a new one blanks the whole app."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def create_app(
    bus: EventBus,
    store: EventStore,
    workspace_base_dir: str = "",
    mode_handler: Any | None = None,
    global_config: Any | None = None,
    projects: dict[str, Any] | None = None,
    config_dir: str | None = None,
    switches: Any | None = None,
    credential_health: Any | None = None,
    reviewer: Any | None = None,
    allowed_networks: list[str] | None = None,
    allowed_hosts: tuple[str, ...] | list[str] = (),
    reviewer_actions: Any | None = None,
    reviewer_replies: Any | None = None,
    quiet_hours: Any | None = None,
    runs: Any | None = None,
    run_actions: Any | None = None,
    run_take: Any | None = None,
    run_take_assigned: Any | None = None,
    run_assigned: Any | None = None,
    open_runs: Callable[[], list] | None = None,
    setup: Any | None = None,
    restart_routes: list | None = None,
    repo_settings_routes: list | None = None,
    tree: Callable[[], dict] | None = None,
) -> Starlette:
    """Create the Starlette dashboard application."""

    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "events": await store.count()})

    async def get_events(request: Request) -> JSONResponse:
        limit = int(request.query_params.get("limit", "100"))
        offset = int(request.query_params.get("offset", "0"))
        project_id = request.query_params.get("project_id")
        ticket_id = request.query_params.get("ticket_id")
        events = await store.query_recent(
            limit=limit, offset=offset,
            project_id=project_id, ticket_id=ticket_id,
        )
        return JSONResponse({"events": events})

    async def get_projects(request: Request) -> JSONResponse:
        projects = await store.get_projects()
        return JSONResponse({"projects": projects})

    async def get_project_tickets(request: Request) -> JSONResponse:
        project_id = request.path_params["project_id"]
        tickets = await store.get_tickets(project_id=project_id)
        return JSONResponse({"tickets": tickets})

    async def get_ticket_events(request: Request) -> JSONResponse:
        ticket_id = request.path_params["ticket_id"]
        limit = int(request.query_params.get("limit", "200"))
        events = await store.query_recent(ticket_id=ticket_id, limit=limit)
        return JSONResponse({"events": events})

    async def credentials_health(request: Request) -> JSONResponse:
        if credential_health is None:
            return JSONResponse({"credentials": [], "checked_at": None})
        if request.query_params.get("refresh") == "1":
            await credential_health.check_all()
        credentials = [s.to_dict() for s in credential_health.snapshot()]
        checked = [c["checked_at"] for c in credentials if c["checked_at"]]
        return JSONResponse({
            "credentials": credentials,
            "checked_at": max(checked) if checked else None,
        })

    async def get_settings_model(request: Request) -> JSONResponse:
        from dashboard.settings_store import ALLOWED_MODELS, get_model
        async with aiosqlite.connect(store._db_path) as conn:
            current = await get_model(conn)
        return JSONResponse({
            "model": current,
            "options": list(ALLOWED_MODELS),
        })

    async def put_settings_model(request: Request) -> JSONResponse:
        from dashboard.settings_store import set_model
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
        model = body.get("model")
        if not model:
            return JSONResponse({"error": "Missing 'model' field"}, status_code=400)
        try:
            async with aiosqlite.connect(store._db_path) as conn:
                await set_model(conn, model)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse({"model": model})

    async def get_settings_quiet_hours(request: Request) -> JSONResponse:
        from dashboard.settings_store import get_quiet_hours
        async with aiosqlite.connect(store._db_path) as conn:
            return JSONResponse((await get_quiet_hours(conn)).to_dict())

    async def put_settings_quiet_hours(request: Request) -> JSONResponse:
        """Store the window and hand it to the running bot (`quiet_hours`, the adapter's object): the next message
        follows it."""
        from dashboard.settings_store import set_quiet_hours
        from integrations.telegram.quiet_hours import QuietHours
        try:
            quiet = QuietHours.from_dict(await request.json())
        except ValueError as e:  # invalid JSON too
            return JSONResponse({"error": str(e)}, status_code=400)
        async with aiosqlite.connect(store._db_path) as conn:
            await set_quiet_hours(conn, quiet)
        if quiet_hours is not None:
            quiet_hours.update(quiet)
        return JSONResponse(quiet.to_dict())

    async def index(request: Request) -> HTMLResponse:
        html_path = Path(__file__).parent / "static" / "index.html"
        return HTMLResponse(html_path.read_text(encoding="utf-8"))

    routes = [
        Route("/", index),
        Route("/api/health", health),
        Route("/api/events", get_events),
        Route("/api/projects", get_projects),
        Route("/api/health/credentials", credentials_health),
        Route("/api/projects/{project_id}/tickets", get_project_tickets),
        Route("/api/tickets/{ticket_id:path}/events", get_ticket_events),
        Route("/api/settings/model", get_settings_model, methods=["GET"]),
        Route("/api/settings/model", put_settings_model, methods=["PUT"]),
        Route("/api/settings/quiet-hours", get_settings_quiet_hours, methods=["GET"]),
        Route("/api/settings/quiet-hours", put_settings_quiet_hours, methods=["PUT"]),
    ]

    if mode_handler is not None:
        from dashboard.daemon_api import build_daemon_routes
        routes.extend(build_daemon_routes(mode_handler, open_runs or (lambda: []), bus))

    if global_config is not None and projects is not None:
        from dashboard.telegram_language import build_language_routes
        routes.extend(build_language_routes(global_config, projects, config_dir or "config-live"))
        from dashboard.commit_attribution import build_attribution_routes
        routes.extend(build_attribution_routes(global_config, config_dir or "config-live"))

    if switches is not None:
        from dashboard.switches_api import build_switch_routes
        routes.extend(build_switch_routes(switches, lambda: projects or {}))

    if tree is not None:
        from dashboard.tree_api import build_tree_routes
        routes.extend(build_tree_routes(tree))

    if reviewer is not None:
        from dashboard.reviews_api import build_review_routes
        routes.extend(build_review_routes(reviewer, lambda: projects or {}, reviewer_actions, reviewer_replies))


    if runs is not None:
        from dashboard.runs_api import build_run_routes
        routes.extend(build_run_routes(runs, run_actions, run_take, run_take_assigned, run_assigned))

    if setup is not None:
        from dashboard.setup_api import build_setup_routes
        routes.extend(build_setup_routes(
            setup, config_dir=Path(config_dir) if config_dir else Path("config-live"),
            global_chat_id=global_config.telegram.default_chat_id if global_config is not None else ""))

    from dashboard.setup_validate import build_validate_routes
    routes.extend(build_validate_routes(
        config_dir=Path(config_dir) if config_dir else Path("config-live"),
        global_chat_id=global_config.telegram.default_chat_id if global_config is not None else "",
        global_bot_token=global_config.telegram.bot_token if global_config is not None else "",
    ))

    if restart_routes is not None:
        routes.extend(restart_routes)

    if repo_settings_routes is not None:
        routes.extend(repo_settings_routes)

    static_dir = str(Path(__file__).parent / "static")
    guard = Middleware(GuardMiddleware, allowed_networks=allowed_networks, allowed_hosts=allowed_hosts)
    app = Starlette(routes=routes, middleware=[guard])
    app.mount("/static", _RevalidatedStaticFiles(directory=static_dir), name="static")
    return app
