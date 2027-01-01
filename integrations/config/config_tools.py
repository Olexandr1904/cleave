"""Config management tools for the project-setup-agent.

Provides validation and CRUD operations on Cleave project config files
in the config-live/ directory.
"""

from __future__ import annotations

import re
import shutil
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import yaml

from config.config_loader import ConfigError, resolve_env_vars
from config.environment_file import environment_problem
from config.yaml_edit import error_place, read_yaml

PROJECT_ID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]+$")
VALIDATE_TIMEOUT = 15


def resolve_env_var(value: str) -> str:
    """Resolve ${VAR_NAME} references in a string value.

    Delegates to config.config_loader.resolve_env_vars so that behavior
    stays consistent with the rest of the codebase (including support for
    embedded references like "Bearer ${TOKEN}"). The underlying ConfigError
    is re-raised as ValueError because tool sandbox callers expect a stdlib
    exception type.

    Raises:
        ValueError: If a referenced environment variable is not set.
    """
    if not value:
        return value
    try:
        return resolve_env_vars(value)
    except ConfigError as e:
        raise ValueError(str(e)) from e


def read_project_config(config_dir: str, project_id: str) -> dict[str, Any]:
    """Read a project's full configuration (project.yaml + all repo configs).

    Returns:
        Dict with keys: project (parsed project.yaml), repos (dict of repo_id -> parsed yaml).

    Raises:
        ValueError: If project_id contains characters other than alphanumerics,
            hyphens, or underscores (prevents path traversal from LLM-supplied input).
        FileNotFoundError: If the project directory or project.yaml doesn't exist.
    """
    if not project_id or not PROJECT_ID_PATTERN.fullmatch(project_id):
        raise ValueError(
            f"Invalid project_id '{project_id}': must contain only alphanumerics, "
            f"hyphens, and underscores."
        )

    proj_dir = Path(config_dir) / "projects" / project_id
    project_file = proj_dir / "project.yaml"
    if not project_file.exists():
        raise FileNotFoundError(f"Project '{project_id}' not found at {proj_dir}")

    project_data = yaml.safe_load(project_file.read_text(encoding="utf-8")) or {}

    repos = {}
    repos_dir = proj_dir / "repos"
    if repos_dir.exists():
        for repo_file in sorted(repos_dir.iterdir()):
            if repo_file.suffix in (".yaml", ".yml"):
                repo_data = yaml.safe_load(repo_file.read_text(encoding="utf-8")) or {}
                repo_id = repo_data.get("repo", {}).get("id", repo_file.stem)
                repos[repo_id] = repo_data

    return {"project": project_data, "repos": repos}


def write_project_config(
    config_dir: str, project_id: str, yaml_content: str
) -> dict[str, Any]:
    """Write project.yaml for a project.

    Creates the project directory if needed. Validates the YAML by reading it
    back after writing.

    Raises:
        ValueError: If project_id contains characters other than alphanumerics,
            hyphens, or underscores.

    Returns:
        Dict with keys: success (bool), path (str), error (str, if failed).
    """
    if not project_id or not PROJECT_ID_PATTERN.fullmatch(project_id):
        raise ValueError(
            f"Invalid project_id '{project_id}': must contain only alphanumerics, "
            f"hyphens, and underscores."
        )

    proj_dir = Path(config_dir) / "projects" / project_id
    project_file = proj_dir / "project.yaml"

    try:
        read_yaml(yaml_content)
    except yaml.YAMLError as e:
        return {"success": False, "path": str(project_file), "error": f"the YAML does not read{error_place(e)}"}

    proj_dir.mkdir(parents=True, exist_ok=True)
    project_file.write_text(yaml_content, encoding="utf-8")

    return {"success": True, "path": str(project_file)}


def write_repo_config(
    config_dir: str, project_id: str, repo_id: str, yaml_content: str
) -> dict[str, Any]:
    """Write a repo config file for a project.

    Creates the repos directory if needed. Validates the YAML by reading it
    back after writing.

    Raises:
        ValueError: If project_id or repo_id contains characters other than
            alphanumerics, hyphens, or underscores.

    Returns:
        Dict with keys: success (bool), path (str), error (str, if failed).
    """
    if not project_id or not PROJECT_ID_PATTERN.fullmatch(project_id):
        raise ValueError(
            f"Invalid project_id '{project_id}': must contain only alphanumerics, "
            f"hyphens, and underscores."
        )
    if not repo_id or not PROJECT_ID_PATTERN.fullmatch(repo_id):
        raise ValueError(
            f"Invalid repo_id '{repo_id}': must contain only alphanumerics, "
            f"hyphens, and underscores."
        )

    repos_dir = Path(config_dir) / "projects" / project_id / "repos"
    repo_file = repos_dir / f"{repo_id}.yaml"

    try:
        read_yaml(yaml_content)
    except yaml.YAMLError as e:
        return {"success": False, "path": str(repo_file), "error": f"the YAML does not read{error_place(e)}"}

    repos_dir.mkdir(parents=True, exist_ok=True)
    repo_file.write_text(yaml_content, encoding="utf-8")

    return {"success": True, "path": str(repo_file)}


def write_environment_file(config_dir: str, project_id: str, repo_id: str, content: str,
                           overwrite: bool = False) -> dict[str, Any]:
    """Write projects/<project_id>/repos/<repo_id>.environment.md, beside the repo's YAML.

    Raises:
        ValueError: If project_id or repo_id is not wholly alphanumerics, hyphens, or underscores.

    Returns:
        {"success": True, "path", "backup": None | str}, or {"success": False, "path", "error"} for a text
        environment_problem refuses and for a file already there without `overwrite`. With `overwrite`, the old
        file is first copied to <name>.bak-<YYYY-MM-DD> (the local date; -2, -3... when that name is taken).
    """
    for what, value in (("project_id", project_id), ("repo_id", repo_id)):
        if not PROJECT_ID_PATTERN.fullmatch(value):
            raise ValueError(
                f"Invalid {what} {value!r}: must contain only alphanumerics, hyphens, and underscores."
            )

    path = Path(config_dir) / "projects" / project_id / "repos" / f"{repo_id}.environment.md"
    problem = environment_problem(content)
    if problem:
        return {"success": False, "path": str(path), "error": problem}

    backup = None
    if path.exists():
        if not overwrite:
            return {"success": False, "path": str(path),
                    "error": "already there: write over it only after the operator's yes"}
        stem = f"{path.name}.bak-{date.today().isoformat()}"
        backup = path.with_name(stem)
        n = 2
        while backup.exists():
            backup = path.with_name(f"{stem}-{n}")
            n += 1
        shutil.copyfile(path, backup)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return {"success": True, "path": str(path), "backup": str(backup) if backup else None}


async def validate_jira(
    url: str, token: str, email: str, project_key: str
) -> dict[str, Any]:
    """Validate Jira credentials and project key.

    Hits {url}/rest/api/3/project/{project_key} with Basic auth.

    Returns:
        Dict with keys: success (bool), project_name (str), error (str, if failed).
    """
    url = url.rstrip("/")
    safe_key = quote(project_key, safe="")
    try:
        async with httpx.AsyncClient(
            auth=(email, token),
            timeout=VALIDATE_TIMEOUT,
        ) as client:
            response = await client.get(f"{url}/rest/api/3/project/{safe_key}")
            if response.status_code == 200:
                data = response.json()
                return {"success": True, "project_name": data.get("name", project_key)}
            return {
                "success": False,
                "error": f"Jira returned HTTP {response.status_code} for project '{project_key}'",
                "status": response.status_code,
            }
    except httpx.TimeoutException:
        return {"success": False, "error": f"Connection to {url} timed out"}
    except httpx.RequestError as e:
        return {"success": False, "error": f"Request to {url} failed: {type(e).__name__}"}


async def validate_github(token: str, owner: str, repo: str) -> dict[str, Any]:
    """Validate GitHub token and repo access.

    Hits https://api.github.com/repos/{owner}/{repo} with Bearer token.

    Returns:
        Dict with keys: success (bool), full_name (str), default_branch (str),
        error (str, if failed).
    """
    safe_owner = quote(owner, safe="")
    safe_repo = quote(repo, safe="")
    try:
        async with httpx.AsyncClient(
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=VALIDATE_TIMEOUT,
        ) as client:
            response = await client.get(
                f"https://api.github.com/repos/{safe_owner}/{safe_repo}"
            )
            if response.status_code == 200:
                data = response.json()
                return {
                    "success": True,
                    "full_name": data.get("full_name", f"{owner}/{repo}"),
                    "default_branch": data.get("default_branch", "main"),
                }
            if response.status_code == 403 and (
                response.headers.get("x-ratelimit-remaining") == "0"
                or "rate limit" in response.text.lower()
            ):
                # A rate-limited token is not a token without access: report it as a 429.
                return {"success": False, "error": "GitHub rate limit (HTTP 403)", "status": 429}
            return {
                "success": False,
                "error": f"GitHub returned HTTP {response.status_code} for {owner}/{repo}",
                "status": response.status_code,
            }
    except httpx.TimeoutException:
        return {"success": False, "error": "Connection to GitHub timed out"}
    except httpx.RequestError as e:
        return {"success": False, "error": f"Request to GitHub failed: {type(e).__name__}"}


async def validate_gitlab(
    token: str, project_id: str, url: str = "https://gitlab.com"
) -> dict[str, Any]:
    """Validate GitLab token and project access.

    Hits {url}/api/v4/projects/{project_id} with Private-Token header.

    Returns:
        Dict with keys: success (bool), project_name (str), error (str, if failed).
    """
    url = url.rstrip("/")
    # GitLab accepts either a numeric project ID or a URL-encoded
    # "namespace/project" path; both forms must have slashes encoded.
    safe_project = quote(str(project_id), safe="")
    try:
        async with httpx.AsyncClient(
            headers={"Private-Token": token},
            timeout=VALIDATE_TIMEOUT,
        ) as client:
            response = await client.get(f"{url}/api/v4/projects/{safe_project}")
            if response.status_code == 200:
                data = response.json()
                return {"success": True, "project_name": data.get("name", project_id)}
            return {
                "success": False,
                "error": f"GitLab returned HTTP {response.status_code} for project {project_id}",
                "status": response.status_code,
            }
    except httpx.TimeoutException:
        return {"success": False, "error": f"Connection to {url} timed out"}
    except httpx.RequestError as e:
        return {"success": False, "error": f"Request to {url} failed: {type(e).__name__}"}


_GITLAB_TREE_PER_PAGE = 100
# A .claude directory holds a handful of skills: a listing longer than this is refused, never cut short.
_GITLAB_TREE_MAX_PAGES = 10


class _UnexpectedBody(Exception):
    """A forge answered 200 with a body not of the shape its API gives."""


def _json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        raise _UnexpectedBody from None


def _entries(body: Any, *fields: str) -> list[dict[str, Any]]:
    """`body` when it is a list of objects in which each of `fields` is a string."""
    if not isinstance(body, list) or not all(
        isinstance(e, dict) and all(isinstance(e.get(f), str) for f in fields) for e in body
    ):
        raise _UnexpectedBody
    return body


def _skill_names(paths: list[str]) -> list[str]:
    """The sorted `<name>` of each `<name>/SKILL.md` among file paths given relative to `.claude/skills`."""
    return sorted({p.split("/")[0] for p in paths if p.count("/") == 1 and p.endswith("/SKILL.md")})


async def list_repo_skills(provider: str, token: str, *, branch: str, owner: str = "", repo: str = "",
                           project_id: str = "", url: str = "https://gitlab.com") -> dict[str, Any]:
    """The repo's own skills at `branch`: the names, sorted, of the directories under `.claude/skills/` that hold
    a `SKILL.md`. {"success": True, "skills": [...]} — an empty list only when the forge showed that the branch
    is there and holds no such directory. {"success": False, "error": str, "status"?: int} for every look that
    failed. `provider`: "github" (owner, repo) or "gitlab" (project_id: a path or a numeric id; url)."""
    if provider == "github":
        return await _github_repo_skills(token, owner, repo, branch)
    if provider == "gitlab":
        return await _gitlab_repo_skills(token, project_id, url, branch)
    return {"success": False, "error": f"Unknown provider {provider!r}: expected 'github' or 'gitlab'"}


def _github_failure(response: httpx.Response, what: str) -> dict[str, Any]:
    if response.status_code == 403 and (
        response.headers.get("x-ratelimit-remaining") == "0"
        or "rate limit" in response.text.lower()
    ):
        return {"success": False, "error": "GitHub rate limit (HTTP 403)", "status": 429}
    return {
        "success": False,
        "error": f"GitHub returned HTTP {response.status_code} for {what}",
        "status": response.status_code,
    }


async def _github_repo_skills(token: str, owner: str, repo: str, branch: str) -> dict[str, Any]:
    base = f"https://api.github.com/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
    where = f"{owner}/{repo} at '{branch}'"
    try:
        async with httpx.AsyncClient(
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=VALIDATE_TIMEOUT,
        ) as client:
            # The listing of .claude gives the skills entry's type and, for a directory, its tree's sha.
            response = await client.get(f"{base}/contents/.claude", params={"ref": branch})
            if response.status_code == 404:
                # No .claude, or no such branch (or repo): only the branch tells which.
                found = await client.get(f"{base}/branches/{quote(branch, safe='')}")
                if found.status_code == 200:
                    return {"success": True, "skills": []}
                if found.status_code == 404:
                    return {
                        "success": False,
                        "error": f"GitHub has no branch '{branch}' in {owner}/{repo}, or the token cannot see "
                                 f"the repo (HTTP 404)",
                        "status": 404,
                    }
                return _github_failure(found, f"branch '{branch}' of {owner}/{repo}")
            if response.status_code != 200:
                return _github_failure(response, f".claude in {where}")
            listing = _json(response)
            if isinstance(listing, dict):
                # .claude is not a directory: a file holds no .claude/skills; anything else cannot be told.
                if listing.get("type") == "file":
                    return {"success": True, "skills": []}
                if isinstance(listing.get("type"), str):
                    return {"success": False, "error": f".claude in {where} is a {listing['type']}"}
                raise _UnexpectedBody
            skills = next((e for e in _entries(listing, "name", "type") if e["name"] == "skills"), None)
            if skills is None:
                return {"success": True, "skills": []}
            if skills["type"] != "dir":
                return {"success": False, "error": f".claude/skills in {where} is a {skills.get('type')}, "
                                                   f"not a directory"}
            if not isinstance(skills.get("sha"), str):
                raise _UnexpectedBody
            response = await client.get(
                f"{base}/git/trees/{quote(skills['sha'], safe='')}", params={"recursive": "1"},
            )
            if response.status_code != 200:
                return _github_failure(response, f".claude/skills in {where}")
            tree = _json(response)
            if not isinstance(tree, dict):
                raise _UnexpectedBody
            entries = _entries(tree.get("tree"), "path", "type")
            if tree.get("truncated"):
                return {"success": False, "error": f"GitHub cut short the tree of .claude/skills in {where}"}
            return {"success": True, "skills": _skill_names([e["path"] for e in entries if e["type"] == "blob"])}
    except _UnexpectedBody:
        return {"success": False, "error": f"GitHub answered for {where} with an unexpected body"}
    except httpx.TimeoutException:
        return {"success": False, "error": "Connection to GitHub timed out"}
    except httpx.RequestError as e:
        return {"success": False, "error": f"Request to GitHub failed: {type(e).__name__}"}


async def _gitlab_repo_skills(token: str, project_id: str, url: str, branch: str) -> dict[str, Any]:
    url = url.rstrip("/")
    base = f"{url}/api/v4/projects/{quote(str(project_id), safe='')}/repository"
    where = f"project {project_id} at '{branch}'"
    try:
        async with httpx.AsyncClient(
            headers={"Private-Token": token},
            timeout=VALIDATE_TIMEOUT,
        ) as client:
            # The whole of .claude, so that the skills entry's own type is seen: GitLab may answer a tree
            # request for a path that is a file with 200 and [], which must not read as "no skills".
            # The pages are read by count, not by header (a proxy or GitLab.com may drop x-next-page): a full page
            # is always followed by the next one, a short or empty page ends the listing.
            entries: list[dict[str, Any]] = []
            for page in range(1, _GITLAB_TREE_MAX_PAGES + 1):
                response = await client.get(f"{base}/tree", params={
                    "path": ".claude", "ref": branch, "recursive": "true",
                    "per_page": _GITLAB_TREE_PER_PAGE, "page": page,
                })
                if response.status_code == 404 and page == 1:
                    break
                if response.status_code != 200:
                    return {
                        "success": False,
                        "error": f"GitLab returned HTTP {response.status_code} for .claude in {where}",
                        "status": response.status_code,
                    }
                listed = _entries(_json(response), "path", "type")
                entries += listed
                if len(listed) < _GITLAB_TREE_PER_PAGE:
                    break
            else:
                return {"success": False, "error": f"GitLab's listing of .claude in {where} runs past "
                                                   f"{_GITLAB_TREE_MAX_PAGES} pages"}
            if not entries:
                # No .claude (a 404, or [] on some versions), or no such branch (or project): the branch tells.
                found = await client.get(f"{base}/branches/{quote(branch, safe='')}")
                if found.status_code == 200:
                    return {"success": True, "skills": []}
                if found.status_code == 404:
                    return {
                        "success": False,
                        "error": f"GitLab has no branch '{branch}' in project {project_id}, or the token cannot "
                                 f"see the project (HTTP 404)",
                        "status": 404,
                    }
                return {
                    "success": False,
                    "error": f"GitLab returned HTTP {found.status_code} for branch '{branch}' of project {project_id}",
                    "status": found.status_code,
                }
            kinds = {e["path"]: e["type"] for e in entries}
            prefix = ".claude/skills/"
            # A path under .claude/skills proves the directory as well as its own entry does: the recursive
            # listing is not documented to name directories.
            if ".claude/skills" not in kinds and not any(p.startswith(prefix) for p in kinds):
                return {"success": True, "skills": []}
            if kinds.get(".claude/skills", "tree") != "tree":
                return {"success": False, "error": f".claude/skills in {where} is a {kinds['.claude/skills']}, "
                                                   f"not a directory"}
            return {
                "success": True,
                "skills": _skill_names([p[len(prefix):] for p, k in kinds.items()
                                        if k == "blob" and p.startswith(prefix)]),
            }
    except _UnexpectedBody:
        return {"success": False, "error": f"GitLab answered for {where} with an unexpected body"}
    except httpx.TimeoutException:
        return {"success": False, "error": f"Connection to {url} timed out"}
    except httpx.RequestError as e:
        return {"success": False, "error": f"Request to {url} failed: {type(e).__name__}"}


async def validate_trello(*, api_key: str, token: str, board_id: str) -> dict:
    """Live check: token works AND board is reachable. Returns board lists on success."""
    if not (api_key and token and board_id):
        return {"success": False, "error": "API key, token, and board ID required"}

    async with httpx.AsyncClient(timeout=15) as client:
        try:
            me = await client.get(
                "https://api.trello.com/1/members/me",
                params={"key": api_key, "token": token},
            )
            if me.status_code in (401, 403):
                return {"success": False, "error": "Invalid Trello API key or token", "status": me.status_code}
            me.raise_for_status()

            lists = await client.get(
                f"https://api.trello.com/1/boards/{board_id}/lists",
                params={"key": api_key, "token": token},
            )
            if lists.status_code == 404:
                return {"success": False, "error": f"Board {board_id!r} not found or not accessible", "status": 404}
            if lists.status_code in (401, 403):
                # The token passed /members/me, so it is valid but cannot see this board.
                return {
                    "success": False,
                    "error": f"Trello denied access to board {board_id} (HTTP {lists.status_code})",
                    "status": 403,
                }
            lists.raise_for_status()
            lists_data = lists.json()
        except httpx.HTTPStatusError as e:
            return {
                "success": False,
                "error": f"Trello returned HTTP {e.response.status_code}",
                "status": e.response.status_code,
            }
        except httpx.HTTPError as e:
            # The error text carries the request URL (key and token): class name only.
            return {"success": False, "error": type(e).__name__}

    return {
        "success": True,
        "lists": [
            {"id": l.get("id", ""), "name": l.get("name", ""), "pos": l.get("pos", 0)}
            for l in lists_data
        ],
    }
