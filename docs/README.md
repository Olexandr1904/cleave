# Cleave — Project Reference

> Single-file context document for AI agents and contributors.
> Last updated: 2026-12-08.
>
> **For users:** start at the top-level [README.md](../README.md). The user-facing references for setup, dashboard, Telegram, labels, and troubleshooting live in [docs/](.). This document is a snapshot for contributors and agents who want the architectural picture in one read.

---

## What is Cleave?

Cleave is a daemon that takes tracker tickets (Jira or Trello) and works each one in one `claude` session that runs a skill: one of Cleave's own two (`cleave:fix-this`, `cleave:implement-this`) or the repo's own. The session's questions and stops come to you in Telegram, and your reply goes back to the same session. Cleave runs its own gates on the result, pushes the branch and opens the PR, with the tracker writes. Humans review and merge PRs — the system never merges.

Beside the tickets, reviewer mode reviews the PRs where it is your turn, in an isolated Claude Code session, and you post the result from Telegram.

It runs as a single Python daemon, manages several projects and repos through config, and runs its skill and review sessions through the Claude Code CLI on the host's claude.ai login.

---

## How It Works

```
Label scan / "analyze ACME-1" / the dashboard's Unsorted column
  |
  v
take: the ticket's files fetched, a skill run stored as queued, the ticket moved to in progress
  |
  v
prepare: the skill checkout moved to origin/<base>, the ticket's files written to the notes directory
  |
  v
session turns (claude -p, resumed) <---- your reply / Approve in Telegram or on the dashboard
  |          \
  |           +--> a question or a stop: the run parks and waits for you
  v
commit check -> Cleave's gates (test, lint, build; a failing gate goes back to the session)
  |
  v
push -> PR ready for review -> tracker writes (move to in review, "PR opened: <url>")
```

The full reference, states included, is [skill-flow.md](skill-flow.md).

---

## Architecture

**Modular monolith** — single daemon, no microservices. State lives in SQLite: `reviewer.db` (skill runs, reviewer jobs, switches, Telegram anchors) and the dashboard's `events.db`.

### Source Tree

```
main.py                          # Entry point, CLI args, wiring of the daemon's parts
orchestrator/
  daemon_loop.py                 # The daemon's loop
  projects.py                    # The loaded projects; hot reload of new ones
  skillflow/                     # The skill flow: intake, label scan, runner, session, gates, publish, replies
  reviewer/                      # Reviewer mode: board, jobs, sessions, posting
  switches.py                    # Running/paused switches (tickets, reviews)
  ticket_prioritizer.py          # Filter, route, sort tickets
  model_resolver.py              # model-* labels
  tg_i18n.py, tg_uk/             # Telegram texts and their Ukrainian catalogue
config/
  schemas.py                     # All dataclasses (GlobalConfig, RepoConfig, SkillFlowConfig, ...)
  config_loader.py               # 3-level YAML loader with env var resolution
  obsolete.py                    # Keys the loader still takes but nothing reads
integrations/
  base/                          # Tracker, VCS and notifier interfaces
  jira/, trello/                 # Trackers
  github/, gitlab/               # Forges
  telegram/                      # Bot adapter, command handler, intent parser
  llm/claude_code_adapter.py     # Claude Code CLI adapter
  config/                        # Config tools for /add-project
dashboard/
  web.py                         # Starlette/uvicorn web server
  runs_api.py, reviews_api.py    # The Tickets and Reviews views' routes
  daemon_api.py                  # Auto/Manual mode and the sidebar's status line
  static/                        # The single-page dashboard
health/                          # Credential checks and validators
plugins/cleave/                  # Cleave's skills (fix-this, implement-this, review-plan)
deploy/                          # launchd plist, systemd unit
scripts/                         # Helper/utility scripts
tests/
```

### Config Cascade

3 levels, deep-merged: `global.yaml` -> `project.yaml` -> `repo.yaml`

```
config-live/
  global.yaml                    # Telegram, Claude, logging, reviewer
  projects/
    acme/
      project.yaml               # Tracker config, parallelism, defaults
      repos/
        acme-app.yaml             # VCS, git, gates, skill_flow, reviewer
```

Secrets via `${ENV_VAR}` references resolved at load time. Every repo with a `skill_flow` section is served on the skill flow.

### Where things live on the host

```
~/CleaveData/reviewer/
  reviewer.db                    # Skill runs, reviewer jobs, switches, Telegram anchors
  skill/repos/<project>/<repo>/  # The skill checkout, made by hand
  skill/runs/<run id>/           # A run's ticket files, session settings and logs
  repos/<project>/<repo>/        # Reviewer mode's review clone
```

---

## Key Decisions

1. **No auto-merge** — human reviews and merges every PR
2. **Claude Code CLI over API** — uses the host's claude.ai login, no API billing
3. **The skill decides how; Cleave is the conveyor** — Cleave's prompts name the skill, its arguments and facts about the host, nothing else
4. **No token in the session** — Cleave does every network write itself: the fetch, the push, the PR and the tracker writes
5. **Multi-provider** — GitHub/GitLab (VCS), Jira/Trello (tracker)

---

## For Detailed Specs

- [Skill flow](skill-flow.md) — one `claude` session per ticket runs a skill, one of Cleave's own or the repo's; a run ends as an ordinary PR, with the tracker writes; in manual mode a separate read-only session reviews the plan of Cleave's skills before the operator approves it (operator reference; host steps in [deploy/README.md](../deploy/README.md#skill-flow-host-prerequisites))
- [Feature Tracker](features/index.md) — feature status table
