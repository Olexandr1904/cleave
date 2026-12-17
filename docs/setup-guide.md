# Cleave Setup Guide

How to install, configure, and run Cleave — the daemon that works tracker tickets with a Claude Code skill session.

---

## 1. Prerequisites

| Requirement | Version | Notes |
|---|---|---|
| Python | 3.10+ | Runtime for Cleave |
| Git | 2.x+ | The skill checkout, the review clones, commits and pushes |
| Node.js | 18+ | Required to install Claude Code CLI via npm |
| JDK | 17+ | Required for Android/Kotlin projects (the gates and the session run gradlew) |
| OS | Ubuntu 22.04+ (production), macOS/Linux (dev) | systemd needed for daemon deployment |

Verify:

```bash
python3 --version   # 3.10+
git --version        # 2.x+
java -version        # 17+
node --version       # 18+
```

### JDK (for Android/Kotlin projects)

Cleave's gates (`skill_flow.gates`, else the repo's `testing.run_command`,
`linting.run_command` and `build.check_command`) and the skill session run
`./gradlew`. Without a JDK these commands fail, and so do the gates.

```bash
# Ubuntu/Debian
sudo apt install openjdk-17-jdk

# macOS
brew install openjdk@17

# Set JAVA_HOME
export JAVA_HOME=$(dirname $(dirname $(readlink -f $(which java))))
echo "export JAVA_HOME=$JAVA_HOME" >> ~/.bashrc
```

Verify: `./gradlew --version` in the repo's skill checkout should print
the Gradle version without errors. Under launchd the daemon sees only `.env`
and the plist's variables: put `JAVA_HOME` in `.env` (see
[deploy/README.md](../deploy/README.md)).

### Host configuration

Before running the daemon, configure these on the host machine. The
dashboard's credential strip shows a token or a `claude` login that is
broken.

**Claude Code permissions** — `.claude/settings.json` is committed to the repo
and pre-approves Read, Write, Edit, git, and common build tools for `claude` run
in this checkout (`/add-project`, and the wizard's setup agent). The skill and
reviewer sessions pass their own settings file. Verify it's present:

```bash
ls .claude/settings.json
```

If it's missing (e.g. an old clone), the **+ New organization** wizard hangs at the
file-write stage.

On a **dedicated host where the wizard's setup agent runs outside the repo
directory** (the workspace base is elsewhere, e.g. `~/CleaveData`), the same
allow-rules must also live in the user-level `~/.claude/settings.json`, and the
workspace base must be listed under `permissions.additionalDirectories` there —
otherwise its writes are still blocked.

**Git identity** — the skill session commits its change in the skill
checkout's worktree, and the reviewer commits an address job's fix. By default
those commits are Cleave's: author `Cleave Bot <cleave@pipeline.local>`
(`git.commit_author_name` / `git.commit_author_email`) and the session's
`Co-Authored-By` line. With `git.cleave_attribution: false` (the dashboard's
Settings view, the wizard's Organization step, or by hand in `global.yaml`,
`project.yaml` or the repo's YAML: see
[configuration-cascade](features/configuration-cascade.md#commit-attribution-2026-12-11))
they carry the host's own git identity instead, and git needs a name and email
there:

```bash
git config --global user.name "Your Name"
git config --global user.email "you@company.com"
```

Cleave reads them from the host's global (or system) git config only; a
per-checkout `git config user.email` is not read. Without them a run stops
before its session, and the health check below names the missing one.

**Git remote auth** — Cleave fetches and pushes with the repo's token from
`.env`, through its own git calls; it needs no SSH key or credential helper.
The host user must keep **no** GitHub login of its own (no `gh` login, no
github.com credential): the session could reach it. See the skill flow's host
steps in [deploy/README.md](../deploy/README.md#skill-flow-host-prerequisites).

**Jira token** — covered in the project configuration section below.

**Verifying setup before first run** — run the health check from the
CLI without starting the daemon:

```bash
python -m health.runner --config config-live
```

This prints each project's validator results — use it in CI or for
smoke-testing a new environment.

---

## 2. Install Claude Code CLI

Cleave runs its skill and review sessions via `claude -p` subprocess calls. You need the Claude Code CLI installed globally.

```bash
npm install -g @anthropic-ai/claude-code
claude --version
```

**Authentication — pick one:**

- **Claude Max/Pro subscription:** Run `claude` once in a terminal, authenticate via browser. No API key needed — leave `CLAUDE_API_KEY` empty in `.env` and Cleave auto-detects the CLI adapter.
- **Anthropic API key:** Get one from [console.anthropic.com](https://console.anthropic.com). Set it as `CLAUDE_API_KEY` in `.env`. Cleave uses the API adapter directly.

---

## 3. Clone & Install

```bash
git clone <repo-url> && cd cleave
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

Verify the install:

```bash
pytest
```

All tests should pass. Dependencies installed by pip:

| Package | Purpose |
|---|---|
| `pyyaml` | Config file parsing |
| `httpx` | Async HTTP client (Jira, GitHub APIs) |
| `python-telegram-bot` | Telegram notifications |
| `anthropic` | Claude API adapter (used when API key is set) |

Dev dependencies (`pytest`, `pytest-asyncio`, `respx`, `ruff`) are included with `.[dev]`.

---

## 4. External Accounts & API Keys

Cleave integrates with four external services. You need accounts and tokens for each.

| Service | What you need | How to get it | Env var(s) |
|---|---|---|---|
| Anthropic Claude | API key OR Claude Max subscription | [console.anthropic.com](https://console.anthropic.com) or Claude Code browser auth | `CLAUDE_API_KEY` (optional if using CLI auth) |
| Jira Cloud | Instance URL + API token + email | [id.atlassian.com/manage/api-tokens](https://id.atlassian.com/manage/api-tokens) | `JIRA_URL`, `JIRA_TOKEN`, `JIRA_EMAIL` |
| GitHub | Personal Access Token with `repo` scope | [github.com/settings/tokens](https://github.com/settings/tokens) | `GITHUB_TOKEN` |
| Telegram | Bot token + chat ID | Create bot via [@BotFather](https://t.me/BotFather), get chat ID via [@userinfobot](https://t.me/userinfobot) | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` |

Set up your environment file:

```bash
cp environment.template .env
```

Edit `.env` and fill in all values. The file is in `.gitignore` — it is never committed.

---

## 5. Configuration

Cleave uses a 3-level YAML config cascade. Lower levels override higher levels; unset fields inherit from the parent.

```
config-live/                     # Your deployment (gitignored)
  global.yaml                    # Telegram, Claude, logging, reviewer
  projects/
    {project-id}/
      project.yaml               # Tracker config, parallelism, defaults
      repos/
        {repo-id}.yaml           # VCS, git, linting, testing, build, skill_flow, reviewer
```

A clean, documented template is tracked at `config-live.example/`. Copy it to get started:

```bash
cp -r config-live.example config-live
```

Secrets are referenced as `${ENV_VAR}` in YAML and resolved at load time from `.env`.

### Running on macOS

Update the default paths in `config-live/global.yaml`, which point at Linux
locations:

```yaml
workspaces:
  base_dir: "~/CleaveData/workspaces"   # any writable directory

logging:
  dir: "~/Library/Logs/cleave"          # created automatically by the daemon
```

For running as a persistent background service, use the launchd plist at
`deploy/com.cleave.daemon.plist` — see [deploy/README.md](../deploy/README.md)
for the full install/unload steps.

### Adding your own project

1. Rename (or create) `config-live/projects/{your-project-id}/`
2. Edit `project.yaml` with your Jira config — see `config-live.example/projects/example-project/project.yaml` as a reference
3. Edit `repos/{your-repo-id}.yaml` with VCS, CI, and quality gate config — see `config-live.example/projects/example-project/repos/example-repo.yaml` as a reference
4. Give the repo a `skill_flow` section ([docs/skill-flow.md](skill-flow.md#configuration)): a repo without one is loaded (its reviewer works) but Cleave takes none of its tickets. `/add-project`, run in a `claude` session in this checkout, writes the section, the environment file and the repo's YAML for you; then do the host steps in [deploy/README.md](../deploy/README.md#skill-flow-host-prerequisites)

The dashboard's [+ New organization wizard](dashboard.md#-new-organization-wizard) sets up a new organization (a project) and its first repo, or adds a repo to one. Its Jira **trigger labels** are optional. Left empty, it writes `trigger_labels: []`, and the organization is [label-free](labels.md#a-label-free-organization): Cleave writes no label to its tickets and takes them only from the dashboard's Unsorted column, so the wizard asks for no repo label (`tracker_label`), for the first repo or for any repo added later. A repo label given to a label-free organization is refused with `a label-free organization takes no repo label`. A Trello board still needs at least one trigger label. When another organization already reads the same Jira project (the same host and key), **Check Jira connection** notes it under the project key, `Organization <other> also reads <KEY>: your assigned tickets will be listed in both Unsorted columns.`; the note does not stop the wizard.

### Key fields to customize per repo

| Field | Purpose |
|---|---|
| `vcs.github.owner` / `vcs.github.repo` | Target GitHub repository |
| `git.clone_url` | Clone URL (use `${GITHUB_TOKEN}` for auth) |
| `jira.project_key` | Jira project to poll |
| `jira.trigger_labels` | Labels that mark tickets for Cleave (ticket must have ALL) |
| `linting.run_command` | Lint command (e.g., `./gradlew detekt`) |
| `testing.run_command` | Test command (e.g., `./gradlew test`) |
| `build.check_command` | Build command (e.g., `./gradlew assembleDebug`) |
| `tracker_label` | The label that routes a ticket to this repo (see [docs/labels.md](labels.md)) |
| `skill_flow` | The skills, the environment file, the notes and worktree directories, the gates (see [docs/skill-flow.md](skill-flow.md#configuration)) |

### Telegram language

The bot writes in English unless a project sets `telegram.language: uk` in its `project.yaml` (or `global.yaml` sets it for every project without its own). Commands and everything posted to GitHub stay English. Change it later in the dashboard's **Settings**. See [docs/telegram.md](telegram.md#language).

### Disabling a project or repo

Set `enabled: false` in `project.yaml` or `{repo-id}.yaml` to exclude it.

### Supported providers

| Integration | Supported | Planned |
|---|---|---|
| VCS | GitHub | GitLab |
| CI | GitHub Actions | Jenkins |
| Tracker | Jira Cloud | — |
| Notifications | Telegram | — |
| LLM | Anthropic API, Claude Code CLI | — |

---

## 6. Running Cleave

### Foreground (development)

```bash
./run.sh
```

`run.sh` kills any existing instance, sources `.env`, and runs `main.py --config config-live`. Use this for local development. Once the daemon is up, the dashboard is available at [http://localhost:8080](http://localhost:8080).

### Dry run

Loads the config and starts the dashboard and Telegram with the skill flow and reviewer mode off (`Skill flow: off (dry-run)…`, `Reviewer: off (dry-run)`): no ticket is taken, nothing is pushed or written to the tracker. Use it to check that the config loads:

```bash
source .env && python main.py --config config-live --dry-run
```

### Single project / repo

```bash
source .env && python main.py --config config-live --project <your-project-id> --repo <your-repo-id>
```

### Run tests

```bash
pytest
```

### CLI flags

| Flag | Required | Description |
|---|---|---|
| `--config PATH` | Yes | Path to config directory containing `global.yaml` and `projects/` |
| `--project ID` | No | Run only for this project |
| `--repo ID` | No | Run only for this repo (requires `--project`) |
| `--dry-run` | No | Start with the skill flow and reviewer mode off: no ticket taken, no side effects |

### Production deployment

For running Cleave as a 24/7 systemd service on a VPS, see [deploy/README.md](../deploy/README.md). It covers:

- VPS requirements (Ubuntu 22.04+, 2+ GB RAM, 20+ GB disk)
- Automated setup script (`deploy/setup.sh`)
- systemd service configuration
- Log management
- First-run validation
