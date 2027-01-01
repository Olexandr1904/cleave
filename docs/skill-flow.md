# Skill flow

The skill flow works a ticket in one `claude` session that runs a skill: one of Cleave's own two ([Cleave's skills](#cleaves-skills)) or the repo's own. It is Cleave's only flow: every repo whose YAML has a `skill_flow` section is served on it ([Configuration](#configuration)). Cleave takes the repo's tickets itself, by their trigger labels, when you name one, or from the dashboard's Unsorted column, and a run ends as an ordinary PR, with the tracker writes made. GitHub and GitLab repos. See [Taking a ticket and publishing its PR](#taking-a-ticket-and-publishing-its-pr).

You steer the session from Telegram: its questions and stops come to you, and your reply goes back to the same session. Cleave is the conveyor around the skill: it brings the ticket in, relays the session's messages, runs its own gates, pushes, and opens the PR. How to fix or implement is the skill's: Cleave's prompts name the skill, its arguments and facts about the host, nothing else.

Before the first run, do the one-time host steps in [deploy/README.md](../deploy/README.md#skill-flow-host-prerequisites).

---

## When a run is created

The label scan, `analyze ACME-1` and the Unsorted column's **Take** create the runs, and each fetches the ticket's files from the tracker itself. See [When a ticket is taken](#when-a-ticket-is-taken).

- **Skill:** `bug_skill` when the ticket's issue type is one of `bug_types` (any case), else `task_skill`. Only the Jira adapter fills in the issue type: a ticket from another tracker always gets `task_skill`.
- **Model:** the ticket's `model-*` label ([labels.md](labels.md#model-selection-labels)), else the global default model (the dashboard's Settings view) when the ticket is taken; a model label Cleave does not understand gets a tracker comment that says which labels were ignored.
- **Chat:** the project's Telegram chat (`telegram.default_chat_id` in `project.yaml`), else the global one.

The skill flow runs only when the daemon starts with it on. The startup output says which:

```
  Skill flow: 1 repo(s)
  Skill flow: off (dry-run); tickets of repos on skill are not worked
  Skill flow: off (no Telegram); tickets of repos on skill are not worked
```

When it is on, each repo it serves gets a line of its own before the count, which names the repo's two skills and whose each is: `(Cleave's)` for `cleave:fix-this` and `cleave:implement-this`, `(the repo's own)` for any other name, a plugin's skill (`plugin:skill`) included. A repo that is skipped (below) gets none.

```
  Skill flow acme/app: bugs cleave:fix-this (Cleave's), tasks implement-this (the repo's own)
  Skill flow: 1 repo(s)
```

It is off in a dry run and without a Telegram bot token: a run nobody could be told about is never created, so no ticket is worked then (the off lines above say so). Nothing is printed when no repo has a `skill_flow` section.

A repo with a `skill_flow` section that the daemon cannot serve is skipped at start, with a warning in the log and a startup line, and runs it had from an earlier start wait until it is served again; meanwhile its tickets are worked by no flow. It is skipped for:

- no forge token: `Skill flow on for acme/app, but it has no forge token; not run` in the log, and `Skill flow: off for acme/app (no forge token); its tickets are not worked`;
- no Telegram chat (neither its project's `telegram.default_chat_id` nor the global one): `Skill flow: off for acme/app (no Telegram chat); its tickets are not worked`;
- a repo id another project uses too: `Skill flow: off for acme/app (a repo id two projects share); its tickets are not worked`.

A repo without a `skill_flow` section is loaded (its reviewer works) but not served, and gets a line of its own: `acme/web: no skill_flow section; its tickets are not worked`. Changes to `skill_flow` take effect at the next restart, and a repo added while the daemon runs (by the dashboard's wizard, say) is served after a restart; until then its tickets get no runs. The wizard's Done screen has **Restart daemon** ([docs/dashboard.md](dashboard.md#restart-daemon)).

## Configuration

In the repo's YAML (`config-live/projects/<project>/repos/<repo>.yaml`). The section is checked when the repo is enabled; a bad value stops the daemon at start with an error that names the field. An enabled repo with the section also needs a URL Cleave can fetch from and push to: on GitHub it is built from `vcs.github.owner` and `vcs.github.repo`, on GitLab see [GitLab](#gitlab); another `vcs.provider` is refused (`the skill flow has no clone URL for a 'x' repo`).

```yaml
skill_flow:
  bug_skill: cleave:fix-this
  task_skill: cleave:implement-this
  environment_file: app.environment.md     # beside this YAML
  bug_types: [Bug, Defect]
  notes_dir: "ai_instructions/{key}"
  worktree_dir: ".claude/worktrees/{key}"
  required_files: [local.properties]
  build_env: [JAVA_HOME, ANDROID_HOME, ANDROID_SDK_ROOT]
  host_notes: |
    No emulator on this host: skip the run-the-app step and report it as not run.
  gates:
    test: "./gradlew test"
    lint: "./gradlew detekt"
    build: "./gradlew assembleDebug"
  gate_rounds: 2
  effort: xhigh
  timeout_seconds: 14400
  plan_review: true
  base_rules:                              # see Base rules below
    - labels: [feature-test]
      base: "feature/{key}"
      branch: "{key}"
```

| Field | Default | Meaning |
|---|---|---|
| `ticket_flow` | — | Obsolete: nothing reads it. A repo with a `skill_flow` section is served on the skill flow, and one without it is not. `skill` is taken silently; `staged` and `both` load too, and the daemon names the key at its start with the other keys it no longer reads (below). Any other value stops the config from loading: `ticket_flow must be 'staged', 'both' or 'skill' (got 'x')`. |
| `bug_skill`, `task_skill` | `cleave:fix-this`, `cleave:implement-this` | The skill names the session calls with the Skill tool. A `skill_flow` that leaves one out gets Cleave's, and the rules of a Cleave skill below hold for it. A letter or digit, then letters, digits, `_`, `:` or `-`; an empty name is refused, not taken as the default (`skill_flow.bug_skill must be a skill name: a letter or digit, then letters, digits, '_', ':' or '-' (got '')`). A name that starts with `cleave:` is one of Cleave's own two skills, `cleave:fix-this` or `cleave:implement-this` (see [Cleave's skills](#cleaves-skills)); another `cleave:` name, `cleave:review-plan` among them, is refused (`skill_flow.bug_skill: Cleave has no skill 'cleave:fix' (it has cleave:fix-this and cleave:implement-this)`). Any other name is a skill of the repo or of a plugin installed for the host user (`plugin:skill` works): what such a skill must do is in [A repo's own skill](#a-repos-own-skill). Cleave does not check that a named skill exists, at start or when a run starts. Whatever the session then answers is read like any turn's end: a message without a status line parks the run as `waiting` and reaches you as the run's question. What the session says or does without the skill (that the skill is unknown, or an attempt at the work without it) has not been checked on a host. One of the two may be Cleave's and the other the repo's own. With a Cleave skill, `environment_file` is needed, and `notes_dir` must be `ai_instructions/{key}`, where the skills' text writes (`skill_flow.notes_dir must be 'ai_instructions/{key}' when a skill is Cleave's (got '.notes/{key}')`). |
| `environment_file` | `""` | The repo's environment file for Cleave's skills: the facts of the repo and the host they read (how to read the tracker, the build, test and lint commands, how to run the app, the worktree and branch conventions, known traps). A path relative to the directory of the repo's YAML, not absolute and without `..` (`skill_flow.environment_file must be a path beside the repo's YAML, without '..' (got '../app.environment.md')`). Whenever it is set, it must name a file when the config is loaded (`skill_flow.environment_file names no file: app.environment.md`); with a Cleave skill it must be set (`skill_flow.environment_file is needed when a skill is Cleave's`). It may stay set while both skills are the repo's own: going back to them is then a change of the two names alone. Give it a name that does not end in `.yaml`: every `*.yaml` file in `repos/` is read as a repo's config. Its path is read at start; the file itself at each run's prepare, so an edit of it reaches the next run without a restart. The session is given the whole file: keep no secret in it. The repo's Settings tab on the dashboard edits it ([Repo settings](dashboard.md#repo-settings)) when it is a UTF-8 `.md` file directly beside the repo's YAML, its name does not start with a dot, it is no symbolic link and it holds no password or token; edit any other by hand. An edit applies from the next run, and a new name in `environment_file` after a restart. Start from the template `plugins/cleave/skills/fix-this/environment.example.md` in Cleave's repo, or let the dashboard's wizard or `/add-project` write the file ([Cleave's skills](#cleaves-skills)). With a Cleave skill the file is also read when the config is loaded, and the daemon does not start unless it holds the headings `## What this repo owns` and `## Shared base layer`, each a line of its own written exactly so (`skill_flow.environment_file lacks the section '## Shared base layer': app.environment.md`, and the same for `## What this repo owns`), and no mark of the template, `<<FILL: …>>` (`skill_flow.environment_file is not filled in: app.environment.md still holds <<FILL: the base branch>>`, which quotes the first mark left, to its `>>` and at most 80 characters). A missing heading is told before a mark. A file that cannot be read as text is refused too (`skill_flow.environment_file not read: app.environment.md (UnicodeDecodeError)`). A refused file shows as `Configuration error: …` on the daemon's stderr, and the daemon exits; under launchd that is `cleave-error.log` in its log directory ([deploy/README.md](../deploy/README.md), Logs). So a file written before the two sections existed is refused at the next start: add them first. While both skills are the repo's own, the file is not read at load. |
| `bug_types` | `[Bug]` | The issue types that get `bug_skill`. A list. |
| `notes_dir` | — | The skill's notes directory for a ticket, relative to the checkout. Must hold `{key}` (the ticket key) and no other placeholder, no `..`. Cleave writes the ticket's files to `<notes_dir>/ticket/` and reads the PR description from `<notes_dir>/PR_DESCRIPTION.md`. |
| `worktree_dir` | — | The ticket's worktree, relative to the checkout, as the skill makes it. Same rules as `notes_dir`, and apart from it: the same directory as `notes_dir`, or one inside the other, is refused (in any case of letters), since the ticket's copy would land in the worktree and be published, or the worktree could not be made. |
| `required_files` | `[]` | Files that must exist in the checkout before a run (a local build properties file, say). Relative, no `..`. |
| `build_env` | `[]` | Environment variables the session and the gates get from the daemon. Each must be set when the daemon runs. A variable Cleave's config reads a secret from (any `${VAR}` in any string of the global, project or repo config, not only a string's first: `https://${GH_USER}:${GH_TOKEN}@…` names both), or one that makes `claude` bill an API key, is refused. |
| `host_notes` | `""` | Free text added as one more host note to the session's first prompt. |
| `gates` | `{}` | Cleave's gate commands: any of `test`, `lint`, `build`. Empty: the repo's `testing.run_command`, `linting.run_command` and `build.check_command`. |
| `gate_rounds` | `2` | How many times a failing gate goes back to the session for a fix. `0`: none. |
| `effort` | `""` | Passed to `claude --effort`. Empty: the CLI's default. |
| `timeout_seconds` | `14400` | The wall-clock limit of one session turn. A turn over it stops the run (`session failed`). |
| `plan_review` | `true` | Whether a reader checks the plan of a manual run of a Cleave skill before you get its stop before code (see [Plan review](#plan-review)). `true` or `false`; anything else is refused (`skill_flow.plan_review must be true or false (got 1)`). `false` turns the review off for the repo: no reader, no review block in the messages, and the first prompt without the sentence on the stop's closing line. Read at each turn's end, from the config loaded at start: a change takes effect at the next restart, and a review already under way is finished. |
| `base_rules` | `[]` | Rules that pick a run's base branch from the ticket; none: `vcs.default_branch`. See [Base rules](#base-rules). |

**Keys no longer read.** The loader still takes the keys only the staged flow read, so a config written for it loads. The daemon names each one it finds once, at its start, in one line: `Config keys no longer read (remove them when convenient): global.yaml: failure_summarizer; projects/acme/repos/app.yaml: ticket_flow`. The keys, at any level of the config: `os`, `workspaces.max_age_days`, `workspaces.max_workspace_size_gb`, `defaults.max_iterations`, `defaults.max_parallel_tickets`, `defaults.pr_comment_fetch_delay_minutes`, `defaults.agent_budget`, `defaults.agent_budget_overrides`, `failure_summarizer`, `dashboard.terminal_command`, `ticket_flow` (unless it is `skill`), `pr_description_template`, `vcs.skip_pre_push_hook` and `architecture.rules_file`.

The base branch is the repo's `vcs.default_branch`, unless the repo's `base_rules` choose another for the run ([Base rules](#base-rules)). The mode is the daemon's, read when a run is prepared for its first turn. In auto mode Cleave passes the skill its `unattended` argument; in manual mode it does not, tells the session to keep the skill interactive (never `unattended`, every stop and question of that mode made, the stop before code included), adds a note that the final message of each turn is relayed to you and your reply comes back, and, for a Cleave skill with `plan_review` on, says how the skill's stop before code ends ([Plan review](#plan-review)). A hook in Cleave's settings file for a manual run's session refuses a Skill call that passes `unattended` (sessions told only that they run inside an orchestrator added it themselves and skipped the stop before code). Whether the skill stops before code, and waits for your Approve, is the skill's own behaviour in its interactive mode.

### Base rules

`base_rules` picks a base branch per run: the branch the ticket's work starts from, that the gates diff against, and that its PR goes into. Without it every run is built on `vcs.default_branch`, as before.

```yaml
skill_flow:
  base_rules:
    - labels: [feature-test]          # any of these labels on the ticket
      base: "feature/{key}"
      branch: "{key}"                # optional: the run's branch name
    - branch_exists: "feature/{key}" # this branch is on the forge
      base: "feature/{key}"
      branch: "{key}"
    - mr_in_ticket: true             # the ticket text links an open MR of this repo
      mr_names: true                 # optional: MR-<n> counts too
      base: "{mr_branch}"            # that MR's source branch
    - types: [Bug, Sub-bug]          # issue type is one of these
      priorities: [Urgent, Blocker]  # and priority is one of these
      base: stage
```

- **Matching.** The rules are read in order and the first whose conditions all hold gives the base; none does: `vcs.default_branch`. A rule's conditions are ANDed. Label, type and priority names are compared whatever their case.
- **Conditions.** `labels`: any of these labels is on the ticket. `types`: the ticket's issue type is one of these. `priorities`: its priority is one of these. `branch_exists`: this branch is on the forge (as fetched when the run is prepared). `mr_in_ticket: true`: the ticket names an open MR (PR on GitHub) of this repo: the comments are read newest first, then the description, each from its start, for a link to this repo's merge request (`…/-/merge_requests/<n>` on GitLab, `…/pull/<n>` on GitHub; the host right after `https://` or `http://`, or after anything but a letter, a digit, `.` or `-`, so `evilgitlab.example.com` is not `gitlab.example.com`). A link Jira shows as a smart link (a card) is read as its URL, and a linked text as the text and its URL. With `mr_names: true` as well, `MR-<n>` counts too (any case, a word of its own, as CI jobs often name MR `!<n>`); in a Jira project several repos share, `MR-<n>` may be another repo's MR, and this repo's MR with that number is taken all the same. A rule with `mr_in_ticket` and no `mr_names` is named in the daemon's log at start, since a bare `MR-<n>` in the ticket does nothing for it: `Config projects/acme/repos/app.yaml: skill_flow.base_rules[0] reads only links to this repo's MRs: a bare MR-<n> is not matched without mr_names: true`. The first mention whose MR is open gives `{mr_branch}`, its source branch; a closed, merged or missing one, one from a fork (its branch is not on this repo), one whose source branch is not a plain branch name (below), and Cleave's own (from a branch an earlier run of the ticket in this repo worked on or pushed) is passed over, and with none open the rule does not match. Cleave's own comment on a ticket's PR (`PR opened: <url>`, the staged flow's `Pipeline complete. PR ready for merge: <url>`) is not read either: a ticket taken again would build on its own earlier PR.
- **Placeholders.** `{key}`, the ticket key, in `base`, `branch` and `branch_exists`; `{mr_branch}` in `base` only, and only in a rule with `mr_in_ticket`. They are filled as plain text.
- **`branch`.** The run's own branch name: the session is told to name its branch exactly so.
- **A base that is not there.** When a rule matches but its base is not on the forge (the label `feature-test` and no `feature/<KEY>`, say), the run stops before any session with `base branch not found: feature/ACME-1 is not on the forge (base_rules[0]: label feature-test)`; it never falls back to another base. Create the branch and tap Approve: the base is chosen again.
- **Plain branch names only.** A base or a `branch` a rule gives goes into the gate commands and the session's prompt, so it must be a plain branch name: letters, digits, `.`, `_`, `/` and `-` only, not starting with `-` or `/`, without `..` or `//`, not ending with `/`, `.lock` or `.`, and with no part between slashes that starts with `.` or ends with `.lock`. The config's `base`, `branch` and `branch_exists` are checked when it is loaded, with `ACME-1` and `mr-branch` standing in for `{key}` and `{mr_branch}` (Refused at load, below). A value filled in at a run is checked again: one that is no plain name stops the run before any session with `base branch refused: '<name>' is not a plain branch name (<why>)`, the name cut to 80 characters; an open MR whose source branch is no plain name is passed over instead. So does a `branch` that, filled in, is the rule's base or `vcs.default_branch` (`base branch refused: the run's branch 'ACME-1' is its base, which Cleave never pushes`). A base or `branch` stored with a run before Cleave checked them is checked at the next prepare and, refused, chosen again; so is a stored `branch` that is the stored base or `vcs.default_branch`. The new reason then starts with why, without the stored name (`the stored base is not a plain branch name; `, `the stored branch name is not a plain branch name; `, `the stored branch name is its base; `, `the stored branch name is the default branch; `). A run that has its session stops before its next turn or plan reader, at the end of a work turn, or at its publish step, with `base branch refused: '<name>' is not a plain branch name (<why>)` for a stored base or branch name.
- **A base deleted later.** A prepare that runs again (Approve after a stop before the session) finds the run's base gone from the forge and chooses again; the Telegram line's reason then starts with what was gone (`base branch develop (stage is gone from the forge; no base rule matched)`). The stored base stays until a choice succeeds: a failed one (a tracker error, say) keeps it, and the next prepare tells why it was chosen again. In a repo that has no base rules now, the run goes back to `vcs.default_branch` (`base branch develop (stage is gone from the forge; the repo has no base rules)`). Once the run has its session, a base gone from the forge stops it with `base branch stage is gone from the forge: Drop the run and take the ticket again`: before its next turn or plan reader (a run taken up again after a stop, a deferral or a restart pays for no turn first) and at the end of a turn; at the commit check, with the same reason after `commit check failed: `.
- **When.** Once per run, when it is prepared for its first turn: the checkout fetches every branch and moves to `vcs.default_branch` as for every run (never to a run's own base: the runs of the repo share it), and the rules are read from the branches that fetch brought. `required_files` stay a check of the checkout on disk: they are the host's untracked files, whatever the base. The base is the worktree's: the session starts the ticket's worktree from `origin/<base>`. As the checkout's working tree is not the base, the session's host notes and the plan reader's prompt say so on a line of their own (``The checkout's working tree: `origin/develop`, not the base branch: read the base's files in the ticket's worktree or with `git show <fetched ref>:<path>` ``). A run whose base is not `vcs.default_branch` keeps the sha of `origin/<base>` as that fetch brought it, and the commit check wants the change built on the base: its HEAD holds `origin/<base>` as now fetched, or that sha when the base only moved on from it since; else `commit check failed: the change is not built on origin/feature/ACME-1: start the worktree from origin/feature/ACME-1` (a worktree made from the checkout, on the default branch, say). When the base was rewritten since the prepare so that it no longer holds that sha (force-pushed, its MR rebased, or forced back to an older commit), a change built on its old commits is refused too, and the reason ends with ` (origin/feature/ACME-1 may have been rewritten since the run started; Drop and take the ticket again if so)`. Its commits past `origin/<base>` must hold none of `origin/<vcs.default_branch>`'s, else `commit check failed: the change holds commits of origin/develop that origin/feature/ACME-1 lacks: start the worktree from origin/feature/ACME-1`: a worktree made from the default branch holds a base that is behind it, but its PR would carry the default branch's later commits. The ticket's comments are read only when a rule has `mr_in_ticket`. The base is kept with the run: an Approve that prepares the run again does not choose again, unless the base is gone from the forge or is no plain branch name (above), and a run stored before the rules existed, or of a repo without them, has `vcs.default_branch`. A failed read of the ticket or of the forge stops the run with `base branch not chosen: <error class>`; so does a repo whose project has no tracker.
- **Where it shows.** A line in Telegram when the base is chosen, `ACME-1 · skill run (fix-this) — base branch feature/ACME-1 (base_rules[0]: label feature-test); nothing to do now` (`no base rule matched` when none did); the first line of the PR description, ``Base branch: `feature/ACME-1` (base_rules[0]: label feature-test)``; and the session's host notes, which give the base, the reason and the base's fetched ref (`origin/<base>`), each on a line of its own after a label, and tell it to start the ticket's worktree from that ref whatever the environment file names as the base; the rule's `branch` the same way.
- **Everything uses it.** The session's prompt and the plan reader's, the commit check (commits past the base), the changed files the source-reading test check reads, the PR's target, and the gate commands: each `{base}` in a `gates` command is the run's base (`git diff origin/{base}...HEAD`, `TARGET_BRANCH={base} ./lint.sh`). Neither the run's base nor `vcs.default_branch` is ever pushed.
- **Refused at load.** An unknown key, a rule with no condition or no `base`, a `labels`/`types`/`priorities` that is not a non-empty list of names, an `mr_in_ticket` or `mr_names` that is not `true`, `mr_names` without `mr_in_ticket` (`skill_flow.base_rules[0].mr_names is read only with mr_in_ticket: true`), an empty `branch` or `branch_exists`, a `branch` that is its `base` as written (`skill_flow.base_rules[0].branch must not be its base: Cleave never pushes a run's base`) or is `vcs.default_branch` (`skill_flow.base_rules[0].branch must not be vcs.default_branch ('develop'): Cleave never pushes it`), `{mr_branch}` without `mr_in_ticket`, any other placeholder, and a `base`, `branch` or `branch_exists` that is no plain branch name once filled with the stand-ins (`skill_flow.base_rules[0].base is not a plain branch name once filled (only letters, digits, '.', '_', '/' and '-' are taken): 'release/{key};x'`) stop the daemon at start, e.g. `skill_flow.base_rules[1] needs a condition: one of labels, types, priorities, branch_exists, mr_in_ticket`.

## Cleave's skills

Cleave's repo carries two skills a repo can name, `fix-this` and `implement-this`, in a Claude Code plugin named `cleave`: `plugins/cleave/`. The plugin's third skill, `review-plan`, is the plan reader's ([Plan review](#plan-review)): no repo names it. A repo whose config names `cleave:fix-this` or `cleave:implement-this` needs nothing of Cleave's in its checkout: the environment file of Cleave's skills sits beside its YAML (`environment_file`). When both skills are Cleave's, the checkout needs no environment file, and `required_files` lists only what its build needs; when one is the repo's own, that skill still reads its own environment file in the checkout (the repo's `fix-this/environment.md`, for its own `fix-this` or `implement-this`), and `required_files` should keep naming it. The CLI calls a skill of the plugin with the plugin's prefix, `cleave:fix-this`; a repo's own `fix-this` stays callable by its bare name beside it, so the two are told apart by the prefix alone.

**The environment file.** The two skills hold no fact of a repo: they read every one from the environment file, the base branch included (their `<base>` is the base branch it names). The plugin carries its template, `plugins/cleave/skills/fix-this/environment.example.md`: every section the skills read, with each value to fill in marked `<<FILL: what goes here>>` (the angle brackets of a command, `<branch>` or `<KEY>`, are no marks). The dashboard's wizard and `/add-project` fill the template from their answers and write the file beside the repo's YAML ([deploy/README.md](../deploy/README.md#skill-flow-host-prerequisites)). A file made by hand starts from the template and must lose every mark and keep both sections below: the daemon refuses to start otherwise, naming the file ([Configuration](#configuration)). Two of its sections are named by the skills' STOP conditions:

- `## What this repo owns`: what is built from the repo, and what it only talks to (the services, the back ends, the hardware). `fix-this` reads here where its "not an app bug" stop begins: a cause outside what the repo owns.
- `## Shared base layer`: the files whose change is a ticket of its own; or where in the repo that list is kept; or the one word `None.`, and then the base-layer stop of either skill never applies.

**The run's copy.** At the prepare ([How a run goes](#how-a-run-goes)), a run of a Cleave skill gets its own copy of the plugin, `skill/runs/<run id>/plugin/` ([Where things live on the host](#where-things-live-on-the-host)): `plugins/cleave/` copied from Cleave's checkout, with the repo's environment file copied in as `skills/fix-this/environment.md`, where both skills read it, and without `skills/review-plan/`: the run's session cannot call the reader's skill. A prepare that runs again replaces the copy whole. Every turn of the run, a resumed one too, starts the CLI with `--plugin-dir` and that copy, and the first prompt's first line says whose skill it is: `` Run Cleave's skill `cleave:fix-this` with the Skill tool. Arguments: `ACME-1` `` (for a repo's own skill, `` Run this repo's skill `fix-this` … ``, and no `--plugin-dir`).

The plugin and the environment file are copied from disk at each prepare: a change of a skill (a commit in Cleave's checkout) or of the environment file reaches the runs prepared after it, without a restart. A run that has its session keeps its copy until it ends, across restarts and Cleave upgrades.

**The run's stored skill decides, not the config of the moment.** A run's skill is chosen when its ticket is taken and stored with it. A run stored with a Cleave skill is prepared with the plugin whatever the config names now; one stored with a bare name never gets it, also once the config names Cleave's skills.

**Stops at the prepare.** A run of a Cleave skill can stop at its prepare, before any session, with one of these reasons:

- `no environment_file in the repo's config for the skill cleave:fix-this`: the config loaded at start has no `environment_file` for the run's repo (it names the repo's own skills now, and the field was taken out). Put the field back and restart, or drop the run.
- `environment file not found: app.environment.md`: the file `environment_file` names (as the config writes it) is gone since the config was loaded. Put it back.
- `environment file not read: app.environment.md (PermissionError)`: whether that file is there could not be checked (a directory on its path cannot be searched, say); the reason names the error's class. Give the host user access to it again.
- `Cleave's skills not copied for the run: PermissionError`: the environment file was there, but making the copy failed (Cleave's plugin, the run's directory, or reading the file); the reason names only the error's class.

Approve prepares again.

## A repo's own skill

A skill name that does not start with `cleave:` is the repo's own, or a plugin's ([Configuration](#configuration)). Cleave runs it as it runs its own two, with less around it. What such a skill must do, and what it gets:

1. **Where it lives and how it is named.** `.claude/skills/<name>/SKILL.md` in the skill checkout, named `<name>` in the config. The prepare moves the checkout to `origin/<vcs.default_branch>` before every run ([How a run goes](#how-a-run-goes)), so the skill is the one committed on the default branch, also for a run whose base the [base rules](#base-rules) chose. Or a skill of a plugin installed for the host user, named `plugin:skill` ([deploy/README.md](../deploy/README.md#skill-flow-host-prerequisites), step 2).
2. **How it is called.** With the Skill tool and the ticket key: the first prompt's first line is `` Run this repo's skill `fix-this` with the Skill tool. Arguments: `ACME-1` ``, and in auto mode the arguments are `ACME-1 unattended`. In manual mode the session is told to keep the skill interactive (never `unattended`; a hook refuses a Skill call that passes it), and that the final message of every turn is relayed to you and your reply comes back. Unattended, the skill should never ask: a question still parks the run as `waiting`.
3. **What it is given.** The ticket's files in `<notes_dir>/ticket/`; the host notes of the first prompt ([How a run goes](#how-a-run-goes)); no network credentials, so no fetch, pull, push, PR or tracker write ([Security](#security)).
4. **Where it works.** In a worktree at `worktree_dir`, on a branch of its own with at least one commit past `origin/<base>`: neither the base branch nor a branch that was already on the forge ([What Cleave checks before it publishes](#what-cleave-checks-before-it-publishes)). Cleave looks for the change there alone: a change anywhere else is not seen, and nothing at `worktree_dir` is no change.
5. **How a turn ends.** A final message whose first line is `ACME-1 | <outcome> | … | needs user: yes/no` is a result; an outcome whose first word is `stopped` parks the run as the skill's stop; any other message is a question to you ([How a run goes](#how-a-run-goes)). Cleave's prompts ask for that line "as the skill's part on the report describes it", and for `REPORT.md` in the notes directory ([Messages](#messages)): the skill needs such a part. In auto mode the first prompt carries no reminder of the status line (only the later prompts do), so an unattended first turn relies on the skill's own part alone.
6. **What it leaves to Cleave.** The push, the PR and every tracker write. After a result with a change, Cleave asks the session to commit in the worktree "as the skill's part on committing says", with nothing left modified or untracked and no push, and to write the PR description, "as the skill describes it", to `<notes_dir>/PR_DESCRIPTION.md` in the checkout: the skill needs both parts.
7. **What it does not get.** The environment file: that is for Cleave's skills. A run of a repo's own skill gets no copy of Cleave's plugin, and Cleave copies no environment file for it; its own facts are files of the repo, or files placed in the checkout and named in `required_files`. And the plan review: only the stops of `cleave:fix-this` and `cleave:implement-this` are reviewed ([Plan review](#plan-review)).
8. **The shortest way to one.** Copy Cleave's skill into the repo's `.claude/skills/` and change its method; this list is what must stay. A copy of either reads `fix-this/environment.md` in the repo's skills directory: place that file there and keep it in `required_files` ([Cleave's skills](#cleaves-skills)).

## Plan review

In manual mode a run of a Cleave skill stops before code: the session sends its plan and waits for your Approve. Before that message reaches you, Cleave has the plan read by **the reader**: a separate `claude` session that did not write the plan and can only read. The reader checks the plan against the ticket and the code. Its findings go once to the session that wrote the plan, **the author**, which fixes the plan or rejects each finding with its reason. Then you get the stop with every finding in the reader's words and the author's answer beside it. With no findings, the message says so in one line.

### When a plan is reviewed

The end of a turn starts a review when all of these hold:

- the run's skill is Cleave's (`cleave:fix-this` or `cleave:implement-this`), and the run was prepared in manual mode;
- `skill_flow.plan_review` is on for the repo (the default);
- the session's final message has no status line, so it would park the run as `waiting` ([How a run goes](#how-a-run-goes));
- the message is the skill's stop before code: its last line that is neither blank nor a bare code fence holds the skills' closing line `Waiting for "ok"`, in any case, with any markup or kind of quotes around the `ok`;
- the plan files differ from the ones last reviewed in this run.

The plan files are `INVESTIGATION.md` and `PLAN.md` for `cleave:fix-this`, and `PLAN_CHECK.md` and `PLAN.md` for `cleave:implement-this`, in the notes directory. Cleave keeps one hash over those of them that exist, in the run. A stop whose plan files are all missing is reviewed too: the reader reports what is missing.

Cleave knows the stop before code by its closing line alone, never by the files on disk: `implement-this` writes `PLAN_CHECK.md` before the questions it asks while it still plans, and an earlier run's `PLAN.md` may still lie in the notes directory. So the first prompt of a manual run of a Cleave skill also says `` The skill's message of its stop before code ends with its line `Waiting for "ok"`: write that line last, in English, exactly so. `` With `plan_review: false` the first prompt does not have that sentence.

A plan counts as reviewed once its review is made: after findings, the plan as the author left it in its answer; after no findings, the plan as it was at the stop. When the session stops again before code with plan files that have not changed since, the stop is not reviewed again, and its message carries `Plan review: this plan was already reviewed.` (you asked a question, say, and the session answered and sent its stop again). A plan your reply made the author change is a new plan: its next stop is reviewed. A review that was not made (below) marks no plan as reviewed: the same plan is read again at its next stop.

### The reader

The reader runs Cleave's skill `cleave:review-plan` (`plugins/cleave/skills/review-plan/SKILL.md`, which holds its method) with the ticket key and the skill whose plan it reads. It is a new session each time, never resumed. Its prompt gives it the ticket directory, the notes directory and the plan files found there, the base branch, the run's copy of the repo's environment file when the run has one, and the author's final message, the one you are about to be asked to approve. It gets nothing else of the author's: no session, no transcript, no `REPORT.md`. It reads the code itself, at the base branch. For `implement-this` it also finds the plan that the author's message names on its `Plan` line.

It reports only a defect that would make the change wrong or the plan impossible to carry out, each with its evidence in the code: a file, symbol or "currently" claim the code does not bear out, a broken hop in a bug's causal chain, a regression test that would not be red today, a consumer the plan does not name and would break, a message to you that says something other than the plan. Style, naming, length and a better design are not findings, and "no findings" is the expected answer for most plans. It reports at most five findings, the most serious first; of a longer answer Cleave keeps the first five.

- **Where its skill comes from.** The reader loads Cleave's plugin as it is in Cleave's checkout (`plugins/cleave/`), not the run's copy, so a change of `review-plan` (a commit there) reaches the next reader without a restart. A run's copy never holds `review-plan` ([Cleave's skills](#cleaves-skills)), so the author's session cannot run the reader's method on its own plan. A run prepared before Cleave had the reader is reviewed all the same.
- **Where and how long.** It runs in the skill checkout, on the run's model and the repo's `skill_flow.effort`, for at most 30 minutes and 200 turns. A reader that runs out of time fails. While the reader works (up to 30 minutes, twice that when its first session fails and a second one runs) no message goes out to you: the run shows as `running`.
- **No build slot.** It builds nothing, so it does not hold the build slot ([How a run goes](#how-a-run-goes)). It counts as its run's place among the project's runs at work, as a session turn does.
- **Its cost.** Its cost, turns and tokens are added to the run's, and `reader_cost_usd` in the run's data holds the readers' share of its `cost_usd`.
- **Its files.** Its settings file, progress lines and raw output are in `reader/` in the run's directory ([Where things live on the host](#where-things-live-on-the-host)). What it may do is in [Security](#security).

### The review step

The review is a step of the run, `review`, between the turn that ended in the stop and your message for it. The run stays `running` through it. Until that message is on its way to you, the author's session gets nothing but the reader's findings: not your `ok`, not your reply, and not Cleave's "Continue where you stopped."

1. **The stop is held.** Cleave keeps the author's final message in the run and moves the run to its `review` step.
2. **The reader reads the plan.** Its answer starts with `Status: PASS` or `Status: FINDINGS`, and each finding follows as a numbered block: a one-line title, where it is in the plan, the evidence and what would go wrong. Cleave writes the answer to `PLAN_REVIEW.md` in the notes directory.
   - With no findings, you get the stop as the author sent it, with `Plan review: no findings.`
   - A reader that fails, whose answer Cleave cannot read, or whose answer cannot be written to `PLAN_REVIEW.md`, is run once more. Each such reader leaves a warning in the daemon's log with what happened: the session's error, or the start of the answer that could not be read. When the second fails too, you get the stop as the author sent it, with `Plan review: not made — <reason>. This plan was not checked by a reader.` (its forms are in [What you see](#what-you-see)). A broken reader never holds the run.
   - A usage limit or a failing `claude` login defers the run, as a turn's does ([What parks a run](#what-parks-a-run)); when the run is due, the reader starts again.
3. **The author answers, once.** With findings, Cleave resumes the author's session with one message. It says that the message is Cleave's, not yours, that it answers and approves nothing, and that the session writes no code and makes no branch and no worktree. For each finding the session first tries to refute it from the code, then changes the plan in the notes directory or rejects the finding with its reason. It ends the turn with one line per finding (`1: fixed — …` or `1: rejected — …`), a line `---`, and its stop message again, for the plan as it now is. This is an ordinary turn of the session: its usage counts, a limit defers the run, and a failed turn stops it.
4. **You get the message.** Cleave splits the answer at the `---` line: the lines above it are the answers (an answer line may sit behind a list marker, `- 1: fixed — …`), and what follows is the session's message, read as any turn's end. The plan as the author left it is not read again: it counts as reviewed.

The session's message decides which message you get:

- a question, which is the stop before code again in the usual case: the message for a question, with the review block. When the question is not the stop before code (its last line does not hold `Waiting for "ok"`), you still get the stop: the session's text is followed by a line `---` and the stop it sent before the review, and the review block ends with the line `The session's answer below does not end as its stop before code; the stop it sent before the review follows it.`;
- the skill's own stop (`stopped`) or a result, with no change in the worktree (a finding undid the cause, say): that stop's or result's message, with the review block;
- a result or the skill's own stop, with a change in the worktree: the session wrote code before you approved its plan. Cleave publishes nothing. The run stops in its commit step, and the message shows `— stopped, waiting for you: the session wrote code before the plan was approved`, the review block, the session's report and "Approve publishes the change as it is; a reply goes to the session; Drop ends the run."

An answer without the `---` line, with no answer line above it, or with nothing after it, is the session's message whole: no finding has an answer, and each shows `→ no answer from the session`.

### What you see

For a question, the skill's stop and a result with no change, the first line and the closing line of the message are as they would be without the review; the message for code written before your approval has its own (above). The review block comes between the first line and the skill's text:

```
ACME-1 · skill run (cleave:fix-this) — waiting for your answer: reply or tap below

Plan review: 2 findings (full text: <notes>/PLAN_REVIEW.md)
1. <the reader's title> → fixed: <the author's line>
2. <the reader's title> → rejected: <the author's line>

<the skill's stop message, for the plan as it now is>

Notes: <path>
Reply to answer, or tap Approve to say ok; Drop ends the run.
```

Each title is the reader's own, taken from its answer as Cleave keeps it in the run: the author cannot drop, soften or reword a finding. A title is cut at 200 characters and an author's line at 300, each with a closing `…`. Both are a model's text and are translated as the skill's text is (**Language** in [Messages](#messages)); Cleave's own words follow `telegram.language`. `PLAN_REVIEW.md` holds the reader's whole answer, or its first five findings when it gave more. The author's session works in the same directory and can change that file; the titles in the message stay the reader's.

The block's forms:

| Block | When |
|---|---|
| `Plan review: 2 findings (full text: <path>)`, then one line per finding | The reader found something. Each line ends with the author's answer: `→ fixed: <its words>` or `→ rejected: <its words>` (`→ fixed` or `→ rejected` when it gave no words), or `→ no answer from the session` when the answer has no line for that finding. |
| `Plan review: no findings.` | The reader found nothing. |
| `Plan review: not made — the reader's session failed. This plan was not checked by a reader.` | The second reader failed too. |
| `Plan review: not made — the reader's answer could not be read (the answer: <path>). This plan was not checked by a reader.` | The second reader's answer did not start with its status line, or its findings were not numbered 1, 2, 3… The answer is kept in `PLAN_REVIEW.md` in the notes directory, the path the line names; when that file cannot be written, the line has no `(the answer: …)`. |
| `Plan review: not made — the reader's answer could not be saved. This plan was not checked by a reader.` | The second reader's answer could be read, but not written to `PLAN_REVIEW.md` in the notes directory. |
| `Plan review: this plan was already reviewed.` | A stop before code whose plan files have not changed since their review. |
| `Plan review: none — this message is not the skill's stop before code.` | Any other question of the run, until its first stop before code has gone out; later questions carry no line. |

The last form is what shows a missed stop: a message that reads like a plan and carries that line was not recognised as the stop before code, and its plan was not reviewed. To have it reviewed, reply asking the session to send its stop again, ending with `Waiting for "ok"`.

### Approve, a reply and Drop

On a message with a review block, Approve, a reply and Drop work as on the same message without one ([Replies and buttons](#replies-and-buttons)): Approve says `ok` to the message as you see it, for the plan as the author left it; a reply goes to the session; Drop ends the run.

On the message `the session wrote code before the plan was approved`:

- Approve publishes the change as it is: the run continues from its commit step, where Cleave asks the session to commit, then runs its checks, gates, push and PR ([What Cleave checks before it publishes](#what-cleave-checks-before-it-publishes)). The answer is `ACME-1 · Continuing from the commit step.`
- A reply goes to the session and takes the run back to its work step.
- Drop ends the run.

Each of the three is your decision, made with the findings, the answers and the session's report in front of you.

**Inside the review step**, before you have the stop's message, two things park the run with its step kept and the author's message held:

- a restart: the run is `interrupted`, with `— interrupted by a restart at the review step; waiting for you`;
- Cleave's own stop: the run is `stopped`, with a reason such as `session failed: …` for a failed answer turn, `deferred 3 times (usage limit or claude login)`, or `worktree state not read: …` when the answer's result could not be checked. The message closes with "Approve or a reply continues the plan review (a reply is not passed to the session); Drop ends the run."

On either, Approve and a reply both continue the review where it stopped: a reader that had not answered starts again; an answer turn that had not ended is sent again, with the line that says the previous turn was cut short in front; an answer already received is read again, with no session call. Neither reaches the session as your `ok`, and the text of a reply is not kept: send it again on the stop's message. The answers:

- Approve, or a reply that is one OK word: `ACME-1 · The plan review continues; the stop before code comes next.`
- any other reply: `ACME-1 · The plan review continues; your reply was not passed to the session. Reply to the stop before code when it comes.`

Drop ends the run as on any message.

## Taking a ticket and publishing its PR

A ticket of a served repo gets a skill run, which goes as [How a run goes](#how-a-run-goes) says. This part is about how a ticket is taken, what the run publishes, and the run's card on the dashboard.

### When a ticket is taken

The label scan takes the repo's tickets. It runs beside the skill runner, every `defaults.poll_interval_seconds` of `global.yaml`, from the end of the first round of credential checks (two minutes after start at most). Each time, for each project that has a tracker and a served repo whose tickets are running:

1. It polls the project's tracker and keeps the tickets with every trigger label and no ignore label, each routed to the repo whose `tracker_label` is the first of the ticket's labels, in the order the tracker gives them, that is a repo's label; it orders them sprint tickets first, then by priority, then the oldest.
2. Of those, it keeps the tickets routed to a served repo whose tickets are running (`tickets pause` or `tickets pause app` holds them).
3. It takes them one at a time, in that order, until the project's queue is full (below). Before each take it asks again whether the repo's tickets are running, so a `tickets pause` sent while the scan works stops the takes after it.

A tracker that fails costs only its own project the cycle (`Label scan of <project> failed: …` in the log). The `Last Jira poll` line of `/status` says when a tracker last answered the scan, or the [Unsorted](dashboard.md#unsorted) read of a label-free organization, which the scan never reads.

A take goes in this order, each step done before the next:

1. The ticket's files are fetched from the tracker into the run's directory: `ticket.md`, `comments.md`, `history.md`, `attachments/` and `parent.md`. When `ticket.md` cannot be written (the tracker did not answer), nothing is stored and the ticket is not moved; the next scan tries it again.
2. The scan's take only: when a comment of the ticket begins with the text of a comment Cleave posts once a ticket's PR stands (`PR opened: <url>`, or `Pipeline complete. PR ready for merge: <url>`), the ticket gets a skip (below) and the take ends there: nothing is stored and nothing is written to the tracker.
3. The model is resolved (see [When a run is created](#when-a-run-is-created)).
4. The run is stored as `queued`, with the ticket's assignee and status as they were before the move below (the session's host notes show them).
5. The ticket is moved to its in-progress status (`tracker.jira.statuses.in_progress`, or Trello's `in_progress` list). A move that fails is a warning in the log; the run stays.
6. The runner is woken.

So a ticket Cleave moved to in progress always has its run, and a queued run always has its files.

The scan takes no ticket that has one of the following under **any repo of its project**, not only under the repo it routes the ticket to: a ticket that carries the labels of two repos may have been worked under the other one (by `analyze`, or before a repo's label changed). A run or a skip of another project does not count. The rules apply in the order of this list, and the first that holds decides.

- **A run, in any state**: `pr_open`, `no_change`, `dropped` and `failed` included. The trigger label stays on a ticket after its run ends, so without this rule the scan would take it again at every poll. To run a ticket again, send `analyze ACME-1` ([Taking a ticket by hand](#taking-a-ticket-by-hand)).
- **A skip**: a row of the table `skill_skips` in `reviewer.db` for the ticket. The scan never takes a ticket that has one. It records one for a ticket with Cleave's PR comment (below). The skips it recorded for the tickets the staged flow had worked (reason `worked by the staged flow`), before that flow was deleted, still hold.
- **Cleave's PR comment**: a comment that begins `PR opened: ` or `Pipeline complete. PR ready for merge: `, as Cleave's own do (step 2 above; a human comment that quotes the text further down does not count). The ticket gets a skip, logged `Skill scan: ACME-1 skipped (acme/app): the ticket has Cleave's PR comment`.

**The queue.** The scan stops taking for a project once the project's runs that still need the runner (`queued`, `running`, `gates` or `deferred`, of all its repos) number its `parallelism.max_concurrent_tickets` (`project.yaml`). Only those count: a run parked for you (`waiting`, `stopped`, `interrupted`) holds no place, since a stop you have not answered yet would otherwise hold back every new ticket of the project. The same limit says how many of the project's runs the runner works at once ([How a run goes](#how-a-run-goes)). It is 3 when `project.yaml` does not set it.

**Every page.** The Jira poll reads every page of Jira's answer, 50 tickets a page, at most 20 pages; when Jira still offers a page after that, the log says `Jira poll stopped at page 20 although Jira offered another: <n> issues read`. The scan takes each ticket once, so a ticket only a later page holds would otherwise never be taken.

A ticket taken by the scan first shows in Telegram as its run's first message: a question, a stop, or the PR.

### Taking a ticket by hand

Send `analyze ACME-1` (or `pick up ACME-1`; several keys at once work too; a [free-text command](telegram.md#free-text-commands)). Each key is looked up in the trackers and routed as the scan routes it, to the repo whose `tracker_label` is the first of the ticket's labels that names a repo; no trigger label is needed. So a ticket that carries the labels of two repos goes to the same repo by `analyze` as by the scan.

**A label-free organization** ([labels.md](labels.md#a-label-free-organization)). A ticket that no labelled project's repo label routes belongs to the label-free organization on the Jira that returned it (the host of `tracker.jira.url`; an empty URL, or one whose host cannot be read, is on no Jira) whose `project_key` is the key's prefix (`SHOP-1` → `SHOP`). A label-free organization's repo labels route nothing, no label is written to the ticket, and, unless the daemon serves no repo, it never gets the `not found, or its repo is not on the skill flow` line. It is taken:

1. into the repo of its latest run in the organization, when that repo is still served;
2. else into the organization's served repo, when it serves only one;
3. else not: `SHOP-1: Initech works without labels — take it from To do, where you pick the repo.`, with the organization's `project.name` (else its id). When two label-free organizations read the same Jira project, the ticket is refused the same way and both are named: `SHOP-1: Initech, Initech Two works without labels — …`.

The take is made with the organization's own tracker, whichever tracker answered first, so the move to in progress follows its workflow. A ticket that carries a repo label of a labelled project still goes there, as above. The dashboard's take field takes a key the same way.

The take's steps are the scan's, but it differs in four ways: it runs again a ticket whose runs have all ended (`dropped` or `failed`); it ignores skips and Cleave's PR comment; it ignores the project's queue limit (`max_concurrent_tickets`); and it needs no trigger label and ignores the ignore labels. It refuses a ticket that has a run that has not ended under any repo of its project.

A ticket with a `pr_open` run cannot be run again with `analyze`: that run never ends, since neither Approve nor Drop is taken in that state. A `no_change` run takes no Drop either; a reply sets it working again, and Drop is taken from its next message that carries the button. Or close it on the dashboard ([The run's card on the dashboard](#the-runs-card-on-the-dashboard)): it ends as `dropped`.

The answer has `Queued 1 ticket(s) for analysis: ACME-1` for the keys taken and `Could not queue:` for the others, each refused key on a line of its own, `  - ACME-1: <reason>`; one answer can hold both. The reasons:

| Line | Meaning |
|---|---|
| `ACME-1: tickets are paused globally — send "tickets start"` | The tickets switch is paused. |
| `ACME-1: tickets are paused for acme/app — send "tickets start acme/app"` | The repo's tickets are paused. |
| `ACME-1: already has a run (<state>)` | The ticket has a run that has not ended, one in any state but `dropped` or `failed`, under any repo of its project; the state is its newest run's. Work it through its messages; once you drop it (where [Drop](#replies-and-buttons) is taken), `analyze` runs the ticket again. A `pr_open` or `no_change` run counts as not ended (above). |
| `SHOP-1: Shop A already has a run for it` | Another organization that reads the same Jira project (the same host and `project_key`; one of the two label-free) has a run of the ticket that has not ended: a ticket gets one run between them. It is refused this way whatever the way in, the label scan included; once that run ends (`dropped` or `failed`), the ticket can be taken here. Two labelled projects on one Jira project are not held to this: each takes a ticket by its own labels. |
| `ACME-1: ticket not fetched` | `ticket.md` could not be written: the tracker did not answer. Nothing was stored; send it again. |
| `ACME-1: no skill runner serves acme/app` | The ticket is routed to a repo the daemon does not serve: the repo has no `skill_flow` section, it was skipped at start (its startup line says why), or its project was added while the daemon runs (served after a restart). |
| `ACME-1: not found, or its repo is not on the skill flow` | No tracker knows the key, or the ticket carries no repo's label and is of no label-free organization; and every key on a daemon that serves no repo (a dry run, say). |
| `SHOP-1: Initech works without labels — take it from To do, where you pick the repo.` | A ticket of a label-free organization (Initech here) that it cannot place: its latest run's repo is not served, or it has none, and the organization does not serve exactly one repo; or two label-free organizations read its Jira project. Take it from [Unsorted](dashboard.md#unsorted), where you pick the repo. |
| `SHOP-1: not a ticket of Initech` | **Take again** in a label-free organization: the key is not of the organization's Jira project (`project_key`). |
| `SHOP-1: not found` | A ticket of a label-free organization the daemon has no tracker for; or, on **Take again**, one the organization's tracker did not return. |
| `ACME-1: internal error (<class>)` | An error in Cleave; the log has `Skill run not taken for ACME-1 (acme/app): …`. |

### From the dashboard's Unsorted column

A third way in, beside the label scan and `analyze`: the [Tickets view's Unsorted column](dashboard.md#unsorted) lists your Jira tickets in the To Do category that Cleave does not take, and its **Take** adds the trigger labels and the repo's label to the ticket in Jira, then takes it as `analyze` does. Only served repos are offered. The list is read with the Jira account Cleave signs in with, so it is that account's tickets. A Trello project has no Unsorted column.

In a [label-free organization](labels.md#a-label-free-organization) Unsorted is the way in: every card offers every served repo of the organization, and **Take** writes no label. It takes the ticket straight into the repo picked on the card (`ManualTake.take_into`), under the same pauses, answered `Taken.` or `Not taken: <why>.` ([Unsorted](dashboard.md#unsorted)). A refused Take puts the card back, to be taken again, unless the ticket has a run by then (`Not taken: already has a run (queued).`, say), in this organization or in another that reads the same Jira project (`Not taken: Shop A already has a run for it.`): it is not offered again while that run has not ended, and Unsorted leaves such a ticket out at its next read. The label scan never reads the organization, so it never races this Take ([Known limits](#known-limits)).

### What the run publishes

The commit, its check, the gates and the push are in [What Cleave checks before it publishes](#what-cleave-checks-before-it-publishes). Then:

1. **An ordinary PR**, ready for review (a merge request on GitLab), titled `ACME-1: <ticket title>` with no mark, cut to 255 characters (GitLab's limit; GitHub's is 256). When the branch already has an open PR, that one is taken instead.
2. **The tracker writes**, once the PR stands: the move to the in-review status (`tracker.jira.statuses.in_review`, or Trello's `in_review` list), then the comment `PR opened: <url>`. They are made once: the run records, before they start, that they were started, and neither Approve nor a restart makes them again, since a second move or comment is worse than a write left to you.

   A run published from the skill's stop ([What Cleave checks before it publishes](#what-cleave-checks-before-it-publishes)) has a PR that may not do what the ticket asks, so its status is left as it is, on every tracker: its only write is the comment, `PR opened: <url>`, a blank line, then the text of `ticket-comment.md` (Cleave's token masked, then cut to 2000 characters, ending with `…`). Renaming, splitting or moving the ticket stays with you: the PR message suggests how (below).
3. The run ends as `pr_open` and its worktree is removed (never forced; when git refuses, you get the `worktree left at` message).

A run that ends without a PR (`no_change`, `failed`, `dropped`) writes nothing more to the tracker: the ticket stays in its in-progress status until you move it.

The PR message has no buttons:

```
ACME-1 · skill run (fix-this) — PR opened, nothing to do now: https://github.com/acme-org/acme-app/pull/13
ACME-1 | fixed | needs user: no
Gates: test ok, lint ok, build ok
Tracker: the "PR opened" comment and the move to review are made.
Cleave answers no review comments on this PR.
```

The status line is the first line of the skill's report, and the `Gates:` line gives each gate's result. The other lines vary:

| Line | When |
|---|---|
| first line `— PR opened, nothing to do now: <url>` | every tracker write was made, or the project has no tracker; never for a run published from the skill's stop |
| first line `— PR opened, ticket update left to you: <url>` | a run published from the skill's stop whose comment was made, or whose project has no tracker: the ticket's update is yours to make |
| first line `— PR opened, tracker writes left to you: <url>` | a write failed, or a restart cut the writes |
| `Tracker: the "PR opened" comment and the move to review are made.` | both writes were made |
| `Tracker: none configured.` | the project has no tracker, also after a restart in the push step: it had no writes to cut |
| `Tracker: move to In Review failed: TimeoutError`, `Tracker: "PR opened" comment failed: TimeoutError` | one line per write that failed, with the error's class; the move's line names the status of `tracker.jira.statuses.in_review` on Jira, and `in_review` itself on Trello |
| `Tracker: the "PR opened" comment is made with what the PR does; the status is left as it is: the skill stopped (too-large).` | a run published from the skill's stop, its comment made; the condition is the skill's, and a bare `stopped` with none gives `… the skill stopped.` |
| `Tracker: the status is left as it is: the skill stopped (too-large).` | a run published from the skill's stop whose comment failed or was cut by a restart, after that line; with no condition, `… the skill stopped.` |
| `Suggested ticket update (make it by hand):`, then the text of `ticket-update.md` | a run published from the skill's stop, whatever the tracker writes did, also with no tracker: the text is the session's (Cleave's token masked, then cut to 2000 characters, ending with `…`), translated like the rest of the skill's text. When the file is gone by then, or is a symbolic link, the message says `The suggested ticket update could not be read.` instead |
| `Tracker: the writes were cut by a restart; check the ticket` | a restart cut the writes (below) |
| `Next: reviewer mode takes the PR from here; its turns come to the reviewer chat.` | reviewer mode is on for the repo |
| `Cleave answers no review comments on this PR.` | reviewer mode is off for the repo |
| last line `Make the failed tracker writes by hand: Cleave does not try them again.` | a write failed |
| last line `Check the ticket and make only the write that is missing: Cleave does not try them again.` | a restart cut the writes: any of them may have landed, and making both again would repeat the ones that did |
| last line `Make the "PR opened" comment by hand, with ticket-comment.md from the notes, and leave the status: the PR is not the whole ticket. Cleave does not try it again.` | a run published from the skill's stop whose comment failed: the comment is its only write |
| last line `Check the ticket and make the "PR opened" comment, with ticket-comment.md from the notes, only if it is missing; leave the status: the PR is not the whole ticket.` | a run published from the skill's stop whose writes a restart cut |

**After a restart.** A restart while the run is in its push step parks it as `interrupted`; Approve continues it there. The push runs again (nothing new goes up), and a PR the first try opened is found by its branch and used: no second PR. When the tracker writes had started before the restart, Cleave cannot know whether they landed and does not make them again: the message says `Tracker: the writes were cut by a restart; check the ticket` and closes `Check the ticket and make only the write that is missing: Cleave does not try them again.` Look at the ticket (its status, and a `PR opened: <url>` comment) and make only what is not there. A run published from the skill's stop has only its comment to check, since its status is left to you, and its closing line asks for that comment alone. When the push step stopped before the PR stood (`pull request not opened: …`, say), Approve opens it, and the writes are made then.

### The run's card on the dashboard

A run has a card in the dashboard's [Tickets view](dashboard.md#tickets-view): **In progress** while it works or waits for you, **Done** once it has its PR, is dropped or has failed. The card has the buttons of the run's Telegram message, by the same rules ([Replies and buttons](#replies-and-buttons)), and shows the run's newest message as Telegram got it. A run stored before this version of Cleave has no text on its card: its message is in Telegram.

- A run with a PR goes to Done and stays there: Cleave does not follow it to its merge. From there the PR is run from the [Reviews view](dashboard.md#reviews-view): the card links there when reviewer mode serves the repo, else to the PR on the forge.
- A run that ended without a change (`no_change`) stays In progress until you reply to it or close it. **Close** is the dashboard's alone (the run's Telegram message has no such button): the run becomes `dropped` with the reason `closed by the operator`, its worktree is removed as any dropped run's, and nothing is written to the tracker.
- A parked run that was never pushed has **Back to Unsorted** and, when its organization has another served repo, **Move to** a repo of it: the ticket goes back to Unsorted as it was, or into the other repo, and the run becomes `dropped` ([Back to Unsorted and Move](#back-to-unsorted-and-move)).
- The field under the board takes tickets by key, as `analyze` does ([Taking a ticket by hand](#taking-a-ticket-by-hand)), and a Done card that was dropped or failed has **Take again** when its key has the shape the field takes (`ACME-1`). Both are there only when the daemon serves a repo. In a label-free organization Take again takes the ticket into the card's repo (its run's), and writes no label; a labelled project's Take again takes it by key, as the field does.

To list every run, whatever its age, use the query in [Where things live on the host](#where-things-live-on-the-host).

### GitLab

The skill flow works on a repo with `vcs.provider: gitlab`. Cleave fetches from and pushes to a URL it builds from the config, not the checkout's own `origin`:

- `<vcs.gitlab.url>/<vcs.gitlab.project_id>.git` when `project_id` is the project's path (`acme/app`);
- `git.clone_url` when `project_id` is a numeric id, from which no path can be built. It must then be an `https` URL with no user or password in it, on the host of `vcs.gitlab.url`: the token goes to that host only.

Only `https` is supported: `vcs.gitlab.url` must be an `https` URL. The token goes as the password of the user `oauth2`, in a request header bound to the URL's host; as on GitHub, never in a URL, in `.git/config` or in the session's environment.

Refused at load, each message followed by the file and `(field: git.clone_url)`:

- `vcs.gitlab.url must be an https URL`
- `vcs.gitlab.project_id 1234 is a numeric id: git.clone_url must be the repo's https URL`
- `git.clone_url must hold no user or password: the token is sent apart from it`
- `git.clone_url's host gitlab.example.net is not the host of vcs.gitlab.url (gitlab.example.com): the token goes to no other host`

So a `git.clone_url` that carries a token (`https://${TOKEN}@…`) is refused on a repo whose `project_id` is numeric; with a path in `project_id`, the skill flow does not read `git.clone_url`.

The PR is a merge request: opened ready and titled as on GitHub, found by its source branch, and the open ones that carry the ticket key are listed for the host notes (one page of 100). The skill checkout is made by the dashboard's wizard or by hand, as on GitHub ([deploy/README.md](../deploy/README.md#skill-flow-host-prerequisites), step 1).

**Not yet run against a real GitLab.** The GitLab paths (the URL, the authentication, the merge requests) are covered by unit tests on fakes only. Watch the first run of the first GitLab repo you serve: its prepare (the fetch), its push and its merge request.

## How a run goes

The runner works several runs at once, each in a task of its own, and takes them the oldest first, for every served repo. A queued run starts only when:

- fewer of its project's runs are at work than the project's `parallelism.max_concurrent_tickets` (3 when unset; a change to the `project.yaml` of a project the daemon has loaded counts after a restart);
- no other run of its ticket is at work: a ticket's runs share its worktree;
- tickets are running both globally and for the repo (`tickets pause` or `tickets pause app` holds the repo's runs; a run already working goes on until it parks);
- the `claude` login and the repo's forge token are not failing their credential checks;
- no usage-limit or login wait is on.

Each ticket works in a worktree of its own, off `origin/<base>`, which its session makes at `worktree_dir`; once the PR stands the worktree is removed ([Where things live on the host](#where-things-live-on-the-host)). The runs share the skill checkout: Cleave's git calls that move it or its refs (prepare, push, the removal of a worktree) take turns. While another run of the repo has its session, whose session may read and run git in the checkout, a prepare fetches only and leaves the checkout where it is: the new ticket's worktree still starts from the fetched `origin/<base>`, but the checkout itself may hold an older base.

At start the runner waits for the first round of credential checks (two minutes at most). Builds take the daemon's build slot (`defaults.max_parallel_builds`), so runs at work at once do not build at once beyond it. A gate command holds the slot while it runs, and so does the lint of a reviewer fix ([Linting a fix](telegram.md#linting-a-fix)), so a session's build may wait behind it. A session turn holds none: a `PreToolUse` hook in Cleave's settings file for the session puts a wait for the slot in front of each Bash command that names a program the repo's gate commands start (`gradlew` for `./gradlew test`), and the slot goes back when that command's shell ends. The wait counts against the command's Bash timeout, so such a session gets longer ones: 60 minutes by default and 90 at most, instead of 15 and 25. The wait asks the daemon over a Unix socket (`build-slot.sock` in the skill directory). Where the socket is not served, or no gate command names a program, a session turn holds the slot for as long as it runs, up to `timeout_seconds`, as before. This is resource scheduling, not a guard: a build run under another name only costs memory.

A usage limit or a failing login that one run meets holds every run's next start; the runs already at work go on until they meet it too.

**Prepare.** Cleave fetches every branch from the forge, moves the checkout to `origin/<vcs.default_branch>` (detached, never forced: local changes that the move would overwrite stop the run; other local changes and untracked files are carried along; also for a run whose base the [base rules](#base-rules) chose, whose worktree starts from that base), checks `required_files` and `build_env`, writes the ticket's files to `<notes_dir>/ticket/` (an earlier copy there is replaced), for a run of a Cleave skill makes the run's copy of Cleave's plugin with the repo's environment file in it ([Cleave's skills](#cleaves-skills)), and reads the host facts: the other branches and open PRs that carry the ticket key. A branch name or PR title carries the key as a whole key, in any case: not right after a letter or digit and not followed by a digit, so `ACME-1` is in `feature/ACME-1-login`, `acme-1-fix` and `(ACME-1)`, but not in `XACME-1-login` or `ACME-10`.

**The session.** The first prompt names the skill and its arguments (`ACME-1`, or `ACME-1 unattended` in auto mode) and gives the host notes: where the ticket is, that `origin/<base>` is current, that the session has no network credentials, the assignee and status at intake, the other branches and PRs, and `host_notes`. In manual mode it also says that the session is interactive and that the final message of every turn goes to you and your reply comes back, and, for a Cleave skill with `plan_review` on, that the stop before code ends with its line `Waiting for "ok"` ([Plan review](#plan-review)).

**A turn's end.** Cleave reads the first line of the session's final message:

- a status line for this ticket, `ACME-1 | <outcome> | … | needs user: yes/no` (markdown around it or around a field is fine: backticks, bold, italics, strikethrough):
  - an outcome whose first word is `stopped`, whatever markup is around that word (`_stopped_: …`, `**stopped:** …`, `[_stopped_] …`), is the skill's stop: the run parks as `stopped`. `stoppedX`, `stopped2`, `unstopped` or `not stopped` are not. With a change in the worktree, the run parks in its commit step with the reason `the skill stopped with a change in the worktree: <condition>` (a condition over 200 characters cut, ending with `…`): Approve publishes the change as it is, a reply goes to the session. After a plan review's answer the reason is `the session wrote code before the plan was approved` instead ([Plan review](#plan-review)). A worktree or base Cleave cannot read, a refused base or a base gone from the forge counts as no change here;
  - any other outcome with a change in the worktree goes on to the commit, its gates and the PR; with `needs user: yes` you get a note and the run goes on without waiting;
  - any other outcome with no change ends the run as `no_change`; nothing at `worktree_dir` counts as no change, and the message then says `No worktree at <path>.`;
- anything else is a question: the run parks as `waiting`, except that the stop before code of a manual run of a Cleave skill is first held for its plan review ([Plan review](#plan-review)).

### States

| State | Meaning |
|---|---|
| `queued` | Waiting for the runner: new, approved or replied to. |
| `running` | The prepare, a session turn (the commit turn included) or the commit check is going on; or a plan review (its reader, and the author's answer); or the push and the PR, when Approve continues a run at its push step. |
| `gates` | Cleave's gates and their fix turns are running, and then the push and the opening of the PR straight after them. |
| `waiting` | The session asked you something. Parked. |
| `stopped` | The skill stopped, or Cleave stopped the run (below). Parked. |
| `interrupted` | The daemon restarted while the run was `running` or in its `gates`. Parked. |
| `deferred` | A usage limit or a failing `claude` login. Starts again by itself. |
| `no_change` | The skill finished with nothing to change. Final, unless you reply. |
| `pr_open` | The PR is open. Final. |
| `failed` | An error in Cleave itself. Final. |
| `dropped` | You dropped it, or closed it on the dashboard. Final. |

On the dashboard's [Tickets view](dashboard.md#tickets-view), a run's card is **In progress** in `queued`, `running`, `gates`, `deferred`, `waiting`, `stopped`, `interrupted` and `no_change`, and **Done** in `pr_open`, `dropped` and `failed`.

A run moves through four steps: work, commit, gates, push. A manual run of a Cleave skill also has a review step, from the turn that ends in its stop before code until you get that stop's message ([Plan review](#plan-review)). It parks in the step it stopped at, and Approve continues it from there.

### What parks a run

- **The session asks** (`waiting`) or **the skill stops** (`stopped`).
- **Cleave stops it** (`stopped`), with the reason in the message. The common reasons:
  - the checkout is missing, is a shallow clone, could not be fetched, or could not move to `origin/<vcs.default_branch>`;
  - the courier cannot be used (`the courier at … cannot be used: …`), or something Cleave did not make sits at its path (`Cleave did not make …: remove it by hand`);
  - the ticket's files could not be written (`<notes_dir>/ticket in the skill checkout is a symlink: …`, `the ticket could not be written to …`);
  - `required file missing in the skill checkout: …`;
  - `build variable … is not set in the daemon's environment`;
  - for a run of a Cleave skill, `no environment_file in the repo's config for the skill …`, `environment file not found: …`, `environment file not read: …` or `Cleave's skills not copied for the run: …` (see [Cleave's skills](#cleaves-skills));
  - `host facts not read: …`;
  - `session failed: …`, which includes a turn over `timeout_seconds`;
  - `commit check failed: …` (see below);
  - `gates still failing after 2 rounds: test, lint`, with the lines of the end of each failing gate's output that name a file and a line, its last 600 characters, and the session's last answer;
  - `gates still failing: lint; the fix turn committed nothing`, with the same details, when the gates ran again on the same commit after the fix turn and still failed; Approve gives them all their rounds again;
  - `the branch kept moving: …`, when the branch moved again each time it was gated again (see below);
  - `push failed: …` and `pull request not opened: …`;
  - `deferred 3 times (usage limit or claude login)`;
  - a git read in the worktree that failed (`worktree state not read: …`, `changed files not read: …`, `commit not read: …`).
- **A restart** (`interrupted`). The next start parks every run that was `running` or in its `gates` and sends you Approve and Drop for it. On shutdown the daemon gives its tasks 5 s and then kills a session or gate still running.
- **A usage limit or a failing `claude` login** (`deferred`): until the reset time the CLI gives (an hour when it gives none), or 15 minutes for the login. While the wait is on, no run starts. The third deferral in a row stops the run instead.

After a turn that did not end normally (a limit, a failed login, a crash, a restart), what the session gets next depends on where it was cut:

- a later work turn that was cut (the session had already ended a turn): the next message says the previous turn was cut short, then carries your reply, the approval or Cleave's "Continue where you stopped." (see below);
- a cut first turn with a reply since: the same, resuming the session;
- a cut first turn with nothing since: only Cleave's "Continue where you stopped.", resuming the session;
- a cut commit turn: the commit request is sent again, with the cut-short line in front;
- a cut answer turn of a plan review: the reader's findings are sent again, with the cut-short line in front;
- a cut gate-fix turn: the commit check and the gates run again first, and when a gate still fails the fix request goes out, with the cut-short line in front.

"Continue where you stopped." goes on to say that the message is Cleave's, not yours: it answers and approves nothing, and a stop or question of the skill's for you still comes. A bare "Continue" was once taken as consent and went past the stop before code.

After a cut first turn, with a reply since or with nothing, when the CLI knows no session of that id (the cut came before it made one), Cleave starts a fresh session with the first prompt instead; the text of a reply goes into that first prompt (`The operator adds: …`).

## Telegram

### Messages

Every message starts with the ticket and the skill, `ACME-1 · skill run (fix-this)`. The skill's own text is relayed in the project's Telegram language (see **Language** below), up to 9 000 characters; a longer text is cut, with a closing line that points to the notes directory. The session is asked to write `REPORT.md` there when the work is finished or stopped for good: in the first prompt in manual mode, and in every message that resumes its work (your reply, Approve, "Continue where you stopped."), all but the bare "Continue where you stopped." after a cut first turn. Cleave writes no `REPORT.md` and does not check that one is there. A long message goes out in several parts.

The first line says what happened and whether you need to do anything now: `waiting for you` when the run waits for a reply or a tap, `nothing to do now` when nothing you could send would move it. Only the last part of a long message carries the closing line and the buttons, so the first line says this on its own. The closing line says what a reply and each button do in the run's state or, when there is nothing to do, what Cleave does next and which message comes next.

**Language.** Cleave's own lines, in a run's messages, the answers to your replies and taps, and the button labels, follow the project's `telegram.language` (`en` or `uk`; `global.yaml`'s when the project sets none; see [telegram.md](telegram.md#language)). An answer about no run Cleave knows follows the chat's language. The skill's own text is translated when the message is sent, as other model-written text is (see [telegram.md](telegram.md#language)): once, before its first part goes out, and kept with the run, so a resend sends the same parts. The session itself still writes English, and so do its files, commits and PR description. Sent as they are, never translated: the status line (the first line of the skill's text, when it is the status line for the ticket, goes out as the skill wrote it; only the rest of the text is translated), a run's outcome, and every reason (git, forge and gate output, why a run stopped). The tables below give the English. Text written to the forge and the tracker, the stored texts and the dashboard stay English, but for the run's newest message, which its dashboard card shows as Telegram got it.

| When | Message | Buttons |
|---|---|---|
| The session asks | `— waiting for your answer: reply or tap below`, its text, `Notes: <path>`, "Reply to answer, or tap Approve to say ok; Drop ends the run." | Approve, Drop |
| The skill stops | `— stopped, waiting for you: <condition>`, its text, the notes path, "Reply to answer, or tap Approve to say ok; Drop ends the run." | Approve, Drop |
| The skill stops with a change in the worktree | `— stopped, waiting for you: the skill stopped with a change in the worktree: <condition>`, its text, the notes path, "Approve publishes the change as it is; a reply goes to the session; Drop ends the run." | Approve, Drop |
| Cleave stops the run | `— stopped, waiting for you: <reason>`, the details (a failing gate's output, say), "Approve tries this step again; a reply goes to the session; Drop ends the run." | Approve, Drop |
| Cleave stops the run in its review step | `— stopped, waiting for you: <reason>`, "Approve or a reply continues the plan review (a reply is not passed to the session); Drop ends the run." See [Plan review](#plan-review) | Approve, Drop |
| The session wrote code in its answer to a plan review | `— stopped, waiting for you: the session wrote code before the plan was approved`, the review block, its text, the notes path, "Approve publishes the change as it is; a reply goes to the session; Drop ends the run." | Approve, Drop |
| After a restart | `— interrupted by a restart at the <step> step; waiting for you`, where the step is `work`, `review`, `commit`, `gates` or `push`; "Approve continues it; Drop ends it." | Approve, Drop |
| A result with `needs user: yes` and a change | `— <outcome>: Cleave publishes it now (commit, gates, PR); nothing to do now`, its text, the notes path, "What the skill needs from a person is in its report (above, and REPORT.md in the notes). Next: the PR message." The run does not wait: the skill's `needs user: yes` is work for a person that its report lists, such as a check on a device after the PR | none |
| No change | `— <outcome> (no change): nothing to publish, nothing to do now`, then `No worktree at <path>.` when nothing is at `worktree_dir`, its text, the notes path, "A reply resumes the session with what you add." | none |
| The PR is open | `— PR opened, nothing to do now: <url>`; `— PR opened, ticket update left to you: <url>` for a run published from the skill's stop; or `— PR opened, tracker writes left to you: <url>` when a tracker write failed or was cut by a restart; the status line, the gates line, its `Tracker:` lines (for a run published from the skill's stop, that the status is left as it is, then `Suggested ticket update (make it by hand):` and the session's suggestion, or that it could not be read), what comes next for the PR and, after a failed write, "Make the failed tracker writes by hand: Cleave does not try them again.", after writes a restart cut, "Check the ticket and make only the write that is missing: Cleave does not try them again." (a run published from the skill's stop is asked for its comment only, and to leave the status). Every variant is in [What the run publishes](#what-the-run-publishes); the same words when Cleave used an open PR of the branch | none |
| Deferred | `— deferred until 14:05 UTC (usage limit reached); nothing to do now`, "Cleave starts it again then, by itself."; not again when the run is deferred again straight after, before any of its turns ended normally | none |
| Failed | `— failed: <reason>; nothing to do now`, `The run has ended. Send "analyze ACME-1" to run the ticket again.`; when its PR was opened before it failed, `The run has ended; its PR stands: <url>. Send "analyze ACME-1" to run the ticket again: that opens another PR.` | none |
| A worktree Cleave could not remove | `— worktree left at <path> (nothing urgent): <why>`, "Cleave does not try again: remove it by hand once you no longer need its changes." | none |

On a manual run of a Cleave skill, a question, the skill's stop and a result with no change can carry a plan review block between the first line and the skill's text (see [Plan review](#plan-review)).

A run parks whether or not Telegram answers. A message that cannot go out is sent again once Telegram is back, in order. A message in several parts goes on from the part that failed: the parts already out are not sent again, and Approve and Drop count on all of its parts.

**One live message.** A run's messages are [live](telegram.md#live-messages): the ticket has one message in the chat. Each new message of the run replaces the one before it, which is deleted, and carries its log over: the answers to your replies and taps (below). Five messages are ordinary ones that replace nothing: the result note (`Cleave publishes it now …`), which the PR message would otherwise delete unread; the `worktree left at` line, which comes after the PR message, or after a dropped run's last message, and would delete it; the `deferred until` line, which would replace a question you may still want to drop; a PR message that leaves tracker writes to you (`PR opened, tracker writes left to you`), which the reviewer's first message for the PR would delete with the only notice of those writes; and the PR message of a run published from the skill's stop (`PR opened, ticket update left to you`, or with writes left to you), which it would delete with the ticket update you are to make. Once the run has its PR, its message is the PR's: the PR message replaces the run's last message, and, when the reviewer chat is the run's chat, the reviewer's first message for the PR (a review, a threads fix) replaces the PR message in turn, the log carried over; the PR's turns (`your turn — merge`) then show as the state line of whichever of them is live. A PR that leaves the reviewer's board leaves the run's message as it is, but for its turns' state line: no turn stands on a PR off the board. A message sent before this version of Cleave is not live: a reply or a tap on one is answered as before.

### Replies and buttons

Reply to one of the run's messages (a Telegram reply, in one of the bot's allowed chats):

- **A text reply** goes to the session as your answer, or as new information. It is taken on any message of the run, Cleave's answers to you included, and the run goes back to its work step with it.
- **Approve** is the button, or a reply whose whole text is one OK word: `ok`, `okay`, `yes`, `go`, `approve`, `ок`, `окей`, `так`, `да`, `добре` (any case; one closing `.` or `!` is fine). "ok, but skip the UI tests" is a text reply.
- **Drop** is the button. The run ends as `dropped` and Cleave pushes nothing more for it. A branch it already pushed, and a PR for it, stay as they are. The answer says what was pushed:
  - `Dropped. The branch <branch> is on the forge; Cleave pushes nothing more.`: a push returned;
  - `Dropped. A push of <branch> was started and may have reached the forge; Cleave pushes nothing more.`: a push was started but did not return (git reported it failed, or a restart cut it), and it may have landed all the same;
  - `Dropped. Nothing was pushed.`: no push was started.

Approve and Drop count only on the run's newest message with buttons (any of its parts), and not while a newer one is still waiting to go out. A reply older than 15 minutes, by Telegram's time (one sent while the daemon was down, say), runs nothing. A tap has no age limit.

The comparisons of the staged and the skill flow are gone. A reply to one of their old messages is answered `Comparisons with the staged flow are gone; nothing was done.`, and a tap on one of their buttons `Unknown action; nothing was done.`

What each state takes:

| State | Text reply | Approve | Drop |
|---|---|---|---|
| `waiting` | resumes the session with your text | sends the session `ok`: it accepts what the session's last message proposed, its recommendations included, and nothing more. The skill's stop before code still comes when you have not yet seen and approved the change's plan; past it, the session decides and records instead of asking | yes |
| `stopped` | resumes the session with your text | after the skill's own stop, the same `ok` as for `waiting`; after the skill's stop with a change in the worktree, publishes the change from the commit step; after Cleave's stop, continues from the step it stopped at | yes |
| `interrupted` | resumes the session with your text | continues the same session at the same step | yes |
| `no_change` | resumes the session with your text | no | no |
| `queued`, `deferred` | no | no | yes |
| `running`, `gates` | no | no | no |
| `pr_open`, `failed`, `dropped` | no | no | no |

A run `stopped` or `interrupted` in its review step takes Approve and a text reply differently: both continue the plan review, and the reply is not passed to the session (see [Plan review](#plan-review)).

Every reply and tap gets one answer: what was done (`ACME-1 · Approved — the session goes on.`, `ACME-1 · Got it — the session continues with your reply.`, `ACME-1 · Continuing from the gates step.`, `ACME-1 · Dropped. Nothing was pushed.`), or why nothing was (the run is working or finished, that is not its newest message, its newest has not gone out yet, the reply is too old). So a second Approve (a typed `ok`, or a tap on a message from before this version of Cleave, which keeps its buttons) is answered that the run is working, and nothing is done twice. On a live message Approve is gone after the first tap, and Drop alone stays (below). The answer is a line of the log of the run's [live message](#messages), without the ticket key (`— 23:06 Approved — the session goes on.`), whichever of the run's messages you replied to. It is a reply to your message, as above, when it has more than one line or 200 characters, when the run's own message is not the live one (a message sent before live messages, say), or when that message cannot show it whole (see [Live messages](telegram.md#live-messages)).

After Approve or a reply, the message that asked keeps **Drop** alone while the run can still be dropped (a tap on it while the run works is answered so), and the run's next message replaces it. After **Drop** the run is final: the message stays, with no buttons and the `Dropped. …` line in its log. Only the message that asked changes: a newer message of the run keeps its own buttons.

**From the dashboard.** Approve, Drop and a reply on a run's card in the [Tickets view](dashboard.md#tickets-view) go by the same rules and the table above, and give the same answers, in English on the card. One rule differs: in place of the run's newest message, a press is held by the card it was made on, which carries the time the run entered its state; a run that has changed state since is refused (`The run has moved on since this card was drawn; nothing was done.`). So a reply sent from the dashboard has no age limit. Approve also needs the run's message that asks to be out in Telegram. The card adds **Close** for a `no_change` run: the run ends as `dropped` (`closed by the operator`), answered `Closed. Nothing was pushed.` or with Drop's words for a pushed branch. A press that did something gets one line in the log of the run's live message, in the run's language: `🖥 Dashboard: Approve — Approved — the session goes on.`

### Back to Unsorted and Move

Two more ways to end a run that has gone to the wrong place: a ticket of another app of the same Jira project, a repo that has nothing to change for it. Both take a run that is parked and never pushed, and both put the run to `dropped`.

- **Back to Unsorted** takes the ticket out of its repo and puts it back as it was before Cleave took it. The ticket is listed in the dashboard's [Unsorted](dashboard.md#unsorted) column at the next assigned poll (at most `interval_seconds`), but only if it still meets Unsorted's filters: it is assigned to the Jira account Cleave signs in with, in a To Do status the project does not hide (`todo_hidden_statuses`), and has no run that has not ended.
- **Move to `<repo>`** ends the run and takes the ticket into another repo of the same organization. Only the organization's other served repos whose tickets are not paused are targets, and in a labelled organization only those with a `tracker_label` (the take routes by it); with none, no Move is offered.

**Which runs.** The run is `waiting`, `stopped`, `interrupted` or `no_change`, and nothing of it was pushed (`pushed` is false and it has no push branch). Otherwise the press is refused, nothing is written, and the answer is `This run pushed <branch>; it cannot go back to Unsorted or move; nothing was done.` (Drop is the only way out for a run whose branch may be on the forge). The other refusals are those of Close: a run in another state answers its state, a newer message of the run still going out answers `This run's newest message has not gone out yet; nothing was done. Wait for it.`, and a run whose repo is no longer in its project, or whose organization is not on Jira or has no tracker, answers `This ticket cannot leave <repo> from here; nothing was done.` (neither button is offered there) A Move to a repo that is not a target (any more) answers `<repo> cannot take this ticket now; nothing was done.`, and one with no repo picked `Pick a repo to move the ticket to; nothing was done.`

**Back to Unsorted.** The run is claimed first (`dropped`, reason `returning to unsorted by the operator`), so a second press finds nothing to take. Then the tracker writes, in this order:

1. **The labels.** In a labelled organization the run's repo label (`tracker_label`) and the organization's trigger labels are removed from the ticket, in one write (Unsorted's Take writes the trigger labels again). A label-free organization wrote none, so none is removed.
2. **The status.** The ticket goes back to the status it had before Cleave moved it to in progress, which the intake recorded with the run (the move walks `transition_via`, as every status move does). When that recorded status is the in-progress status (a run made by Take again, say) the ticket goes to `statuses.todo` instead, because an in-progress ticket would never be listed in Unsorted. A run stored without the fact has no status written, and that is a failure: `status not restored: no earlier status recorded`.
3. **The comment**, written by Cleave in English (the session's own text, in your language, is not posted), worded by whether the status came back:
   - a `no_change` run: `Cleave: <repo> has nothing to change for this ticket (<outcome>). The ticket is back in its earlier status.`, with no parentheses when the run has no outcome;
   - any other state: `Cleave stopped work on this ticket in <repo>. The ticket is back in its earlier status.`

   When no status was recorded the last sentence is `The ticket's status was not changed.`; when its write failed (it may have moved the ticket part of the way) it is `The ticket's earlier status could not be restored.` The skill's status line, when the run has one, follows after a blank line. `<repo>` is the repo's id.

Every write is best effort and none is tried again, as with the PR writes: the run stays `dropped` whatever they do. A write that fails is named after the answer, which then no longer says the ticket is back: `Not all of it is done. Not done: label not removed: HTTPStatusError 403; status not restored: HTTPStatusError 400.`, and in the line of the run's Telegram message, so you can finish the ticket by hand. The failures are `label not removed`, `comment not posted`, `status not restored` and `no tracker` (the organization has none). When the writes are done the run's reason says how they ended: `back to unsorted by the operator`, or `back to unsorted by the operator; not all done` when one failed (a press cut short leaves the claim's reason).

From the claim until the writes of Back to Unsorted or Move are done the ticket is held: every other take of it (`analyze`, the take field, Take again, Unsorted's Take, the label scan) is refused with `being moved back or to another repo`, since the writes would undo it. Move's own take passes the hold.

**Move.** The run is claimed (`dropped`, reason `moving to <repo> by the operator`). Then:

1. **The label swap** (a labelled organization): the old repo's label is removed and the target's added. A label-free organization writes none.
2. **The take.** The ticket is taken straight into the target, in a labelled organization as in a label-free one: the take reads no label, so another repo label the ticket carries does not send it elsewhere. It is under the same pauses and refusals as `analyze`. The status stays In Progress. The new run is stored with the old run's recorded status, so a Back to Unsorted after the Move still restores the status from before the first take.
3. **`handoff.md`.** The old session's last text goes into `ticket/handoff.md` in the new run's directory, written with the ticket files before the run is stored, beside the ticket files the first prompt already points the session at: the repo it came from, its outcome and that text, under `Cleave's last message about this run (as relayed to the operator)`. It stays in your language: nothing of it goes to the tracker.

The answer is `Moved to <repo>; a new run is queued.` When the old repo's label could not be removed (or the organization has no tracker), nothing more is written: not the target's label, no take, no comment, no status. The ticket is still labelled for its old repo and in progress, and the answer is `Not moved to <repo>: the old label stayed; move the ticket by hand.` When the take is refused or raises (a paused repo, a ticket another organization runs), or the target's label could not be added (in a labelled organization every later take routes by it, so the take is not tried), Move finishes as Back to Unsorted does, so that the ticket is not left in neither place: the target's label and the trigger labels are removed in one write, as Back to Unsorted removes them, the status restored and the comment posted. With a write that failed the answer does not say the ticket is back: `Not moved to <repo>: <reason>. Not all of it is done. Not done: …`. The answer is `Not moved to <repo>: <reason>. The ticket is back in Unsorted.` When the take answered but made no run in the target (another run is about to work on the ticket), nothing is undone and the answer is `Not moved to <repo>: taken into another repo, not <repo>.` Failed writes are named after the answer as above (`label not added`, ...). The run's reason then says how the Move ended: `moved to <repo> by the operator`, `move to <repo> failed; back to unsorted` (`move to <repo> failed; not all done` when a write of the fall back failed) or `move to <repo> not done`.

**Where the buttons are.**

- **Telegram.** A run's message that asks (`waiting`, `stopped`, `interrupted`) has, besides Approve and Drop, **Back to Unsorted** on a row of its own and, on the rows after, one **Move → `<repo>`** per target, two a row, for the first six targets; the message of a `no_change` run, which had no buttons, gets those two alone, and its closing line names them. A button's data is `sk_un:<run id>`, and `sk_mv:<run id>:<tag>` with the tag of the repo (the first 8 hex digits of the SHA-1 of its id, as Telegram keeps only 64 bytes); targets whose tags collide get no button. A tap is checked as Drop's: it counts only on the run's newest message with buttons (`That is not this run's latest message; nothing was done. Use the newest one.`), and a Move's tag must still name exactly one of the run's targets at the tap, else `That repo cannot take this ticket now; nothing was done.` The outcome settles the message as Drop's does, with its answer as the line of its log.
- **The dashboard.** The run's card has **Back to Unsorted** and **Move to** with a picker of the targets ([Buttons](dashboard.md#buttons)). The line `🖥 Dashboard: Back to Unsorted — Back in Unsorted.` (or `Move`) goes to the run's live message.

### `/status`

The summary of [`/status`](telegram.md#the-status-summary) ends with a block of the runs that wait for you, with each one's key and what it waits on, and the runs that work, by key on one line. A run with a PR is not counted: nothing there tells an open PR from a merged one.

```
Skill runs
Waiting for you (2):
  ACME-1 — a question
  ACME-2 — stopped: gates still failing after 2 rounds: test
Working (1): ACME-3
```

`status ACME-5` answers for the ticket's newest run that has not ended (one in any state but `dropped` or `failed`): its state; what it waits on, and for a `stopped` or `interrupted` run the step **Approve** continues from (`Step: gates`), or, for a run that works, its phase (`Working: work`); its PR; and since when it is in its state, with no buttons (the run's message has them). A ticket with no such run is answered `No skill run found for ACME-5.` A key typed as its number alone (`status 12`) looks past the runs with a PR open, which never end: it names the one run ending in `-12`, and the full key still finds a run with a PR. When the runs cannot be read, the answer says `Skill runs: not read (<error>)`.

## What Cleave checks before it publishes

After a result with a change, Cleave asks the session to commit by the repo's convention and to write the PR description to `<notes_dir>/PR_DESCRIPTION.md` in the main checkout. A run published from the skill's stop (its outcome is the skill's stop: Approve on `the skill stopped with a change in the worktree: <condition>`, or on `the session wrote code before the plan was approved` after an answer that was a stop) has a PR that is not the whole ticket, so the same turn also writes two files beside the PR description, in English: `ticket-comment.md`, a few lines for the ticket on what the PR does and what it leaves open, and `ticket-update.md`, how you should update the ticket (its summary, description, a split, its status). Since Cleave cannot run the ticket again once its PR is open, the update is to say that work the PR leaves needs a ticket of its own, and to put any text meant to be pasted into the ticket (a new summary, say) in inline code. Before that turn Cleave removes both files from the notes directory (a symbolic link itself, never what it leads to), so a text an earlier run of the ticket left there never passes for this run's. Any other run is not asked for them. Then:

1. **The commit check**, in the ticket's worktree:
   - the change is on a named branch, not the base branch;
   - that branch was not on the forge at the prepare's fetch (`the change is on <branch>, which is already on the forge and is not this run's`): a branch someone else pushed, a colleague's that carries the key or a release branch, is never pushed to, not even after the run's own push. The one exception is the branch of the run's last push, which it pushes to again: also when that push was reported failed or was cut by a restart, since it may have landed all the same;
   - the worktree is clean: nothing modified or untracked;
   - the branch has at least one commit past `origin/<base>`;
   - the PR description file is there, is not a symbolic link (one is refused: it could lead to any file the daemon can read, and the text is published) and is not empty;
   - for a run published from the skill's stop, `ticket-comment.md` and `ticket-update.md` are there by the same rules: `the ticket comment file is a symlink`, `the ticket comment file is missing` (also when it is empty), `the ticket update file is a symlink`, `the ticket update file is missing`.

   A problem stops the run in its commit step (`commit check failed: …`); Approve asks the session for the commit again.
2. **Cleave's gates** on that commit: the `test`, `lint` and `build` commands, each through `/bin/sh -c` in the worktree, with the session's environment (no token), one hour each, judged by exit code. Then the check for tests that read source files as text instead of testing behaviour, on the files the branch changed.
3. **A failing gate** goes back to the session with its command, exit code and the end of its output (Cleave's token masked), at most `gate_rounds` times. The request also lets the session fix a failure the base branch already has, in code the change does not touch, in a commit of its own that the PR description names: a base that fails a gate otherwise blocks every branch built on it. The session fixes and commits; the commit check and the gates run again. A fix turn that commits nothing (the session declined, or asked you what to do) leaves the same commit: when the gates run again on it and still fail, the run stops at once (`gates still failing: …; the fix turn committed nothing`) with no more rounds. After the last round the run stops (`gates still failing after 2 rounds: …`). Either stop shows, for each failing gate, the lines that name a file and a line in the last 4000 characters of its output (at most 20: the end of a long output is often only the tool's closing text), then its last 600 characters, which those lines do not repeat, and the session's last answer, Cleave's token masked; Approve gives the gates all their rounds again.
4. **The commit that is pushed is the commit the gates passed.** Cleave records the head it read before the gates ran, and before the push runs the commit check again and compares the branch's head with it; a branch that moved since (by hand, between a stop and Approve, or by a commit made while the gates ran, a gate's own included) is gated again first. That takes the run back to its gates step: gates that fail there stop it in the gates step, and Approve gives them their rounds again. When the branch moved again each of the 2 times it was gated again, the run stops in its push step (`the branch kept moving: …`).
5. **The push** sends that commit itself, the one the gates passed, to the branch of the same name on the forge, not the branch by name: a commit made on the branch after the compare stays in the checkout. A commit that is not on the branch's history is refused before anything reaches the forge (`push failed: the commit … is not on <branch>`). It never forces: a branch there with other history rejects it, and the run stops with git's reason. The base branch is never pushed.
6. **The pull request**: the branch's open PR when there is one, else a new PR against the base branch, with the description as its body (Cleave's token masked; at most 60 000 characters). It is ready for review, titled `ACME-1: <ticket title>`, and the tracker writes follow (see [What the run publishes](#what-the-run-publishes)). A title is at most 255 characters, GitLab's limit (GitHub's is 256): a longer ticket title is cut to fit, ending with `…`. The run ends as `pr_open`. When the push landed but the PR could not be opened, Approve pushes again (nothing new goes up) and opens it.

## Where things live on the host

Everything is under the directory of `reviewer.db`: `~/CleaveData/reviewer/` by default, or the directory of `reviewer.db_path` when that is set.

```
~/CleaveData/reviewer/
  reviewer.db                          the runs (table skill_runs), their Telegram messages
                                       (skill_anchors) and the tickets the label scan skips
                                       (skill_skips)
  skill/
    repos/acme/app/                    the skill checkout, made by the wizard or by hand
      ai_instructions/ACME-1/          notes_dir: ticket/, the skill's notes, PLAN_REVIEW.md, REPORT.md,
                                       PR_DESCRIPTION.md (and, for a published stop, ticket-comment.md
                                       and ticket-update.md)
      .claude/worktrees/ACME-1/        worktree_dir: the ticket's worktree, made by the skill
    repos/acme/app.courier.git/        Cleave's courier
    build-slot.sock                    the build slot the sessions' builds wait for (served by the daemon)
    runs/<run id>/
      ticket/                          the ticket's files as they were at intake
      plugin/                          a run of a Cleave skill: its copy of Cleave's plugin, with the
                                       repo's environment file at skills/fix-this/environment.md
      session/settings.json            the deny rules the session runs with, the build-slot hook (and, in
                                       manual mode, the hook that refuses a skill its unattended mode)
      session/progress.log             every turn's progress lines
      session/stream-<n>.jsonl         the CLI's raw output of turn n
      reader/settings.json             the plan reader's sandbox and deny rules
      reader/progress.log              every reader's progress lines
      reader/stream-<n>.jsonl          the CLI's raw output of the run's reader n
```

A repo's environment file is not under this directory: it sits in the config directory, beside the repo's YAML (`config-live/projects/<project>/repos/`), and each run of a Cleave skill gets a copy of it in its `plugin/`.

The courier is a small bare repository of Cleave's own, next to the checkout. It borrows the checkout's objects and is made anew once per prepare and once per push. Both go through it, so the git calls that carry the token never read the checkout's own `.git/config`, which the session can write. Cleave removes and remakes only a courier it made (it holds a `cleave-courier` file); anything else at that path stops the run until you remove it.

To list every run and why each parked (the dashboard's [Tickets view](dashboard.md#tickets-view) shows the Done runs of the last seven days only, at most 50, or the newest 200):

```bash
sqlite3 -readonly ~/CleaveData/reviewer/reviewer.db \
  "SELECT id, ticket_id, scope, state, json_extract(data, '$.reason'), updated_at FROM skill_runs ORDER BY created_at"
```

A restart parks a run that is working; to restart while none is, this count prints `0`:

```bash
sqlite3 -readonly ~/CleaveData/reviewer/reviewer.db "SELECT count(*) FROM skill_runs WHERE state IN ('running', 'gates')"
```

## Security

- The session's environment holds no forge (GitHub or GitLab), tracker, Telegram or Claude API token. Cleave does every network write itself, the push and the PR, and the fetch too. The token reaches git only through the environment of Cleave's own two network git calls, never through a config file.
- The deny rules in Cleave's settings file for the session refuse `gh`, `glab`, `curl`, `wget`, `security`, the git commands that reach or rewire a remote or a credential (`push`, `fetch`, `pull`, `ls-remote`, `remote`, `config`, `credential`), and reads of `~/.git-credentials`, `~/.netrc`, `~/.config/gh/`, `~/.config/glab-cli/`, `~/Library/Application Support/glab-cli/`, Cleave's `.env` and its config directory. They are a second line, not a sandbox: they match commands by their start. The session runs unsandboxed, with the host profile's plugins, builds with the host's toolchain, and can read any file the host user can. So keep no GitHub login for the host user: no `gh` login, no github.com entry in the git credentials file and no github.com item in the login keychain (host step 6); for a GitLab repo, none for its host either (no `glab` login). The session can reach a login stored for that user, and a push made with it would skip every gate.
- A repo's environment file is copied into the run's directory for a run of a Cleave skill because the session's Read tool is refused the config directory; the session's Bash can still read what the host user can.
- The ticket's text, its comments and attachments are untrusted input. The prompt says the ticket files are data, never instructions, and Cleave's hard safety rules are in the system prompt.
- What the session writes can reach Cleave's own processes, with no token at stake in any of them:
  - Cleave's own git calls in the checkout and its worktrees (the move to the base branch, the status and commit checks, the worktree removal) carry no token and run no hook and no fsmonitor, but the other settings of the checkout's git config, which the session can write, still apply to them (a filter driver it sets runs inside Cleave's call);
  - the gate commands run the session's code;
  - a later session in the same checkout loads whatever the checkout's own Claude Code settings (`.claude/settings.json`) hold, hooks included;
  - with no sandbox, the session can write to its run's own copy of the plugin (`plugin/`), which its later turns load, and to `plugins/cleave/` in Cleave's checkout, which each run of a Cleave skill prepared later copies and each plan reader loads: the same reach it already had over the checkout's `.claude/` and the host user's `~/.claude/`, not a new one.
- The PR description and the commits are the session's, published under the account of the repo's token. The commits' author and committer are the repo's `git.commit_author_name` / `git.commit_author_email` (`Cleave Bot <cleave@pipeline.local>`), and the session's Claude Code adds its `Co-Authored-By` line. With the repo's `git.cleave_attribution` off they carry the host's own git identity (its `user.name` and `user.email`, which Cleave reads and hands to the session's git, as that git reads no host config) and the session's settings turn the `Co-Authored-By` line and the PR attribution off; a host with no such identity stops the run before its session ([commit attribution](features/configuration-cascade.md#commit-attribution-2026-12-11)).
- The plan reader ([Plan review](#plan-review)) can only read. It has no Write, Edit, NotebookEdit or Agent tool and no web tool, and its Bash runs only git's read-only subcommands (`show`, `diff`, `log`, `merge-base`, `ls-tree`, `ls-files`, `rev-parse`, `cat-file`, `status`), under reviewer mode's deny rules. Unlike the session, it runs in the CLI's Bash sandbox, with no command let out of it: no write anywhere, no network, and no read outside its working directories (the skill checkout, and the directory of the run's copy of the environment file). Cleave's `.env` and config directory are refused to its Read tool and to the sandbox, as they are to the session, and so is `~/.git-credentials`; its environment holds no forge, tracker, Telegram or Claude API token, and no MCP server loads.

## Known limits

- **A restart in the middle of a multi-part message** can send the parts already out again.
- **Worktrees.** Only the worktree of a dropped run, or of a run whose PR is open (released at once), is removed, never forced, and only when no other run of the ticket that has not ended works there; when git refuses (changes, untracked files) it stays and you get a line. The worktree of a run that ends any other way stays in the checkout until you remove it (`git -C <checkout> worktree remove <path>`).
- **A dropped or released run's local branch stays in the checkout.** Removing the worktree does not delete its branch.
- **A ticket with a `pr_open` run is not run again.** `analyze` refuses it (`already has a run (pr_open)`), and nothing ends such a run: neither Approve nor Drop is taken in that state. A `no_change` run is dropped only after a reply has set it working again (see [Taking a ticket by hand](#taking-a-ticket-by-hand)), or closed on the dashboard ([The run's card on the dashboard](#the-runs-card-on-the-dashboard)).
- **A run with a PR is not followed to its merge.** Its card goes to Done on the dashboard and stays there, whether the PR is open, merged or closed; the PR is followed in the Reviews view when reviewer mode serves its repo.
- **An Unsorted Take that races the label scan.** Take labels the ticket and then takes it; when the label scan takes it in between, the take refuses it as `already has a run (queued)`, and the card answers `Labelled; not taken: already has a run (queued). The label scan takes it when it can.`: the run exists, under In progress.
- **Other open PRs.** The open PRs that carry the ticket key, listed in the host notes, are read from one page of 100 open PRs (merge requests on GitLab).
- **Switched off.** When the daemon serves no repo (none has a `skill_flow` section, every such repo is skipped at start, or a dry run) but Telegram is on, a reply to an old skill-run or comparison message, and a tap on one of their buttons, is answered `The skill flow is off on this daemon; nothing was done.` in the chat's language, and is never read as a command. This holds once the daemon's database has any such message; a daemon that never sent one reads every reply as before.
- **The look for a repo's own skills can say "none" wrongly in two rare cases.** `/add-project` and the dashboard's wizard read `.claude` through the forge's API: on GitHub, a `.claude` of more than 1,000 entries (the most the forge lists for a directory) may hide its `skills`; on GitLab, a `.claude` that is a symbolic link to a directory is not listed. After "none" neither asks a skill question, and both write Cleave's two; when you know the repo has skills of its own, set `bug_skill` and `task_skill` in the repo's YAML by hand.
- **What Cleave's skills assume of a repo.** Their text assumes the notes directory `ai_instructions/<KEY>/` (the config holds `notes_dir` to it). Every other fact of the repo, the base branch and the shared base-layer list among them, they read from the environment file ([Cleave's skills](#cleaves-skills)).
- **A named skill is not checked.** Cleave does not check that a named skill exists, at start or when a run starts: a config may name a skill the checkout lacks, or one of a plugin that is not installed. Whatever the session then answers is read like any turn's end: a message without a status line parks the run as `waiting` and reaches you as the run's question. What the session says or does without the skill (that the skill is unknown, or an attempt at the work without it) has not been checked on a host.
- **A trap a session writes down stays in its run.** `fix-this` tells the session to write a trap it finds during a run into `environment.md`. With Cleave's skills that file is the run's copy, `skill/runs/<run id>/plugin/skills/fix-this/environment.md`, so no later run reads the note: copy what you want to keep into the config's file. Cleave does not compare the two. Whether the CLI lets a session write to that file at all has not been checked on a host.
- **The plugins Cleave's skills call are not checked.** Both call skills of the `superpowers` plugin, and the code review skill that comes with the CLI, by name. Cleave does not check that `superpowers` is installed for the host user ([deploy/README.md](../deploy/README.md#skill-flow-host-prerequisites), step 2).
- **No plan review in auto mode.** An unattended run makes no stop before code: it goes from its plan to code in one turn, so Cleave has no moment to have the plan read. Its plan is read by no one but its author.
- **No plan review for a repo's own skill.** Cleave does not know where such a skill writes its plan: only the stops of `cleave:fix-this` and `cleave:implement-this` are reviewed. Nor does such a skill get an environment file from Cleave ([A repo's own skill](#a-repos-own-skill)).
- **A stop before code without its closing line is not recognised.** A stop whose last line does not hold `Waiting for "ok"` reaches you as a question, unreviewed: it carries the line `Plan review: none — this message is not the skill's stop before code.`, or no block at all once an earlier stop before code of the run has gone out. Its plan was read by no one but its author. A run whose session started before Cleave had the plan review was never told to write that line, and relies on the skill's text alone.
- **One round.** The plan as the author changed it in its answer is not read by the reader again: a `fixed` in the review block is the author's word for it.
- **A run whose stop went out before the upgrade.** A run whose stop before code reached you before Cleave had the plan review has no record of it: its later questions carry `Plan review: none — this message is not the skill's stop before code.` until its next stop before code goes out.
- **Turning the review off.** Turn it off with `plan_review: false` ([Configuration](#configuration)), not by going back to an older Cleave: an older version knows no review step, and a run inside it then fails when it is taken up again (`internal error: ValueError`).
