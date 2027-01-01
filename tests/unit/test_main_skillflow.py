"""Tests for main's skill-flow wiring: one skill repo per loaded repo with ticket_flow both or skill, the objects main
builds around them (one store and one chat for all), the intake, the replies and "analyze KEY" on the command handler,
and the runner's and the label scan's background tasks started and stopped around the daemon."""
from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

import main
import orchestrator.daemon_loop as daemon_loop_module
import orchestrator.projects as projects_module
import orchestrator.reviewer.db as db_module
import orchestrator.skillflow.intake as intake_module
import orchestrator.skillflow.manual as manual_module
import orchestrator.skillflow.replies as replies_module
import orchestrator.skillflow.runner as runner_module
import orchestrator.skillflow.scan as scan_module
from config.schemas import (GitConfig, GitHubConfig, GitLabConfig, LoadedProject, RepoConfig,
                            TelegramConfig, VCSConfig)
from dashboard.events import EventBus
from health.credentials import CredentialHealth
from integrations.base.tracker import TicketData
from integrations.telegram.handlers.mode import ModeHandler
from integrations.telegram.telegram_adapter import TelegramAdapter
from main import _build_vcs_adapter, _skill_repos, _start_skill, _stop_background
from orchestrator.daemon_loop import DaemonLoop
from orchestrator.projects import Projects
from orchestrator.reviewer.db import connect
from orchestrator.skillflow.actions import SkillActions
from orchestrator.skillflow.chat import SkillChat
from orchestrator.skillflow.intake import SkillIntake
from orchestrator.skillflow.manual import ManualTake
from orchestrator.skillflow.replies import SkillOff, SkillReplies
from orchestrator.skillflow.store import SkillStore
from orchestrator.switches import Switches
from orchestrator.tg_live import LiveMessages
from tests.unit.test_main_startup import _MINIMAL_GLOBAL_YAML
from tests.unit.test_skillflow_intake import FakeTracker

NOW = "2026-11-17T10:00:00+00:00"


def _repo(name: str, flow: str, *, owner: str = "acme-org", token: str | None = None, chat: str = "7") -> RepoConfig:
    """A GitHub repo whose project's Telegram chat is `chat` (the loader copies the project's chat into each repo); on
    "staged" it has no skill_flow section, on "both" or "skill" it has one."""
    cfg = RepoConfig(ticket_flow=flow, telegram=TelegramConfig(default_chat_id=chat), skill_flow_set=flow != "staged")
    github = GitHubConfig(token=f"tok-{name}" if token is None else token, owner=owner, repo=f"acme-{name}")
    cfg.vcs = VCSConfig(provider="github", default_branch="develop", github=github)
    return cfg


def projects_with(both=(), staged=(), project: str = "acme", skill=()) -> dict[str, LoadedProject]:
    repos = ({name: _repo(name, "both") for name in both} | {name: _repo(name, "staged") for name in staged}
             | {name: _repo(name, "skill") for name in skill})
    return {project: LoadedProject(repos=repos)}


def adapters_for(projects: dict[str, LoadedProject]) -> dict:
    """As main builds them: keyed by repo id, each with its repo config; none for a repo without a token."""
    return {repo_id: (adapter, cfg) for project in projects.values() for repo_id, cfg in project.repos.items()
            if (adapter := _build_vcs_adapter(cfg)) is not None}


def test_skill_repos_not_for_staged(tmp_path):
    projects = projects_with(both=["app"], staged=["web"])
    repos = _skill_repos(projects, adapters_for(projects), tmp_path, dry_run=False, telegram=True)
    assert [r.scope for r in repos] == ["acme/app"]
    assert repos[0].checkout.path == tmp_path / "repos" / "acme" / "app"
    assert repos[0].checkout.base_branch == "develop"


@pytest.mark.parametrize("kwargs, line", [({"dry_run": True, "telegram": True}, "Skill flow: off (dry-run)"),
                                          ({"dry_run": False, "telegram": False}, "Skill flow: off (no Telegram)")])
def test_skill_flow_off(tmp_path, capsys, kwargs, line):
    projects = projects_with(both=["app"])
    assert _skill_repos(projects, adapters_for(projects), tmp_path, **kwargs) == []
    assert line in capsys.readouterr().out


@pytest.mark.parametrize("kwargs, why", [({"dry_run": True, "telegram": True}, "dry-run"),
                                         ({"dry_run": False, "telegram": False}, "no Telegram")])
def test_the_off_line_says_the_repos_tickets_are_worked_by_no_flow(tmp_path, capsys, kwargs, why):
    """With the skill flow off, no flow works the tickets of a repo with a section."""
    projects = projects_with(both=["app"])
    assert _skill_repos(projects, adapters_for(projects), tmp_path, **kwargs) == []
    assert capsys.readouterr().out == f"  Skill flow: off ({why}); tickets of repos on skill are not worked\n"


def test_no_skill_flow_line_without_a_served_repo(tmp_path, capsys):
    projects = projects_with(staged=["web"])
    assert _skill_repos(projects, adapters_for(projects), tmp_path, dry_run=True, telegram=False) == []
    assert "Skill flow" not in capsys.readouterr().out


def test_a_repo_without_a_forge_adapter_is_skipped(tmp_path, caplog):
    projects = projects_with(both=["app"])
    assert _skill_repos(projects, {}, tmp_path, dry_run=False, telegram=True) == []
    assert "no forge token" in caplog.text


def test_a_repo_without_a_telegram_chat_is_skipped(tmp_path, capsys, caplog):
    """A run nobody can be told about is never made: no project chat and no global chat, no skill repo."""
    projects = {"acme": LoadedProject(repos={"app": _repo("app", "both", chat=""), "web": _repo("web", "both")})}
    with caplog.at_level(logging.WARNING, logger="main"):
        repos = _skill_repos(projects, adapters_for(projects), tmp_path, dry_run=False, telegram=True)
    assert [r.scope for r in repos] == ["acme/web"]
    assert ("  Skill flow: off for acme/app (no Telegram chat); its tickets are not worked\n"
            in capsys.readouterr().out)
    assert "acme/app" in caplog.text and "Telegram chat" in caplog.text

    # The global chat is a chat too.
    repos = _skill_repos(projects, adapters_for(projects), tmp_path, dry_run=False, telegram=True,
                         global_chat_id="42")
    assert [r.scope for r in repos] == ["acme/app", "acme/web"]
    assert "Skill flow: off" not in capsys.readouterr().out


def test_the_checkout_and_the_forge_adapter_hold_one_token(tmp_path):
    """The checkout's redact masks only its own token, and the runner cleans the forge's error texts with it."""
    projects = projects_with(both=["app"])
    adapters = adapters_for(projects)
    [repo] = _skill_repos(projects, adapters, tmp_path, dry_run=False, telegram=True)
    assert repo.vcs is adapters["app"][0]
    assert repo.checkout._token == repo.vcs._token == "tok-app"
    assert "tok-app" not in repo.checkout.redact("GitHub said: tok-app")
    assert repo.checkout._url == "https://github.com/acme-org/acme-app.git"


def test_a_repo_id_another_project_uses_too_is_skipped(tmp_path, caplog):
    """main keys the forge adapters by repo id alone: the same id in a second project keeps only that project's
    adapter, whose token and repo are not this repo's."""
    beta = LoadedProject(repos={"app": _repo("app", "both", owner="beta-org", token="tok-beta")})
    projects = {**projects_with(both=["app"]), "beta": beta}
    adapters = adapters_for(projects)   # "app" is beta's
    with caplog.at_level(logging.WARNING, logger="main"):
        repos = _skill_repos(projects, adapters, tmp_path, dry_run=False, telegram=True)
    assert [r.scope for r in repos] == ["beta/app"]
    assert repos[0].vcs is adapters["app"][0] and repos[0].checkout._token == "tok-beta"
    assert "acme/app" in caplog.text and "no forge token" not in caplog.text


def test_a_repo_on_skill_is_served(tmp_path, capsys):
    """Beside the repos on both, with the same checkout and adapter; reviewed when reviewer mode owns its scope."""
    projects = projects_with(skill=["app"], both=["web"], staged=["doc"])
    adapters = adapters_for(projects)
    repos = _skill_repos(projects, adapters, tmp_path, dry_run=False, telegram=True, reviewed=frozenset({"acme/app"}))
    assert [(r.scope, r.cfg.ticket_flow, r.reviewed) for r in repos] == [("acme/web", "both", False),
                                                                         ("acme/app", "skill", True)]
    app = repos[1]
    assert app.vcs is adapters["app"][0]
    assert (app.checkout.path, app.checkout.base_branch) == (tmp_path / "repos" / "acme" / "app", "develop")
    assert (app.checkout._url, app.checkout._auth_user, app.checkout._token) == (
        "https://github.com/acme-org/acme-app.git", "x-access-token", "tok-app")
    assert "Skill flow: off" not in capsys.readouterr().out


def _gitlab_repo(project_id: str, clone_url: str = "") -> RepoConfig:
    cfg = RepoConfig(ticket_flow="skill", telegram=TelegramConfig(default_chat_id="7"),
                     git=GitConfig(clone_url=clone_url))
    cfg.vcs = VCSConfig(provider="gitlab", default_branch="main", gitlab=GitLabConfig(
        token="tok-gl", project_id=project_id, url="https://gitlab.acme.example"))
    return cfg


@pytest.mark.parametrize("cfg, url", [
    (_gitlab_repo("acme-org/acme-app"), "https://gitlab.acme.example/acme-org/acme-app.git"),
    # A numeric project id names no path: the repo's own git.clone_url is the clone URL.
    (_gitlab_repo("42", clone_url="https://gitlab.acme.example/acme-org/acme-app.git"),
     "https://gitlab.acme.example/acme-org/acme-app.git"),
])
def test_a_gitlab_repo_on_skill_gets_its_checkout_url_and_user(tmp_path, cfg, url):
    projects = {"acme": LoadedProject(repos={"app": cfg})}
    adapters = adapters_for(projects)
    [repo] = _skill_repos(projects, adapters, tmp_path, dry_run=False, telegram=True)
    assert repo.vcs is adapters["app"][0] and repo.vcs._token == "tok-gl"
    assert (repo.checkout._url, repo.checkout._auth_user, repo.checkout._token) == (url, "oauth2", "tok-gl")
    assert repo.checkout.base_branch == "main"


def _unservable(flow: str, missing: str) -> dict[str, LoadedProject]:
    """acme/app on `flow`, with no forge token, no Telegram chat, or its repo id in a second project too."""
    app = _repo("app", flow, token="" if missing == "token" else None, chat="" if missing == "chat" else "7")
    projects = {"acme": LoadedProject(repos={"app": app})}
    if missing == "unique id":
        projects["beta"] = LoadedProject(repos={"app": _repo("app", "both", owner="beta-org", token="tok-beta")})
    return projects


@pytest.mark.parametrize("missing, why", [("token", "no forge token"), ("chat", "no Telegram chat"),
                                          ("unique id", "a repo id two projects share")])
def test_a_skill_repo_that_cannot_be_served_says_its_tickets_are_not_worked(tmp_path, capsys, caplog, missing, why):
    """When the skill flow cannot serve a repo with a section, no flow works its tickets."""
    projects = _unservable("skill", missing)
    with caplog.at_level(logging.WARNING, logger="main"):
        repos = _skill_repos(projects, adapters_for(projects), tmp_path, dry_run=False, telegram=True)
    assert "acme/app" not in [r.scope for r in repos]
    assert f"  Skill flow: off for acme/app ({why}); its tickets are not worked\n" in capsys.readouterr().out
    assert "acme/app" in caplog.text and "not run" in caplog.text


@pytest.mark.parametrize("bug, task, line", [
    ("cleave:fix-this", "cleave:implement-this",
     "  Skill flow acme/app: bugs cleave:fix-this (Cleave's), tasks cleave:implement-this (Cleave's)\n"),
    ("cleave:fix-this", "implement-this",
     "  Skill flow acme/app: bugs cleave:fix-this (Cleave's), tasks implement-this (the repo's own)\n"),
    ("fix-this", "tools:implement",
     "  Skill flow acme/app: bugs fix-this (the repo's own), tasks tools:implement (the repo's own)\n"),
])
def test_a_served_repo_gets_a_line_that_names_its_skills(tmp_path, capsys, bug, task, line):
    projects = projects_with(both=["app"])
    flow = projects["acme"].repos["app"].skill_flow
    flow.bug_skill, flow.task_skill = bug, task
    [repo] = _skill_repos(projects, adapters_for(projects), tmp_path, dry_run=False, telegram=True)
    assert line in capsys.readouterr().out


def test_a_repo_that_is_not_served_gets_no_skills_line(tmp_path, capsys):
    projects = _unservable("both", "token")
    assert _skill_repos(projects, adapters_for(projects), tmp_path, dry_run=False, telegram=True) == []
    assert "Skill flow acme/app: bugs" not in capsys.readouterr().out


class FakeRunner:
    """Stands in for the SkillRunner, keeping the arguments it was built with: start() (the recovery) and
    loop(stop) count their calls, and the loop returns once stop is set."""

    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs
        self.started = self.looped = 0
        self.stops: list[asyncio.Event] = []

    def wake(self) -> None:
        pass

    def set_actions(self, actions) -> None:
        self.actions = actions

    async def start(self):
        self.started += 1

    async def loop(self, stop):
        self.looped += 1
        self.stops.append(stop)
        await stop.wait()


async def test_start_skill_recovers_at_once_and_loops_when_ready():
    runner, ready = FakeRunner(), asyncio.Event()
    tasks = _start_skill(runner, ready, wait=60)
    await asyncio.sleep(0)
    assert runner.started == 1 and runner.looped == 0
    ready.set(); await asyncio.sleep(0.01)
    assert runner.looped == 1
    await _stop_background(tasks, timeout=1.0)


async def test_start_skill_stops_by_its_event():
    runner, ready = FakeRunner(), asyncio.Event()
    tasks = _start_skill(runner, ready, wait=60)
    ready.set(); await asyncio.sleep(0.01)
    assert list(tasks) == ["Skill runs"]
    [(task, stop)] = tasks.values()
    assert runner.stops == [stop]
    await _stop_background(tasks, timeout=1.0)
    assert task.done() and not task.cancelled()   # stopped by its event, not cancelled


class FakePoll:
    def __init__(self):
        self.stops: list[asyncio.Event] = []

    async def loop(self, stop):
        self.stops.append(stop)
        await stop.wait()


async def test_start_skill_starts_the_assigned_poll_when_ready():
    runner, poll, ready = FakeRunner(), FakePoll(), asyncio.Event()
    tasks = _start_skill(runner, ready, wait=60, assigned=poll)
    await asyncio.sleep(0)
    assert poll.stops == []
    ready.set(); await asyncio.sleep(0.01)
    assert len(poll.stops) == 1
    await _stop_background(tasks, timeout=1.0)


async def test_start_skill_stops_the_assigned_poll_by_its_event():
    runner, poll, ready = FakeRunner(), FakePoll(), asyncio.Event()
    tasks = _start_skill(runner, ready, wait=60, assigned=poll)
    ready.set(); await asyncio.sleep(0.01)
    task, stop = tasks["Assigned poll"]
    assert poll.stops == [stop]
    await _stop_background(tasks, timeout=1.0)
    assert task.done() and not task.cancelled()


def test_start_skill_without_a_runner_starts_nothing():
    assert _start_skill(None, asyncio.Event()) == {}


class _Built:
    """Stands in for the SkillIntake or the SkillReplies main builds, keeping its arguments."""

    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs


_SKILL_FLOW = {"bug_skill": "fix-this", "task_skill": "implement-this", "notes_dir": "ai_instructions/{key}",
               "worktree_dir": ".claude/worktrees/{key}"}


def _repo_yaml(name: str, flow: str, token: str) -> str:
    return yaml.safe_dump({
        "repo": {"id": name, "name": f"acme-{name}"},
        "vcs": {"provider": "github", "default_branch": "develop",
                "github": {"token": token, "owner": "acme-org", "repo": f"acme-{name}"}},
        "ticket_flow": flow, "tracker_label": name,
        **({} if flow == "staged" else {"skill_flow": _SKILL_FLOW}),
    })


def _run_main(tmp_path, monkeypatch, *, flow: str = "both", telegram: bool = True, dry_run: bool = False,
              tokenless_web: bool = False, language: str = "", web_flow: str = "both", real_intake: bool = False,
              poll_interval: int = 300, dashboard: bool = False):
    """main() from start to shutdown, over a config with one project, acme, whose repo app has `flow` as its
    ticket_flow and whose chat is 7 (in `language`, "": global.yaml's), and with the dashboard off unless `dashboard`. Each repo's tracker
    label is its id; the daemon polls every `poll_interval` s. With `tokenless_web`, a second repo, web, on `web_flow`
    but with no GitHub token. With `telegram`, a bot token and 42 as the global chat (no request is made). Returns what
    main built (the daemon's loop as "loop" and its registry as "serving", the runner, the keeper,
    the board, the intake, the replies, the label scan as "scan" and the command handler as "handler"; each only when
    built; the intake the real one with `real_intake`) and the names it gave _stop_background. A second call on the
    same tmp_path rewrites the config and keeps reviewer.db."""
    monkeypatch.setenv("ACME_GITHUB_TOKEN", "tok-app")
    cfg = tmp_path / "config-live"
    repos_dir = cfg / "projects" / "acme" / "repos"
    repos_dir.mkdir(parents=True, exist_ok=True)
    project_telegram = "telegram:\n  default_chat_id: '7'\n" + (f"  language: {language}\n" if language else "")
    (cfg / "projects" / "acme" / "project.yaml").write_text(
        "project:\n  id: acme\n  name: Acme\n" + project_telegram, encoding="utf-8")
    (repos_dir / "app.yaml").write_text(_repo_yaml("app", flow, "${ACME_GITHUB_TOKEN}"), encoding="utf-8")
    if tokenless_web:
        (repos_dir / "web.yaml").write_text(_repo_yaml("web", web_flow, ""), encoding="utf-8")
    global_yaml = _MINIMAL_GLOBAL_YAML.format(
        ws=tmp_path / "ws", log=tmp_path / "log", db=tmp_path / "events.db", rv=tmp_path / "rv" / "reviewer.db",
    ).replace("poll_interval_seconds: 300", f"poll_interval_seconds: {poll_interval}", 1)
    global_yaml += f"dashboard:\n  enabled: {str(dashboard).lower()}\n  db_path: {tmp_path / 'events.db'}\n"
    if telegram:
        global_yaml = global_yaml.replace("bot_token: ''", "bot_token: '123:not-a-real-bot-token'", 1)
        global_yaml = global_yaml.replace("default_chat_id: ''", "default_chat_id: '42'", 1)
    (cfg / "global.yaml").write_text(global_yaml, encoding="utf-8")
    built: dict = {}

    def recorder(name, cls):
        def build(*args, **kwargs):
            built[name] = cls(*args, **kwargs)
            return built[name]
        return build

    async def no_event(self):
        return None

    async def no_send(self, chat_id, text, buttons=None, reply_to_message_id=None):
        return 1

    def keep_handler(self, handler):
        built["handler"] = handler

    stopped: list[str] = []

    async def stop_background(background, timeout):
        stopped.extend(background)
        await _stop_background(background, timeout)

    async def idle(self, stop):
        self.first_round.set()   # the first round is done at once: the runner's loop starts
        await stop.wait()

    class NoTickets(DaemonLoop):
        async def run(self):   # the daemon shuts down at once
            return None

    monkeypatch.setenv("GRADLE_USER_HOME", str(tmp_path / "gradle"))   # main caps build memory there
    monkeypatch.setattr(main, "_stop_background", stop_background)
    monkeypatch.setattr(runner_module, "SkillRunner", recorder("runner", FakeRunner))
    monkeypatch.setattr(intake_module, "SkillIntake", recorder("intake", SkillIntake if real_intake else _Built))
    monkeypatch.setattr(scan_module, "TicketScan", recorder("scan", FakeRunner))
    monkeypatch.setattr(replies_module, "SkillReplies", recorder("replies", _Built))
    monkeypatch.setattr(TelegramAdapter, "start_polling", no_event)
    monkeypatch.setattr(TelegramAdapter, "stop_polling", no_event)
    monkeypatch.setattr(TelegramAdapter, "send_message", no_send)
    monkeypatch.setattr(TelegramAdapter, "set_command_handler", keep_handler)
    monkeypatch.setattr(CredentialHealth, "run", idle)
    monkeypatch.setattr(projects_module, "Projects", recorder("serving", Projects))
    monkeypatch.setattr(daemon_loop_module, "DaemonLoop", recorder("loop", NoTickets))
    root = logging.getLogger()
    before = list(root.handlers)
    monkeypatch.setattr(root, "handlers", list(before))   # main adds its log file's handler
    try:
        assert main.main(["--config", str(cfg), *(["--dry-run"] if dry_run else [])]) == 0
    finally:
        for handler in root.handlers:
            if handler not in before:
                handler.close()
    return cfg, built, stopped


def test_main_wires_the_skill_flow(tmp_path, monkeypatch, capsys):
    cfg, built, stopped = _run_main(tmp_path, monkeypatch, language="uk")

    assert "  Skill flow: 1 repo(s)\n" in capsys.readouterr().out
    served, runner, intake, replies = built["serving"], built["runner"], built["intake"], built["replies"]
    repos, store, chat, llm = runner.args
    assert [r.scope for r in repos] == ["acme/app"]
    assert repos[0].checkout.path == tmp_path / "rv" / "skill" / "repos" / "acme" / "app"
    assert repos[0].vcs is served.repo_vcs["app"][0]   # the adapter main registered for the repo
    assert type(llm).__name__ == "ClaudeCodeAdapter"
    # One store and one chat: a reply and the runner are kept apart by the lock inside the one store object.
    assert isinstance(store, SkillStore) and isinstance(chat, SkillChat)
    assert store is intake.args[0] is replies.args[0] is chat._store
    assert chat is replies.args[1] and isinstance(chat._notifier, TelegramAdapter)
    kwargs = runner.kwargs
    assert isinstance(kwargs["slot"], asyncio.Semaphore)
    # The sessions' builds wait for that same slot over the skill directory's socket.
    assert kwargs["build_slot"]._slot is kwargs["slot"]
    assert kwargs["build_slot"].path == tmp_path / "rv" / "skill" / "build-slot.sock"
    # project.yaml sets no parallelism: 3 at once, as for a project the daemon does not know.
    assert kwargs["limit_of"]("acme") == 3 and kwargs["limit_of"]("gone") == 3
    assert isinstance(kwargs["switches"], Switches)
    failing = kwargs["credential_failing"]
    assert isinstance(failing.__self__, CredentialHealth) and failing.__name__ == "failing"
    assert isinstance(kwargs["get_mode"].__self__, ModeHandler) and kwargs["get_mode"].__name__ == "get_mode"
    assert kwargs["runs_dir"] == tmp_path / "rv" / "skill" / "runs"
    assert kwargs["secret_paths"] == [Path(main.__file__).parent / ".env", cfg.absolute()]
    assert isinstance(kwargs["event_bus"], EventBus)
    assert kwargs["language_of"]("acme/app") == "uk"   # the project's telegram.language
    tracker = MagicMock()
    served.register_tracker("acme", tracker)
    assert kwargs["tracker_for"]("acme") is tracker   # by project id, as the runner asks
    # The intake: writing to the runs directory, waking the runner, telling the repo's chat.
    _, runs_dir, chat_id_for = intake.args
    assert runs_dir == kwargs["runs_dir"]
    assert set(intake.kwargs) == {"wake", "serves", "default_model",
                                  "project_repos", "co_readers"}
    assert list(intake.kwargs["project_repos"]("acme")) == ["app"]
    assert intake.kwargs["wake"] == runner.wake
    assert intake.kwargs["serves"]("acme/app") and not intake.kwargs["serves"]("acme/web")   # only the runner's repos
    assert chat_id_for(served.projects["acme"].repos["app"]) == "7"   # the repo's chat
    assert chat_id_for(RepoConfig()) == "42"                           # else the global one
    # The replies: on the command handler, waking the runner; a known scope's language, else the chat's.
    assert replies.args[2] == runner.wake and built["handler"]._skill is replies
    assert "comparisons" not in replies.kwargs and "wake_keeper" not in replies.kwargs
    language_of = replies.kwargs["language_of"]
    assert language_of("acme/app", "42") == "uk"
    assert language_of("", "7") == "uk" and language_of("", "42") == "en"
    # The replies act through the layer of a run's actions, on the same store, chat and runner; what
    # it does to a run's message is in the run's project's language.
    actions = replies.kwargs["actions"]
    assert isinstance(actions, SkillActions)
    assert actions._store is store and actions._chat is chat and actions._wake == runner.wake
    assert actions._language_of("acme/app") == "uk"
    assert runner.actions is actions      # the runner's buttons offer what the replies take
    SkillReplies(*replies.args, **replies.kwargs)
    # The runner recovered at once, looped once the first credential round was done and stopped by its event; the
    # label scan and the To do column's poll run beside it for the served repo.
    assert stopped == ["Credential health", "Skill runs", "Ticket scan", "Assigned poll"]
    assert runner.started == 1 and [s.is_set() for s in runner.stops] == [True]


def test_main_gives_the_skill_chat_the_live_layer(tmp_path, monkeypatch):
    """The daemon's one live layer; a run's message it moves is anchored again by the skill chat."""
    _, built, _ = _run_main(tmp_path, monkeypatch)
    chat = built["runner"].args[2]
    assert isinstance(chat._live, LiveMessages) and chat._live._movers["run"] == chat.moved


def test_the_intake_main_builds_refuses_a_repo_it_skipped(tmp_path, monkeypatch, caplog):
    """web is on both but has no GitHub token: no runner serves it, so the intake makes no run for its tickets."""
    with caplog.at_level(logging.WARNING, logger="main"):
        _, built, _ = _run_main(tmp_path, monkeypatch, tokenless_web=True)
    assert "acme/web" in caplog.text and "no forge token" in caplog.text
    recorded = built["intake"]
    assert [r.scope for r in built["runner"].args[0]] == ["acme/app"]
    SkillIntake(*recorded.args, **recorded.kwargs)   # the real intake takes what main gave it
    assert not recorded.kwargs["serves"]("acme/web") and recorded.kwargs["serves"]("acme/app")


def test_main_gives_the_intake_the_organizations_on_the_same_jira_project(tmp_path, monkeypatch):
    """By the live projects (a hot-reloaded one counts), each named by its project.name, else its id."""
    _, built, _ = _run_main(tmp_path, monkeypatch)
    co_readers = built["intake"].kwargs["co_readers"]
    assert list(co_readers("acme")) == []
    for project_id, name in (("a", "Shop A"), ("b", "")):
        project = LoadedProject()
        project.config.project.name = name
        jira = project.config.tracker.jira
        jira.url, jira.project_key, jira.trigger_labels = "https://initech.atlassian.net", "SHOP", []
        built["serving"].projects[project_id] = project
    assert list(co_readers("a")) == [("b", "b")] and list(co_readers("b")) == [("a", "Shop A")]


def test_main_builds_nothing_without_a_both_repo(tmp_path, monkeypatch, capsys):
    _, built, stopped = _run_main(tmp_path, monkeypatch, flow="staged")

    assert "Skill flow" not in capsys.readouterr().out
    assert set(built) == {"loop", "serving", "handler"}   # no runner, no intake, no replies
    assert built["handler"]._skill is None
    assert stopped == ["Credential health"]


@pytest.mark.parametrize("telegram, dry_run, line", [
    (False, False, "  Skill flow: off (no Telegram); tickets of repos on skill are not worked\n"),
    (True, True, "  Skill flow: off (dry-run); tickets of repos on skill are not worked\n")])
def test_main_skill_flow_off(tmp_path, monkeypatch, capsys, telegram, dry_run, line):
    """A run nobody could be told about, or one a dry run would make, is never created: no intake is attached."""
    _, built, stopped = _run_main(tmp_path, monkeypatch, telegram=telegram, dry_run=dry_run)

    out = capsys.readouterr().out
    assert line in out and "Skill flow: 1 repo(s)" not in out
    assert not {"runner", "intake", "replies"} & set(built)
    if telegram:
        assert built["handler"]._skill is None
    assert stopped == ["Credential health"]


class MainRig:
    """main() run on one tmp_path, so every run reads and writes the same reviewer.db: `store` is a SkillStore on it,
    for what an earlier daemon left there."""

    def __init__(self, tmp_path, monkeypatch):
        self._tmp_path, self._monkeypatch = tmp_path, monkeypatch
        self.store = SkillStore(connect(tmp_path / "rv" / "reviewer.db"))
        self.stopped: list[str] = []
        self.language = ""   # acme's telegram.language for the next run

    def wired(self, both=()) -> SimpleNamespace:
        """main() with the repo app on ticket_flow both when it is in `both`, else staged; what it built."""
        _, built, self.stopped = _run_main(self._tmp_path, self._monkeypatch,
                                           flow="both" if "app" in both else "staged", language=self.language)
        return SimpleNamespace(command_handler=built["handler"], built=built)

    def start(self) -> list[str]:
        """The names of the background tasks main stopped, with app on both."""
        self.wired(both=["app"])
        return self.stopped


@pytest.fixture
def main_rig(tmp_path, monkeypatch):
    return MainRig(tmp_path, monkeypatch)


def test_the_runner_starts_and_stops_with_the_daemon(main_rig):
    assert "Skill runs" in main_rig.start()


def test_skill_off_with_old_anchors(main_rig):
    main_rig.store.add_anchor("-100", 5, "run1", NOW)
    handler = main_rig.wired(both=[]).command_handler
    assert isinstance(handler._skill, SkillOff)
    # On the daemon's own store, answering in the chat's language.
    assert handler._skill.is_anchor("-100", 5) and not handler._skill.is_anchor("-100", 6)
    main_rig.language = "uk"
    off = main_rig.wired(both=[]).command_handler._skill
    assert off._language_of("7") == "uk" and off._language_of("42") == "en"   # acme's chat; the global one


def test_no_skill_off_on_a_daemon_that_never_used_it(main_rig):
    assert main_rig.wired(both=[]).command_handler._skill is None


# --- /status of the wired daemon ---

def test_status_counts_from_the_last_tracker_poll_not_from_the_start(main_rig, tmp_path):
    """The label scan tells the handler each time a tracker answers (test_main_starts_the_ticket_scan_with_a_served_repo
    checks the wiring); /status counts from then."""
    handler = main_rig.wired(both=["app"]).command_handler
    handler._last_poll_time -= 3600   # the daemon started an hour ago
    assert "Last Jira poll: 1h 0m ago" in handler._summary_text()
    handler.update_last_poll_time()
    assert re.search(r"Last Jira poll: \ds ago", handler._summary_text())


# --- the code-review fix wave ---

@pytest.mark.parametrize("flow, telegram", [
    ("staged", False),   # no skill flow at all: the skill store is still built
    ("both", False),     # skill flow off (no Telegram)
    ("staged", True),    # the has_anchors check too
    ("both", True),      # the skill repos too
    ("skill", True),
])
def test_one_skill_connection_on_every_daemon(tmp_path, monkeypatch, flow, telegram):
    """The switches', the reviewer store's and the skill store's: the skill store is built whatever the daemon
    serves, and every part of the skill flow shares that one store."""
    calls = []
    real = db_module.connect

    def counting(*args, **kwargs):
        calls.append(args)
        return real(*args, **kwargs)

    monkeypatch.setattr(db_module, "connect", counting)
    _run_main(tmp_path, monkeypatch, flow=flow, telegram=telegram)
    assert len(calls) == 3


# --- a repo on skill ---

def _ticket(key: str, *labels: str) -> TicketData:
    return TicketData(id=key, url=f"https://acme.example/browse/{key}", summary="Login crashes", description="",
                      labels=["ai-pipeline", *labels], status="To Do")


def _tickets_set(tmp_path, **states: str) -> None:
    """The tickets switches an earlier daemon left, by scope ("*": the global one); a first boot has them paused."""
    switches = Switches(connect(tmp_path / "rv" / "reviewer.db"))
    for scope, state in states.items():
        switches.set("tickets", state, scope=scope)


def test_main_starts_the_ticket_scan_with_a_served_repo(tmp_path, monkeypatch, capsys):
    _, built, stopped = _run_main(tmp_path, monkeypatch, flow="skill", poll_interval=77)
    serving, scan, runner, handler = built["serving"], built["scan"], built["runner"], built["handler"]
    projects, tracker_for, intake, store, served = scan.args
    assert projects is serving.projects and intake is built["intake"]
    assert store is runner.args[1] and served == frozenset({"acme/app"})
    tracker = MagicMock()
    serving.register_tracker("acme", tracker)
    assert tracker_for("acme") is tracker
    assert scan.kwargs["interval_seconds"] == 77                       # the daemon's poll interval
    assert scan.kwargs["on_polled"] == handler.update_last_poll_time   # /status shows the scan's polls too
    # Looped once the first credential round was done, stopped by its own event with the other skill tasks.
    assert stopped == ["Credential health", "Skill runs", "Ticket scan", "Assigned poll"]
    assert scan.started == 0 and [s.is_set() for s in scan.stops] == [True]
    assert "  Skill flow: 1 repo(s)\n" in capsys.readouterr().out

    # A repo that says ticket_flow both is served and scanned like any; one the flow cannot serve is not scanned.
    _, built, stopped = _run_main(tmp_path, monkeypatch, flow="both", tokenless_web=True, web_flow="skill")
    assert [r.scope for r in built["runner"].args[0]] == ["acme/app"]
    assert built["scan"].args[4] == frozenset({"acme/app"}) and "Ticket scan" in stopped
    assert "  Skill flow: off for acme/web (no forge token); its tickets are not worked\n" in capsys.readouterr().out


@pytest.mark.parametrize("states, app, web", [
    ({}, False, False),                                   # a first boot: tickets paused globally
    ({"*": "running", "acme/app": "paused"}, False, True),  # the repo's own pause
    ({"*": "running"}, True, True),
])
def test_the_scan_takes_only_while_neither_tickets_pause_holds(tmp_path, monkeypatch, states, app, web):
    _tickets_set(tmp_path, **states)
    _, built, _ = _run_main(tmp_path, monkeypatch, flow="skill")
    is_running = built["scan"].kwargs["is_running"]
    assert (is_running("acme", "app"), is_running("acme", "web")) == (app, web)


@pytest.mark.parametrize("states, answer", [
    ({"*": "running"}, {"valid": ["ACME-1"],
                        "invalid": ["ACME-404: not found, or its repo is not on the skill flow"]}),
    ({}, {"valid": [], "invalid": ['ACME-1: tickets are paused globally — send "tickets start"',
                                    "ACME-404: not found, or its repo is not on the skill flow"]}),
    ({"*": "running", "acme/app": "paused"}, {"valid": [], "invalid": [
        'ACME-1: tickets are paused for acme/app — send "tickets start acme/app"',
        "ACME-404: not found, or its repo is not on the skill flow"]}),
])
def test_analyze_reaches_the_entrance_for_a_skill_repo(tmp_path, monkeypatch, states, answer):
    """"analyze ACME-1" on a repo on skill makes a standalone run, unless a tickets pause holds; a key the skill flow
    does not route is refused."""
    tracker = FakeTracker()
    tracker.tickets["ACME-1"] = _ticket("ACME-1", "app")
    monkeypatch.setattr(main, "_build_tracker_for_project", lambda cfg, project_id, on_auth_failure=None: tracker)
    _tickets_set(tmp_path, **states)
    _, built, _ = _run_main(tmp_path, monkeypatch, flow="skill", real_intake=True)

    assert asyncio.run(built["handler"]._analyze_callback(["ACME-1", "ACME-404"])) == answer
    runs = built["runner"].args[1].runs_for_ticket("acme/app", "ACME-1")   # the one skill store
    assert [(run.state, run.standalone) for run in runs] == ([("queued", True)] if answer["valid"] else [])


@pytest.mark.parametrize("flow, dry_run", [("staged", False), ("skill", True)])
def test_analyze_refuses_every_key_without_a_served_repo(tmp_path, monkeypatch, flow, dry_run):
    _, built, _ = _run_main(tmp_path, monkeypatch, flow=flow, dry_run=dry_run)
    assert built["handler"]._analyze_callback is main._not_taken


@pytest.mark.parametrize("kwargs, manual", [
    ({"flow": "both"}, True),
    ({"flow": "both", "tokenless_web": True, "web_flow": "skill"}, True),   # web cannot be served, app is
    ({"flow": "skill"}, True),
])
def test_analyze_goes_through_the_skill_flow_with_a_served_repo(tmp_path, monkeypatch, kwargs, manual):
    """Elsewhere every key is the staged path's, which looks it up itself: a second lookup would only double the tracker
    calls."""
    _, built, _ = _run_main(tmp_path, monkeypatch, **kwargs)
    callback = built["handler"]._analyze_callback
    assert "intake" in built and isinstance(callback, ManualTake) == manual


def test_analyze_asks_the_tracker_of_a_project_added_by_hot_reload(tmp_path, monkeypatch):
    """The trackers analyze asks are the ones main registers on the registry, a hot-reloaded project's too."""
    added = FakeTracker()
    added.tickets["ACME-7"] = _ticket("ACME-7", "app")
    monkeypatch.setattr(main, "_build_tracker_for_project",
                        lambda cfg, project_id, on_auth_failure=None: added if project_id == "beta" else None)
    _tickets_set(tmp_path, **{"*": "running"})
    _, built, _ = _run_main(tmp_path, monkeypatch, flow="skill", real_intake=True)
    served = built["serving"]
    served.projects["beta"] = LoadedProject()   # as the rescan adds a project, then calls the hook
    for on_added in served._on_added:
        on_added("beta", served.projects["beta"])

    assert asyncio.run(built["handler"]._analyze_callback(["ACME-7"])) == {"valid": ["ACME-7"], "invalid": []}


def test_a_staged_directory_on_disk_no_longer_keeps_a_ticket_out(tmp_path, monkeypatch):
    """The label scan takes a labelled ticket whatever the staged flow left on disk; a skip row from before holds."""
    _, built, _ = _run_main(tmp_path, monkeypatch, flow="skill", real_intake=True)
    intake, repo_cfg = built["intake"], built["serving"].projects["acme"].repos["app"]
    (tmp_path / "ws" / "acme" / "app" / "tickets" / "ACME-1").mkdir(parents=True)   # global.yaml's workspaces.base_dir
    store = built["runner"].args[1]   # the one skill store
    store.add_skip("acme/app", "ACME-2", "worked by the staged flow", NOW)
    tracker = FakeTracker()
    tracker.tickets = {key: _ticket(key, "app") for key in ("ACME-1", "ACME-2")}

    async def scan():
        return [await intake.take(tracker.tickets[key], "acme", "app", repo_cfg, tracker, explicit=False)
                for key in ("ACME-1", "ACME-2")]

    taken, skipped = asyncio.run(scan())
    assert taken.run.ticket_id == "ACME-1" and (skipped.run, skipped.reason) == (None, "skipped: worked by the staged flow")


class _RecordingIntake:
    """Takes every ticket it is given but one of a repo without a skill_flow section, as the intake's serves check
    refuses it; records (key, scope)."""

    def __init__(self):
        self.taken: list[tuple[str, str]] = []

    async def take(self, ticket, project_id, repo_id, repo_cfg, tracker, *, explicit, carry=None, handoff="",
                   held_ok=False):
        self.taken.append((ticket.id, f"{project_id}/{repo_id}"))
        if not repo_cfg.skill_flow_set:
            return SimpleNamespace(run=None, reason=f"no skill runner serves {project_id}/{repo_id}")
        return SimpleNamespace(run=object(), reason="")


def _board_take_rig(skill=("app",), both=(), staged=("web",)):
    projects = projects_with(skill=skill, both=both, staged=staged)
    for repo_id, cfg in projects["acme"].repos.items():
        cfg.tracker_label = repo_id
    tracker = FakeTracker()
    tracker.tickets = {"ACME-1": _ticket("ACME-1", "app"), "ACME-2": _ticket("ACME-2", "web")}
    skill_repos = [SimpleNamespace(cfg=cfg, scope=f"acme/{repo_id}")
                   for repo_id, cfg in projects["acme"].repos.items() if cfg.skill_flow_set]
    switches = SimpleNamespace(is_running=lambda name, project_id, repo_id: True, get=lambda name: "running")
    intake = _RecordingIntake()
    take = main._board_take(intake, switches, projects=projects, trackers={"acme": tracker}, skill_repos=skill_repos)
    return take, intake


def test_the_boards_take_refuses_what_the_skill_flow_does_not_serve():
    """A key routed to a repo no runner serves is refused by the intake; a key no tracker knows with the board's one
    line: the board never reaches the staged flow (it is given no staged callback)."""
    take, intake = _board_take_rig()
    assert isinstance(take, ManualTake)
    answer = asyncio.run(take(["ACME-1", "ACME-2", "ACME-404"]))
    assert answer == {"valid": ["ACME-1"], "invalid": ["ACME-2: no skill runner serves acme/web",
                                                       "ACME-404: not found, or its repo is not on the skill flow"]}
    assert intake.taken == [("ACME-1", "acme/app"), ("ACME-2", "acme/web")]


def test_the_board_takes_nothing_without_a_served_repo():
    take, _ = _board_take_rig(skill=(), staged=("app",))
    assert take is None
    take, _ = _board_take_rig(skill=(), both=("app",))      # a repo that says both is served like any
    assert take is not None


@pytest.mark.parametrize("flow, take_scopes", [("skill", {"acme/app"}), ("both", {"acme/app"})])
def test_main_builds_the_runs_board(tmp_path, monkeypatch, flow, take_scopes):
    """The board gets the layer, and a take field only where the take's route exists; a run's notes directory is in
    its repo's skill checkout."""
    import orchestrator.skillflow.runs_board as runs_board_module

    boards: list[_Built] = []
    monkeypatch.setattr(runs_board_module, "RunsBoard", lambda *a, **kw: boards.append(_Built(*a, **kw)))
    _, built, _ = _run_main(tmp_path, monkeypatch, flow=flow)
    [board] = boards
    assert isinstance(board.args[1], SkillActions) and board.args[0] is built["runner"].args[1]
    assert board.kwargs["take_scopes"] == take_scopes
    assert board.kwargs["ticket_url"]("acme/app", "ACME-1") == ""   # the project tracks no Jira
    assert board.kwargs["in_reviews"]("acme/app") is False
    run = SimpleNamespace(scope="acme/app", ticket_id="ACME-1")
    assert board.kwargs["notes_dir"](run).endswith("/acme/app/ai_instructions/ACME-1")
    assert board.kwargs["notes_dir"](SimpleNamespace(scope="acme/gone", ticket_id="ACME-1")) == ""


def test_main_builds_one_shell_for_the_skill_flow(tmp_path, monkeypatch):
    _, built, _ = _run_main(tmp_path, monkeypatch)
    loop, served, runner = built["loop"], built["serving"], built["runner"]
    assert loop._cycles == [served.rescan]                                   # the rescan, once
    assert isinstance(runner.kwargs["slot"], asyncio.Semaphore)


def test_main_gives_the_registry_the_config_dir_and_the_loops_wake(tmp_path, monkeypatch):
    cfg, built, _ = _run_main(tmp_path, monkeypatch)
    loop, served = built["loop"], built["serving"]
    # The listener's event would go to a store whose loop has ended.
    monkeypatch.setattr(built["runner"].kwargs["event_bus"], "emit", lambda *args, **kwargs: None)
    repos_dir = cfg / "projects" / "beta" / "repos"
    repos_dir.mkdir(parents=True)
    (cfg / "projects" / "beta" / "project.yaml").write_text("project:\n  id: beta\n  name: Beta\n", encoding="utf-8")
    (repos_dir / "site.yaml").write_text(_repo_yaml("site", "staged", "${ACME_GITHUB_TOKEN}"), encoding="utf-8")
    loop.wake_event.clear()
    assert asyncio.run(served.rescan()) == ["beta"]      # without config_dir, rescan adds nothing for ever
    assert "beta" in served.projects
    assert loop.wake_event.is_set()                       # without wake, the added project waits for the next poll


def test_a_tracker_registered_later_reaches_every_holder(tmp_path, monkeypatch):
    takes: list[ManualTake] = []

    def take(*args, **kwargs):
        takes.append(ManualTake(*args, **kwargs))
        return takes[-1]

    monkeypatch.setattr(manual_module, "ManualTake", take)
    _, built, _ = _run_main(tmp_path, monkeypatch, flow="skill")
    served, tracker = built["serving"], MagicMock()
    served.register_tracker("acme", tracker)
    assert built["runner"].kwargs["tracker_for"]("acme") is tracker
    assert served.tracker_for("acme") is tracker
    assert built["handler"]._get_trackers()["acme"] is tracker                 # the command handler's resolver
    assert built["scan"].args[1]("acme") is tracker                            # the scan's lookup
    # The board's take and analyze: each holds the registry's own dict.
    assert len(takes) == 2 and all(t._trackers is served.trackers for t in takes)
    assert built["handler"]._analyze_callback in takes


def test_the_switches_and_telegram_wake_the_loop(tmp_path, monkeypatch):
    _, built, _ = _run_main(tmp_path, monkeypatch)
    wake_event = built["loop"].wake_event
    assert not wake_event.is_set()
    # The listener's event would go to a store whose loop has ended.
    monkeypatch.setattr(built["runner"].kwargs["event_bus"], "emit", lambda *args, **kwargs: None)
    built["runner"].kwargs["switches"].set("tickets", "running")   # its listener
    assert wake_event.is_set()
    wake_event.clear()
    built["handler"]._wake_fn()
    assert wake_event.is_set()


@pytest.mark.parametrize("flow", ["skill", "both"])
def test_the_board_has_a_todo_with_a_served_repo(tmp_path, monkeypatch, flow):
    """The To do column's store, its poll and its take route exist only where the board's take does."""
    import orchestrator.skillflow.runs_board as runs_board_module
    from orchestrator.skillflow.assigned_store import AssignedStore

    boards: list[_Built] = []
    monkeypatch.setattr(runs_board_module, "RunsBoard", lambda *a, **kw: boards.append(_Built(*a, **kw)))
    _run_main(tmp_path, monkeypatch, flow=flow)
    [board] = boards
    assert isinstance(board.kwargs["assigned"], AssignedStore)


def test_main_wires_runs_scopes_take_into_and_on_polled(tmp_path, monkeypatch):
    """analyze and the board's take know the skill runs and the served scopes; To do's Take takes a label-free ticket
    through the board take's take_into; the To do poll tells /status a tracker answered, as the label scan does."""
    import orchestrator.skillflow.assigned as assigned_module

    made: dict = {}

    def keep(name, cls):
        def build(*args, **kwargs):
            made.setdefault(name, []).append(cls(*args, **kwargs))
            return made[name][-1]
        return build

    monkeypatch.setattr(manual_module, "ManualTake", keep("manual", ManualTake))
    monkeypatch.setattr(assigned_module, "AssignedTake", keep("todo", assigned_module.AssignedTake))
    monkeypatch.setattr(assigned_module, "AssignedPoll", keep("poll", assigned_module.AssignedPoll))
    _, built, _ = _run_main(tmp_path, monkeypatch, flow="skill")
    handler, store = built["handler"], built["runner"].args[1]
    [board_take] = [take for take in made["manual"] if take is not handler._analyze_callback]
    assert len(made["manual"]) == 2
    assert all(take._runs is store and take._served == frozenset({"acme/app"}) for take in made["manual"])
    [todo] = made["todo"]
    assert todo._take is board_take and todo._take_into == board_take.take_into
    [poll] = made["poll"]
    assert poll._on_polled == handler.update_last_poll_time


# --- what the dashboard reads of the start: which repos the skill flow serves, and why one is off ---


def test_a_served_repo_is_reported_with_its_skills(tmp_path):
    projects = projects_with(skill=["app"])
    _skill_repos(projects, adapters_for(projects), tmp_path, dry_run=False, telegram=True)
    assert main._skill_report == {"acme/app": {"served": True, "bugs": "cleave:fix-this (Cleave's)",
                                               "tasks": "cleave:implement-this (Cleave's)"}}


def _off_for(why: str):
    """Projects and adapters whose repo acme/app is off for `why`."""
    if why == "no forge token":
        return projects_with(skill=["app"]), {}
    if why == "a repo id two projects share":
        beta = LoadedProject(repos={"app": _repo("app", "both", owner="beta-org", token="tok-beta")})
        projects = {**projects_with(skill=["app"]), "beta": beta}
        return projects, adapters_for(projects)
    projects = {"acme": LoadedProject(repos={"app": _repo("app", "skill", chat="")})}
    return projects, adapters_for(projects)


@pytest.mark.parametrize("why", ["no forge token", "a repo id two projects share", "no Telegram chat"])
def test_a_repo_that_is_off_is_reported_with_its_reason(tmp_path, capsys, why):
    projects, adapters = _off_for(why)
    _skill_repos(projects, adapters, tmp_path, dry_run=False, telegram=True)
    assert main._skill_report["acme/app"] == {"served": False, "reason": why}
    # The printed line is as before.
    assert f"  Skill flow: off for acme/app ({why}); its tickets are not worked\n" in capsys.readouterr().out


@pytest.mark.parametrize("kwargs, why", [({"dry_run": True, "telegram": True}, "dry-run"),
                                         ({"dry_run": False, "telegram": False}, "no Telegram")])
def test_with_no_telegram_every_asking_repo_is_reported_off(tmp_path, kwargs, why):
    projects = projects_with(both=["app"], skill=["api"], staged=["web"])
    _skill_repos(projects, adapters_for(projects), tmp_path, **kwargs)
    assert main._skill_report == {"acme/app": {"served": False, "reason": why},
                                  "acme/api": {"served": False, "reason": why}}


def test_the_report_is_of_the_last_start_only(tmp_path):
    projects = projects_with(skill=["app"])
    _skill_repos(projects, adapters_for(projects), tmp_path, dry_run=False, telegram=True)
    _skill_repos(projects_with(staged=["web"]), {}, tmp_path, dry_run=False, telegram=True)
    assert main._skill_report == {}


class _Stores:
    """The stores _live_work asks, holding the given rows; any state not given has none."""

    def __init__(self, runs=(), jobs=(), posts=()) -> None:
        self.runs, self.jobs, self.posts = list(runs), list(jobs), list(posts)

    def in_states(self, states):
        return [r for r in self.runs if r.state in states]

    def jobs_in_state(self, state):
        return [j for j in self.jobs if j.state == state]

    def posts_in_state(self, state):
        return [p for p in self.posts if p.state == state]


def _live(stores: _Stores, *, busy=(), taken=None) -> list[str]:
    review_jobs = None if taken is None else SimpleNamespace(in_flight=lambda: list(taken))
    return main._live_work(skill_store=stores, reviewer_store=stores,
                           setup=SimpleNamespace(busy=lambda: list(busy)),
                           review_jobs=review_jobs)


def test_live_work_names_each_thing_in_progress():
    stores = _Stores(
        runs=[SimpleNamespace(scope="acme/app", ticket_id="ACME-1", state="gates"),
              SimpleNamespace(scope="acme/app", ticket_id="ACME-2", state="running")],
        jobs=[SimpleNamespace(id="j7", scope="acme/app", number=7, state="running"),
              SimpleNamespace(id="j8", scope="acme/app", number=8, state="queued")],
        posts=[SimpleNamespace(scope="acme/app", number=9, state="posting"),
               SimpleNamespace(scope="acme/app", number=10, state="posted")],
    )
    assert _live(stores, busy=["the setup of acme/app (cloning)"]) == [
        "skill run acme/app ACME-1 (gates)", "skill run acme/app ACME-2 (running)",
        "review job acme/app #7", "a post to acme/app #9",
        "the setup of acme/app (cloning)",
    ]


def test_live_work_names_a_job_the_runner_took_that_the_store_still_shows_queued():
    queued = SimpleNamespace(id="j8", scope="acme/app", number=8, state="queued")
    assert _live(_Stores(jobs=[queued]), taken=[queued]) == ["review job acme/app #8"]


def test_live_work_names_a_running_job_the_runner_holds_once():
    running = SimpleNamespace(id="j7", scope="acme/app", number=7, state="running")
    assert _live(_Stores(jobs=[running]), taken=[running]) == ["review job acme/app #7"]


@pytest.mark.parametrize("state", ["queued", "deferred", "waiting", "interrupted", "stopped", "pr_open"])
def test_waiting_and_queued_runs_are_not_live(state):
    assert _live(_Stores(runs=[SimpleNamespace(scope="acme/app", ticket_id="ACME-1", state=state)])) == []


def test_the_restarts_shutdown_stops_each_loop_that_takes_work_then_the_daemon(tmp_path, monkeypatch):
    """The dashboard's restart is handed the daemon's live work, start time and report, and a shutdown that sets the
    stop event of every loop that starts work by itself before it shuts the daemon's loop down."""
    import uvicorn

    import dashboard.daemon_restart as restart_module
    import dashboard.web as web_module

    handed: dict = {}
    tasks: dict = {}
    seen: dict = {}
    start_skill = main._start_skill

    def keep_tasks(*args, **kwargs):
        tasks.update(start_skill(*args, **kwargs))
        return tasks

    def create_app(*args, **kwargs):
        shutdown = kwargs["restart_routes"]["shutdown"]
        seen["before"] = {name: stop.is_set() for name, (_, stop) in tasks.items()}
        shutdown()
        seen["after"] = {name: stop.is_set() for name, (_, stop) in tasks.items()}
        return object()

    class NoServer:
        def __init__(self, config):
            self.should_exit = False

        async def serve(self):
            return None

    monkeypatch.setattr(main, "_start_skill", keep_tasks)
    monkeypatch.setattr(restart_module, "build_restart_routes", lambda **kwargs: handed.update(kwargs) or handed)
    monkeypatch.setattr(web_module, "create_app", create_app)
    monkeypatch.setattr(uvicorn, "Server", NoServer)
    _, built, _ = _run_main(tmp_path, monkeypatch, flow="skill", dashboard=True)

    assert set(seen["before"]) == {"Skill runs", "Ticket scan", "Assigned poll"}
    assert not any(seen["before"].values()) and all(seen["after"].values())
    assert built["loop"].shutdown_event.is_set()
    assert handed["live"]() == []
    assert handed["served"]() == {"acme/app": {"served": True, "bugs": "fix-this (the repo's own)",
                                               "tasks": "implement-this (the repo's own)"}}
    assert handed["started_at"] < datetime.now(timezone.utc).isoformat()
    assert handed["supervised"]() in (True, False)


def test_main_names_the_obsolete_config_keys_once_at_its_start(tmp_path, monkeypatch, capsys):
    cfg, _, _ = _run_main(tmp_path, monkeypatch, flow="both")
    out = capsys.readouterr().out
    assert out.count("Config keys no longer read") == 1
    assert "projects/acme/repos/app.yaml: ticket_flow" in out
    _run_main(tmp_path, monkeypatch, flow="skill")          # ticket_flow: skill is what every repo is on
    assert "app.yaml: ticket_flow" not in capsys.readouterr().out


@pytest.mark.parametrize("telegram", [True, False])
def test_the_dashboard_tree_marks_the_repos_this_start_serves(tmp_path, monkeypatch, telegram):
    """Without Telegram no repo is served: the tree is there and says so."""
    import uvicorn

    import dashboard.web as web_module

    apps: list[dict] = []

    class NoServer:
        def __init__(self, config):
            self.should_exit = False

        async def serve(self):
            return None

    monkeypatch.setattr(web_module, "create_app", lambda *args, **kwargs: apps.append(kwargs) or object())
    monkeypatch.setattr(uvicorn, "Server", NoServer)
    _run_main(tmp_path, monkeypatch, flow="skill", telegram=telegram, dashboard=True)
    [kwargs] = apps
    assert kwargs["tree"]() == {"orgs": [{"id": "acme", "name": "Acme", "label_free": False, "repos": [
        {"id": "app", "name": "acme-app", "tickets": telegram, "reviews": False},
    ]}]}


def test_the_dashboard_serves_the_settings_of_each_loaded_repo(tmp_path, monkeypatch):
    """The repo settings routes read the live projects and the config dir the daemon started with."""
    import uvicorn
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    import dashboard.web as web_module

    apps: list[dict] = []

    class NoServer:
        def __init__(self, config):
            self.should_exit = False

        async def serve(self):
            return None

    monkeypatch.setattr(web_module, "create_app", lambda *args, **kwargs: apps.append(kwargs) or object())
    monkeypatch.setattr(uvicorn, "Server", NoServer)
    _run_main(tmp_path, monkeypatch, flow="skill", dashboard=True)
    [kwargs] = apps
    client = TestClient(Starlette(routes=kwargs["repo_settings_routes"]))
    r = client.get("/api/repo-settings/acme/app")
    assert r.status_code == 200 and r.json()["file"] == "projects/acme/repos/app.yaml"
    assert r.json()["values"]["vcs.github.token"] == "${ACME_GITHUB_TOKEN}"


@pytest.mark.parametrize("module", ["orchestrator.orchestrator", "workspace.workspace_manager",
                                    "orchestrator.workflow_router", "orchestrator.agent_failure_summarizer",
                                    "orchestrator.ticket_announce"])
def test_the_daemon_starts_with_no_staged_object(tmp_path, monkeypatch, capsys, module):
    """With the module unimportable (None in sys.modules makes an import raise), the daemon still starts and serves."""
    import sys
    monkeypatch.setitem(sys.modules, module, None)
    _, built, stopped = _run_main(tmp_path, monkeypatch, flow="skill")
    assert "  Skill flow: 1 repo(s)\n" in capsys.readouterr().out
    assert "Skill runs" in stopped and "orchestrator" not in built


@pytest.mark.parametrize("kwargs", [{"dry_run": False, "telegram": True}, {"dry_run": True, "telegram": False}])
def test_a_repo_without_a_skill_flow_section_says_its_tickets_are_not_worked(tmp_path, capsys, kwargs):
    """A repo with no skill_flow section is loaded (its reviewer works) and not served: the start says so, whatever
    else is served."""
    projects = projects_with(skill=["app"], staged=["web"])
    repos = _skill_repos(projects, adapters_for(projects), tmp_path, **kwargs)
    assert "acme/web" not in [r.scope for r in repos]
    assert "  acme/web: no skill_flow section; its tickets are not worked\n" in capsys.readouterr().out
