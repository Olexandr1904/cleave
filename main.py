#!/usr/bin/env python3
"""Cleave — Autonomous AI Development Pipeline.

Entry point for the daemon. Parses CLI arguments and starts the daemon's loop, with the skill flow, the
reviewer, Telegram and the dashboard beside it.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from collections.abc import Awaitable, Coroutine, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from orchestrator.skillflow.manual import ManualTake

logger = logging.getLogger(__name__)

from config.schemas import GlobalConfig, LoadedProject, ProjectConfig, RepoConfig, is_cleave_skill
from integrations.base.vcs import VCSInterface
from orchestrator.reviewer.chat import ReviewerChat
from orchestrator.reviewer.service import RepoContext, _where
from orchestrator.skillflow.runner import SkillRepo
from orchestrator.skillflow.store import SkillStore
from orchestrator.switches import scope_of


def _build_tracker_for_project(cfg, project_id, on_auth_failure=None):
    """Build a TrackerInterface from a TrackerConfig.

    Returns None if the provider's credentials are missing (lenient behavior —
    a project can be partially configured during setup).
    """
    if cfg.provider == "jira" and cfg.jira.url:
        from integrations.jira.jira_adapter import JiraAdapter
        j = cfg.jira
        return JiraAdapter(
            url=j.url, email=j.email, token=j.token,
            project_key=j.project_key,
            trigger_labels=j.trigger_labels,
            ignore_labels=j.ignore_labels,
            statuses={
                "todo": j.statuses.todo,
                "in_progress": j.statuses.in_progress,
                "in_review": j.statuses.in_review,
                "done": j.statuses.done,
            },
            on_auth_failure=on_auth_failure,
            transition_via=j.transition_via,
            transition_dates=j.transition_dates,
            todo_hidden_statuses=j.todo_hidden_statuses,
        )
    if cfg.provider == "trello" and cfg.trello.api_key and cfg.trello.token and cfg.trello.board_id:
        from integrations.trello.trello_adapter import TrelloAdapter
        t = cfg.trello
        return TrelloAdapter(
            api_key=t.api_key,
            token=t.token,
            board_id=t.board_id,
            trigger_labels=t.trigger_labels,
            ignore_labels=t.ignore_labels,
            list_mapping={
                "todo": t.lists.todo,
                "in_progress": t.lists.in_progress,
                "in_review": t.lists.in_review,
                "done": t.lists.done,
            },
            on_auth_failure=on_auth_failure,
        )
    # No matching provider configured or credentials missing — caller will
    # treat this project as "no tracker".
    logger.warning(
        "No tracker built for project %s (provider=%s); check credentials.",
        project_id, cfg.provider,
    )
    return None


def _build_vcs_adapter(
    repo_cfg: RepoConfig, on_auth_failure: Callable[[int], None] | None = None,
) -> VCSInterface | None:
    """Return the VCS adapter for this repo, or None if the provider is
    unsupported or required credentials are missing."""
    provider = repo_cfg.vcs.provider
    if provider == "github" and repo_cfg.vcs.github.token:
        from integrations.github.github_adapter import GitHubAdapter
        return GitHubAdapter(
            token=repo_cfg.vcs.github.token,
            owner=repo_cfg.vcs.github.owner,
            repo=repo_cfg.vcs.github.repo,
            on_auth_failure=on_auth_failure,
        )
    if provider == "gitlab" and repo_cfg.vcs.gitlab.token:
        from integrations.gitlab.gitlab_adapter import GitLabAdapter
        return GitLabAdapter(
            token=repo_cfg.vcs.gitlab.token,
            project_id=repo_cfg.vcs.gitlab.project_id,
            url=repo_cfg.vcs.gitlab.url or "https://gitlab.com",
            on_auth_failure=on_auth_failure,
        )
    return None


def _allowed_links(repo_cfg: RepoConfig, project_cfg: ProjectConfig) -> tuple[str, ...]:
    """The link prefixes a posted review body may use, lowercased as body_problems expects: the
    repo owner's on GitHub, or the repo's top group on GitLab (`https://<host>/<group>/`, read
    from its clone URL: the project path, or git.clone_url for a numeric id), plus the tracker's
    host (the Jira URL's scheme and host, or Trello's). A Jira URL without both adds none, nor
    does a GitLab repo without a clone URL: links to it are refused."""
    if repo_cfg.vcs.provider == "gitlab":
        links = _gitlab_group(repo_cfg)
    else:
        links = [f"https://github.com/{repo_cfg.vcs.github.owner}/"]
    tracker = project_cfg.tracker
    jira = urlsplit(tracker.jira.url)
    if tracker.provider == "jira" and jira.scheme and jira.hostname:
        links.append(f"{jira.scheme}://{jira.hostname}/")
    elif tracker.provider == "trello":
        links.append("https://trello.com/")
    return tuple(link.lower() for link in links)


def _gitlab_group(repo_cfg: RepoConfig) -> list[str]:
    """`<vcs.gitlab.url>/<the first part of the repo's path under it>/`, or none when the repo has
    no project path (_gitlab_project)."""
    try:
        _, _, path = _gitlab_project(repo_cfg)
    except ValueError:
        return []
    return [f"{_gitlab_base(repo_cfg)}/{path.split('/')[0]}/"]


def _gitlab_base(repo_cfg: RepoConfig) -> str:
    return (repo_cfg.vcs.gitlab.url or "https://gitlab.com").rstrip("/")   # as clone_target reads it


def _gitlab_project(repo_cfg: RepoConfig) -> tuple[str, str, str]:
    """(clone URL, git auth user, project path with its namespace) of a GitLab repo: clone_target's
    URL (from the project path, or git.clone_url for a numeric id) and its path under
    vcs.gitlab.url (`team/sub/example-repo`). ValueError, quoting neither URL, when it has no
    clone URL or its clone URL names no project under vcs.gitlab.url."""
    from config.skill_forge import clone_target
    url, user = clone_target(repo_cfg.vcs, repo_cfg.git)
    base = _gitlab_base(repo_cfg) + "/"
    path = url[len(base):].strip("/").removesuffix(".git") if url.lower().startswith(base.lower()) else ""
    if "/" not in path:   # every GitLab project is in a namespace
        raise ValueError("its clone URL names no project (group/name) under vcs.gitlab.url")
    return url, user, path


def _reviewed_scopes(contexts: list[RepoContext]) -> frozenset[str]:
    """The scope of every repo reviewer mode owns."""
    return frozenset(ctx.scope for ctx in contexts)


def _reviewer_contexts(
    global_config: GlobalConfig,
    projects: dict[str, LoadedProject],
    on_auth_failure: Callable[[str], Callable[[int], None]],
    *,
    dry_run: bool = False,
) -> list[RepoContext]:
    """One reviewer context per loaded repo with reviews enabled (GitHub or GitLab, checked at load).

    Each builds its own forge adapter, reporting a 401/403 through `on_auth_failure(key)` on the
    repo's `forge:<project>/<repo>` credential. A GitHub repo's readiness and poster are the
    repo's commands, run with the forge token; a GitLab repo's are the built-in ones, through its
    GitLab reader, and its clone fetches from clone_target's URL as its auth user, an MR's head
    from GitLab's ref. A repo without a forge token is skipped with a warning, and so is a GitLab
    repo without a project path (_gitlab_project: a numeric project id needs git.clone_url, as the
    skill flow's does). A dry run gets none: the reviewer would clone, send lines and write
    reviewer.db.
    """
    if dry_run:
        if any(r.reviewer.enabled for p in projects.values() for r in p.repos.values()):
            print("  Reviewer: off (dry-run)")
        return []

    from orchestrator.reviewer.clone import ReviewClone, github_clone_url, gitlab_pr_ref
    from orchestrator.reviewer.db import reviewer_db_path
    from orchestrator.reviewer.forge_github import GitHubForgeReader
    from orchestrator.reviewer.forge_gitlab import GitLabForgeReader
    from orchestrator.reviewer.poster import CommandPoster
    from orchestrator.reviewer.poster_gitlab import GitLabPoster
    from orchestrator.reviewer.readiness import CommandReadiness
    from orchestrator.reviewer.readiness_gitlab import GitLabReadiness
    from orchestrator.skillflow.gates import gate_commands

    clones_dir = reviewer_db_path(global_config.reviewer).parent / "repos"
    contexts: list[RepoContext] = []
    for project_id, project in projects.items():
        for repo_id, repo_cfg in project.repos.items():
            cfg = repo_cfg.reviewer
            if not cfg.enabled:
                continue
            gitlab = repo_cfg.vcs.provider == "gitlab"
            if gitlab:
                try:
                    url, git_user, path = _gitlab_project(repo_cfg)
                except ValueError as e:   # its text quotes no URL: either can hold a password
                    logger.warning("Reviews enabled for %s/%s, but %s; not reviewed", project_id, repo_id, e)
                    continue
            adapter = _build_vcs_adapter(
                repo_cfg, on_auth_failure=on_auth_failure(f"forge:{project_id}/{repo_id}"),
            )
            if adapter is None:
                logger.warning(
                    "Reviews enabled for %s/%s, but it has no forge token; not reviewed",
                    project_id, repo_id,
                )
                continue
            clone_dir = clones_dir / project_id / repo_id
            if gitlab:
                reader = GitLabForgeReader(adapter, project=path, web_url=f"{_gitlab_base(repo_cfg)}/{path}")
                clone = ReviewClone(clone_dir, url, cfg.base_branch, repo_cfg.vcs.gitlab.token,
                                    git_user=git_user, pr_ref=gitlab_pr_ref)
                readiness, forge, poster = GitLabReadiness(reader), reader, GitLabPoster(reader)
            else:
                github = repo_cfg.vcs.github
                clone = ReviewClone(
                    clone_dir, github_clone_url(github.owner, github.repo), cfg.base_branch, github.token,
                )
                readiness = CommandReadiness(
                    cfg.readiness, repo=f"{github.owner}/{github.repo}", token=github.token,
                )
                forge = GitHubForgeReader(adapter)
                poster = CommandPoster(
                    cfg.poster, repo=f"{github.owner}/{github.repo}", token=github.token,
                )
            contexts.append(RepoContext(
                project_id, repo_id, cfg, clone=clone, readiness=readiness, forge=forge, poster=poster,
                allowed_links=_allowed_links(repo_cfg, project.config),
                commit_author=(repo_cfg.git.commit_author_name, repo_cfg.git.commit_author_email),
                cleave_attribution=repo_cfg.git.cleave_attribution,
                lint_command=gate_commands(repo_cfg).get("lint", ""),
                build_env=tuple(repo_cfg.skill_flow.build_env),
            ))
    return contexts


def _skill_chat_id(repo_cfg: RepoConfig, global_chat_id: str) -> str:
    """The chat a repo's skill runs write to: the repo's (its project's) Telegram chat, else the
    global one; "" when there is neither."""
    return repo_cfg.telegram.default_chat_id or global_chat_id


# What the last start served, for the dashboard: "<project>/<repo>" -> {"served": True, "bugs": ..., "tasks": ...}
# or {"served": False, "reason": ...}, for each repo that asked for the skill flow. Filled by _skill_repos.
_skill_report: dict[str, dict] = {}


def _skill_off(project_id: str, repo_id: str, repo_cfg: RepoConfig, why: str) -> None:
    """The startup line of a repo with a skill_flow section the skill flow cannot serve: no flow works its
    tickets. The reason goes into _skill_report."""
    _skill_report[scope_of(project_id, repo_id)] = {"served": False, "reason": why}
    print(f"  Skill flow: off for {project_id}/{repo_id} ({why}); its tickets are not worked")


def _skill_repos(
    projects: dict[str, LoadedProject],
    vcs_adapters: dict[str, tuple[VCSInterface, RepoConfig]],
    skill_dir: Path,
    *,
    dry_run: bool,
    telegram: bool,
    global_chat_id: str = "",
    reviewed: frozenset[str] = frozenset(),
) -> list[SkillRepo]:
    """One skill repo per loaded repo with a skill_flow section (a clone target checked at load), a
    forge adapter and a Telegram chat; reviewed when its scope is in `reviewed`, the scopes reviewer
    mode owns.

    Its checkout is at skill_dir/repos/<project>/<repo>, cloned from its forge's URL as its auth
    user (clone_target), with the token its forge adapter was built from: the checkout's redact
    masks only its own token. A repo without a forge token, a chat (_skill_chat_id) or an id of its
    own is skipped with a warning, and a line (_skill_off). A dry run gets none, and nor does a
    daemon without Telegram: a run nobody could be told about is never made; a line says the skill
    flow is off when a repo asked for it, and that no flow works the tickets of a repo on skill.
    Each repo that asked is in _skill_report, served or off with its reason.
    """
    _skill_report.clear()
    wanted = [(project_id, repo_id, repo_cfg) for project_id, project in projects.items()
              for repo_id, repo_cfg in project.repos.items()
              if repo_cfg.skill_flow_set]
    # Loaded (its reviewer works) and not served: said once, so a section left out is never silent.
    for project_id, project in projects.items():
        for repo_id, repo_cfg in project.repos.items():
            if not repo_cfg.skill_flow_set:
                print(f"  {project_id}/{repo_id}: no skill_flow section; its tickets are not worked")
    if not wanted:
        return []
    # With the skill flow off, no flow works their tickets.
    unworked = "; tickets of repos on skill are not worked"
    if dry_run:
        print(f"  Skill flow: off (dry-run){unworked}")
        _skill_report.update({scope_of(p, r): {"served": False, "reason": "dry-run"} for p, r, _ in wanted})
        return []
    if not telegram:
        print(f"  Skill flow: off (no Telegram){unworked}")
        _skill_report.update({scope_of(p, r): {"served": False, "reason": "no Telegram"} for p, r, _ in wanted})
        return []

    from config.skill_forge import clone_target
    from orchestrator.skillflow.checkout import SkillCheckout

    repos: list[SkillRepo] = []
    for project_id, repo_id, repo_cfg in wanted:
        if repo_id not in vcs_adapters:
            _skill_off(project_id, repo_id, repo_cfg, "no forge token")
            logger.warning(
                "Skill flow on for %s/%s, but it has no forge token; not run", project_id, repo_id,
            )
            continue
        adapter, adapter_cfg = vcs_adapters[repo_id]
        # Keyed by repo id alone: the same id in another project keeps that project's adapter, with
        # its token.
        if adapter_cfg is not repo_cfg:
            _skill_off(project_id, repo_id, repo_cfg, "a repo id two projects share")
            logger.warning(
                "Skill flow on for %s/%s, but another project has a repo %s too; not run",
                project_id, repo_id, repo_id,
            )
            continue
        if not _skill_chat_id(repo_cfg, global_chat_id):
            _skill_off(project_id, repo_id, repo_cfg, "no Telegram chat")
            logger.warning(
                "Skill flow on for %s/%s, but it has no Telegram chat; not run",
                project_id, repo_id,
            )
            continue
        vcs = repo_cfg.vcs
        url, auth_user = clone_target(vcs, repo_cfg.git)
        token = vcs.github.token if vcs.provider == "github" else vcs.gitlab.token
        checkout = SkillCheckout(
            skill_dir / "repos" / project_id / repo_id, url, vcs.default_branch, token,
            auth_user=auth_user,
        )
        repos.append(SkillRepo(
            project_id, repo_id, repo_cfg, checkout, adapter,
            reviewed=scope_of(project_id, repo_id) in reviewed,
        ))
        flow = repo_cfg.skill_flow
        print(f"  Skill flow {project_id}/{repo_id}: bugs {_whose(flow.bug_skill)}, "
              f"tasks {_whose(flow.task_skill)}")
        _skill_report[scope_of(project_id, repo_id)] = {
            "served": True, "bugs": _whose(flow.bug_skill), "tasks": _whose(flow.task_skill)}
    return repos


def _whose(skill: str) -> str:
    """A skill's name and whose it is, for the start line of a served repo."""
    return f"{skill} (Cleave's)" if is_cleave_skill(skill) else f"{skill} (the repo's own)"


def _tickets_running(switches) -> Callable[[str, str], bool]:
    """(project, repo) -> whether its tickets run: neither the global tickets switch nor the repo's
    is paused."""
    return lambda project_id, repo_id: switches.is_running("tickets", project_id, repo_id)


def _ticket_scan(
    skill_repos: list[SkillRepo], intake, store: SkillStore, switches, *,
    projects: dict[str, LoadedProject], tracker_for: Callable, interval_seconds: float,
    on_polled: Callable[[], None] | None = None,
):
    """The label scan for the served repos, every `interval_seconds`, on the projects' live config;
    `on_polled` is told each time a tracker answers. None when no repo is served."""
    if not skill_repos:
        return None
    from orchestrator.skillflow.scan import TicketScan

    return TicketScan(
        projects, tracker_for, intake, store, frozenset(repo.scope for repo in skill_repos),
        is_running=_tickets_running(switches), on_polled=on_polled or (lambda: None),
        interval_seconds=interval_seconds,
    )


async def _not_taken(keys: list[str]) -> dict[str, list[str]]:
    """The answer for keys no tracker knows, or that no repo's label routes, and for every key on a daemon that
    serves no repo."""
    return {"valid": [], "invalid": [f"{key}: not found, or its repo is not on the skill flow" for key in keys]}


def _analyze_callback(
    intake, switches, *, projects: dict[str, LoadedProject], trackers: Mapping, skill_repos: list[SkillRepo],
    runs: SkillStore | None = None,
) -> Callable:
    """The command handler's "analyze KEY": with a served repo, a ticket routed to a repo goes to the
    intake's entrance, under the tickets switches; every other key is refused (_not_taken), and every key
    without a served repo. A label-free project's ticket goes to its latest run's repo, from `runs`."""
    if not skill_repos:
        return _not_taken
    from orchestrator.skillflow.manual import ManualTake

    return ManualTake(
        projects, trackers, intake, staged=_not_taken, is_running=_tickets_running(switches),
        paused_globally=lambda: switches.get("tickets") == "paused",
        runs=runs, served=frozenset(repo.scope for repo in skill_repos),
    )


def _board_take(
    intake, switches, *, projects: dict[str, LoadedProject], trackers: Mapping, skill_repos: list[SkillRepo],
    runs: SkillStore | None = None,
) -> ManualTake | None:
    """The dashboard board's take of tickets by key: a ticket routed to a repo goes to the intake's
    entrance, as "analyze KEY" takes it, under the same pauses; every other key is refused. None when
    no repo is served. Its take_into is To do's Take in a label-free project."""
    if not skill_repos:
        return None
    from orchestrator.skillflow.manual import ManualTake

    return ManualTake(
        projects, trackers, intake, staged=_not_taken, is_running=_tickets_running(switches),
        paused_globally=lambda: switches.get("tickets") == "paused",
        runs=runs, served=frozenset(repo.scope for repo in skill_repos),
    )


def _reviewer_chat(
    notifier, global_config: GlobalConfig, projects: dict[str, LoadedProject], store=None, translator=None,
    live=None,
) -> ReviewerChat | None:
    """The reviewer chat, else the operator chat; a failed send raises. With `store`, every message it
    sends is a reply anchor in it; with `translator`, the model-written text of its messages is
    translated into the Telegram language; with `live`, a job's message is the live message of its
    kind on the PR.

    None when there is no target (no Telegram, or no chat id): then no line counts as delivered.
    """
    from integrations.telegram.resolve import operator_chat_id

    chat_id = global_config.reviewer.telegram_chat_id or operator_chat_id(global_config, projects)
    if notifier is None or not chat_id:
        return None
    return ReviewerChat(notifier, chat_id, store=store, translator=translator, live=live)


def _allowed_chat_ids(global_config: GlobalConfig, projects: dict[str, LoadedProject]) -> set[str]:
    """The chats the command handler takes messages from: telegram.default_chat_id in global.yaml
    and each project's. The reviewer reads replies and taps in these chats only, and in none when
    there is none (the ticket pipeline then takes every chat). The reviewer chat is not added: when
    it is none of these, replies there are ignored, and the startup says so."""
    allowed_chat_ids: set[str] = set()
    if global_config.telegram.default_chat_id:
        allowed_chat_ids.add(global_config.telegram.default_chat_id)
    for proj in projects.values():
        pcid = proj.config.telegram.default_chat_id
        if pcid:
            allowed_chat_ids.add(pcid)
    reviewer_chat_id = global_config.reviewer.telegram_chat_id
    if reviewer_chat_id and reviewer_chat_id not in allowed_chat_ids:
        print("  Reviewer: replies are ignored — reviewer.telegram_chat_id is not an allowed chat")
        logger.warning(
            "Reviewer replies are ignored: reviewer.telegram_chat_id is not an allowed chat",
        )
    return allowed_chat_ids


def _start_background(name: str, coro: Coroutine) -> asyncio.Task:
    """A background task that logs, once, if it ends on an exception: else it would stop silently.

    Logged with the exception's class and raising file:line only: its message can carry
    subprocess stderr, so a token. A cancelled task or a clean return is not logged.
    """
    def report(task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception() is not None:
            logger.error("%s stopped unexpectedly: %s", name, _where(task.exception()))

    task = asyncio.create_task(coro)
    task.add_done_callback(report)
    return task


FIRST_ROUND_WAIT_SECONDS = 120.0


async def _when_ready(
    ready: asyncio.Event, stop: asyncio.Event,
    run: Callable[[asyncio.Event], Awaitable[None]], wait: float, *, name: str = "",
    start: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Await start() at once, when given; then run(stop) once `ready` is set or `wait` s have
    passed (a warning naming the part, `name`, says so); no run(stop) if `stop` is set first."""
    if start is not None:
        await start()
    waiters = {asyncio.create_task(ready.wait()), asyncio.create_task(stop.wait())}
    try:
        await asyncio.wait(waiters, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for waiter in waiters:
            waiter.cancel()
    if stop.is_set():
        return
    if not ready.is_set():
        logger.warning(
            "Credential health: first round not done after %.0f s; starting %s anyway",
            wait, name or "the reviewer",
        )
    await run(stop)


def _start_reviewer(
    reviewer, runner, small, ready: asyncio.Event | None = None, wait: float = FIRST_ROUND_WAIT_SECONDS,
) -> dict[str, tuple[asyncio.Task, asyncio.Event]]:
    """Start the reviewer's poll, its job runner and its edit and draft runner, each with its own
    stop event, for _stop_background. With `ready`, the poll and the two runners' loops start once
    it is set, `wait` s at most; the runners' start() (the jobs a dead process left running, failed)
    runs at once.

    Nothing without a repo to review: then none is built and all are None.
    """
    background = {}
    for name, part in (("Reviewer", reviewer), ("Review jobs", runner), ("Review edits", small)):
        if part is not None:
            stop = asyncio.Event()
            if ready is None:
                coro = part.run(stop)
            elif part is reviewer:   # the poll has nothing to recover: all of it waits
                coro = _when_ready(ready, stop, part.run, wait, name=name)
            else:
                coro = _when_ready(ready, stop, part.loop, wait, name=name, start=part.start)
            background[name] = (_start_background(name, coro), stop)
    return background


def _recover_posts(posting) -> None:
    """Without Telegram, whose replies' start() does this and announces each: the reviewer posts a restart left
    `posting`, marked interrupted and logged. Never raises (cancellation aside)."""
    try:
        posts = posting.recover()
    except Exception as e:
        logger.warning("Reviewer posts not recovered: %s", type(e).__name__)
        return
    for post in posts:
        logger.warning("Reviewer %s on %s#%d interrupted by a restart: marked interrupted",
                       post.kind, post.scope, post.number)


def _start_skill(
    runner, ready: asyncio.Event, wait: float = FIRST_ROUND_WAIT_SECONDS, *, scan=None, assigned=None,
) -> dict[str, tuple[asyncio.Task, asyncio.Event]]:
    """Start the skill runner with its own stop event, for _stop_background: its start() (the runs
    a dead process left running, interrupted) at once, its loop once `ready` is set, `wait` s at
    most. The label scan and the To do column's poll (`assigned`), when given, likewise (their loops
    only), each with its own stop event: no tracker is polled before the first round.

    Nothing without a runner: no repo runs the skill flow.
    """
    if runner is None:
        return {}
    stop = asyncio.Event()
    coro = _when_ready(ready, stop, runner.loop, wait, name="Skill runs", start=runner.start)
    background = {"Skill runs": (_start_background("Skill runs", coro), stop)}
    if scan is not None:
        scan_stop = asyncio.Event()
        coro = _when_ready(ready, scan_stop, scan.loop, wait, name="Ticket scan")
        background["Ticket scan"] = (_start_background("Ticket scan", coro), scan_stop)
    if assigned is not None:
        assigned_stop = asyncio.Event()
        coro = _when_ready(ready, assigned_stop, assigned.loop, wait, name="Assigned poll")
        background["Assigned poll"] = (_start_background("Assigned poll", coro), assigned_stop)
    return background


def _setup_service(
    global_config: GlobalConfig, *, config_dir: str, skill_dir: Path, llm, read_model: Callable[[], str],
    secret_paths: list[Path],
):
    """The dashboard wizard's setup service: its records beside the skill directory, its checkouts in it, its
    draft session on the Claude Code CLI (the daemon's adapter when it is one)."""
    from integrations.llm.claude_code_adapter import ClaudeCodeAdapter
    from orchestrator.setup.record import SetupStore
    from orchestrator.setup.service import SetupService

    root = Path(__file__).parent
    return SetupService(
        store=SetupStore(skill_dir.parent / "setup"), config_dir=Path(config_dir).absolute(), env_path=root / ".env",
        skill_dir=skill_dir, repo_root=root,
        llm=llm if isinstance(llm, ClaudeCodeAdapter) else ClaudeCodeAdapter(model_provider=read_model),
        read_model=read_model, secret_paths=secret_paths, global_chat_id=global_config.telegram.default_chat_id,
    )


def _live_work(*, skill_store, reviewer_store, setup, review_jobs=None) -> list[str]:
    """One line per thing in progress that a restart would cut: a skill run's turn or its gates (the plan reader
    runs inside such a run), a review job (running, or taken by `review_jobs`, the job runner, and not yet marked
    running), a post going out, a setup's clone, draft or write. A run that waits for the operator,
    or is queued, survives a restart and is not named."""
    jobs = {job.id: job for job in reviewer_store.jobs_in_state("running")}
    for job in review_jobs.in_flight() if review_jobs is not None else []:
        jobs.setdefault(job.id, job)
    return [
        *(f"skill run {run.scope} {run.ticket_id} ({run.state})" for run in skill_store.in_states(("running", "gates"))),
        *(f"review job {job.scope} #{job.number}" for job in jobs.values()),
        *(f"a post to {post.scope} #{post.number}" for post in reviewer_store.posts_in_state("posting")),
        *setup.busy(),
    ]


async def _stop_background(
    background: dict[str, tuple[asyncio.Task | None, asyncio.Event]], timeout: float,
) -> None:
    """Set every stop event, then wait for all the tasks under one budget; cancel the late ones.

    A None task is skipped. A task that raised never stops the rest: the callback of
    _start_background has logged it.
    """
    names = {task: name for name, (task, _) in background.items() if task is not None}
    for _, stop in background.values():
        stop.set()
    _, pending = await asyncio.wait(set(names), timeout=timeout)
    for task in pending:
        logger.warning("%s did not stop within %gs; cancelled", names[task], timeout)
        task.cancel()
    if pending:
        await asyncio.wait(pending)


def _stderr_level(handler: logging.Handler, environ: Mapping[str, str]) -> None:
    """CLEAVE_STDERR_LEVEL, a level name, as the stderr handler's level: under launchd stderr is a
    file nothing rotates, and the rotating log file has every line. Unset or not a level name:
    unchanged."""
    level = logging.getLevelName(environ.get("CLEAVE_STDERR_LEVEL", "").upper())
    if isinstance(level, int):
        handler.setLevel(level)


def _quiet_http_loggers() -> None:
    """httpx logs full request URLs at INFO; the Telegram Bot API URL carries the token."""
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def get_version() -> str:
    """Read version from package metadata, falling back to pyproject.toml."""
    try:
        from importlib.metadata import PackageNotFoundError, version
        return version("cleave")
    except PackageNotFoundError:
        pass
    try:
        from pathlib import Path
        import re
        pyproject = Path(__file__).parent / "pyproject.toml"
        match = re.search(r'version\s*=\s*"([^"]+)"', pyproject.read_text())
        return match.group(1) if match else "unknown"
    except Exception:
        return "unknown"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        prog="cleave",
        description="Cleave — Autonomous AI Development Pipeline",
    )
    parser.add_argument(
        "--config",
        required=True,
        metavar="PATH",
        help="Path to the configuration directory containing global.yaml and projects/",
    )
    parser.add_argument(
        "--project",
        metavar="ID",
        default=None,
        help="Run only for the specified project (by project id)",
    )
    parser.add_argument(
        "--repo",
        metavar="ID",
        default=None,
        help="Run only for the specified repo (by repo id, requires --project)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Poll tickets and log actions without executing agents or creating workspaces",
    )

    args = parser.parse_args(argv)

    if args.repo and not args.project:
        parser.error("--repo requires --project to be specified")

    return args


def main(argv: list[str] | None = None) -> int:
    """Main entry point."""
    started_at = datetime.now(timezone.utc).isoformat()
    args = parse_args(argv)

    version = get_version()
    print(f"Cleave v{version} starting with config: {args.config}")
    if args.project:
        print(f"  Project filter: {args.project}")
    if args.repo:
        print(f"  Repo filter: {args.repo}")
    if args.dry_run:
        print("  Mode: dry-run")

    # Load full config hierarchy
    from config.config_loader import ConfigError, load_config

    try:
        global_config, projects = load_config(
            args.config,
            project_filter=args.project,
            repo_filter=args.repo,
        )
    except ConfigError as e:
        from config.secret_text import Mask

        print(f"Configuration error: {Mask().text(str(e))}", file=sys.stderr)   # it can quote a value
        return 1

    print(f"  Config loaded: logging={global_config.logging.level}")
    print(f"  Projects discovered: {len(projects)}")
    for pid, proj in projects.items():
        print(f"    [{pid}] {proj.config.project.name} — {len(proj.repos)} repo(s)")
        for rid, repo in proj.repos.items():
            print(f"      [{rid}] {repo.repo.name}")
    from config.obsolete import obsolete_keys

    if obsolete := obsolete_keys(args.config):
        print(f"  Config keys no longer read (remove them when convenient): {'; '.join(obsolete)}")

    if not projects:
        print("  No active projects configured — dashboard starting so you can create one via the wizard.")

    # Initialize the daemon's components
    import asyncio

    from integrations.llm.claude_adapter import ClaudeAdapter
    from orchestrator import build_env
    from orchestrator.daemon_loop import DaemonLoop
    from orchestrator.projects import Projects

    # Configure logging — stderr (terminal) + rotating file (persistent).
    # Without the file handler, all logger.warning/error/info calls vanish
    # when the terminal running run.sh scrolls or closes, leaving us blind
    # for post-mortem analysis of agent/CLI failures.
    log_level = getattr(logging, global_config.logging.level.upper(), logging.INFO)
    log_format = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    stderr_handler = logging.StreamHandler()
    _stderr_level(stderr_handler, os.environ)
    logging.basicConfig(level=log_level, format=log_format, handlers=[stderr_handler])
    _quiet_http_loggers()

    from logging.handlers import RotatingFileHandler

    log_dir = Path(global_config.logging.dir)
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        # Probe write access — Path.mkdir(exist_ok=True) succeeds even on
        # an existing dir we can't write to.
        (log_dir / ".write-probe").touch()
        (log_dir / ".write-probe").unlink()
    except (PermissionError, OSError):
        log_dir = Path(__file__).parent / "data"
        log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "cleave-daemon.log"
    file_handler = RotatingFileHandler(
        str(log_file), maxBytes=10 * 1024 * 1024, backupCount=5,
    )
    file_handler.setFormatter(logging.Formatter(log_format))
    file_handler.setLevel(log_level)
    logging.getLogger().addHandler(file_handler)
    print(f"  Daemon logs: {log_file}")

    # Initialize event system
    from dashboard.events import EventBus
    from dashboard.event_store import EventStore

    event_bus = EventBus()
    db_path = global_config.dashboard.db_path
    if not Path(db_path).is_absolute():
        db_path = str(Path(__file__).parent / db_path)
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    event_store = EventStore(db_path)

    # Initialize LLM adapter (model read fresh from runtime store on every dispatch).
    import sqlite3 as _sqlite3

    def _read_model() -> str:
        with _sqlite3.connect(db_path) as _conn:
            row = _conn.execute(
                "SELECT value FROM settings WHERE key='model'"
            ).fetchone()
        if row is None:
            from dashboard.settings_store import DEFAULT_MODEL
            return DEFAULT_MODEL
        return row[0]

    if global_config.claude.api_key:
        llm = ClaudeAdapter(
            api_key=global_config.claude.api_key,
            default_model_provider=_read_model,
        )
        print("  LLM: Anthropic API adapter")
    else:
        from integrations.llm.claude_code_adapter import ClaudeCodeAdapter
        llm = ClaudeCodeAdapter(model_provider=_read_model)
        print("  LLM: Claude Code CLI adapter (using existing auth)")

    # Cap the JVM heap the build toolchain may request, so concurrent/oversized
    # Android builds don't OOM the host (Kotlin daemon getting killed mid-compile).
    if global_config.defaults.cap_build_memory:
        from orchestrator.build_env import apply_build_memory_limits, explicit_gradle_user_home
        gradle_user_home = explicit_gradle_user_home(os.environ)
        if gradle_user_home is None:
            print("  Build memory caps: skipped (GRADLE_USER_HOME not set; ~/.gradle is shared, left alone)")
        else:
            try:
                props = apply_build_memory_limits(
                    gradle_user_home,
                    gradle_heap_mb=global_config.defaults.build_gradle_heap_mb,
                    kotlin_heap_mb=global_config.defaults.build_kotlin_heap_mb,
                )
                print(
                    f"  Build memory caps applied: {props} "
                    f"(gradle={global_config.defaults.build_gradle_heap_mb}MB, "
                    f"kotlin={global_config.defaults.build_kotlin_heap_mb}MB)"
                )
            except OSError as e:
                print(f"  WARNING: could not write build memory caps: {e}")

    # Initialize integration adapters
    vcs = None
    notifier = None

    # Credential health — built before the adapters so they can report a 401/403 to it.
    import shutil

    from health.credentials import CredentialHealth, build_credentials
    from integrations.telegram.resolve import daemon_bot_token, operator_chat_id

    claude_bin = shutil.which("claude") or "claude"

    async def _credential_line(text: str) -> None:
        """Send a credential-health line to the operator chat; nothing without Telegram."""
        if notifier is None:
            return
        chat_id = operator_chat_id(global_config, projects)
        if chat_id:
            await notifier.send_message(chat_id, text)

    from orchestrator.tg_i18n import chat_language, project_language

    def _language_of(project_id: str) -> str:
        """The Telegram language of a project ("": global.yaml's), read from the live config: the
        dashboard's Settings change it without a restart."""
        return project_language(global_config, projects, project_id)

    credential_health = CredentialHealth(
        lambda: build_credentials(global_config, projects, claude_bin),
        send_line=_credential_line,
        language=lambda: _language_of(""),
    )

    def _auth_reporter(key: str) -> Callable[[int], None]:
        """The adapter callback that reports a 401/403 on credential `key`."""
        return lambda status: credential_health.report_auth_failure(key, status)


    # Build a tracker per project. Provider is dispatched on tracker.provider.
    from integrations.base.tracker import TrackerInterface
    trackers: dict[str, TrackerInterface] = {}
    for project_id, project in projects.items():
        tracker = _build_tracker_for_project(
            project.config.tracker, project_id,
            on_auth_failure=_auth_reporter(f"tracker:{project_id}"),
        )
        if tracker is not None:
            trackers[project_id] = tracker
            print(f"  Tracker for {project_id}: {project.config.tracker.provider}")

    # VCS adapter — per-repo; first non-None adapter becomes the daemon
    # default (used as fallback when a workspace has no repo-scoped adapter).
    vcs_adapters: dict[str, tuple[VCSInterface, RepoConfig]] = {}
    for proj_id, proj in projects.items():
        for repo_id, repo_cfg in proj.repos.items():
            adapter = _build_vcs_adapter(
                repo_cfg, on_auth_failure=_auth_reporter(f"forge:{proj_id}/{repo_id}"),
            )
            if adapter is None:
                continue
            vcs_adapters[repo_id] = (adapter, repo_cfg)
            if vcs is None:
                vcs = adapter
            print(f"  {repo_cfg.vcs.provider} adapter for {repo_id}")

    # Telegram notifier — prefer the global token, else fall back to the first
    # project that configured one. The dashboard wizard writes Telegram creds
    # per-project, so global is usually empty; without this fallback the
    # notifier stays None and every escalation dead-ends at FAILED with
    # "No notifier configured for escalation".
    tg_token, _ = daemon_bot_token(global_config, projects)
    translator = None
    if tg_token:
        from integrations.llm.claude_code_adapter import ClaudeCodeAdapter
        from integrations.telegram.telegram_adapter import TelegramAdapter
        from orchestrator.reviewer.db import reviewer_db_path
        from orchestrator.tg_translate import Translator

        notifier = TelegramAdapter(bot_token=tg_token, event_bus=event_bus)
        # Model-written text in a message for a project whose telegram.language is not English: one
        # light, tool-less `claude -p` turn per message, on the claude.ai login like the reviewer's.
        translator = Translator(
            ClaudeCodeAdapter(), work_dir=reviewer_db_path(global_config.reviewer).parent / "translate",
        )
        notifier.set_translator(translator)
        print("  Telegram adapter initialized")

    def _build_repo_adapters(project_id, project, logger_):
        """Build + register VCS adapters for each repo in a single project."""
        for repo_id, repo_cfg in project.repos.items():
            adapter = _build_vcs_adapter(
                repo_cfg, on_auth_failure=_auth_reporter(f"forge:{project_id}/{repo_id}"),
            )
            if adapter is None:
                continue
            serving.register_repo_vcs(repo_id, adapter, repo_cfg)
            logger_.info(
                "Hot-reload: registered %s adapter for %s",
                repo_cfg.vcs.provider, repo_id,
            )

    def on_project_added(project_id, new_project):
        log = logging.getLogger(__name__)
        _build_repo_adapters(project_id, new_project, log)

        if serving.tracker_for(project_id) is None:
            new_tracker = _build_tracker_for_project(
                new_project.config.tracker, project_id,
                on_auth_failure=_auth_reporter(f"tracker:{project_id}"),
            )
            if new_tracker is not None:
                serving.register_tracker(project_id, new_tracker)
                log.info(
                    "Tracker (%s) registered for project %s",
                    new_project.config.tracker.provider, project_id,
                )

        if command_handler is not None:
            pcid = new_project.config.telegram.default_chat_id
            if pcid:
                command_handler.add_allowed_chat_id(pcid)
            command_handler.set_trackers_resolver(lambda: dict(serving.trackers))

        for rid, repo in new_project.repos.items():
            event_bus.emit(
                "project_loaded",
                f"Project {project_id}/{rid}: {repo.repo.name}",
                project_id=project_id,
                data={"repo_id": rid, "repo_name": repo.repo.name},
            )

        log.info("Project %s added and live (no restart required)", project_id)

    loop = DaemonLoop(global_config, dry_run=args.dry_run)
    serving = Projects(projects, trackers=trackers, config_dir=args.config, wake=loop.wake)
    loop.add_cycle(serving.rescan)
    serving.on_added(on_project_added)
    slot = build_env.build_slot(global_config)


    # Register per-repo VCS adapters
    for repo_id, (adapter, repo_cfg) in vcs_adapters.items():
        serving.register_repo_vcs(repo_id, adapter, repo_cfg)

    # Initialize mode handler (auto/manual pipeline mode)
    from integrations.telegram.handlers.mode import ModeHandler

    daemon_state_path = str(Path(args.config) / "daemon_state.json")
    mode_handler = ModeHandler(
        state_file_path=daemon_state_path,
        default_mode=global_config.pipeline.mode,
    )
    print(f"  Mode handler initialized (mode: {mode_handler.get_mode()})")

    # Running/paused switches (tickets, reviews), persisted in reviewer.db
    from orchestrator.reviewer.db import connect, reviewer_db_path
    from orchestrator.switches import Switches

    switches = Switches(connect(reviewer_db_path(global_config.reviewer)))

    def _on_switch_changed(mode: str, scope: str, state: str, by: str) -> None:
        event_bus.emit(
            "switch_changed", f"Switch {mode} {scope}: {state} (by {by})",
            data={"mode": mode, "scope": scope, "state": state, "by": by},
        )
        if mode == "tickets" and state == "running":
            loop.wake()

    switches.add_listener(_on_switch_changed)
    print(f"  Switches: tickets={switches.get('tickets')}, reviews={switches.get('reviews')}")

    # The reviewer's and the skill flow's model sessions run on the claude.ai login (the CLI), never
    # the API key; they may read neither the repo's .env nor the config directory.
    secret_paths = [Path(__file__).parent / ".env", Path(args.config).absolute()]

    # Reviewer: polls each repo with reviewer.enabled, runs its review jobs one at a time and its
    # edit and draft jobs one at a time; the replies to its messages are wired with the command
    # handler. Repos added by hot reload wait for a restart.
    from integrations.telegram.telegram_adapter import TelegramAdapter
    from orchestrator.reviewer.service import ReviewerService
    from orchestrator.reviewer.store import ReviewerStore
    from orchestrator.tg_live import LiveMessages, LiveStore

    reviewer_data = reviewer_db_path(global_config.reviewer).parent
    # The switches' database: with Telegram on, a reply to a reviewer message is answered from it
    # even with no repo to review.
    reviewer_conn = connect(reviewer_db_path(global_config.reviewer))
    reviewer_store = ReviewerStore(reviewer_conn)
    # The daemon's one live messages' layer (with Telegram), on reviewer.db; settled at start, when
    # no press still runs.
    live = None
    if isinstance(notifier, TelegramAdapter):
        live = LiveMessages(notifier, LiveStore(reviewer_conn))
        live.settle()
    reviewer_chat = _reviewer_chat(
        notifier, global_config, projects, store=reviewer_store, translator=translator, live=live,
    )
    if reviewer_chat is not None and live is not None:
        live.on_move("job", reviewer_chat.moved)
    # Build the chat-id allowlist from global + per-project configs so
    # the bot ignores commands from other chats. An empty set disables
    # the bot (fail-safe); None would disable the check entirely. The
    # reviewer reads replies in these chats only.
    allowed_chat_ids = _allowed_chat_ids(global_config, projects) if notifier is not None else set()
    reviewer = None
    review_jobs = None
    review_edits = None
    reply_parser = None
    reviewer_contexts = _reviewer_contexts(
        global_config, projects, _auth_reporter, dry_run=args.dry_run,
    )
    if reviewer_contexts:
        from integrations.llm.claude_code_adapter import ClaudeCodeAdapter
        from orchestrator.reviewer.forge_words import GITHUB
        from orchestrator.reviewer.reply_llm import ReplyParser
        from orchestrator.reviewer.runner import JobRunner, RunnerConfig
        from orchestrator.reviewer.small_jobs import SmallJobRunner, SmallRunnerConfig

        reviewer = ReviewerService(
            reviewer_contexts, reviewer_store, switches, credential_health.failing,
            reviewer_chat.send if reviewer_chat is not None else None,
            event_bus=event_bus, language_of=_language_of,
            chat=reviewer_chat,
        )
        jobs = global_config.reviewer.jobs
        review_jobs = JobRunner(
            reviewer_contexts, reviewer_store, switches,
            credential_health.failing, credential_health.report_auth_failure,
            reviewer_chat, ClaudeCodeAdapter(), trackers,
            RunnerConfig(
                reviewer_data / "jobs", secret_paths, jobs, ledgers_dir=reviewer_data / "ledgers",
                work_dir=reviewer_data / "work", max_parallel=global_config.reviewer.max_parallel_jobs,
                min_free_bytes=global_config.workspaces.min_free_disk_gb * 1024**3,
            ),
            event_bus=event_bus, language_of=_language_of, build_slot=slot,
        )
        # Edit and draft sessions read the review job's copy only; nothing is posted.
        review_edits = SmallJobRunner(
            reviewer_store, reviewer_chat, ClaudeCodeAdapter(),
            SmallRunnerConfig(reviewer_data / "jobs", secret_paths, jobs), event_bus=event_bus,
            language_of=_language_of,
            forge_of=lambda scope: next((c.forge.name for c in reviewer_contexts if c.scope == scope), GITHUB),
        )
        # A reply the grammar does not know: the model's command runs only after a Yes.
        reply_parser = ReplyParser(
            ClaudeCodeAdapter(), jobs["command"], work_dir=reviewer_data / "command",
        )
        # Posting needs a reply read in the chat the reviewer's messages go to.
        replies_read = reviewer_chat is not None and reviewer_chat.chat_id in allowed_chat_ids
        from_telegram = ", posting from Telegram" if replies_read else ""
        print(f"  Reviewer: {len(reviewer_contexts)} repo(s), jobs on{from_telegram}")

    # Skill flow: the label scan, the To do column's take and "analyze KEY" make the runs. They
    # are worked one at a time in the pipeline's build slot; the replies to their messages are
    # wired with the command handler. Repos added by hot reload wait for a restart.
    skill_dir = reviewer_data / "skill"
    global_chat_id = global_config.telegram.default_chat_id
    skill_repos = _skill_repos(
        projects, vcs_adapters, skill_dir, dry_run=args.dry_run, telegram=notifier is not None,
        global_chat_id=global_chat_id, reviewed=_reviewed_scopes(reviewer_contexts),
    )
    served_scopes = frozenset(repo.scope for repo in skill_repos)   # To do's take and poll, and the tree
    # The dashboard wizard's setups: one a restart cut is settled before the dashboard serves.
    setup_service = _setup_service(global_config, config_dir=args.config, skill_dir=skill_dir, llm=llm,
                                   read_model=_read_model, secret_paths=secret_paths)
    if not args.dry_run:   # a dry run writes nothing
        setup_service.recover()
    skill_runner = None
    skill_slot = None
    skill_intake = None
    skill_replies = None
    skill_actions = None
    runs_board = None
    board_take = None
    assigned_store = assigned_take = assigned_poll = None   # the To do column's, with the board's take
    open_runs = None
    from orchestrator.skillflow.chat import SkillChat

    # One store and one chat for the runner, the intake, the replies and the scan: the
    # compare-and-set that keeps a reply and the runner apart is a lock inside the one store object.
    # The store is built on every daemon: one that serves no repo still answers a reply to an earlier
    # daemon's run messages (SkillOff).
    skill_conn = connect(reviewer_db_path(global_config.reviewer))
    skill_store = SkillStore(skill_conn)

    def _scope_language(scope: str) -> str:
        """The Telegram language of a scope ("<project>/<repo>"): its project's."""
        return _language_of(scope.split("/", 1)[0])

    if skill_repos:
        from functools import partial

        from config.schemas import ParallelismConfig
        from dashboard.reviews_api import _jira_url
        from integrations.llm.claude_code_adapter import ClaudeCodeAdapter
        from orchestrator.skillflow.actions import SkillActions
        from orchestrator.skillflow.build_slot import BuildSlotServer
        from orchestrator.skillflow.intake import SkillIntake
        from orchestrator.skillflow.labelfree import co_readers
        from orchestrator.skillflow.models import ENDED_STATES, RUN_STATES
        from orchestrator.skillflow.replies import SkillReplies
        from orchestrator.skillflow.runner import SkillRunner
        from orchestrator.skillflow.runs_board import RunsBoard
        from orchestrator.skillflow.steps import fill

        skill_chat = SkillChat(notifier, skill_store, translator=translator, live=live)
        if live is not None:
            live.on_move("run", skill_chat.moved)
        skill_runs = skill_dir / "runs"
        # A session's builds take the build slot over this socket, served from the start; while it is not
        # served, a session turn holds the slot for as long as it runs.
        skill_slot = BuildSlotServer(slot, skill_dir / "build-slot.sock")

        def _parallel_limit(project_id: str) -> int:
            """How many of the project's runs work at once, from the loaded projects: a project added by hot
            reload has its own; a change to a loaded project's file counts after a restart."""
            project = projects.get(project_id)
            parallelism = project.config.parallelism if project is not None else ParallelismConfig()
            return parallelism.max_concurrent_tickets

        skill_runner = SkillRunner(
            skill_repos, skill_store, skill_chat, ClaudeCodeAdapter(),
            slot=slot, switches=switches,
            credential_failing=credential_health.failing, get_mode=mode_handler.get_mode,
            runs_dir=skill_runs, secret_paths=secret_paths, event_bus=event_bus,
            language_of=_scope_language, tracker_for=serving.tracker_for,
            limit_of=_parallel_limit, build_slot=skill_slot,
        )

        # Runs only for the repos the runner serves: a repo skipped above, or one added by hot
        # reload, would get runs no runner takes.
        served = frozenset(repo.scope for repo in skill_repos)
        skill_intake = SkillIntake(
            skill_store, skill_runs, lambda repo_cfg: _skill_chat_id(repo_cfg, global_chat_id),
            wake=skill_runner.wake, serves=served.__contains__,
            default_model=_read_model,
            project_repos=lambda project_id: projects[project_id].repos,
            # The organizations on the same Jira project, one of the two label-free: one run between them.
            co_readers=lambda project_id: [(other, projects[other].config.project.name or other)
                                           for other in co_readers(projects, project_id)],
        )
        # The runs /status counts: every one not ended, a run with a PR among them.
        open_runs = partial(skill_store.in_states, tuple(s for s in RUN_STATES if s not in ENDED_STATES))
        # The dashboard's board of the runs, and its take of tickets by key: built here, not with
        # Telegram's command handler, so a daemon whose notifier is not Telegram's has them too.
        board_take = _board_take(
            skill_intake, switches, projects=projects, trackers=trackers, skill_repos=skill_repos,
            runs=skill_store,
        )
        # Back to Unsorted and Move write to the trackers and take through the board's take: only where that exists.
        skill_moves = None
        if board_take is not None:
            from orchestrator.skillflow.moves import TicketMoves

            skill_moves = TicketMoves(
                projects, serving.tracker_for, skill_store, board_take, served=served_scopes,
                is_running=_tickets_running(switches),
            )
        # The rules of a run's actions, one for Telegram's replies and the dashboard's board.
        skill_actions = SkillActions(
            skill_store, skill_chat, skill_runner.wake, language_of=_scope_language,
            moves=skill_moves,
        )
        # What a run's message's buttons offer: the runner is built before the actions.
        skill_runner.set_actions(skill_actions)
        skill_replies = SkillReplies(
            skill_store, skill_chat, skill_runner.wake, actions=skill_actions,
            # An answer about no known run is in the chat's language.
            language_of=lambda scope, chat_id: (
                _scope_language(scope) if scope else chat_language(global_config, projects, chat_id)
            ),
        )
        # The To do column (the operator's assigned tickets Cleave does not take): read by its poll
        # (built with the label scan, below), taken through the board's take, so only where that take exists.
        if board_take is not None:
            from orchestrator.skillflow.assigned import AssignedTake
            from orchestrator.skillflow.assigned_store import AssignedStore

            assigned_store = AssignedStore(skill_conn)
            assigned_take = AssignedTake(projects, serving.tracker_for, assigned_store, board_take,
                                         runs=skill_store, served=served_scopes, take_into=board_take.take_into)
        reviewed = _reviewed_scopes(reviewer_contexts)
        skill_repo_of = {repo.scope: repo for repo in skill_repos}

        def _run_ticket_url(scope: str, key: str) -> str:
            """The ticket's page in its project's Jira, "" elsewhere; read from the live projects."""
            base = _jira_url(projects, scope.split("/", 1)[0])
            return f"{base}/browse/{key}" if base else ""

        def _run_notes_dir(run) -> str:
            """The run's notes directory in its repo's skill checkout, "" for a scope no served repo has."""
            repo = skill_repo_of.get(run.scope)
            if repo is None:
                return ""
            return str(repo.checkout.path / fill(repo.cfg.skill_flow.notes_dir, run.ticket_id))

        runs_board = RunsBoard(
            skill_store, skill_actions, ticket_url=_run_ticket_url,
            in_reviews=reviewed.__contains__,
            # The take's field never shows without its route.
            take_scopes=(frozenset(repo.scope for repo in skill_repos) if board_take is not None else frozenset()),
            notes_dir=_run_notes_dir,
            assigned=assigned_store,
        )
        print(f"  Skill flow: {len(skill_repos)} repo(s)")
    elif notifier is not None:
        from orchestrator.skillflow.replies import SkillOff

        # A reply to a message an earlier daemon's skill runs sent is answered
        # "the skill flow is off" rather than read as a command.
        if skill_store.has_anchors():
            skill_replies = SkillOff(
                skill_store, SkillChat(notifier, skill_store),
                language_of=lambda chat_id: chat_language(global_config, projects, chat_id),
            )

    # The reviewer's commands, checked and run alike for a reply in Telegram and a click in the
    # dashboard: both share this one Posting, so one post or push runs at a time.
    from orchestrator.reviewer.actions import ReviewerActions
    from orchestrator.reviewer.posting import Posting

    reviewer_actions = ReviewerActions(
        reviewer_contexts, reviewer_store, reviewer,
        Posting(reviewer_store, ledgers_dir=reviewer_data / "ledgers", work_dir=reviewer_data / "work"),
        review_edits, reply_parser, credential_failing=credential_health.failing,
    )

    # Initialize command handler for Telegram free-text control
    command_handler = None
    reviewer_replies = None
    if notifier is not None:
        from integrations.telegram.command_handler import CommandHandler
        from integrations.telegram.intent_parser import IntentParser
        from integrations.telegram.telegram_adapter import TelegramAdapter
        from orchestrator.reviewer.replies import ReviewerReplies

        if isinstance(notifier, TelegramAdapter):
            # The replies to reviewer messages: the only way anything is posted. With no repo to
            # review they answer that reviewer mode is off.
            reviewer_replies = ReviewerReplies(
                reviewer_contexts, reviewer_store, reviewer, reviewer_chat, reviewer_actions.posting,
                review_edits, reply_parser, credential_failing=credential_health.failing,
                language_of=_language_of, actions=reviewer_actions,
            )
            intent_parser = IntentParser(
                llm_adapter=llm,
                intent_parser_config=global_config.intent_parser,
            )

            jira_base_url = ""
            for proj in projects.values():
                cfg = proj.config.tracker
                if cfg.provider == "jira" and cfg.jira.url:
                    jira_base_url = cfg.jira.url
                    break
            # Trello: card-specific shortUrl; no daemon-level base needed.

            command_handler = CommandHandler(
                intent_parser=intent_parser,
                notifier=notifier,
                mode_handler=mode_handler,
                jira_base_url=jira_base_url,
                started_at=datetime.now(timezone.utc).isoformat(),
                get_trackers=lambda: dict(serving.trackers),
                analyze_callback=_analyze_callback(
                    skill_intake, switches, projects=projects, trackers=trackers, skill_repos=skill_repos,
                    runs=skill_store,
                ),
                # An empty allowlist locks the bot: no chat is admitted (docs/telegram.md, Allowlist).
                allowed_chat_ids=allowed_chat_ids,
                event_bus=event_bus,
                switches=switches,
                get_projects=lambda: projects,
                language_of=_language_of,
                chat_language=lambda chat_id: chat_language(global_config, projects, chat_id),
                reviewer=reviewer_replies,
                # Never None: with an empty allowlist the reviewer reads no chat at all.
                reviewer_chat_ids=allowed_chat_ids,
                skill=skill_replies,
                skill_runs=open_runs,
            )
            command_handler._wake_fn = lambda: loop.wake()
            notifier.set_command_handler(command_handler)
            print(
                f"  Telegram CommandHandler wired (allowlist: {len(allowed_chat_ids)} chat id(s))"
            )

    # The label scan, for the served repos on skill; /status counts the last poll from its polls
    # too, and from the To do poll's of a label-free project, which the scan never reads.
    on_polled = command_handler.update_last_poll_time if command_handler is not None else None
    ticket_scan = _ticket_scan(
        skill_repos, skill_intake, skill_store, switches, projects=projects,
        tracker_for=serving.tracker_for,
        interval_seconds=global_config.defaults.poll_interval_seconds,
        on_polled=on_polled,
    )
    if assigned_store is not None:
        from orchestrator.skillflow.assigned import AssignedPoll

        assigned_poll = AssignedPoll(
            projects, serving.tracker_for, assigned_store, skill_store, served_scopes,
            interval_seconds=global_config.defaults.poll_interval_seconds, on_polled=on_polled or (lambda: None),
        )

    print("  Daemon initialized. Starting main loop...")

    # Run the main loop. Telegram polling runs via PTB's own background tasks
    # (start_polling returns after initialization), then the daemon's loop
    # blocks until SIGINT/SIGTERM. On exit we stop the Telegram side cleanly.
    async def _run_all() -> None:
        from integrations.telegram.telegram_adapter import TelegramAdapter

        # Initialize persistent event store
        await event_store.initialize()
        event_bus.add_listener(lambda e: asyncio.ensure_future(event_store.insert(e)))

        # Credential health checks run in the background, with or without the dashboard.
        credential_stop = asyncio.Event()
        credential_task = _start_background(
            "Credential health", credential_health.run(credential_stop),
        )
        # No poll and no job before the first credential round: until then the forge and login
        # states are unknown.
        reviewer_tasks = _start_reviewer(
            reviewer, review_jobs, review_edits, ready=credential_health.first_round,
        )
        if skill_slot is not None:
            await skill_slot.start()   # a warning when it cannot be served
        skill_tasks = _start_skill(
            skill_runner, credential_health.first_round, scan=ticket_scan, assigned=assigned_poll,
        )

        # Init runtime settings table (model picker, Telegram quiet hours).
        import aiosqlite as _aiosqlite
        from dashboard.settings_store import get_quiet_hours, init_settings
        async with _aiosqlite.connect(db_path) as _conn:
            await init_settings(_conn)
            # One object for the bot and the dashboard: a save in Settings applies to the next message.
            quiet_hours = await get_quiet_hours(_conn)
        if isinstance(notifier, TelegramAdapter):
            notifier.quiet_hours = quiet_hours

        if not isinstance(notifier, TelegramAdapter) and not args.dry_run:
            # The dashboard posts without Telegram too: a post a restart cut short is marked interrupted before it
            # serves (with Telegram, the replies' start() does it). A dry run writes nothing.
            _recover_posts(reviewer_actions.posting)

        # Start dashboard web server
        dash_config = global_config.dashboard
        web_server = None
        web_server_task: asyncio.Task | None = None
        if dash_config.enabled:
            from dashboard.web import create_app
            import uvicorn

            from dashboard.daemon_restart import build_restart_routes, supervised
            from dashboard.repo_settings import RepoSettings
            from dashboard.repo_settings_api import build_repo_settings_routes
            from dashboard.tree_api import build_tree
            from orchestrator.setup.write import check_config

            def _restart_shutdown() -> None:
                """The restart's shutdown: every loop that starts work by itself is stopped first, so none takes
                work in the moments before _run_all's finally stops it; then the daemon's loop, as by a SIGTERM."""
                for _, stop in (*reviewer_tasks.values(), *skill_tasks.values()):
                    stop.set()
                loop.shutdown()

            restart_routes = build_restart_routes(
                live=lambda: _live_work(skill_store=skill_store, reviewer_store=reviewer_store, setup=setup_service,
                                        review_jobs=review_jobs),
                check=lambda: check_config(Path(args.config).absolute(), Path(__file__).parent / ".env",
                                           repo_root=Path(__file__).parent),
                supervised=lambda: supervised(os.environ),
                shutdown=_restart_shutdown,
                started_at=started_at,
                served=lambda: dict(_skill_report),
            )
            # A repo's Settings tab reads the live projects; a save is checked in a staged copy, as the restart's.
            repo_settings_routes = build_repo_settings_routes(RepoSettings(
                lambda: projects, Path(args.config).absolute(), Path(__file__).parent / ".env",
                Path(__file__).parent, started_at))
            # The sidebar's tree reads the live projects: one hot reload adds shows, its repos not served.
            reviewed_scopes = _reviewed_scopes(reviewer_contexts)

            app = create_app(
                event_bus, event_store,
                workspace_base_dir=global_config.workspaces.base_dir,
                mode_handler=mode_handler,
                global_config=global_config,
                projects=projects,
                config_dir=args.config,
                switches=switches,
                credential_health=credential_health,
                reviewer=reviewer,
                runs=runs_board,
                run_actions=skill_actions,
                run_take=board_take,
                run_take_assigned=assigned_take,
                run_assigned=assigned_store,
                open_runs=open_runs,
                allowed_networks=global_config.dashboard.allowed_networks,
                allowed_hosts=global_config.dashboard.allowed_hosts,
                setup=setup_service,
                restart_routes=restart_routes,
                repo_settings_routes=repo_settings_routes,
                # The layer the replies run their commands through: one Posting for both channels.
                reviewer_actions=reviewer_actions,
                reviewer_replies=reviewer_replies,
                quiet_hours=quiet_hours,
                tree=lambda: build_tree(projects, served_scopes, reviewed_scopes),
            )
            config = uvicorn.Config(
                app, host=dash_config.host, port=dash_config.port,
                log_level="warning",
            )
            web_server = uvicorn.Server(config)
            web_server_task = asyncio.create_task(web_server.serve())
            print(f"  Dashboard: http://{dash_config.host}:{dash_config.port}")

        event_bus.emit("daemon_started", f"Cleave v{version} started")

        # Emit events for configured projects so they appear in the dashboard
        for pid, proj in projects.items():
            for rid, repo in proj.repos.items():
                event_bus.emit(
                    "project_loaded",
                    f"Project {pid}/{rid}: {repo.repo.name}",
                    project_id=pid,
                    data={"repo_id": rid, "repo_name": repo.repo.name},
                )

        tg_active = isinstance(notifier, TelegramAdapter)
        try:
            # The bot's start is inside: when it fails (no network yet after a boot), what was
            # started is stopped before the process exits.
            if tg_active:
                # Before any reply can arrive: the posts a restart cut short are marked interrupted and
                # announced (the replies are built with the command handler, whenever Telegram is on).
                # Not in a dry run, which writes nothing and sends no line.
                if not args.dry_run:
                    await reviewer_replies.start()
                await notifier.start_polling()
                print("  Telegram polling started")
            await loop.run()
        finally:
            # First, while Telegram can still deliver a line from a check in flight. A review job,
            # or a skill run's turn or gate, still running is cancelled: its process group is
            # killed.
            await _stop_background({
                "Credential health": (credential_task, credential_stop),
                **reviewer_tasks,
                **skill_tasks,
            }, timeout=5.0)
            if skill_slot is not None:
                skill_slot.close()
            if tg_active:
                # A post cut short here stays `posting`: the next start announces it.
                await reviewer_replies.aclose()
                try:
                    await notifier.stop_polling()
                except Exception as e:
                    logging.getLogger(__name__).warning(
                        "Error stopping Telegram polling: %s", e,
                    )
            # A clone or a draft under way is cancelled: the next start's recover() settles its record.
            await setup_service.aclose()
            if web_server:
                web_server.should_exit = True
            if web_server_task is not None:
                try:
                    await asyncio.wait_for(web_server_task, timeout=5.0)
                except asyncio.TimeoutError:
                    logging.getLogger(__name__).warning(
                        "Dashboard server did not shut down within 5s; cancelling",
                    )
                    web_server_task.cancel()
                    try:
                        await web_server_task
                    except (asyncio.CancelledError, Exception):
                        pass
                except Exception as e:
                    logging.getLogger(__name__).warning(
                        "Error during dashboard shutdown: %s", e,
                    )

    async def _run_and_close() -> None:
        # However the daemon ends (a start that fails with no network yet after a boot, the
        # dashboard's port taken, a shutdown), the event store is closed: its connection is a
        # thread that keeps a finished process alive, and launchd never restarts a live one.
        try:
            await _run_all()
        finally:
            await event_store.close()

    try:
        asyncio.run(_run_and_close())
    except KeyboardInterrupt:
        print("\nShutdown requested.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
