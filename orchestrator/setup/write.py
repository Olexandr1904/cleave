"""The setup's write, with no model in it: the operator's fields checked, the build variables written to .env, the new
files built in a staging copy of the config directory, that copy checked with the `check-config` command
`/add-project` uses, and only then the new files renamed into the live config directory. A failure undoes what the
write did; the live config directory is touched by the final renames only."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from collections.abc import Awaitable, Callable, MutableMapping
from pathlib import Path

import yaml

from config.config_loader import env_var_names
from config.schemas import CLEAVE_SKILLS
from config.secret_text import Mask
from config.url_host import url_host
from dashboard.env_writer import EnvCollisionError, EnvValueError, append_vars, read_existing_vars, remove_vars
from dashboard.project_create_payload import shared_forge, telegram_language
from dashboard.telegram_language import YamlEditError, set_yaml_language
from integrations.config.config_tools import (
    read_project_config,
    write_environment_file,
    write_project_config,
    write_repo_config,
)
from integrations.config.setup_files import (
    FIELD_DEFAULTS,
    EnvironmentFacts,
    ProjectAnswers,
    RepoAnswers,
    environment_text,
    field_problems,
    needs_environment_file,
    project_yaml,
    repo_yaml,
)
from orchestrator.setup.record import SetupRecord

STAGING = ".setup-staging"
SETTINGS_STAGING = ".settings-staging"   # the repo Settings tab's (dashboard/repo_settings.py)
_NOT_COPIED = (STAGING, ".backups", SETTINGS_STAGING)
_GLOBAL_BOT_TOKEN = "TELEGRAM_BOT_TOKEN"


class WriteFailed(Exception):
    """The write did not happen; str() is the text for the top of the draft screen, `fields` the problems by field
    key, `file` and `field` what the config check named."""

    def __init__(self, text: str, *, fields: dict[str, str] | None = None, file: str = "", field: str = "") -> None:
        super().__init__(text)
        self.fields = fields or {}
        self.file = file
        self.field = field


async def check_config(config_dir: Path, env_path: Path, *, repo_root: Path) -> dict:
    """`setup_cli check-config` on the config directory, as a subprocess with the daemon's own environment; the JSON
    object of its last output line, its error masked: the loader quotes a value it refuses, which can hold a URL's
    password or a token written in the YAML itself."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "integrations.config.setup_cli", "check-config", "--config", str(config_dir),
        "--env-file", str(env_path), cwd=repo_root,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await proc.communicate()
    except BaseException:
        if proc.returncode is None:
            proc.kill()
        raise
    lines = out.decode("utf-8", "replace").strip().splitlines()
    try:
        result = json.loads(lines[-1]) if lines else None
    except ValueError:
        result = None
    if not isinstance(result, dict):
        return {"success": False, "error": "the config check printed no result"}
    if isinstance(result.get("error"), str):
        result["error"] = Mask().text(result["error"])
    return result


# --- the record, as the builders take it ---

def _skills(record: SetupRecord) -> tuple[str, str]:
    skills = record.answers.get("skills") or {}
    return skills.get("bug_skill") or CLEAVE_SKILLS[0], skills.get("task_skill") or CLEAVE_SKILLS[1]


def _field(record: SetupRecord, key: str) -> str:
    return record.fields.get(key) or str(FIELD_DEFAULTS.get(key, ""))


def _required_files(record: SetupRecord) -> tuple[str, ...]:
    return tuple(item["path"] for item in record.fields.get("required_files", []))


def _repo_answers(record: SetupRecord, config_dir: Path) -> RepoAnswers:
    identity, vcs = record.answers["identity"], record.answers["vcs"]
    github, gitlab = vcs.get("github") or {}, vcs.get("gitlab") or {}
    bug_skill, task_skill = _skills(record)
    bug_types = [name.strip() for name in record.fields.get("bug_types") or FIELD_DEFAULTS["bug_types"]]
    return RepoAnswers(
        repo_id=identity["repo_id"], repo_display_name=identity["repo_display_name"],
        tracker_label=vcs.get("tracker_label", ""), provider=vcs["provider"], token_var=record.token_var,
        default_branch=vcs["default_branch"], owner=github.get("owner", ""), repo_name=github.get("repo", ""),
        gitlab_url=gitlab.get("url", ""), gitlab_project_path=gitlab.get("project_path", ""),
        shared_forge=_takes_the_org_forge(record, config_dir),
        bug_skill=bug_skill, task_skill=task_skill, bug_types=tuple(name for name in bug_types if name),
        required_files=_required_files(record), build_env=tuple(record.fields.get("build_env", [])),
        test_command=record.fields.get("test_all", ""), lint_command=record.fields.get("lint", ""),
        build_command=record.fields.get("build", ""))


def _project_answers(record: SetupRecord, bot_token_var: str) -> ProjectAnswers:
    """A new organization's project.yaml answers, its forge included: its repos take the token from there."""
    tracker, vcs = record.answers["tracker"], record.answers["vcs"]
    provider = tracker["provider"]
    section = dict(tracker[provider])
    secret_keys = [key for key, value in section.items() if isinstance(value, dict) and "var" in value]
    tracker_vars = {key: section.pop(key)["var"] for key in secret_keys}
    url = (vcs.get("gitlab") or {}).get("url", "") if vcs["provider"] == "gitlab" else ""
    return ProjectAnswers(
        project_id=record.project_id, display_name=record.answers["identity"]["display_name"],
        tracker={"provider": provider, provider: section}, tracker_vars=tracker_vars,
        bot_token_var=bot_token_var, chat_id=(record.answers.get("telegram") or {}).get("chat_id") or "",
        forge={"provider": vcs["provider"], "url": url, "token_var": record.token_var},
        cleave_attribution=(record.answers.get("git") or {}).get("cleave_attribution"))


def _takes_the_org_forge(record: SetupRecord, config_dir: Path) -> bool:
    """The repo's YAML leaves its token (and GitLab's URL) to project.yaml: a new organization writes its forge
    there; a repo added to an organization whose shared token is the one this setup holds inherits it."""
    if record.mode == "new_project":
        return True
    project = read_project_config(str(config_dir), record.project_id)["project"]
    forge = shared_forge(project, record.answers["vcs"]["provider"])
    return forge is not None and forge["token_var"] == record.token_var


def _tracker_line(tracker: dict) -> str:
    if tracker.get("provider") == "jira":
        return f"Jira at {url_host((tracker.get('jira') or {}).get('url', ''))}"
    return "Trello"


def _environment_facts(record: SetupRecord, config_dir: Path) -> EnvironmentFacts:
    vcs = record.answers["vcs"]
    if vcs["provider"] == "gitlab":
        repo_name = vcs["gitlab"]["project_path"]
        forge = f"GitLab at {url_host(vcs['gitlab']['url'])}, {repo_name}"
    else:
        repo_name = f"{vcs['github']['owner']}/{vcs['github']['repo']}"
        forge = f"GitHub, {repo_name}"
    if record.mode == "new_project":
        tracker = record.answers["tracker"]
    else:
        tracker = read_project_config(str(config_dir), record.project_id)["project"].get("tracker") or {}
    return EnvironmentFacts(
        repo_name=repo_name, tracker=_tracker_line(tracker), forge=forge, base_branch=vcs["default_branch"],
        bug_branch=_field(record, "bug_branch"), task_branch=_field(record, "task_branch"),
        required_files=_required_files(record), one_test=_field(record, "test_one"),
        all_tests=_field(record, "test_all"), build=_field(record, "build"), lint=_field(record, "lint"),
        notes=_field(record, "notes"), run_app=_field(record, "run_app"), plans=_field(record, "plans"),
        commit=_field(record, "commit"), owns=_field(record, "owns"), base_layer=_field(record, "base_layer"),
        traps=tuple(record.fields.get("traps", [])))


def environment_preview(record: SetupRecord, config_dir: Path, template: str) -> str | None:
    """The environment file the write would make; None when both skills are the repo's own."""
    if not needs_environment_file(*_skills(record)):
        return None
    return environment_text(template, _environment_facts(record, config_dir))


def files_to_write(record: SetupRecord) -> list[str]:
    """The config-relative paths the write makes, in the order written."""
    repos = f"projects/{record.project_id}/repos"
    files = [f"projects/{record.project_id}/project.yaml"] if record.mode == "new_project" else []
    if needs_environment_file(*_skills(record)):
        files.append(f"{repos}/{record.repo_id}.environment.md")
    files.append(f"{repos}/{record.repo_id}.yaml")
    return files


# --- the write ---

def _answer_vars(value) -> set[str]:
    """Every {"var": NAME} of the redacted answers."""
    if isinstance(value, dict):
        if set(value) == {"var"}:
            return {value["var"]}
        return {name for item in value.values() for name in _answer_vars(item)}
    if isinstance(value, list):
        return {name for item in value for name in _answer_vars(item)}
    return set()


def _secret_vars(record: SetupRecord, config_dir: Path) -> frozenset[str]:
    """Every variable Cleave's config reads a secret from: this payload's, the token variable, the global bot token,
    and those of `global.yaml` and of every project's and every repo's YAML in the config directory."""
    names = _answer_vars(record.answers) | {record.token_var, _GLOBAL_BOT_TOKEN}
    projects = config_dir / "projects"
    for path in [config_dir / "global.yaml", *projects.glob("*/project.yaml"), *projects.glob("*/repos/*.yaml")]:
        if path.is_file():
            try:
                names |= env_var_names(yaml.safe_load(path.read_text(encoding="utf-8")))
            except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
                raise WriteFailed(f"{path.relative_to(config_dir)} does not read: fix it before writing "
                                  f"({type(e).__name__})", file=str(path)) from None
    return frozenset(names)


def _check_fields(record: SetupRecord, config_dir: Path, build_values: dict[str, str],
                  environ: MutableMapping[str, str]) -> None:
    problems = field_problems(record.fields, secret_vars=_secret_vars(record, config_dir))
    needed = set(record.fields.get("build_env", [])) - set(environ)
    for name in build_values:
        if name not in needed:
            problems.setdefault(f"build_env.{name}", "not a variable this repo needs")
    if problems:
        raise WriteFailed("some fields need a correction", fields=problems)


def _add_build_values(env_path: Path, build_values: dict[str, str], environ: MutableMapping[str, str]) -> list[str]:
    """The names written to .env and `environ`."""
    if not build_values:
        return []
    try:
        append_vars(env_path, build_values)
    except EnvCollisionError as e:
        raise WriteFailed("some fields need a correction",
                          fields={f"build_env.{name}": "already in .env" for name in e.vars}) from None
    except EnvValueError as e:
        raise WriteFailed("some fields need a correction", fields={
            f"build_env.{e.name}": "holds a quote or a line break: put it into .env by hand"}) from None
    environ.update(build_values)
    return list(build_values)


def _refuse_linked_project(record: SetupRecord, config_dir: Path) -> None:
    """The staging copy keeps a symlink as a symlink: a build through it would write into the live directory or
    outside the config directory."""
    project_dir = config_dir / "projects" / record.project_id
    if record.mode == "add_repo" and project_dir.is_symlink():
        raise WriteFailed(f"projects/{record.project_id} is a symlink in the config directory: the write does not "
                          "go through a link", file=str(project_dir))


def _make_staging(config_dir: Path) -> Path:
    staging = config_dir / STAGING
    shutil.rmtree(staging, ignore_errors=True)
    shutil.copytree(config_dir, staging, symlinks=True,
                    ignore=lambda directory, names: [n for n in names if n in _NOT_COPIED]
                    if Path(directory) == config_dir else [])
    return staging


def _ok(result: dict, live: Path) -> None:
    if not result.get("success"):
        raise WriteFailed(result.get("error") or "not written", file=str(live))


def _build(record: SetupRecord, staging: Path, config_dir: Path, env_path: Path, template: str) -> None:
    p, r = record.project_id, record.repo_id
    live_repos = config_dir / "projects" / p / "repos"
    if record.mode == "add_repo":
        for name in (f"{r}.yaml", f"{r}.environment.md"):
            if (live_repos / name).exists():
                raise WriteFailed(f"projects/{p}/repos/{name} is already in the config directory",
                                  file=str(live_repos / name))
    if record.mode == "new_project":
        telegram = record.answers.get("telegram") or {}
        if telegram.get("bot_token"):
            bot_token_var = telegram["bot_token"]["var"]
        elif _GLOBAL_BOT_TOKEN in read_existing_vars(env_path):
            bot_token_var = _GLOBAL_BOT_TOKEN
        else:
            bot_token_var = ""
        project_file = config_dir / "projects" / p / "project.yaml"
        _ok(write_project_config(str(staging), p, project_yaml(_project_answers(record, bot_token_var))),
            project_file)
        language = telegram_language(record.answers)
        if language:
            try:
                set_yaml_language(staging / "projects" / p / "project.yaml", language)
            except YamlEditError as e:
                raise WriteFailed(str(e), file=str(project_file)) from None
    preview = environment_preview(record, config_dir, template)
    if preview is not None:
        _ok(write_environment_file(str(staging), p, r, preview), live_repos / f"{r}.environment.md")
    _ok(write_repo_config(str(staging), p, r, repo_yaml(_repo_answers(record, config_dir))),
        live_repos / f"{r}.yaml")


def _checked(result: dict, staging: Path, config_dir: Path) -> None:
    if result.get("success"):
        return

    def live(text) -> str:
        return str(text or "").replace(str(staging), str(config_dir))

    raise WriteFailed(live(result.get("error")) or "the config check failed", file=live(result.get("file")),
                      field=live(result.get("field")))


def _move(record: SetupRecord, staging: Path, config_dir: Path) -> None:
    p, r = record.project_id, record.repo_id
    if record.mode == "new_project":
        (config_dir / "projects").mkdir(exist_ok=True)
        target = config_dir / "projects" / p
        if target.exists():
            raise WriteFailed(f"projects/{p} is already in the config directory", file=str(target))
        try:
            os.rename(staging / "projects" / p, target)
        except OSError as e:
            raise WriteFailed(f"could not move projects/{p} into the config directory: {e}") from None
        return
    live_repos = config_dir / "projects" / p / "repos"
    live_repos.mkdir(exist_ok=True)
    names = [Path(path).name for path in files_to_write(record)]
    for name in names:
        if (live_repos / name).exists():
            raise WriteFailed(f"projects/{p}/repos/{name} is already in the config directory",
                              file=str(live_repos / name))
    placed: list[Path] = []
    try:
        for name in names:
            os.replace(staging / "projects" / p / "repos" / name, live_repos / name)
            placed.append(live_repos / name)
    except OSError as e:
        for path in placed:
            path.unlink(missing_ok=True)
        raise WriteFailed(f"could not move projects/{p}/repos/{r} into the config directory: {e}") from None


async def write_config(record: SetupRecord, *, config_dir: Path, env_path: Path, template: str,
                       build_values: dict[str, str], environ: MutableMapping[str, str],
                       check: Callable[[Path], Awaitable[dict]]) -> list[str]:
    """Write the repo's config (and a new project's) from the record; the config-relative paths written. Raises
    WriteFailed after undoing what it did; a cancellation is undone the same way and goes on."""
    staging = config_dir / STAGING
    added: list[str] = []
    try:
        _check_fields(record, config_dir, build_values, environ)
        _refuse_linked_project(record, config_dir)
        added = _add_build_values(env_path, build_values, environ)
        record.build_env_added = added
        staging = _make_staging(config_dir)
        _build(record, staging, config_dir, env_path, template)
        _checked(await check(staging), staging, config_dir)
        _move(record, staging, config_dir)
    except BaseException as e:
        if added:
            remove_vars(env_path, added)
            for name in added:
                environ.pop(name, None)
        record.build_env_added = []
        if isinstance(e, Exception) and not isinstance(e, WriteFailed):
            raise WriteFailed(f"the write failed: {e}") from e
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return files_to_write(record)
