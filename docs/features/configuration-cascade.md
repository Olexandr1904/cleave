# Feature: Configuration Cascade

**Status:** Implemented
**Created:** 2026-04-07
**Updated:** 2026-12-11
**Author:** Oleksandr Brazhenko

## Description

3-level configuration hierarchy: `global.yaml` → `project.yaml` → `repo.yaml`. Lower-level values override higher-level values; unset fields inherit from parent. All secrets via environment variable references (`${VAR_NAME}`). The config system drives all project-specific, repo-specific, and environment-specific behavior.

## Requirements

- FR1: 3-level config hierarchy: `global.yaml` → `project.yaml` → `repo.yaml` with cascading overrides
- FR2: `global.yaml` includes operator profile (role, stack, preferences, global rules) injected into all agents
- FR3: Environment variable references (`${VAR_NAME}`) resolved at load time; missing vars raise clear errors
- FR4: Config loader scans `projects/` subdirectories to discover all projects
- FR5: Each project's `project.yaml` merged on top of global defaults
- FR6: Each repo's `{repo-id}.yaml` merged on top of project config
- FR7: `enabled: false` on a project or repo excludes it from discovery
- FR8: `--project` and `--repo` CLI flags filter to specific project/repo
- FR9: Invalid or missing required fields produce clear validation errors with file path and field name
- FR10: Agent prompt files may reference project-level data injected at runtime

## Technical Approach

- Config loader module in `config/` directory
- `load_config()` takes config dir path and optional project/repo filters
- Deep merge: dicts are merged recursively, scalars and lists are overridden
- Env var resolution via regex matching `${VAR_NAME}` patterns
- Validation checks required fields and types after merge
- Returns structured config objects (GlobalConfig, ProjectConfig, RepoConfig)

## Dependencies

- PyYAML for YAML parsing
- Environment variables for secrets
- CLI flags (`--config`, `--project`, `--repo`) from main.py

## Acceptance Criteria

- [ ] Global config parses with operator profile, telegram, claude, workspaces, defaults, logging
- [ ] Project config overrides global; repo config overrides project
- [ ] Env vars resolved; missing env var raises clear error
- [ ] Disabled projects/repos excluded from discovery
- [ ] CLI filters work for single project/repo
- [ ] Invalid config produces clear validation errors

## Change Log

| Date | Description |
|------|-------------|
| 2026-04-07 | Initial draft — seeded from PRD and architecture docs |
| 2026-04-29 | `_parse_vcs_section` now passes through any top-level VCSConfig fields beyond `provider`/`github`/`gitlab` (e.g. `skip_pre_push_hook`). Earlier the loader only handled the three nested sub-configs and silently dropped everything else, so operators could set `vcs.skip_pre_push_hook: true` in yaml and the value would never reach the runtime config object — looked configured, did nothing. Validation against VCSConfig fields kept strict (a typo like `skip_pre_pus_hook` raises ConfigError). |
| 2026-12-10 | Organization-level `vcs` and `ci` blocks in `project.yaml`, merged under each repo's own (section below). A repo's own key there is a `ConfigError`; the organization's branch is a fallback only; an inherited GitLab token goes only to the organization's host. |
| 2026-12-10 | A behaviour change for a hand-written `project.yaml`: a `vcs` or `ci` block there, which the loader ignored before, is now read. Its allowed keys are inherited by every repo of the project (a repo's own value wins), and a key that belongs to a repo (`vcs.gitlab.project_id`, `ci.jenkins.job_key`, …) stops the config from loading with a `ConfigError`. A project.yaml with neither block loads as before. |
| 2026-12-11 | `git.cleave_attribution`, one switch for Cleave's traces in commits, settable in `global.yaml`, `project.yaml` and a repo's YAML (section below). A config without the key loads as before. |
| 2026-12-11 | The host rule reads hosts with `config/url_host.py`'s `url_host`: a host that cannot be read safely (an empty URL, a bad port or bracket, a password with an unencoded `/`, `?` or `#`) matches none and is a `ConfigError`, never a `ValueError` or a piece of the password in the message. A repo that sets a `vcs`/`ci` key itself (its token as a literal, say) no longer has the organization's variable named for that key in its `env_refs`, so the credential checks do not name its own token by the organization's variable. |
| 2026-12-18 | A repo's YAML and companion files can be edited from the dashboard's Settings tab (section below). The loader is unchanged. |

## Repo-level edits from the dashboard (2026-12-18)

A repo's own YAML can be edited from its Settings tab on the dashboard ([Repo settings](../dashboard.md#repo-settings)). The page changes only the repo's file, never `project.yaml` or `global.yaml`, so the cascade above is untouched. The daemon loads the YAML once at start: a saved YAML change takes effect after a restart, which the page offers. The companion files (`<repo>.review.md`, `<repo>.address.md`, `<repo>.environment.md`) are read at each job, so an edit of one the running daemon already names applies from the next job; one the YAML newly names needs the restart too, since its name is a YAML change. Privileged keys need a confirmation and are logged; a secret stays a `${VAR}` reference; and the strict line-preserving editor refuses what it cannot edit exactly (`edit this key in the file by hand`).

## Organization-level `vcs` and `ci` (2026-12-10)

`project.yaml` (an organization, as the dashboard calls a project) may hold a `vcs` block and a `ci` block that every repo of the project inherits:

```yaml
vcs:
  provider: gitlab                  # github | gitlab
  gitlab:
    url: "https://gitlab.example.com"
    token: "${GITLAB_TOKEN}"
  default_branch: "develop"         # optional
  branch_prefix: "feature"          # optional
ci:
  provider: jenkins
  jenkins:
    url: "https://jenkins.example.com"
    username: "${JENKINS_USER}"
    token: "${JENKINS_TOKEN}"
```

- **Allowed keys.** `vcs` takes only `provider`, `default_branch`, `branch_prefix`, `github.token`, `gitlab.url`, `gitlab.token`; `ci` takes only `provider`, `jenkins.url`, `jenkins.username`, `jenkins.token`. Any other key (`vcs.gitlab.project_id`, `vcs.github.owner`, `vcs.skip_pre_push_hook`, `ci.jenkins.job_key`, …) is a `ConfigError` naming `project.yaml` and the field: it would apply to every repo. `_load_project_config` checks the blocks with `_org_section` and keeps them, env vars resolved, as `ProjectConfig.vcs_defaults` and `ProjectConfig.ci_defaults` (`{}` when absent).
- **The merge.** `_load_repo_config` parses `_merged_vcs(vcs_defaults, <repo's vcs>)` and `_merged_ci(ci_defaults, <repo's ci>)` in place of the repo's own blocks: the repo's values win key by key (`merge_dicts`). `RepoConfig.vcs` and `.ci` are the merged result, so no consumer changes. A project without the blocks merges `{}`: its repos load exactly as before.
- **The branch is the repo's.** The organization's `default_branch` and `branch_prefix` are fallbacks: each is dropped when the repo sets that key at `vcs.<key>` or in its provider block `vcs.<provider>.<key>` (the provider is the repo's, else the organization's, else `github`), so `_parse_vcs_section`'s hoisting cannot let the organization's top-level value beat the repo's.
- **A repo on another forge.** A repo whose `vcs.provider` differs from the organization's is parsed with its own provider; the organization's provider block rides along unread.
- **The host rule.** An inherited GitLab token goes only to the organization's host. A GitLab repo that sets `gitlab.url` but not `gitlab.token`, under an organization that gives `gitlab.token`, must name the host of the organization's `gitlab.url` (`https://gitlab.com` when it gives none). Hosts are compared as the wizard's `borrowed_token_refusal` compares them, by one helper, `url_host` (`config/url_host.py`): the URL's host name, lower-cased, with its port when one is given (`:443` is not dropped); scheme, path and a trailing `/` do not count. Another host is a `ConfigError` on `vcs.gitlab.url` in the repo's file: "the organization's token is for <host>, not for <other host>". The message names the two hosts only, never a URL: `vcs.gitlab.url` can hold a user and password. A host that cannot be read safely is no host and matches none, another such one included: a URL with no scheme, an empty one, a port that is not a number, a `[` that does not close, or an `@` after the host (a password with an unencoded `/`, `?` or `#`, whose rest would otherwise be read as the host). The message calls it "a URL whose host cannot be read"; when it is the organization's URL, the error names `vcs.gitlab.url` in `project.yaml`.
- **Variable names.** A repo's `env_refs` are the project's refs under `vcs.` and `ci.`, less those at a path the repo's YAML sets itself (a literal token, say), overlaid by the repo's own, so the credential checks (`health/credentials.py`) name an inherited token by the organization's variable. The project's `env_vars` already join each repo's `config_vars`.
- Nothing reads `ci.jenkins` yet: it only gives Jenkins credentials a place. The host rule covers GitLab only: a Jenkins adapter must add its own before it uses an inherited token.

## Commit attribution (2026-12-11)

`git.cleave_attribution` turns Cleave's two traces in a repo's history on or off together: the commit author (`git.commit_author_name` / `git.commit_author_email`, `Cleave Bot <cleave@pipeline.local>` by default) and the `Co-Authored-By: Claude …` line the session's Claude Code adds to its commits.

```yaml
git:
  cleave_attribution: false   # default true
```

- **Where.** `global.yaml` (every repo's default; the dashboard's Settings view writes it), `project.yaml` (an organization's; the wizard's Organization step writes it for a new one) and `repos/<repo>.yaml`. The lowest level that sets it wins: the repo's, else its `project.yaml`'s, else `global.yaml`'s, else `true`. `GlobalConfig.cleave_attribution` and `ProjectConfig.cleave_attribution` (`None` when `project.yaml` does not set it) hold the upper levels; the loader writes the result into each repo's `GitConfig.cleave_attribution`. In `global.yaml` and `project.yaml` only this key of `git` is read; the others stay unread there, as before.
- **A value that is not `true` or `false`** (`"false"` in quotes, `0`) is a `ConfigError` naming the file and `git.cleave_attribution`.
- **On (`true`, and a config without the key):** exactly as before. The skill session gets `GIT_AUTHOR_*` / `GIT_COMMITTER_*` with the repo's `commit_author_*`, the reviewer's address-job commit is made with them, and the sessions' settings files are as before.
- **Off (`false`):** the commits carry the host's own git identity: `user.name` and `user.email` as the daemon's user has them in the host's global (or system) git config. Cleave's git calls and sessions read no host git config, so Cleave reads that identity itself (`health.validators.host_git_identity`) and hands on those two settings only: the skill session's environment gets `GIT_CONFIG_COUNT` / `GIT_CONFIG_KEY_n` / `GIT_CONFIG_VALUE_n` for `user.name` and `user.email` and no `GIT_AUTHOR_*` / `GIT_COMMITTER_*`, and the reviewer's push commits with them. The settings file of each skill and reviewer session of the repo also carries `"attribution": {"commit": "", "pr": ""}` and the older `"includeCoAuthoredBy": false`: in Claude Code's settings an empty `attribution.commit` hides the commit trailer and an empty `attribution.pr` the PR attribution; `includeCoAuthoredBy` is what a CLI from before `attribution` reads.
- **No silent empty identity.** With the switch off and no `user.name` or `user.email` on the host, a skill run stops before its session (`git.cleave_attribution is off, and the host's git has no user.email: run git config --global on the host`), and the reviewer's push is not made (`Not pushed to #<n>: git.cleave_attribution is off, and the host's git has no user.email.`). The project health check (`python -m health.runner --config …`) says so beforehand for a project with a repo that has the switch off: a `git_identity` check on `host`, yellow when it fails.
- **When it takes effect.** A repo's value is resolved when the config is loaded: a change, in a YAML file or in the Settings view, applies from the daemon's next start.

## Telegram language (2026-11-16)

`TelegramConfig.language` — `en` or `uk` (`TELEGRAM_LANGUAGES` in `config/schemas.py`); any other value is a `ConfigError` naming `telegram.language`. It does not cascade through the repo's `telegram` copy: the language of a project is read with `orchestrator.tg_i18n.project_language(global_config, projects, project_id)` — the project's own, else `global.yaml`'s, else English — from the live config, which the dashboard's Settings view updates in memory as it writes the YAML. See [docs/telegram.md](../telegram.md#language).

## TrackerConfig wrapper (2026-05-12)

`ProjectConfig.tracker: TrackerConfig` replaces `ProjectConfig.jira: JiraConfig`. `TrackerConfig` wraps `provider` ("jira" | "trello"), `jira: JiraConfig`, and `trello: TrelloConfig`. The config loader accepts both the new `tracker:` block and legacy top-level `jira:` blocks (migrated transparently at load time with an INFO log). If both are present, `tracker:` wins and a WARNING is logged. Unknown providers raise `ConfigError`.

## VCS default-branch hoisting (2026-05-11)

`VCSConfig.default_branch` and `VCSConfig.branch_prefix` are now first-class fields (previously they were per-provider sub-config only). The loader copies up from the matching sub-config when the parent is empty, so existing config-live/ files keep working. The orchestrator no longer needs `provider == "github"` ternaries to pick the right branch name.
