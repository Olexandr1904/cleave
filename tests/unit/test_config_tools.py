"""Tests for integrations/config/config_tools.py."""

from __future__ import annotations

import json
from datetime import date

import pytest
import yaml

from pathlib import Path

import httpx
import respx

from integrations.config.config_tools import (
    resolve_env_var,
    read_project_config,
    write_project_config,
    write_repo_config,
    validate_jira,
    validate_github,
    validate_gitlab,
    validate_trello,
    list_repo_skills,
    write_environment_file,
)


class TestResolveEnvVar:
    def test_resolves_env_var(self, monkeypatch):
        monkeypatch.setenv("MY_TOKEN", "secret123")
        assert resolve_env_var("${MY_TOKEN}") == "secret123"

    def test_missing_env_var_raises(self):
        with pytest.raises(ValueError, match="not set"):
            resolve_env_var("${NONEXISTENT_VAR_XYZ}")

    def test_plain_string_returned_as_is(self):
        assert resolve_env_var("plain-value") == "plain-value"

    def test_empty_string(self):
        assert resolve_env_var("") == ""

    def test_partial_env_var_not_resolved(self):
        assert resolve_env_var("prefix-${") == "prefix-${"

    def test_embedded_env_var_resolved(self, monkeypatch):
        monkeypatch.setenv("MY_TOKEN", "secret123")
        assert resolve_env_var("Bearer ${MY_TOKEN}") == "Bearer secret123"


class TestReadProjectConfig:
    def test_reads_project_and_repos(self, tmp_path):
        proj_dir = tmp_path / "projects" / "acme"
        proj_dir.mkdir(parents=True)
        repos_dir = proj_dir / "repos"
        repos_dir.mkdir()

        project_yaml = {"project": {"id": "acme", "name": "Acme Corp"}, "jira": {"project_key": "ACM"}}
        (proj_dir / "project.yaml").write_text(yaml.dump(project_yaml))

        repo_yaml = {"repo": {"id": "api", "name": "API Service"}, "vcs": {"provider": "github"}}
        (repos_dir / "api.yaml").write_text(yaml.dump(repo_yaml))

        result = read_project_config(str(tmp_path), "acme")
        assert result["project"]["project"]["id"] == "acme"
        assert len(result["repos"]) == 1
        assert result["repos"]["api"]["repo"]["id"] == "api"

    def test_project_not_found(self, tmp_path):
        (tmp_path / "projects").mkdir()
        with pytest.raises(FileNotFoundError, match="not found"):
            read_project_config(str(tmp_path), "nonexistent")

    @pytest.mark.parametrize(
        "bad_id",
        [
            "../../etc",
            "../etc",
            "foo/bar",
            "foo bar",
            "foo.bar",
            "",
            ".",
            "..",
            "foo\\bar",
        ],
    )
    def test_invalid_project_id_rejected(self, tmp_path, bad_id):
        (tmp_path / "projects").mkdir()
        with pytest.raises(ValueError, match="Invalid project_id"):
            read_project_config(str(tmp_path), bad_id)

    def test_project_id_ending_with_a_line_break_rejected(self, tmp_path):
        proj_dir = tmp_path / "projects" / "beta\n"
        proj_dir.mkdir(parents=True)
        (proj_dir / "project.yaml").write_text("project:\n  id: beta\n")
        with pytest.raises(ValueError, match="Invalid project_id"):
            read_project_config(str(tmp_path), "beta\n")


class TestWriteProjectConfig:
    def test_writes_project_yaml(self, tmp_path):
        yaml_content = yaml.dump({
            "project": {"id": "acme", "name": "Acme Corp", "enabled": True},
            "jira": {"url": "https://acme.atlassian.net", "project_key": "ACM"},
        })
        result = write_project_config(str(tmp_path), "acme", yaml_content)
        assert result["success"] is True

        written = yaml.safe_load(
            (tmp_path / "projects" / "acme" / "project.yaml").read_text()
        )
        assert written["project"]["id"] == "acme"

    def test_creates_directories(self, tmp_path):
        yaml_content = yaml.dump({"project": {"id": "new"}})
        write_project_config(str(tmp_path), "new", yaml_content)
        assert (tmp_path / "projects" / "new" / "project.yaml").exists()

    def test_invalid_yaml_returns_error(self, tmp_path):
        result = write_project_config(str(tmp_path), "bad", "{{invalid yaml: [")
        assert result["success"] is False
        assert "error" in result
        assert not (tmp_path / "projects" / "bad" / "project.yaml").exists()
        assert not (tmp_path / "projects" / "bad").exists()

    @pytest.mark.parametrize("bad_id", ["../etc", "foo/bar", "with space", "", "..", ".hidden"])
    def test_invalid_project_id_rejected(self, tmp_path, bad_id):
        with pytest.raises(ValueError, match="Invalid project_id"):
            write_project_config(str(tmp_path), bad_id, "project: {}\n")

    def test_project_id_ending_with_a_line_break_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="Invalid project_id"):
            write_project_config(str(tmp_path), "beta\n", "project: {}\n")
        assert list(tmp_path.iterdir()) == []


class TestWriteRepoConfig:
    def test_writes_repo_yaml(self, tmp_path):
        yaml_content = yaml.dump({
            "repo": {"id": "api", "name": "API Service"},
            "vcs": {"provider": "github"},
        })
        result = write_repo_config(str(tmp_path), "acme", "api", yaml_content)
        assert result["success"] is True

        written = yaml.safe_load(
            (tmp_path / "projects" / "acme" / "repos" / "api.yaml").read_text()
        )
        assert written["repo"]["id"] == "api"

    def test_creates_directories(self, tmp_path):
        yaml_content = yaml.dump({"repo": {"id": "web"}})
        write_repo_config(str(tmp_path), "acme", "web", yaml_content)
        assert (tmp_path / "projects" / "acme" / "repos" / "web.yaml").exists()

    def test_invalid_yaml_returns_error(self, tmp_path):
        result = write_repo_config(str(tmp_path), "acme", "bad", "{{not yaml")
        assert result["success"] is False
        assert not (tmp_path / "projects" / "acme" / "repos" / "bad.yaml").exists()
        assert not (tmp_path / "projects" / "acme").exists()

    @pytest.mark.parametrize("bad_id", ["../etc", "foo/bar", "with space", "", ".."])
    def test_invalid_project_id_rejected(self, tmp_path, bad_id):
        with pytest.raises(ValueError, match="Invalid project_id"):
            write_repo_config(str(tmp_path), bad_id, "api", "repo: {}\n")

    def test_project_id_ending_with_a_line_break_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="Invalid project_id"):
            write_repo_config(str(tmp_path), "acme\n", "api", "repo: {}\n")
        assert list(tmp_path.iterdir()) == []

    @pytest.mark.parametrize("bad_id", ["../etc", "foo/bar", "with space", "", ".."])
    def test_invalid_repo_id_rejected(self, tmp_path, bad_id):
        with pytest.raises(ValueError, match="Invalid repo_id"):
            write_repo_config(str(tmp_path), "acme", bad_id, "repo: {}\n")

    def test_repo_id_ending_with_a_line_break_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="Invalid repo_id"):
            write_repo_config(str(tmp_path), "acme", "app\n", "repo: {}\n")
        assert list(tmp_path.iterdir()) == []


class TestValidateJira:
    @respx.mock
    async def test_success(self):
        respx.get("https://acme.atlassian.net/rest/api/3/project/ACM").mock(
            return_value=httpx.Response(200, json={"key": "ACM", "name": "Acme Project"})
        )
        result = await validate_jira("https://acme.atlassian.net", "token123", "bot@acme.com", "ACM")
        assert result["success"] is True
        assert result["project_name"] == "Acme Project"

    @respx.mock
    async def test_auth_failure(self):
        respx.get("https://acme.atlassian.net/rest/api/3/project/ACM").mock(
            return_value=httpx.Response(401)
        )
        result = await validate_jira("https://acme.atlassian.net", "bad-token", "bot@acme.com", "ACM")
        assert result["success"] is False
        assert "401" in result["error"] or "auth" in result["error"].lower()

    @respx.mock
    async def test_project_not_found(self):
        respx.get("https://acme.atlassian.net/rest/api/3/project/BAD").mock(
            return_value=httpx.Response(404)
        )
        result = await validate_jira("https://acme.atlassian.net", "token123", "bot@acme.com", "BAD")
        assert result["success"] is False
        assert "404" in result["error"] or "not found" in result["error"].lower()


class TestValidateGitHub:
    @respx.mock
    async def test_success(self):
        respx.get("https://api.github.com/repos/acme/api").mock(
            return_value=httpx.Response(200, json={
                "full_name": "acme/api",
                "default_branch": "main",
            })
        )
        result = await validate_github("token123", "acme", "api")
        assert result["success"] is True
        assert result["full_name"] == "acme/api"
        assert result["default_branch"] == "main"

    @respx.mock
    async def test_auth_failure(self):
        respx.get("https://api.github.com/repos/acme/api").mock(
            return_value=httpx.Response(401)
        )
        result = await validate_github("bad-token", "acme", "api")
        assert result["success"] is False

    @respx.mock
    async def test_repo_not_found(self):
        respx.get("https://api.github.com/repos/acme/nonexistent").mock(
            return_value=httpx.Response(404)
        )
        result = await validate_github("token123", "acme", "nonexistent")
        assert result["success"] is False


class TestValidateGitLab:
    @respx.mock
    async def test_success(self):
        respx.get("https://gitlab.com/api/v4/projects/12345").mock(
            return_value=httpx.Response(200, json={"name": "My Project", "id": 12345})
        )
        result = await validate_gitlab("token123", "12345", "https://gitlab.com")
        assert result["success"] is True
        assert result["project_name"] == "My Project"

    @respx.mock
    async def test_auth_failure(self):
        respx.get("https://gitlab.com/api/v4/projects/12345").mock(
            return_value=httpx.Response(401)
        )
        result = await validate_gitlab("bad-token", "12345", "https://gitlab.com")
        assert result["success"] is False


class TestValidationRequestErrors:
    """Non-ConnectError RequestError subclasses must return a failure dict."""

    @respx.mock
    async def test_jira_read_error_returns_dict(self):
        respx.get("https://acme.atlassian.net/rest/api/3/project/ACM").mock(
            side_effect=httpx.ReadError("connection reset")
        )
        result = await validate_jira(
            "https://acme.atlassian.net", "token", "bot@acme.com", "ACM"
        )
        assert result["success"] is False
        assert "ReadError" in result["error"]

    @respx.mock
    async def test_github_read_error_returns_dict(self):
        respx.get("https://api.github.com/repos/acme/api").mock(
            side_effect=httpx.ReadError("boom")
        )
        result = await validate_github("token", "acme", "api")
        assert result["success"] is False
        assert "ReadError" in result["error"]


class TestValidationPathEncoding:
    """Path segments must be URL-encoded so slashes and other specials don't alter the URL.

    We inspect the actual request path via respx.calls rather than matching on the
    pre-encoded URL (respx normalizes `%2F` back to `/` during URL pattern parsing).
    """

    @respx.mock
    async def test_jira_project_key_with_special_chars_is_encoded(self):
        respx.route(host="acme.atlassian.net").mock(
            return_value=httpx.Response(200, json={"name": "Acme"})
        )
        await validate_jira(
            "https://acme.atlassian.net", "token", "bot@acme.com", "ACM/../admin"
        )
        assert len(respx.calls) == 1
        raw_path = respx.calls.last.request.url.raw_path.decode()
        assert "ACM%2F..%2Fadmin" in raw_path
        assert "/project/ACM/" not in raw_path

    @respx.mock
    async def test_github_owner_with_slash_is_encoded(self):
        respx.route(host="api.github.com").mock(
            return_value=httpx.Response(404)
        )
        await validate_github("token", "acme/evil", "api")
        raw_path = respx.calls.last.request.url.raw_path.decode()
        assert "acme%2Fevil" in raw_path

    @respx.mock
    async def test_gitlab_path_id_is_encoded(self):
        respx.route(host="gitlab.com").mock(
            return_value=httpx.Response(200, json={"name": "API"})
        )
        await validate_gitlab("token", "acme/api", "https://gitlab.com")
        raw_path = respx.calls.last.request.url.raw_path.decode()
        assert "acme%2Fapi" in raw_path


@respx.mock
async def test_validate_github_failure_carries_status():
    respx.get("https://api.github.com/repos/o/r").respond(401)
    assert (await validate_github(token="t", owner="o", repo="r"))["status"] == 401


@respx.mock
async def test_validate_jira_failure_carries_status():
    respx.get("https://x/rest/api/3/project/K").respond(404)
    assert (await validate_jira(url="https://x", token="t", email="e", project_key="K"))["status"] == 404


@respx.mock
async def test_validate_trello_auth_failure_carries_status():
    respx.route(url__startswith="https://api.trello.com/1/members/me").respond(401)
    assert (await validate_trello(api_key="k", token="t", board_id="b"))["status"] == 401


@respx.mock
async def test_validate_github_timeout_has_no_status():
    respx.get("https://api.github.com/repos/o/r").mock(side_effect=httpx.ConnectTimeout("x"))
    assert "status" not in await validate_github(token="t", owner="o", repo="r")


@respx.mock
async def test_validate_trello_http_error_hides_credentials():
    respx.route(url__startswith="https://api.trello.com/1/members/me").respond(200, json={})
    respx.route(url__startswith="https://api.trello.com/1/boards/b/lists").respond(500)
    result = await validate_trello(api_key="KEYSECRET", token="TOKSECRET", board_id="b")
    assert result["status"] == 500
    assert "KEYSECRET" not in repr(result) and "TOKSECRET" not in repr(result)


@respx.mock
async def test_validate_trello_request_error_hides_credentials():
    respx.route(url__startswith="https://api.trello.com/1/members/me").mock(
        side_effect=httpx.ConnectError("https://api.trello.com/1/members/me?key=KEYSECRET&token=TOKSECRET")
    )
    result = await validate_trello(api_key="KEYSECRET", token="TOKSECRET", board_id="b")
    assert result["success"] is False
    assert "KEYSECRET" not in repr(result) and "TOKSECRET" not in repr(result)


@pytest.mark.parametrize("code", [401, 403])
@respx.mock
async def test_validate_trello_board_denied_is_no_access(code):
    respx.route(url__startswith="https://api.trello.com/1/members/me").respond(200, json={})
    respx.route(url__startswith="https://api.trello.com/1/boards/b/lists").respond(code)
    assert await validate_trello(api_key="k", token="t", board_id="b") == {
        "success": False, "error": f"Trello denied access to board b (HTTP {code})", "status": 403,
    }


@pytest.mark.parametrize("headers,body", [
    ({"x-ratelimit-remaining": "0"}, {"message": "Forbidden"}),
    ({}, {"message": "API rate limit exceeded for user ID 1."}),
    ({}, {"message": "You have exceeded a secondary rate limit."}),
])
@respx.mock
async def test_validate_github_rate_limit_403_is_429(headers, body):
    respx.get("https://api.github.com/repos/o/r").respond(403, headers=headers, json=body)
    result = await validate_github(token="t", owner="o", repo="r")
    assert (result["status"], result["error"]) == (429, "GitHub rate limit (HTTP 403)")


@respx.mock
async def test_validate_github_plain_403_stays_403():
    respx.get("https://api.github.com/repos/o/r").respond(
        403, headers={"x-ratelimit-remaining": "4999"}, json={"message": "Must have admin rights"},
    )
    result = await validate_github(token="t", owner="o", repo="r")
    assert (result["status"], result["error"]) == (403, "GitHub returned HTTP 403 for o/r")


# --- list_repo_skills -------------------------------------------------------------------------------------------------

GH_REPO = "/repos/acme/app"
GL_REPO = "/api/v4/projects/12345/repository"

# What lies under .claude/skills in the listing tests, relative to it.
SKILLS_TREE = [
    ("fix-this", "tree"), ("fix-this/SKILL.md", "blob"),
    ("implement-this", "tree"), ("implement-this/SKILL.md", "blob"),
    ("notes", "tree"), ("notes/readme.md", "blob"),
    ("group", "tree"), ("group/nested", "tree"), ("group/nested/SKILL.md", "blob"),
    ("README.md", "blob"),
]


def _github_claude_dir(skills_type: str = "dir") -> list[dict]:
    return [
        {"name": "settings.json", "type": "file", "sha": "f00"},
        {"name": "skills", "type": skills_type, "sha": "5k111"},
    ]


def _github_skills_tree(entries=SKILLS_TREE) -> dict:
    return {"sha": "5k111", "tree": [{"path": p, "type": t} for p, t in entries], "truncated": False}


def _gitlab_claude_tree(entries=SKILLS_TREE) -> list[dict]:
    return [{"path": ".claude/settings.json", "type": "blob"}, {"path": ".claude/skills", "type": "tree"}] + [
        {"path": f".claude/skills/{p}", "type": t} for p, t in entries
    ]


async def _github_skills(branch: str = "main") -> dict:
    return await list_repo_skills("github", "test-token", branch=branch, owner="acme", repo="app")


async def _gitlab_skills(branch: str = "main") -> dict:
    return await list_repo_skills(
        "gitlab", "test-token", branch=branch, project_id="12345", url="https://gitlab.example.com",
    )


@respx.mock
async def test_github_list_repo_skills_lists_the_directories_that_hold_a_skill():
    respx.get(host="api.github.com", path=f"{GH_REPO}/contents/.claude").respond(200, json=_github_claude_dir())
    respx.get(host="api.github.com", path=f"{GH_REPO}/git/trees/5k111").respond(200, json=_github_skills_tree())
    assert await _github_skills() == {"success": True, "skills": ["fix-this", "implement-this"]}


@respx.mock
async def test_gitlab_list_repo_skills_lists_the_directories_that_hold_a_skill():
    respx.get(host="gitlab.example.com", path=f"{GL_REPO}/tree").respond(200, json=_gitlab_claude_tree())
    assert await _gitlab_skills() == {"success": True, "skills": ["fix-this", "implement-this"]}


@respx.mock
async def test_github_list_repo_skills_a_repo_without_the_directory_has_none():
    respx.get(host="api.github.com", path=f"{GH_REPO}/contents/.claude").respond(404, json={"message": "Not Found"})
    respx.get(host="api.github.com", path=f"{GH_REPO}/branches/main").respond(200, json={"name": "main"})
    assert await _github_skills() == {"success": True, "skills": []}


@respx.mock
async def test_github_list_repo_skills_a_claude_dir_without_skills_has_none():
    respx.get(host="api.github.com", path=f"{GH_REPO}/contents/.claude").respond(
        200, json=[{"name": "settings.json", "type": "file", "sha": "f00"}],
    )
    assert await _github_skills() == {"success": True, "skills": []}


@respx.mock
async def test_gitlab_list_repo_skills_a_repo_without_the_directory_has_none():
    respx.get(host="gitlab.example.com", path=f"{GL_REPO}/tree").respond(404, json={"message": "404 Tree Not Found"})
    respx.get(host="gitlab.example.com", path=f"{GL_REPO}/branches/main").respond(200, json={"name": "main"})
    assert await _gitlab_skills() == {"success": True, "skills": []}


@respx.mock
async def test_gitlab_list_repo_skills_an_empty_listing_of_claude_asks_the_branch():
    # Some GitLab versions answer a tree request for a missing path with 200 and [].
    respx.get(host="gitlab.example.com", path=f"{GL_REPO}/tree").respond(200, json=[])
    respx.get(host="gitlab.example.com", path=f"{GL_REPO}/branches/main").respond(200, json={"name": "main"})
    assert await _gitlab_skills() == {"success": True, "skills": []}


@respx.mock
async def test_gitlab_list_repo_skills_a_claude_dir_without_skills_has_none():
    respx.get(host="gitlab.example.com", path=f"{GL_REPO}/tree").respond(
        200, json=[{"path": ".claude/settings.json", "type": "blob"}],
    )
    assert await _gitlab_skills() == {"success": True, "skills": []}


@respx.mock
async def test_github_list_repo_skills_a_missing_branch_is_not_none():
    respx.get(host="api.github.com", path=f"{GH_REPO}/contents/.claude").respond(404, json={"message": "Not Found"})
    branch = respx.get(host="api.github.com").respond(404, json={"message": "Branch not found"})
    result = await _github_skills("release/9.9")
    assert result["success"] is False and result["status"] == 404
    assert "release/9.9" in result["error"]
    assert branch.calls.last.request.url.raw_path.decode() == f"{GH_REPO}/branches/release%2F9.9"


@respx.mock
async def test_gitlab_list_repo_skills_a_missing_branch_is_not_none():
    respx.get(host="gitlab.example.com", path=f"{GL_REPO}/tree").respond(404, json={"message": "404 Tree Not Found"})
    branch = respx.get(host="gitlab.example.com").respond(404, json={"message": "404 Branch Not Found"})
    result = await _gitlab_skills("release/9.9")
    assert result["success"] is False and result["status"] == 404
    assert "release/9.9" in result["error"]
    assert branch.calls.last.request.url.raw_path.decode() == f"{GL_REPO}/branches/release%2F9.9"


@pytest.mark.parametrize("code", [401, 403])
@respx.mock
async def test_github_list_repo_skills_a_refused_token_is_not_none(code):
    respx.get(host="api.github.com").respond(code, json={"message": "Bad credentials"})
    result = await _github_skills()
    assert result["success"] is False and result["status"] == code
    assert "test-token" not in json.dumps(result)


@pytest.mark.parametrize("code", [401, 403])
@respx.mock
async def test_gitlab_list_repo_skills_a_refused_token_is_not_none(code):
    respx.get(host="gitlab.example.com").respond(code, json={"message": "401 Unauthorized"})
    result = await _gitlab_skills()
    assert result["success"] is False and result["status"] == code
    assert "test-token" not in json.dumps(result)


@respx.mock
async def test_github_list_repo_skills_a_rate_limit_is_not_none():
    respx.get(host="api.github.com").respond(403, headers={"x-ratelimit-remaining": "0"}, json={"message": "x"})
    result = await _github_skills()
    assert result["success"] is False and result["status"] == 429


@pytest.mark.parametrize("error", [httpx.ConnectTimeout("slow"), httpx.ConnectError("refused")])
@respx.mock
async def test_github_list_repo_skills_a_forge_that_does_not_answer_is_not_none(error):
    respx.get(host="api.github.com").mock(side_effect=error)
    result = await _github_skills()
    assert result["success"] is False and "status" not in result


@pytest.mark.parametrize("error", [httpx.ConnectTimeout("slow"), httpx.ConnectError("refused")])
@respx.mock
async def test_gitlab_list_repo_skills_a_forge_that_does_not_answer_is_not_none(error):
    respx.get(host="gitlab.example.com").mock(side_effect=error)
    result = await _gitlab_skills()
    assert result["success"] is False and "status" not in result


@respx.mock
async def test_github_list_repo_skills_skills_that_is_a_file_is_not_none():
    respx.get(host="api.github.com", path=f"{GH_REPO}/contents/.claude").respond(
        200, json=_github_claude_dir(skills_type="file"),
    )
    result = await _github_skills()
    assert result["success"] is False and ".claude/skills" in result["error"]


@respx.mock
async def test_gitlab_list_repo_skills_skills_that_is_a_file_is_not_none():
    respx.get(host="gitlab.example.com", path=f"{GL_REPO}/tree").respond(
        200, json=[{"path": ".claude/skills", "type": "blob"}],
    )
    result = await _gitlab_skills()
    assert result["success"] is False and ".claude/skills" in result["error"]


@respx.mock
async def test_github_list_repo_skills_a_branch_with_a_slash_is_looked_up():
    claude = respx.get(host="api.github.com", path=f"{GH_REPO}/contents/.claude").respond(
        200, json=_github_claude_dir(),
    )
    respx.get(host="api.github.com", path=f"{GH_REPO}/git/trees/5k111").respond(
        200, json=_github_skills_tree([("fix-this", "tree"), ("fix-this/SKILL.md", "blob")]),
    )
    assert await _github_skills("release/1.0") == {"success": True, "skills": ["fix-this"]}
    assert claude.calls.last.request.url.params["ref"] == "release/1.0"


@respx.mock
async def test_gitlab_list_repo_skills_a_branch_with_a_slash_is_looked_up():
    tree = respx.get(host="gitlab.example.com", path=f"{GL_REPO}/tree").respond(
        200, json=_gitlab_claude_tree([("fix-this", "tree"), ("fix-this/SKILL.md", "blob")]),
    )
    assert await _gitlab_skills("release/1.0") == {"success": True, "skills": ["fix-this"]}
    assert tree.calls.last.request.url.params["ref"] == "release/1.0"


def _full_page(entries: list[dict]) -> list[dict]:
    """`entries` padded with other files of .claude to a full page of 100."""
    return entries + [{"path": f".claude/agents/a{i}.md", "type": "blob"} for i in range(100 - len(entries))]


@respx.mock
async def test_gitlab_list_repo_skills_every_page_is_read():
    pages = {
        "1": _full_page(_gitlab_claude_tree([("fix-this", "tree"), ("fix-this/SKILL.md", "blob")])),
        "2": [{"path": ".claude/skills/implement-this/SKILL.md", "type": "blob"}],
    }
    respx.get(host="gitlab.example.com", path=f"{GL_REPO}/tree").mock(
        side_effect=lambda request: httpx.Response(200, json=pages[request.url.params["page"]]),
    )
    assert await _gitlab_skills() == {"success": True, "skills": ["fix-this", "implement-this"]}


@respx.mock
async def test_gitlab_list_repo_skills_a_full_page_without_a_next_page_header_is_not_the_end():
    pages = {"1": _full_page([]), "2": _gitlab_claude_tree([("fix-this", "tree"), ("fix-this/SKILL.md", "blob")])}
    respx.get(host="gitlab.example.com", path=f"{GL_REPO}/tree").mock(
        side_effect=lambda request: httpx.Response(200, json=pages[request.url.params["page"]]),
    )
    assert await _gitlab_skills() == {"success": True, "skills": ["fix-this"]}


@respx.mock
async def test_gitlab_list_repo_skills_too_many_pages_fail():
    respx.get(host="gitlab.example.com", path=f"{GL_REPO}/tree").respond(200, json=_full_page(_gitlab_claude_tree()))
    result = await _gitlab_skills()
    assert result["success"] is False and "pages" in result["error"]


@respx.mock
async def test_gitlab_list_repo_skills_a_listing_of_blobs_only_proves_the_directory():
    respx.get(host="gitlab.example.com", path=f"{GL_REPO}/tree").respond(
        200, json=[{"path": ".claude/skills/fix-this/SKILL.md", "type": "blob"}],
    )
    assert await _gitlab_skills() == {"success": True, "skills": ["fix-this"]}


@pytest.mark.parametrize("claude,tree", [
    ("not json", None),
    ({"message": "x"}, None),  # neither a listing nor a file
    ([{"type": "dir", "sha": "5k111"}], None),  # an entry without its name
    ([{"name": "skills", "type": "dir"}], None),  # the skills directory without its sha
    (_github_claude_dir(), "not json"),
    (_github_claude_dir(), [{"path": "fix-this/SKILL.md", "type": "blob"}]),  # an array where an object is
    (_github_claude_dir(), {"sha": "5k111", "truncated": False}),  # a tree without its tree
    (_github_claude_dir(), {"tree": [{"type": "blob"}], "truncated": False}),  # an entry without its path
])
@respx.mock
async def test_github_list_repo_skills_an_unexpected_body_is_not_none(claude, tree):
    def body(value):
        return httpx.Response(200, text=value) if isinstance(value, str) else httpx.Response(200, json=value)

    respx.get(host="api.github.com", path=f"{GH_REPO}/contents/.claude").mock(return_value=body(claude))
    respx.get(host="api.github.com", path=f"{GH_REPO}/git/trees/5k111").mock(return_value=body(tree))
    respx.get(host="api.github.com", path=f"{GH_REPO}/branches/main").respond(200, json={"name": "main"})
    result = await _github_skills()
    assert result == {"success": False, "error": "GitHub answered for acme/app at 'main' with an unexpected body"}


@pytest.mark.parametrize("listing", [
    "not json",
    {},  # an object where an array is
    {"message": "x"},
    [{"type": "blob"}],  # an entry without its path
    [{"path": ".claude/skills", "type": None}],
])
@respx.mock
async def test_gitlab_list_repo_skills_an_unexpected_body_is_not_none(listing):
    response = (httpx.Response(200, text=listing) if isinstance(listing, str)
                else httpx.Response(200, json=listing))
    respx.get(host="gitlab.example.com", path=f"{GL_REPO}/tree").mock(return_value=response)
    respx.get(host="gitlab.example.com", path=f"{GL_REPO}/branches/main").respond(200, json={"name": "main"})
    result = await _gitlab_skills()
    assert result == {"success": False, "error": "GitLab answered for project 12345 at 'main' with an unexpected body"}


@respx.mock
async def test_list_repo_skills_refuses_an_unknown_provider():
    route = respx.route()
    result = await list_repo_skills("bitbucket", "test-token", branch="main", owner="acme", repo="app")
    assert result["success"] is False and "bitbucket" in result["error"]
    assert not route.called


# --- write_environment_file ---

BOTH = "## What this repo owns\nthe app\n\n## Shared base layer\nnone\n"


def _environment_path(tmp_path: Path) -> Path:
    return tmp_path / "projects" / "acme" / "repos" / "app.environment.md"


def test_the_file_is_written_beside_the_repos_yaml(tmp_path):
    result = write_environment_file(str(tmp_path), "acme", "app", BOTH)
    path = _environment_path(tmp_path)
    assert result == {"success": True, "path": str(path), "backup": None} and path.read_text() == BOTH


@pytest.mark.parametrize("project, repo", [("../x", "app"), ("acme", "a/b"), ("", "app"), ("acme", "app\n")])
def test_a_bad_id_is_refused(tmp_path, project, repo):
    with pytest.raises(ValueError):
        write_environment_file(str(tmp_path), project, repo, BOTH)
    assert list(tmp_path.rglob("*")) == []


@pytest.mark.parametrize("text, error", [("## What this repo owns\n", "lacks the section '## Shared base layer'"),
                                         (BOTH + "<<FILL: x>>", "still holds <<FILL: x>>")])
def test_a_text_that_is_no_environment_file_is_refused(tmp_path, text, error):
    result = write_environment_file(str(tmp_path), "acme", "app", text)
    assert result == {"success": False, "path": str(_environment_path(tmp_path)), "error": error}
    assert not _environment_path(tmp_path).exists()


def test_a_file_that_is_there_is_not_written_over(tmp_path):
    write_environment_file(str(tmp_path), "acme", "app", BOTH)
    result = write_environment_file(str(tmp_path), "acme", "app", BOTH + "more\n")
    assert result == {
        "success": False,
        "path": str(_environment_path(tmp_path)),
        "error": "already there: write over it only after the operator's yes",
    }
    assert _environment_path(tmp_path).read_text() == BOTH


def test_with_overwrite_the_old_file_is_kept_as_a_dated_copy(tmp_path):
    write_environment_file(str(tmp_path), "acme", "app", BOTH)
    result = write_environment_file(str(tmp_path), "acme", "app", BOTH + "new\n", overwrite=True)
    path = _environment_path(tmp_path)
    backup = path.with_name(f"app.environment.md.bak-{date.today().isoformat()}")
    assert result == {"success": True, "path": str(path), "backup": str(backup)}
    assert backup.read_text() == BOTH and path.read_text() == BOTH + "new\n"


def test_a_second_overwrite_on_one_day_keeps_both_copies(tmp_path):
    write_environment_file(str(tmp_path), "acme", "app", BOTH)
    write_environment_file(str(tmp_path), "acme", "app", BOTH + "second\n", overwrite=True)
    result = write_environment_file(str(tmp_path), "acme", "app", BOTH + "third\n", overwrite=True)
    path = _environment_path(tmp_path)
    first = path.with_name(f"app.environment.md.bak-{date.today().isoformat()}")
    second = path.with_name(f"app.environment.md.bak-{date.today().isoformat()}-2")
    assert result["backup"] == str(second)
    assert first.read_text() == BOTH and second.read_text() == BOTH + "second\n"
    assert path.read_text() == BOTH + "third\n"


@pytest.mark.parametrize("bad,place", [("a: 1\nb: *s3cretPw9\n", " (line 2, column 4)"), ("a: !!int s3cretPw9\n", "")])
def test_a_yaml_that_does_not_read_is_refused_without_its_text(tmp_path, bad, place):
    for result in (write_project_config(str(tmp_path), "p", bad), write_repo_config(str(tmp_path), "p", "r", bad)):
        assert result["success"] is False and result["error"] == f"the YAML does not read{place}"
