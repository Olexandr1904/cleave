"""Tests for integrations/config/setup_cli.py: one command, one JSON object, and the token never in its output."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import respx

from integrations.config import config_tools
from integrations.config.setup_cli import _without, main, read_env_value

GH_REPO = "/repos/acme/app"
BOTH = "## What this repo owns\nthe app\n\n## Shared base layer\nnone\n"


def _github_argv(env_file: Path, token_var: str = "GITHUB_TOKEN") -> list[str]:
    return ["list-repo-skills", "--provider", "github", "--owner", "acme", "--repo", "app", "--branch", "main",
            "--token-var", token_var, "--env-file", str(env_file)]


def _gitlab_argv(env_file: Path) -> list[str]:
    return ["list-repo-skills", "--provider", "gitlab", "--project-id", "group/app",
            "--url", "https://gitlab.example.com", "--branch", "main",
            "--token-var", "GITLAB_TOKEN", "--env-file", str(env_file)]


@pytest.fixture
def calls(monkeypatch):
    """Replace list_repo_skills with a fake that records each call and answers with one skill."""
    recorded: list[dict] = []

    async def fake(provider, token, **kwargs):
        recorded.append({"provider": provider, "token": token, **kwargs})
        return {"success": True, "skills": ["fix-this"]}

    monkeypatch.setattr(config_tools, "list_repo_skills", fake)
    return recorded


@pytest.fixture(autouse=True)
def _no_token_in_the_environment(monkeypatch):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GITLAB_TOKEN", raising=False)


def _run(capsys, argv: list[str]) -> tuple[int, dict, str]:
    code = main(argv)
    out, err = capsys.readouterr()
    return code, json.loads(out), out + err


# --- read_env_value ---

@pytest.mark.parametrize("line", ["GITHUB_TOKEN=abc", "export GITHUB_TOKEN=abc", 'GITHUB_TOKEN="abc"',
                                  " GITHUB_TOKEN = abc "])
def test_the_one_name_is_read_from_env_lines(tmp_path, line):
    env = tmp_path / ".env"
    env.write_text(f"OTHER=x\n{line}\n")
    assert read_env_value(env, "GITHUB_TOKEN") == "abc"


def test_a_names_prefix_a_comment_and_an_equals_sign(tmp_path):
    env = tmp_path / ".env"
    env.write_text("#GITHUB_TOKEN=no\nGITHUB_TOKEN_2=two\nGITHUB_TOKEN=a=b\n")
    assert read_env_value(env, "GITHUB_TOKEN") == "a=b"
    assert read_env_value(env, "GITLAB_TOKEN") is None
    assert read_env_value(tmp_path / "missing.env", "GITHUB_TOKEN") is None


def test_a_name_written_twice_gives_its_last_value(tmp_path):
    env = tmp_path / ".env"
    env.write_text("GITHUB_TOKEN=old\nGITHUB_TOKEN=new\n")
    assert read_env_value(env, "GITHUB_TOKEN") == "new"


# --- main ---

def test_an_error_of_a_tool_is_one_json_object_without_a_traceback(tmp_path, capsys, monkeypatch):
    content = tmp_path / "env.md"
    content.write_text(BOTH)
    code, result, _ = _run(capsys, ["write-environment-file", "--config", str(tmp_path), "--project", "../x",
                                    "--repo", "app", "--content-file", str(content)])
    assert code == 1 and result["success"] is False and "Invalid project_id" in result["error"]

    async def raises(provider, token, **kwargs):
        raise RuntimeError("Bearer abc")

    monkeypatch.setattr(config_tools, "list_repo_skills", raises)
    monkeypatch.setenv("GITHUB_TOKEN", "abc")
    code, result, printed = _run(capsys, _github_argv(tmp_path / ".env"))
    assert code == 1 and result == {"success": False, "error": "internal error (RuntimeError)"}
    assert "abc" not in printed and "Traceback" not in printed


def test_the_token_comes_from_the_environment_first(tmp_path, capsys, monkeypatch, calls):
    env = tmp_path / ".env"
    env.write_text("GITHUB_TOKEN=from-file\n")
    monkeypatch.setenv("GITHUB_TOKEN", "from-env")
    code, result, _ = _run(capsys, _github_argv(env))
    assert code == 0 and result == {"success": True, "skills": ["fix-this"]}
    assert calls == [{"provider": "github", "token": "from-env", "branch": "main", "owner": "acme", "repo": "app"}]


def test_the_token_comes_from_env_file_when_the_environment_has_none(tmp_path, capsys, monkeypatch, calls):
    env = tmp_path / ".env"
    env.write_text("GITLAB_TOKEN=from-file\n")
    monkeypatch.setenv("GITLAB_TOKEN", "")
    code, _, _ = _run(capsys, _gitlab_argv(env))
    assert code == 0
    assert calls == [{"provider": "gitlab", "token": "from-file", "branch": "main", "project_id": "group/app",
                      "url": "https://gitlab.example.com"}]


def test_no_token_anywhere_is_said(tmp_path, capsys, monkeypatch, calls):
    monkeypatch.chdir(tmp_path)
    argv = ["list-repo-skills", "--provider", "github", "--owner", "acme", "--repo", "app", "--branch", "main",
            "--token-var", "GITHUB_TOKEN"]
    code, result, _ = _run(capsys, argv)
    assert code == 1
    assert result == {"success": False, "error": "GITHUB_TOKEN is set neither in the environment nor in .env"}
    assert calls == []


@respx.mock
def test_the_output_never_holds_the_token(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text("# a comment line\nOTHER=elsewhere\nGITHUB_TOKEN='s3cr3t-token'\n")
    route = respx.get(host="api.github.com", path=f"{GH_REPO}/contents/.claude")

    route.respond(200, json=[{"name": "settings.json", "type": "file", "sha": "f00"}])
    code, result, printed = _run(capsys, _github_argv(env))
    assert code == 0 and result == {"success": True, "skills": []}
    assert route.calls.last.request.headers["Authorization"] == "Bearer s3cr3t-token"

    route.respond(401, json={"message": "Bad credentials"})
    code2, result2, printed2 = _run(capsys, _github_argv(env))
    assert code2 == 1 and result2["success"] is False

    for text in (printed, printed2):
        assert "s3cr3t-token" not in text and "elsewhere" not in text and "a comment line" not in text


def test_a_token_variable_that_is_no_name_is_refused(tmp_path, capsys, calls):
    code, result, _ = _run(capsys, _github_argv(tmp_path / ".env", token_var="A B"))
    assert code == 1 and result["success"] is False and result["error"]
    assert calls == []


def test_write_environment_file_command(tmp_path, capsys):
    content = tmp_path / "env.md"
    content.write_text(BOTH)
    argv = ["write-environment-file", "--config", str(tmp_path / "config-live"), "--project", "acme",
            "--repo", "app", "--content-file", str(content)]
    path = tmp_path / "config-live" / "projects" / "acme" / "repos" / "app.environment.md"

    code, result, _ = _run(capsys, argv)
    assert code == 0 and result == {"success": True, "path": str(path), "backup": None}
    assert path.read_text() == BOTH

    code, result, _ = _run(capsys, argv)
    assert code == 1 and result["success"] is False and "already there" in result["error"]

    code, result, _ = _run(capsys, argv + ["--overwrite"])
    assert code == 0 and result["backup"] is not None


@pytest.mark.parametrize("url", ["http://gitlab.example.com", "https://octo:s3cr3t-pw@gitlab.example.com",
                                 "https://octo@gitlab.example.com"])
def test_an_unsafe_gitlab_url_is_refused_before_any_request(tmp_path, capsys, monkeypatch, calls, url):
    monkeypatch.setenv("GITLAB_TOKEN", "abc")
    argv = _gitlab_argv(tmp_path / ".env")
    argv[argv.index("--url") + 1] = url
    code, result, printed = _run(capsys, argv)
    assert code == 1
    assert result == {"success": False, "error": "--url must be an https URL without a user or a password"}
    assert calls == [] and "s3cr3t-pw" not in printed and "octo" not in printed and "http:" not in printed


# --- check-config ---

REPO_YAML = ('repo:\n  id: app\n\ntracker_label: app\n\nvcs:\n  provider: github\n  github:\n'
             '    token: "${GITHUB_TOKEN}"\n    owner: acme\n    repo: app\n')
SKILL_YAML = REPO_YAML + ('\nticket_flow: skill\nskill_flow:\n  bug_skill: "cleave:fix-this"\n'
                          '  task_skill: "cleave:implement-this"\n  environment_file: "app.environment.md"\n'
                          '  notes_dir: "ai_instructions/{key}"\n  worktree_dir: ".claude/worktrees/{key}"\n')


def _config(tmp_path: Path, repo_yaml: str = REPO_YAML) -> Path:
    """A config directory under tmp_path: global.yaml, project acme, its repo app."""
    config = tmp_path / "config"
    repos = config / "projects" / "acme" / "repos"
    repos.mkdir(parents=True)
    (config / "global.yaml").write_text("os: mac\n")
    (config / "projects" / "acme" / "project.yaml").write_text("project:\n  id: acme\n")
    (repos / "app.yaml").write_text(repo_yaml)
    return config


def _check(capsys, config: Path, env_file: Path) -> tuple[int, dict, str]:
    before = dict(os.environ)
    outcome = _run(capsys, ["check-config", "--config", str(config), "--env-file", str(env_file)])
    assert dict(os.environ) == before
    return outcome


def test_check_config_a_config_that_loads(tmp_path, capsys, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("GITHUB_TOKEN=from-file\n")
    monkeypatch.setenv("GITHUB_TOKEN", "from-shell")
    code, result, _ = _check(capsys, _config(tmp_path), env)
    assert code == 0 and result == {"success": True, "projects": 1, "repos": 1}
    assert os.environ["GITHUB_TOKEN"] == "from-shell"


def test_check_config_a_variable_only_in_the_shell_is_a_failure(tmp_path, capsys, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("")
    monkeypatch.setenv("GITHUB_TOKEN", "from-shell")
    code, result, printed = _check(capsys, _config(tmp_path), env)
    assert code == 1 and result == {
        "success": False, "error": f"GITHUB_TOKEN is set in this shell but not in {env}: the daemon will not see it",
        "field": "GITHUB_TOKEN", "file": None}
    assert "from-shell" not in printed

    monkeypatch.setenv("FLOW", "staged")
    code, result, _ = _check(capsys, _config(tmp_path / "two", REPO_YAML + 'ticket_flow: "${FLOW}"\n'), env)
    assert code == 1 and result["field"] == "FLOW"
    assert result["error"] == f"FLOW, GITHUB_TOKEN are set in this shell but not in {env}: the daemon will not see them"


def test_check_config_the_env_file_wins_over_the_shell(tmp_path, capsys, monkeypatch):
    config = _config(tmp_path, REPO_YAML + 'ticket_flow: "${FLOW}"\n')
    env = tmp_path / ".env"
    env.write_text("GITHUB_TOKEN=s3cr3t-token\nFLOW=nonsense\n")
    monkeypatch.setenv("FLOW", "staged")
    code, result, _ = _check(capsys, config, env)
    assert code == 1 and result["field"] == "ticket_flow" and "(got '${FLOW}')" in result["error"]

    env.write_text("GITHUB_TOKEN=s3cr3t-token\nFLOW=staged\n")
    monkeypatch.setenv("FLOW", "nonsense")
    code, result, _ = _check(capsys, config, env)
    assert code == 0 and result["success"] is True
    assert os.environ["FLOW"] == "nonsense"


def test_check_config_a_name_the_launchd_job_gives_is_no_failure(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("HOME", "/home/octo")
    config = _config(tmp_path, REPO_YAML.replace("owner: acme", 'owner: "${HOME}"'))
    env = tmp_path / ".env"
    env.write_text("GITHUB_TOKEN=s3cr3t-token\n")
    code, result, _ = _check(capsys, config, env)
    assert code == 0 and result["success"] is True


def test_check_config_a_variable_set_nowhere(tmp_path, capsys):
    code, result, _ = _check(capsys, _config(tmp_path), tmp_path / "missing.env")
    assert code == 1 and result["success"] is False
    assert "Environment variable 'GITHUB_TOKEN' is not set" in result["error"]
    assert result["field"] == "GITHUB_TOKEN" and result["file"] is None


def test_check_config_the_variable_only_in_the_env_file(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text("export GITHUB_TOKEN='s3cr3t-token'\n")
    code, result, printed = _check(capsys, _config(tmp_path), env)
    assert code == 0 and result == {"success": True, "projects": 1, "repos": 1}
    assert "GITHUB_TOKEN" not in os.environ and "s3cr3t-token" not in printed


def test_check_config_a_refused_environment_file(tmp_path, capsys):
    config = _config(tmp_path, SKILL_YAML)
    (config / "projects" / "acme" / "repos" / "app.environment.md").write_text("## What this repo owns\nthe app\n")
    env = tmp_path / ".env"
    env.write_text("GITHUB_TOKEN=s3cr3t-token\n")
    code, result, _ = _check(capsys, config, env)
    assert code == 1 and result["success"] is False
    assert result["error"].startswith(
        "skill_flow.environment_file lacks the section '## Shared base layer': app.environment.md")
    assert result["field"] == "skill_flow.environment_file"
    assert result["file"] == str(config / "projects" / "acme" / "repos" / "app.yaml")


def test_check_config_never_prints_a_value_it_resolved(tmp_path, capsys, monkeypatch):
    config = _config(tmp_path, REPO_YAML + 'ticket_flow: "${FLOW}"\n')
    env = tmp_path / ".env"
    env.write_text("GITHUB_TOKEN=s3cr3t-token\nFLOW=s3cr3t-flow\n")
    code, result, printed = _check(capsys, config, env)
    assert code == 1 and result["field"] == "ticket_flow"
    assert "(got '${FLOW}')" in result["error"]
    assert "s3cr3t" not in printed


def test_check_config_hides_a_value_it_quotes_escaped(tmp_path, capsys):
    config = _config(tmp_path, REPO_YAML + "ticket_flow: '\"x${T}'\n")
    env = tmp_path / ".env"
    env.write_text("GITHUB_TOKEN=s3cr3t-token\nT=ab'cdef\n")
    code, result, printed = _check(capsys, config, env)
    assert code == 1 and result["field"] == "ticket_flow"
    assert "${T}" in result["error"] and "cdef" not in printed

    env.write_text("GITHUB_TOKEN=s3cr3t-token\nT=ab\\cdef\n")      # a backslash: repr doubles it
    code, result, printed = _check(capsys, config, env)
    assert code == 1 and "${T}" in result["error"] and "cdef" not in printed


def test_check_config_hides_only_what_the_config_reads(tmp_path, capsys):
    config = _config(tmp_path, REPO_YAML + 'ticket_flow: "nonsense-staged"\n')
    env = tmp_path / ".env"
    env.write_text("GITHUB_TOKEN=s3cr3t-token\nMODE=staged\n")      # MODE is no reference of the config
    code, result, _ = _check(capsys, config, env)
    assert code == 1 and "must be 'staged', 'both' or 'skill' (got 'nonsense-staged')" in result["error"]


def test_check_config_an_unexpected_error_is_its_class_name(tmp_path, capsys, monkeypatch):
    config = _config(tmp_path, "repo: [unclosed\n")
    code, result, _ = _check(capsys, config, tmp_path / "missing.env")
    assert code == 1 and result["success"] is False and result["error"].startswith("internal error (")

    env = tmp_path / ".env"
    env.write_text("AAA_FIRST=fine\nBBB_SECOND=nul\x00byte\n")   # os.environ refuses the second
    monkeypatch.setenv("AAA_FIRST", "old")                         # _check: it gets "old" back
    code, result, _ = _check(capsys, _config(tmp_path / "other"), env)
    assert code == 1 and result == {"success": False, "error": "internal error (ValueError)"}


@pytest.mark.parametrize("argv", [
    [],
    ["no-such-command"],
    ["list-repo-skills", "--provider", "github"],
    ["list-repo-skills", "--provider", "bitbucket", "--branch", "main", "--token-var", "GITHUB_TOKEN"],
    ["list-repo-skills", "--provider", "github", "--branch", "main", "--token-var", "GITHUB_TOKEN"],
    ["list-repo-skills", "--provider", "gitlab", "--branch", "main", "--token-var", "GITLAB_TOKEN"],
    ["write-environment-file", "--config", "c", "--project", "acme", "--repo", "app",
     "--content-file", "no-such-file.md"],
    ["check-config"],
    ["check-config", "--config", "no-such-config"],
    ["--help"],
])
def test_the_command_prints_one_json_object(tmp_path, capsys, monkeypatch, calls, argv):
    monkeypatch.chdir(tmp_path)
    code = main(argv)
    out, err = capsys.readouterr()
    result = json.loads(out)
    assert code == 1 and result["success"] is False and isinstance(result["error"], str)
    assert err == "" and calls == []


@pytest.mark.parametrize("value,text,shown", [
    ("Hush.Example.com", "host hush.example.com is not", "host ${V} is not"),              # urlsplit lower-cases a host
    ("https://Hush.Example.com:8443/x", "host hush.example.com is not", "host ${V} is not"),
    ("Hush.Example.com:8443", "host hush.example.com is not", "host ${V} is not"),
    ("tools/check.py", "tools and tools/check.py", "tools and ${V}"),                        # a path has no host
    ("abc", "ABC abc", "ABC abc"),
    ("a.b+c", "a.b+c axb+c", "${V} axb+c"),
    ("\u0130stanbul-7", "at \u0130stanbul-7.", "at ${V}."),        # its lower case is a character longer
])
def test_a_value_is_hidden_in_any_case(value, text, shown):
    assert _without(text, {"V": value}) == shown


def test_the_longest_value_is_hidden_first_and_a_name_is_never_rewritten():
    assert _without("secretlong secret", {"SECRET": "secret", "B": "secretLONG"}) == "${B} ${SECRET}"
    assert _without("plain", {}) == "plain"
