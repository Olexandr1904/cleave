"""Tests for orchestrator/setup/write.py: the config is built in a staging copy, checked with setup_cli's
check-config, and only then renamed into the live config directory; a failure leaves the live one as it was."""
from __future__ import annotations

import asyncio
import copy
import dataclasses
import os
from pathlib import Path

import pytest
import yaml

from config.config_loader import load_config
from dashboard.env_writer import read_existing_vars
from integrations.config.setup_cli import read_env_values
from integrations.config.setup_files import (
    EnvironmentFacts,
    ProjectAnswers,
    RepoAnswers,
    environment_text,
    project_yaml,
    repo_yaml,
)
from orchestrator.setup import write as write_module
from orchestrator.setup.record import SetupRecord
from orchestrator.setup.write import (
    STAGING,
    WriteFailed,
    check_config,
    environment_preview,
    files_to_write,
    write_config,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = (REPO_ROOT / "plugins" / "cleave" / "skills" / "fix-this" / "environment.example.md").read_text(
    encoding="utf-8")
SECRETS = {"ACME_JIRA_TOKEN": "jira-secret-1", "ACME_GITHUB_TOKEN": "forge-secret-2",
           "ACME_TELEGRAM_BOT_TOKEN": "bot-secret-3"}
NEW_FILES = ["projects/acme/project.yaml", "projects/acme/repos/app.environment.md", "projects/acme/repos/app.yaml"]
ADD_FILES = ["projects/acme/repos/app.environment.md", "projects/acme/repos/app.yaml"]

JIRA = {"provider": "jira", "jira": {
    "url": "https://tracker.example.com", "project_key": "ACME", "email": "bot@example.com",
    "token": {"var": "ACME_JIRA_TOKEN"}, "trigger_labels": ["ai-pipeline"], "ignore_labels": [],
    "statuses": {"todo": "To Do", "in_progress": "In Progress", "in_review": "In Review", "done": "Done"}}}


def _fields(**changes) -> dict:
    fields = {
        "bug_types": ["Bug"], "test_all": "make test", "test_one": "make test ONE=x", "lint": "make lint",
        "build": "make build", "notes": "",
        "required_files": [{"path": "local.properties", "why": "the SDK's path"}],
        "build_env": ["JAVA_HOME"],
        "bug_branch": "bugfix/<KEY>-<summary>, kebab case", "task_branch": "task/<KEY>-<summary>, kebab case",
        "run_app": "", "plans": "the path the ticket names, then ai_instructions/<KEY>/", "commit": "",
        "owns": "The app; it talks to the API.", "base_layer": "None.", "traps": ["The build needs a JDK."],
    }
    fields.update(changes)
    return fields


def _new_project_record(**telegram) -> SetupRecord:
    answers = {
        "mode": "new_project",
        "identity": {"project_id": "acme", "display_name": "Acme", "repo_id": "app", "repo_display_name": "App"},
        "tracker": copy.deepcopy(JIRA),
        "vcs": {"provider": "github", "github": {"owner": "acme", "repo": "app"}, "default_branch": "main",
                "tracker_label": "app", "token": {"var": "ACME_GITHUB_TOKEN"}},
        "telegram": telegram if telegram else {"bot_token": {"var": "ACME_TELEGRAM_BOT_TOKEN"}, "chat_id": "-100",
                                               "language": "en"},
    }
    return SetupRecord(project_id="acme", repo_id="app", mode="new_project", state="review", answers=answers,
                       token_var="ACME_GITHUB_TOKEN", fields=_fields())


def _add_repo_record() -> SetupRecord:
    answers = {
        "mode": "add_repo",
        "identity": {"project_id": "acme", "repo_id": "app", "repo_display_name": "App"},
        "vcs": {"provider": "github", "github": {"owner": "acme", "repo": "app"}, "default_branch": "main",
                "tracker_label": "app", "token_from_repo": "web"},
    }
    return SetupRecord(project_id="acme", repo_id="app", mode="add_repo", state="review", answers=answers,
                       token_var="ACME_GITHUB_TOKEN", fields=_fields())


def _record(mode: str) -> SetupRecord:
    return _new_project_record() if mode == "new_project" else _add_repo_record()


def _add_project(config: Path) -> None:
    """Project acme on disk, a Jira project with one repo `web` whose two skills are its own."""
    project = project_yaml(ProjectAnswers(
        project_id="acme", display_name="Acme",
        tracker={"provider": "jira", "jira": {k: v for k, v in JIRA["jira"].items() if k != "token"}},
        tracker_vars={"token": "ACME_JIRA_TOKEN"}, chat_id="-100"))
    web = repo_yaml(RepoAnswers(repo_id="web", repo_display_name="Web", tracker_label="web", provider="github",
                                token_var="ACME_GITHUB_TOKEN", default_branch="main", owner="acme", repo_name="web",
                                bug_skill="fix-it", task_skill="do-it"))
    repos = config / "projects" / "acme" / "repos"
    repos.mkdir(parents=True)
    (config / "projects" / "acme" / "project.yaml").write_text(project, encoding="utf-8")
    (repos / "web.yaml").write_text(web, encoding="utf-8")


@pytest.fixture
def env(tmp_path) -> Path:
    path = tmp_path / ".env"
    path.write_text("".join(f"export {name}={value}\n" for name, value in SECRETS.items()), encoding="utf-8")
    return path


@pytest.fixture
def config(tmp_path) -> Path:
    path = tmp_path / "config"
    path.mkdir()
    (path / "global.yaml").write_text('os: mac\ntelegram:\n  default_chat_id: "-100"\n', encoding="utf-8")
    return path


@pytest.fixture
def config_with_project(config) -> Path:
    _add_project(config)
    return config


@pytest.fixture
def secrets_set(monkeypatch):
    """The variables the written config reads, for load_config in this process."""
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)


def _real_check(env: Path):
    return lambda staging: check_config(staging, env, repo_root=REPO_ROOT)


async def _write(record, config, env, *, build_values=None, environ=None, check=None) -> list[str]:
    return await write_config(record, config_dir=config, env_path=env, template=TEMPLATE,
                              build_values={} if build_values is None else build_values,
                              environ={} if environ is None else environ,
                              check=check or _real_check(env))


def snapshot(path: Path) -> dict[str, bytes]:
    """{relative path: bytes} of every file."""
    return {str(p.relative_to(path)): p.read_bytes() for p in path.rglob("*") if p.is_file()}


# --- the write that passes ---

async def test_a_new_project_appears_in_one_rename_and_loads(config, env, secrets_set):
    record = _new_project_record()
    files = await _write(record, config, env)
    assert files == NEW_FILES == files_to_write(record)
    assert load_config(str(config))[1]["acme"].repos["app"].ticket_flow == "skill"
    assert not (config / STAGING).exists()


async def test_a_repo_is_added_to_a_project_that_exists(config_with_project, env, secrets_set):
    record = _add_repo_record()
    project_before = (config_with_project / "projects" / "acme" / "project.yaml").read_bytes()
    files = await _write(record, config_with_project, env)
    assert files == ADD_FILES == files_to_write(record)
    repos = load_config(str(config_with_project))[1]["acme"].repos
    assert sorted(repos) == ["app", "web"] and repos["app"].ticket_flow == "skill"
    assert (config_with_project / "projects" / "acme" / "project.yaml").read_bytes() == project_before
    assert not (config_with_project / STAGING).exists()


def _app_answers(**changes) -> RepoAnswers:
    """The RepoAnswers of the records' repo `app`."""
    return dataclasses.replace(RepoAnswers(
        repo_id="app", repo_display_name="App", tracker_label="app", provider="github",
        token_var="ACME_GITHUB_TOKEN", default_branch="main", owner="acme", repo_name="app", bug_types=("Bug",),
        required_files=("local.properties",), build_env=("JAVA_HOME",), test_command="make test",
        lint_command="make lint", build_command="make build"), **changes)


async def test_the_written_repo_yaml_is_the_builders(config, env):
    await _write(_new_project_record(), config, env)
    expected = repo_yaml(_app_answers(shared_forge=True))
    assert (config / "projects" / "acme" / "repos" / "app.yaml").read_text(encoding="utf-8") == expected


async def test_a_repo_added_to_a_project_without_a_forge_is_written_as_before(config_with_project, env):
    await _write(_add_repo_record(), config_with_project, env)
    written = (config_with_project / "projects" / "acme" / "repos" / "app.yaml").read_text(encoding="utf-8")
    assert written == repo_yaml(_app_answers())
    assert 'token: "${ACME_GITHUB_TOKEN}"' in written


async def test_a_repo_whose_setup_holds_another_token_than_the_orgs_keeps_its_own(config_with_project, env):
    project = config_with_project / "projects" / "acme" / "project.yaml"
    project.write_text(project.read_text(encoding="utf-8")
                       + 'vcs:\n  provider: github\n  github:\n    token: "${ACME_ORG_GITHUB_TOKEN}"\n',
                       encoding="utf-8")
    with env.open("a", encoding="utf-8") as f:
        f.write("export ACME_ORG_GITHUB_TOKEN=org-secret-6\n")
    await _write(_add_repo_record(), config_with_project, env)
    written = (config_with_project / "projects" / "acme" / "repos" / "app.yaml").read_text(encoding="utf-8")
    assert written == repo_yaml(_app_answers())


async def test_a_repo_on_another_forge_than_the_orgs_writes_its_own_forge(config_with_project, env, monkeypatch):
    """The organization shares a GitLab token; a GitHub repo added to it writes its own vcs block and token."""
    project = config_with_project / "projects" / "acme" / "project.yaml"
    project.write_text(project.read_text(encoding="utf-8") + 'vcs:\n  provider: gitlab\n  gitlab:\n'
                       '    url: "https://gitlab.example.com"\n    token: "${ACME_GITLAB_TOKEN}"\n', encoding="utf-8")
    secrets = {**SECRETS, "ACME_GITLAB_TOKEN": "gitlab-secret-5", "ACME_APP_GITHUB_TOKEN": "own-secret-7"}
    env.write_text("".join(f"export {name}={value}\n" for name, value in secrets.items()), encoding="utf-8")
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    record = _add_repo_record()
    del record.answers["vcs"]["token_from_repo"]
    record.answers["vcs"]["token"] = {"var": "ACME_APP_GITHUB_TOKEN"}
    record.token_var = "ACME_APP_GITHUB_TOKEN"
    await _write(record, config_with_project, env)
    written = (config_with_project / "projects" / "acme" / "repos" / "app.yaml").read_text(encoding="utf-8")
    assert written == repo_yaml(_app_answers(token_var="ACME_APP_GITHUB_TOKEN"))
    assert 'provider: "github"' in written and 'token: "${ACME_APP_GITHUB_TOKEN}"' in written
    vcs = load_config(str(config_with_project))[1]["acme"].repos["app"].vcs
    assert (vcs.provider, vcs.github.token, vcs.github.owner, vcs.github.repo) == ("github", "own-secret-7", "acme",
                                                                                  "app")


async def test_the_written_project_yaml_is_the_builders_with_the_language(config, env):
    await _write(_new_project_record(), config, env)
    written = yaml.safe_load((config / "projects" / "acme" / "project.yaml").read_text(encoding="utf-8"))
    expected = yaml.safe_load(project_yaml(ProjectAnswers(
        project_id="acme", display_name="Acme",
        tracker={"provider": "jira", "jira": {k: v for k, v in JIRA["jira"].items() if k != "token"}},
        tracker_vars={"token": "ACME_JIRA_TOKEN"}, bot_token_var="ACME_TELEGRAM_BOT_TOKEN", chat_id="-100",
        forge={"provider": "github", "url": "", "token_var": "ACME_GITHUB_TOKEN"})))
    expected["telegram"]["language"] = "en"
    assert written == expected


def _gitlab_new_org_record() -> SetupRecord:
    """A new organization on GitLab whose Jira labels are left empty: label-free."""
    record = _new_project_record()
    record.answers["tracker"]["jira"]["trigger_labels"] = []
    record.answers["vcs"] = {"provider": "gitlab", "default_branch": "develop",
                             "gitlab": {"url": "https://gitlab.example.com", "project_path": "team/app"},
                             "token": {"var": "ACME_GITLAB_TOKEN"}}
    record.token_var = "ACME_GITLAB_TOKEN"
    return record


def _added_to_the_gitlab_org() -> SetupRecord:
    answers = {
        "mode": "add_repo",
        "identity": {"project_id": "acme", "repo_id": "web", "repo_display_name": "Web"},
        "vcs": {"provider": "gitlab", "default_branch": "main",
                "gitlab": {"url": "https://gitlab.example.com", "project_path": "team/web"}},
    }
    return SetupRecord(project_id="acme", repo_id="web", mode="add_repo", state="review", answers=answers,
                       token_var="ACME_GITLAB_TOKEN", fields=_fields())


async def test_a_new_org_writes_a_config_that_loads_with_the_inherited_forge(config, env, secrets_set, monkeypatch):
    monkeypatch.setenv("ACME_GITLAB_TOKEN", "gitlab-secret-5")
    with env.open("a", encoding="utf-8") as f:
        f.write("export ACME_GITLAB_TOKEN=gitlab-secret-5\n")
    await _write(_gitlab_new_org_record(), config, env)
    project = (config / "projects" / "acme" / "project.yaml").read_text(encoding="utf-8")
    assert 'gitlab:\n    url: "https://gitlab.example.com"\n    token: "${ACME_GITLAB_TOKEN}"\n' in project
    assert "    trigger_labels: []\n" in project

    await _write(_added_to_the_gitlab_org(), config, env)
    loaded = load_config(str(config))[1]["acme"]
    for repo_id, path, branch in (("app", "team/app", "develop"), ("web", "team/web", "main")):
        text = (config / "projects" / "acme" / "repos" / f"{repo_id}.yaml").read_text(encoding="utf-8")
        assert "token" not in text and "url:" not in text and "tracker_label" not in text
        gitlab = loaded.repos[repo_id].vcs.gitlab
        assert (gitlab.url, gitlab.token, gitlab.project_id) == ("https://gitlab.example.com", "gitlab-secret-5", path)
        assert loaded.repos[repo_id].vcs.default_branch == branch
    assert loaded.config.tracker.jira.trigger_labels == []


@pytest.mark.parametrize("mode", ["new_project", "add_repo"])
async def test_the_preview_is_the_file_the_write_makes(config, env, mode):
    if mode == "add_repo":
        _add_project(config)
    record = _record(mode)
    preview = environment_preview(record, config, TEMPLATE)
    await _write(record, config, env)
    assert (config / "projects" / "acme" / "repos" / "app.environment.md").read_text(encoding="utf-8") == preview


@pytest.mark.parametrize("mode", ["new_project", "add_repo"])
def test_the_preview_is_the_template_filled_from_the_fields(config, mode):
    if mode == "add_repo":
        _add_project(config)
    expected = environment_text(TEMPLATE, EnvironmentFacts(
        repo_name="acme/app", tracker="Jira at tracker.example.com", forge="GitHub, acme/app", base_branch="main",
        bug_branch="bugfix/<KEY>-<summary>, kebab case", task_branch="task/<KEY>-<summary>, kebab case",
        required_files=("local.properties",), one_test="make test ONE=x", all_tests="make test",
        build="make build", lint="make lint", notes="", run_app="",
        plans="the path the ticket names, then ai_instructions/<KEY>/", commit="",
        owns="The app; it talks to the API.", base_layer="None.", traps=("The build needs a JDK.",)))
    assert environment_preview(_record(mode), config, TEMPLATE) == expected


def test_the_preview_names_a_trello_project_and_a_gitlab_repo(config):
    record = _new_project_record()
    record.answers["tracker"] = {"provider": "trello", "trello": {
        "api_key": {"var": "ACME_TRELLO_KEY"}, "token": {"var": "ACME_TRELLO_TOKEN"}, "board_id": "b1",
        "trigger_labels": ["ai-pipeline"], "ignore_labels": [],
        "lists": {"todo": "L1", "in_progress": "L2", "in_review": "L3", "done": "L4"}}}
    record.answers["vcs"] = {"provider": "gitlab", "default_branch": "main", "tracker_label": "app",
                             "gitlab": {"url": "https://gitlab.example.com", "project_path": "acme/app"},
                             "token": {"var": "ACME_GITLAB_TOKEN"}}
    preview = environment_preview(record, config, TEMPLATE)
    assert "Trello" in preview and "GitLab at gitlab.example.com, acme/app" in preview


async def test_own_skills_write_no_environment_file(config, env, secrets_set):
    record = _new_project_record()
    record.answers["skills"] = {"bug_skill": "fix-it", "task_skill": "do-it"}
    record.fields = {key: value for key, value in _fields().items()
                     if key in ("bug_types", "test_all", "lint", "build", "required_files", "build_env")}
    assert environment_preview(record, config, TEMPLATE) is None
    files = await _write(record, config, env)
    assert files == ["projects/acme/project.yaml", "projects/acme/repos/app.yaml"]
    assert not (config / "projects" / "acme" / "repos" / "app.environment.md").exists()
    assert load_config(str(config))[1]["acme"].repos["app"].skill_flow.bug_skill == "fix-it"


@pytest.mark.parametrize("telegram, in_env, expected", [
    ({"bot_token": {"var": "ACME_TELEGRAM_BOT_TOKEN"}}, False, "${ACME_TELEGRAM_BOT_TOKEN}"),
    ({}, True, "${TELEGRAM_BOT_TOKEN}"),
    ({}, False, None),
])
async def test_the_three_shapes_of_the_bot_token(config, env, telegram, in_env, expected):
    if in_env:
        with env.open("a", encoding="utf-8") as f:
            f.write("export TELEGRAM_BOT_TOKEN=global-bot-4\n")
    record = _new_project_record(chat_id="-100", **telegram)
    await _write(record, config, env)
    written = yaml.safe_load((config / "projects" / "acme" / "project.yaml").read_text(encoding="utf-8"))
    assert written["telegram"].get("bot_token") == expected
    assert "language" not in written["telegram"]


# --- build variables ---

async def test_a_build_value_is_written_to_env_and_the_environment(config, env):
    record = _new_project_record()
    environ: dict[str, str] = {}
    await _write(record, config, env, build_values={"JAVA_HOME": "/opt/my jdk"}, environ=environ)
    assert read_env_values(env)["JAVA_HOME"] == "/opt/my jdk"
    assert environ == {"JAVA_HOME": "/opt/my jdk"}
    assert record.build_env_added == ["JAVA_HOME"]


@pytest.mark.parametrize("environ, build_values", [
    ({"JAVA_HOME": "/usr/jdk"}, {"JAVA_HOME": "/opt/jdk"}),
    ({}, {"OTHER_VAR": "x"}),
])
async def test_a_build_value_for_a_variable_the_daemon_has_is_refused(config, env, environ, build_values):
    before = env.read_bytes()
    with pytest.raises(WriteFailed) as exc:
        await _write(_new_project_record(), config, env, build_values=build_values, environ=dict(environ))
    name = next(iter(build_values))
    assert exc.value.fields == {f"build_env.{name}": "not a variable this repo needs"}
    assert env.read_bytes() == before


async def test_a_build_value_with_a_quote_is_a_field_problem(config, env):
    before = env.read_bytes()
    with pytest.raises(WriteFailed) as exc:
        await _write(_new_project_record(), config, env, build_values={"JAVA_HOME": "it's"})
    assert exc.value.fields == {"build_env.JAVA_HOME": "holds a quote or a line break: put it into .env by hand"}
    assert env.read_bytes() == before


@pytest.mark.parametrize("mode, name", [
    ("new_project", "ACME_JIRA_TOKEN"),            # from the answers
    ("new_project", "TELEGRAM_BOT_TOKEN"),
    ("add_repo", "ACME_JIRA_TOKEN"),               # from the project.yaml on disk
    ("add_repo", "ACME_GITHUB_TOKEN"),             # the token variable
    ("add_repo", "GLOBAL_SECRET"),                 # from global.yaml
])
async def test_a_build_variable_cleave_reads_a_secret_from_is_refused(config, env, mode, name):
    _add_project(config)
    (config / "global.yaml").write_text('os: mac\nnotify:\n  key: "${GLOBAL_SECRET}"\n', encoding="utf-8")
    record = _record(mode)
    record.fields["build_env"] = [name]
    with pytest.raises(WriteFailed) as exc:
        await _write(record, config, env, check=_never_called)
    assert exc.value.fields == {f"build_env.{name}": "Cleave's config reads a secret from it"}


@pytest.mark.parametrize("mode", ["new_project", "add_repo"])
async def test_a_build_variable_another_projects_repo_reads_a_secret_from_is_refused(config, env, mode):
    if mode == "add_repo":
        _add_project(config)
    other = config / "projects" / "octo" / "repos"
    other.mkdir(parents=True)
    (other / "tool.yaml").write_text('vcs:\n  github:\n    token: "${OTHER_GITHUB_TOKEN}"\n', encoding="utf-8")
    (other.parent / "project.yaml").write_text('tracker:\n  jira:\n    token: "${OTHER_JIRA_TOKEN}"\n',
                                               encoding="utf-8")
    for name in ("OTHER_GITHUB_TOKEN", "OTHER_JIRA_TOKEN"):
        record = _record(mode)
        record.fields["build_env"] = [name]
        with pytest.raises(WriteFailed) as exc:
            await _write(record, config, env, check=_never_called)
        assert exc.value.fields == {f"build_env.{name}": "Cleave's config reads a secret from it"}


async def test_an_added_repo_whose_project_directory_is_a_symlink_is_refused(tmp_path, config, env):
    elsewhere = tmp_path / "elsewhere"
    _add_project(elsewhere)
    (config / "projects").mkdir()
    (config / "projects" / "acme").symlink_to(elsewhere / "projects" / "acme")
    before = snapshot(elsewhere)
    with pytest.raises(WriteFailed) as exc:
        await _write(_add_repo_record(), config, env, check=_never_called)
    assert "projects/acme" in str(exc.value) and "symlink" in str(exc.value)
    assert exc.value.file == str(config / "projects" / "acme")
    assert snapshot(elsewhere) == before and not (config / STAGING).exists()


@pytest.mark.parametrize("broken", [b"project: [unclosed\n", b"\xff\xfe not utf-8\n"])
async def test_a_project_file_that_does_not_read_refuses_the_write_by_name(config, env, broken):
    other = config / "projects" / "other"
    other.mkdir(parents=True)
    (other / "project.yaml").write_bytes(broken)
    config_before, env_before = snapshot(config), env.read_bytes()
    record = _new_project_record()
    with pytest.raises(WriteFailed) as exc:
        await _write(record, config, env, build_values={"JAVA_HOME": "/opt/jdk"}, check=_never_called)
    assert str(exc.value).startswith("projects/other/project.yaml does not read: fix it before writing (")
    assert snapshot(config) == config_before and env.read_bytes() == env_before


async def _never_called(staging: Path) -> dict:
    raise AssertionError("the check ran")


# --- failures ---

def _break(config: Path, env: Path, record: SetupRecord, break_at: str, monkeypatch) -> dict:
    """Arrange for the write to fail at `break_at`; the keyword arguments of the call."""
    kwargs = {"build_values": {"JAVA_HOME": "/opt/jdk"}, "environ": {}}
    if break_at == "fields":
        record.fields["owns"] = ""
    elif break_at == "env_collision":
        record.fields["build_env"] = ["JAVA_HOME", "ANDROID_HOME"]
        kwargs["build_values"] = {"JAVA_HOME": "/opt/jdk", "ANDROID_HOME": "/opt/sdk"}
        with env.open("a", encoding="utf-8") as f:
            f.write("export ANDROID_HOME=/elsewhere\n")
    elif break_at == "environment_file_exists":
        repos = config / "projects" / "acme" / "repos"
        repos.mkdir(parents=True, exist_ok=True)
        (repos / "app.environment.md").write_text("written by hand\n", encoding="utf-8")
    elif break_at == "check":
        async def failing(staging: Path) -> dict:
            return {"success": False, "error": "boom", "file": None, "field": None}
        kwargs["check"] = failing
    elif break_at == "last_move":
        live = config / "projects" / "acme"
        real_rename, real_replace = os.rename, os.replace

        def rename(src, dst, *a, **k):
            if Path(dst) == live:
                raise OSError("disk full")
            return real_rename(src, dst, *a, **k)

        def replace(src, dst, *a, **k):
            if Path(dst) == live / "repos" / "app.yaml":
                raise OSError("disk full")
            return real_replace(src, dst, *a, **k)

        monkeypatch.setattr(write_module.os, "rename", rename)
        monkeypatch.setattr(write_module.os, "replace", replace)
    return kwargs


@pytest.mark.parametrize("mode", ["new_project", "add_repo"])
@pytest.mark.parametrize("break_at", ["fields", "env_collision", "environment_file_exists", "check", "last_move"])
async def test_a_failure_leaves_the_live_config_byte_for_byte(config, env, mode, break_at, monkeypatch):
    if mode == "add_repo":
        _add_project(config)
    record = _record(mode)
    kwargs = _break(config, env, record, break_at, monkeypatch)
    before = snapshot(config)
    with pytest.raises(WriteFailed):
        await _write(record, config, env, **kwargs)
    assert snapshot(config) == before and not (config / STAGING).exists()
    assert "JAVA_HOME" not in read_existing_vars(env) and "JAVA_HOME" not in kwargs["environ"]
    assert record.build_env_added == []


@pytest.mark.parametrize("mode", ["new_project", "add_repo"])
async def test_a_cancelled_check_leaves_the_live_config_byte_for_byte(config, env, mode):
    if mode == "add_repo":
        _add_project(config)
    record = _record(mode)
    before = snapshot(config)
    started = asyncio.Event()

    async def waits(staging: Path) -> dict:
        started.set()
        await asyncio.sleep(60)
        return {"success": True}

    environ: dict[str, str] = {}
    task = asyncio.create_task(_write(record, config, env, build_values={"JAVA_HOME": "/opt/jdk"},
                                      environ=environ, check=waits))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert snapshot(config) == before and not (config / STAGING).exists()
    assert "JAVA_HOME" not in read_existing_vars(env) and environ == {}
    assert record.build_env_added == []


async def test_a_field_problem_is_named_on_its_field(config, env):
    record = _new_project_record()
    record.fields["owns"] = ""
    with pytest.raises(WriteFailed) as exc:
        await _write(record, config, env, check=_never_called)
    assert str(exc.value) == "some fields need a correction"
    assert exc.value.fields == {"owns": "required"}


async def test_an_environment_file_already_there_is_named(config_with_project, env):
    live = config_with_project / "projects" / "acme" / "repos" / "app.environment.md"
    live.write_text("written by hand\n", encoding="utf-8")
    with pytest.raises(WriteFailed) as exc:
        await _write(_add_repo_record(), config_with_project, env, check=_never_called)
    assert exc.value.file == str(live)


@pytest.mark.parametrize("name", ["app.yaml", "app.environment.md"])
async def test_a_repo_file_that_appeared_during_the_check_is_not_written_over(config_with_project, env, name):
    live = config_with_project / "projects" / "acme" / "repos" / name
    others = [p for p in live.parent.iterdir()]

    async def appears(staging: Path) -> dict:
        live.write_text("written by hand\n", encoding="utf-8")
        return {"success": True}

    with pytest.raises(WriteFailed) as exc:
        await _write(_add_repo_record(), config_with_project, env, check=appears)
    assert exc.value.file == str(live)
    assert live.read_text(encoding="utf-8") == "written by hand\n"
    assert sorted(live.parent.iterdir()) == sorted([*others, live])


def test_the_tracker_host_has_no_user_and_keeps_its_port(config):
    record = _new_project_record()
    record.answers["tracker"]["jira"]["url"] = "https://user:secret@tracker.example.com:8443/x"
    preview = environment_preview(record, config, TEMPLATE)
    assert "Jira at tracker.example.com:8443" in preview and "secret" not in preview


@pytest.mark.parametrize("url", ["https://zqbot:zqpw1#zqpw2@tracker.example.com",
                                 "https://zqbot:12#zqpw2@tracker.example.com", "https://[bad"])
def test_a_tracker_host_that_cannot_be_read_names_no_user_or_password(config, url):
    record = _new_project_record()
    record.answers["tracker"]["jira"]["url"] = url
    preview = environment_preview(record, config, TEMPLATE)
    assert "Jira at . " in preview and "zq" not in preview


async def test_a_new_project_that_appeared_during_the_check_is_not_written_over(config, env):
    async def appears(staging: Path) -> dict:
        (config / "projects" / "acme").mkdir(parents=True)
        return {"success": True}

    with pytest.raises(WriteFailed):
        await _write(_new_project_record(), config, env, check=appears)
    assert list((config / "projects" / "acme").iterdir()) == []


def _break_web(config: Path) -> Path:
    """Repo web's YAML on disk with a ticket_flow the loader refuses (a YAML that does not parse fails setup_cli's
    check with its class name only, before the loader can name the file)."""
    web = config / "projects" / "acme" / "repos" / "web.yaml"
    web.write_text(web.read_text(encoding="utf-8").replace("ticket_flow: skill", "ticket_flow: nonsense"),
                   encoding="utf-8")
    return web


async def test_a_failed_check_names_the_live_path_not_the_staging_one(config_with_project, env):
    web = _break_web(config_with_project)
    with pytest.raises(WriteFailed) as exc:
        await _write(_add_repo_record(), config_with_project, env)
    staging = str(config_with_project / STAGING)
    assert "ticket_flow" in str(exc.value) and exc.value.field == "ticket_flow"
    assert staging not in str(exc.value) and staging not in exc.value.file
    assert exc.value.file == str(web)


async def test_a_staging_copy_left_by_a_crash_is_replaced(config, env):
    left = config / STAGING / "projects" / "junk"
    left.mkdir(parents=True)
    (left / "project.yaml").write_text("project: [\n", encoding="utf-8")
    await _write(_new_project_record(), config, env)
    assert not (config / STAGING).exists()
    assert not (config / "projects" / "junk").exists()


async def test_the_staging_copy_leaves_out_backups(config, env):
    (config / ".backups").mkdir()
    (config / ".backups" / "old.yaml").write_text("x\n", encoding="utf-8")
    seen: list[bool] = []

    async def looks(staging: Path) -> dict:
        seen.append((staging / ".backups").exists() or (staging / STAGING).exists())
        return {"success": True}

    await _write(_new_project_record(), config, env, check=looks)
    assert seen == [False]


# --- check_config ---

async def test_check_config_runs_the_setup_cli(tmp_path, env):
    config = tmp_path / "config"
    config.mkdir()
    (config / "global.yaml").write_text("os: mac\n", encoding="utf-8")
    _add_project(config)
    good = await check_config(config, env, repo_root=REPO_ROOT)
    assert good["success"] is True and good["repos"] == 1
    web = _break_web(config)
    bad = await check_config(config, env, repo_root=REPO_ROOT)
    assert bad["success"] is False and bad["file"] == str(web)


# --- git.cleave_attribution: the Organization step's checkbox ---

async def test_a_new_organization_left_signed_writes_no_git_block(config, env, secrets_set):
    await _write(_new_project_record(), config, env)
    written = yaml.safe_load((config / "projects" / "acme" / "project.yaml").read_text(encoding="utf-8"))
    assert "git" not in written
    assert load_config(str(config))[1]["acme"].repos["app"].git.cleave_attribution is True


async def test_a_new_organization_unsigned_writes_the_switch_off(config, env, secrets_set):
    record = _new_project_record()
    record.answers["git"] = {"cleave_attribution": False}
    await _write(record, config, env)
    written = yaml.safe_load((config / "projects" / "acme" / "project.yaml").read_text(encoding="utf-8"))
    assert written["git"] == {"cleave_attribution": False}
    project = load_config(str(config))[1]["acme"]
    assert project.config.cleave_attribution is False and project.repos["app"].git.cleave_attribution is False


async def test_check_config_masks_a_password_the_loader_quotes(tmp_path, env, monkeypatch):
    async def quotes(*args, **kwargs):
        class Proc:
            returncode = 0

            async def communicate(self):
                return b'{"success": false, "error": "\'https://u:s3cretPw9@gitlab.example.com\' is wrong"}\n', b""
        return Proc()

    monkeypatch.setattr(write_module.asyncio, "create_subprocess_exec", quotes)
    result = await check_config(tmp_path, env, repo_root=REPO_ROOT)
    assert result["error"] == "'https://u:***@gitlab.example.com' is wrong"
