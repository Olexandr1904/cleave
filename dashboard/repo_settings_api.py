"""Dashboard routes of a repo's Settings tab (dashboard/repo_settings.py): GET /api/repo-settings/{org}/{repo},
POST /api/repo-settings/{org}/{repo}/preview and PUT /api/repo-settings/{org}/{repo}."""
from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from dashboard.repo_settings import RepoFileError, RepoSettings
from dashboard.reviews_api import _body


def build_repo_settings_routes(service: RepoSettings) -> list[Route]:
    """GET /api/repo-settings/{org}/{repo}, the payload of a loaded repo: 404 for a repo the daemon has not loaded,
    409 for a YAML that no longer reads. POST …/preview, a change set checked and nothing written. PUT, the change set
    written."""

    async def read(request: Request) -> JSONResponse:
        try:
            payload = service.read(request.path_params["org"], request.path_params["repo"])
        except RepoFileError as e:
            return JSONResponse({"error": str(e)}, status_code=409)
        if payload is None:
            return JSONResponse({"error": "unknown repo"}, status_code=404)
        return JSONResponse(payload)

    async def preview(request: Request) -> JSONResponse:
        """A change set checked and staged, nothing written (spec 5.4), answered as `RepoSettings.preview` says; 403
        for a cross-site request, 400 for a body that is not a JSON object."""
        body = await _body(request)
        if isinstance(body, JSONResponse):
            return body
        status, payload = await service.preview(request.path_params["org"], request.path_params["repo"], body)
        return JSONResponse(payload, status_code=status)

    async def save(request: Request) -> JSONResponse:
        """The change set written (spec 5.4 steps 7-9), answered as `RepoSettings.save` says; 403 for a cross-site
        request, 400 for a body that is not a JSON object."""
        body = await _body(request)
        if isinstance(body, JSONResponse):
            return body
        status, payload = await service.save(request.path_params["org"], request.path_params["repo"], body,
                                             request.client.host if request.client else "unknown")
        return JSONResponse(payload, status_code=status)

    return [Route("/api/repo-settings/{org}/{repo}", read, methods=["GET"]),
            Route("/api/repo-settings/{org}/{repo}/preview", preview, methods=["POST"]),
            Route("/api/repo-settings/{org}/{repo}", save, methods=["PUT"])]
