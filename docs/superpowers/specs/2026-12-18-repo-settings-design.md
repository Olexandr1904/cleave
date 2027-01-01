# Repo settings in the dashboard — design

Status: approach chosen by the operator on 2026-12-18 ("A: an editor for every key"). The operator delegated the
remaining questions to the builder ("the executor decides questions itself"); every such decision below is marked
**call**, with its reason and what it costs if it is wrong.

## 1. Intent

The operator turns features on and tunes them by editing a repo's YAML file in `config-live/projects/<org>/repos/`
on the host. That is slow and error-prone: one bad key stops the daemon at its next start. The ask is a **Settings
tab for each repo in the dashboard**, in which every key a repo YAML can hold is visible and editable, so reviewer
mode (the trigger for this work) and every other repo setting can be changed without opening the file.

Success: the operator opens a repo in the dashboard, opens Settings, turns reviewer mode on (with its process doc
created from the template), adjusts a command, previews the change, saves, restarts the daemon from the same page,
and the repo runs with the new settings — without touching a file on the host.

## 2. Goals, non-goals, anti-goals

Goals
- G1. Every key of a repo YAML (`RepoConfig` in `config/schemas.py`, all sections) is shown and editable.
- G2. A save never leaves a config the daemon cannot load: the change is validated by the daemon's own loader
  before the live file is replaced.
- G3. **Strict:** every line outside the changed keys stays byte-identical — comments (including the comments that
  follow a removed key), key order, indentation, quoting and flow/block style.
- G4. Secrets stay in `.env`: the page shows and writes only `${VAR}` references, never a value.
- G5. The companion files beside the repo YAML (`<repo>.review.md`, `<repo>.address.md`, `<repo>.environment.md`)
  can be created (from a template) and edited from the same page, since reviewer mode and the skill flow cannot
  be turned on without them.
- G6. The page says plainly when a saved change takes effect: a YAML change after a daemon restart (offered on the
  page); an edit of a companion file the daemon already uses at the next job, with no restart (§5.9).

Non-goals
- Project-level (`project.yaml`) and global (`global.yaml`) settings. The existing Settings view keeps its few
  global keys; a project/global editor is a later step.
- Editing `.env` values (secrets). Only the `${VAR}` reference is edited here.
- Hot reload. A restart applies changes, as today.
- Creating or deleting repos (the wizard and `/remove-project` do that), and listing disabled repos.

Anti-goals (a failure even if it works)
- A save that corrupts or reformats the operator's YAML (lost comments, reordered keys, changed quoting elsewhere).
- A save that makes the next daemon start fail.
- A secret value reaching the browser, a log line or an error message.
- A host command changed silently: a change to anything that runs on the host or decides where credentials go
  must be seen and confirmed.

## 3. Facts the design rests on (recon, `.superpowers/sdd/repo-settings-recon.md`)

- The schema is plain `@dataclass`es (not pydantic); `Cls(**section)` rejects unknown keys; types are checked only
  where the loader has a hand-written check. `reviewer.*` is fully validated only when `reviewer.enabled` is true.
- Config is read once at start (`main.py`); `Projects.rescan()` never replaces a loaded project. `POST
  /api/daemon/restart` exists (it runs `check-config`, refuses while work is live or unsupervised) and
  `GET /api/daemon/started` gives the start time.
- The loader is all-or-nothing: one bad file aborts the whole load. The wizard validates by copying the config dir to
  a staging dir and running `python -m integrations.config.setup_cli check-config --config <dir> --env-file <env>`
  as a subprocess (`orchestrator/setup/write.py: check_config`); its JSON result carries `error`, `field`, `file`.
- The only editor of an existing YAML (`dashboard/telegram_language.py: set_yaml_value`) is a one-scalar regex line
  edit. No round-trip YAML library is installed (only `pyyaml==6.0.2`).
- Secrets are `${VAR}` references resolved at load; `RepoConfig.env_refs` maps dotted path → variable name.
- The dashboard has no login; access is limited by an IP allow list (localhost + Tailscale) and a Host check, and
  every write refuses cross-site requests (`Origin`/`Sec-Fetch-Site`; `_cross_site` also demands JSON).
- There is no repo page: a repo node shows the Tickets or Reviews view (`TABS` in `tree-view.js`, `VIEWS` in
  `routes.js`, `routeFromHash`/`loadView` in `app.js`); `tabsHtml` reads a count for every tab.
- Some keys are obsolete (`config/obsolete.py: OBSOLETE`); `tracker` and `telegram` in a repo YAML are ignored (the
  project's are used).
- Some keys load but no runtime code reads them (builder check, 2026-12-18): `helpers.*`, `ci.*`,
  `architecture.protected_files`, `git.depth`, `vcs.*.branch_prefix`, the repo-level `parallelism` (the project's is
  used: `skillflow/scan.py:78`, `main.py:1151`) and the repo-level `defaults` (which, when set, replaces the project's
  as a whole, `config_loader.py:1229`).
- Companion files are read at every job, not at start: `doc_path`/`address_doc_path` at each review's Prepare
  (`orchestrator/reviewer/prepare.py:301-304`), `environment_path` at each skill run
  (`orchestrator/skillflow/runner.py:445-455`; `docs/skill-flow.md:78`). `check-config` does not read the review
  document, so a missing `Prepare`/`Re-check` heading passes the check and fails the next review
  (`prepare.py:280`).
- A round-trip YAML library is not byte-faithful (builder check with `ruamel.yaml` 0.19.1 on the example repo
  YAML): a no-op load/dump re-flows flow lists and re-indents block lists, and removing a key drops the comment lines
  after it. A `yaml.safe_load` comparison cannot see either.

## 4. Approaches

- **A. An editor for every key (chosen by the operator).** A form generated from the schema covers all sections;
  complex structures get a YAML-snippet editor. Most work; host commands become editable from the browser, which
  this design guards (§5.8).
- B. A form for the keys changed often (reviewer on/off, base branch, thresholds, skill-flow switches), commands and
  complex keys read-only. Less work and less risk, but leaves YAML editing for the rest.
- C. A raw YAML text editor with validation before save. Cheapest and complete, but it is still YAML editing, which
  is what the operator wants to stop doing.

## 5. Design

### 5.1 Where it lives

- A third tab, **Settings**, beside Tickets and Reviews, shown on **repo nodes only** (not on an organization or
  All). View name `config`, hash `#/config/<org>/<repo>` (the router accepts `[a-z]+` view names; `settings` is taken
  by the global Settings view). The tab has no count.
- Server: a new module `dashboard/repo_settings_api.py` (`build_repo_settings_routes(...)`), wired in
  `dashboard/web.py` like the other `build_*_routes`.
- Pure helpers outside the dashboard: `config/repo_fields.py` (the field catalogue) and `config/yaml_edit.py`
  (round-trip edits). Client: `dashboard/static/js/repo-settings-model.js` (pure, unit-tested) and
  `dashboard/static/js/repo-settings.js` (DOM).

### 5.2 The field catalogue (`config/repo_fields.py`)

One list of `FieldSpec`s, one per **leaf** key of a repo YAML, **generated** by walking `RepoConfig`'s dataclasses
with `dataclasses.fields` and `typing.get_type_hints` (so a key added to the schema appears without UI work), plus a
hand-written overlay for what the types cannot say.

`FieldSpec` (frozen dataclass, serialised to JSON for the client):
- `path` — dotted, e.g. `reviewer.process.doc_file`.
- `section` — UI group: the first path segment (`reviewer`, `skill_flow`, `vcs`, …); scalars at the top level
  (`tracker_label`, `jira_repo_label`, `ticket_flow`, `pr_description_template`) go to a `general` group.
- `type` — one of `bool`, `int`, `str`, `enum`, `lines` (a `list[str]`: one item per line), `argv` (a command,
  `list[str]`: one argument per line), `yaml` (anything else: `list[list[str]]`, `dict[str, str]`, `list[dict]`, and
  the `defaults` section's nested structures — edited as a YAML snippet of just that subtree).
- `default` — the dataclass default (JSON), and `forge_defaults` (`{"gitlab": …}`) where the loader defaults by
  forge (`reviewer.readiness.kind`, `reviewer.poster.kind`, `reviewer.process.address_protected`).
- `choices` — for `enum` (`vcs.provider`: github/gitlab; `reviewer.readiness.kind` and `reviewer.poster.kind`: the
  loader's built-in kinds; `ci.provider`; `ticket_flow`; `skill_flow.effort`: the values the loader accepts).
- flags: `secret` (a `${VAR}` reference is the only allowed value), `env_ref` (may contain `${VAR}`; e.g.
  `git.clone_url`), `privileged` (§5.8), `file_ref` (names a companion file beside the YAML), `obsolete` (in
  `OBSOLETE`), `ignored` (`tracker.*`, `telegram.*`: the project's are used), `unused` (loads, but this version
  reads it nowhere: the list in §3 — confirm each with a grep when building the catalogue), `label`, `help` (one
  line).
- **call:** `unused` keys stay editable (the operator asked for every key) but sit in a last group, "Not read by
  this version", each with the badge *has no effect*; they get no "from the organization" chip. Reason: honest
  about effect, still complete. Cost if wrong: one more group to scroll past.

Excluded from the catalogue: `init=False` fields (`doc_path`, `address_doc_path`, `environment_path`, the new
`source_file`), and `env_refs`, `skill_flow_set`, which the loader computes.

A test walks `RepoConfig` and fails if any leaf is missing from the catalogue, and pins the `secret` and
`privileged` sets (§5.7, §5.8), so neither can drift when the schema grows.

### 5.3 Reading: `GET /api/repo-settings/{org}/{repo}`

The repo is found in the live config (`projects`); its YAML path comes from a new `RepoConfig.source_file`
(`init=False`, set by `_load_repo_config`). Response:
- `file` — the path relative to the config dir; `version` — a sha256 over the file's bytes, then over each
  companion the page shows (`companions`, below), in a fixed order: its bytes, or a marker when it is missing, or
  refused by its name, a link or not a regular file (a companion refused as not UTF-8 text is hashed by its bytes).
  A companion changed on disk since the page loaded therefore makes a preview or save stale, as a changed YAML does.
- `fields` — the catalogue.
- `values` — for each catalogue path the file **sets**, its value as written (the file is parsed with
  `yaml.safe_load` on the raw text, so `${VAR}` stays a reference). A `secret` field whose value is not a
  `${NAME}` reference is sent as `{"masked": true}`, never the literal (anti-goal: secrets in the browser).
- `effective` — for each path the file does **not** set, the value the running daemon uses (from the live
  `RepoConfig`), so the page can say "default: 300" or "from the organization: gitlab". Never for `secret` fields;
  for those, `env_refs` gives the variable name only. A value the loader read from the environment is left out, and
  so is one it derived from such a value: `derived_refs` gives the variable's name for each (`vcs.default_branch` from
  a `${NAME}` in `vcs.github.default_branch`, `reviewer.base_branch` from that, `tracker_label` from
  `jira_repo_label`, what an omitted key takes from a `${NAME}` `vcs.provider`, the organization's `defaults`).
- `organization` — the paths of `effective` whose running value is the one the organization's `project.yaml` sets
  (a key of its `vcs` or `ci` block, or its `git.cleave_attribution`). Every other value of `effective` is a default:
  the key's own, its forge's, global.yaml's, or one the loader derives from another key of the same file
  (`tracker_label` from `jira_repo_label`, `vcs.default_branch` from `vcs.github.default_branch`).
- `unknown` — paths the file sets that are not in the catalogue (typos, removed keys), with their YAML text,
  redacted as §5.7 says. A key that is not a string, or that holds a `.` (a flat `reviewer.enabled: true`), is
  unknown too, at any depth: the loader never reads it as nested keys, and no dotted path names it. It is sent with
  `by_hand: true` and shown read-only under Other keys, with no Remove: "edit this key in the file by hand".
- `companions` — `review`, `address`, `environment`: each `{name, exists, text, live}`, the text with LF line ends (as
  a textarea holds it), `live` whether the running config names the file (§5.9). The name is the one the YAML sets (`reviewer.process.doc_file`, `address_doc_file`,
  `skill_flow.environment_file`) or, when unset, the conventional `<stem>.review.md` / `<stem>.address.md` /
  `<stem>.environment.md` beside the YAML. A companion that is not UTF-8 text is never read or written: it is sent
  as `{name, exists: false, text: "", refused: "not UTF-8 text"}` and shown with its reason and no editor, as an
  unsafe name or a link is. So is one that holds a password or a token (§5.7): shown masked, a save would write the
  mask.
- `templates` — the starting texts for the three companions (**call**, builder check 3):
  - review and address: two new forge-neutral templates, `config/companion_templates/review.md` and
    `address.md`, derived from `config-live.example/.../example-repo.review.md` and `.address.md` with the
    GitLab-specific facts replaced by fill-ins the server knows for this repo — `{forge}` (GitHub/GitLab),
    `{repo}` (owner/repo or the GitLab project path), `{host}` (github.com or the GitLab host) — and one
    `<<FILL: …>>` mark where the team's own review rules go. The server fills the three fill-ins before sending.
    Reason: the example files name a GitLab repo and host, which a document saved unchanged would hand to the
    unattended reviewer. A fill-in the config reads from the environment, or that would hold a piece of a URL's
    credentials, is a `<<FILL: …>>` mark instead. Cost if wrong: two short template files to maintain beside the examples.
  - environment: the skill's template `plugins/cleave/skills/fix-this/environment.example.md` as it is, with its
    `<<FILL: …>>` marks (not the repo root's `environment.template`, which is the `.env` template). The page says
    the marks must be replaced; the loader refuses a file with marks while a skill is Cleave's, so a save fails
    with the loader's own message until they are. Filling it from repo facts as the wizard does is not attempted.
- `changed_since_start` — true when the **YAML** was modified after the daemon started (`mtime` vs `started_at`):
  "saved, not yet running". Companion files do not count (they are read live, §5.9).

### 5.4 Changes, preview and save

The client sends a **change set**, never a whole file:
```json
{"version": "<sha256>",
 "changes": [{"path": "reviewer.enabled", "op": "set", "value": true},
             {"path": "reviewer.process.doc", "op": "unset"}],
 "files": {"review": "…markdown…"},
 "confirm_privileged": false}
```
- `POST /api/repo-settings/{org}/{repo}/preview` — validates and stages; returns `{ok, diff, problems,
  privileged}`. Writes nothing.
- `PUT /api/repo-settings/{org}/{repo}` — the same, then writes. `200 {version, restart_needed: true}`;
  `400` malformed body; `409` version mismatch (the YAML or a companion it shows changed: `{error: "the file changed
  since this page loaded", stale: true}`, which the page reads by `stale`) or a privileged change without
  `confirm_privileged`; `422 {problems}` validation failed (nothing written); `500 {error, backup}` when the backup
  fails (nothing written), `500 {error, backup, partial: true}` when a write fails part way (§5.10).

Steps (both routes; the PUT continues to 7–9):
1. `_cross_site` refusal and JSON body, as `reviews_api.py`.
2. Reject if the current version (§5.3: the YAML and the companions it shows) ≠ `version`.
3. Per change: an `unset` must find its key in the file (a path the file does not hold, a flat dotted key included,
   is a problem at that path, not a silent no-op); the path is in the catalogue (an `unknown` path may only be
   `unset`); the value has the field's type
   (`yaml` values arrive as text and must parse to the dataclass's shape; an alias of a value it is inside, or aliases
   that stand for more than 20,000 values, are refused before the value is built); a `secret` field takes `""` or exactly
   `${NAME}`; any other field refuses `${` in a string value or list item (for `yaml` values: in any parsed string, so a
   comment never trips it) unless the field is `env_ref` or `privileged`, a push guard (§5.8) excepted (the wizard's rule — `$` would be
   env-substituted at load, pulling a secret into a shown place; a privileged field is confirmed by the operator and
   logged, and its commands run without a shell, so `${HOME}/tool` is the only way to use an environment value); `enum` values are in `choices`; `ignored` paths may only be `unset`.
4. Apply with `config/yaml_edit.apply_changes(text, changes)` (§5.5).
5. Companion files: `files` keys are `review`, `address`, `environment`; text is written under the companion name of
   §5.3 (after the change set is applied, so a renamed `doc_file` is honoured). A text sent for a companion whose
   name the change set changes to an existing file is refused at the key that names it (save the new name first).
   A companion name must be a plain file name beside the YAML (no `/`, no `..`), checked here even when the
   reviewer is off; a companion that is not UTF-8 text is never written. A companion is written back with its own
   line ends (CRLF stays CRLF; a new file gets LF), and its diff shows the lines as written. What the jobs will read
   is checked here too, since `check-config` does not read the documents: when the candidate config has the
   reviewer enabled with a `doc_file`, every section it names (`prepare_section`, `recheck_section`, and
   `sharded_section` when set) must be found in the candidate review document **by the same lookup Prepare uses**
   (reuse it, do not re-implement it); the same for what the address job reads from the address document; and a
   review or address document that still holds a `<<FILL:` mark is refused.
6. Stage and check: copy the config dir to a fresh temp dir (excluding `.setup-staging`, `.backups` and the
   settings staging dir itself), write the candidate YAML and companion files into it, run `check_config(staging,
   env_path, repo_root=…)` from `orchestrator/setup/write.py`. A copy that fails (a symbolic link that loops, a
   file that cannot be read) is a general `problems` entry. A check failure becomes a `problems` entry, mapped to a
   catalogue path when `field` names one, else general; the message is the loader's, with each environment value it
   read written as `${NAME}`, in any case and as a URL's host (`setup_cli._without`), then masked (§5.7). The diff is a unified diff of old → new for the YAML and
   each companion file, redacted as §5.7 says.
7. (PUT) Under one `asyncio.Lock` per config dir: re-check the version (409 if the YAML or a companion it shows
   changed during the check) and that no file the save creates has appeared since the plan (409, `stale: true`);
   back up each live file that will change to `<config>/.backups/repo-settings/<UTC yyyymmddTHHMMSSZ>/<relative
   path>` (directories 0700, each copy with its file's mode); write companion files first, then the YAML, each
   atomically (temp file beside + fsync + `os.replace` + fsync of the directory, keep mode, as
   `telegram_language._write_atomic`). After the last write keep the newest 50 of these backup folders: only a folder
   named as the stamp is deleted, never through a link, and a failure is logged and does not fail the save.
8. (PUT) Log one INFO line: `repo settings saved: <org>/<repo> by <client ip>: set a.b, c.d; unset e.f; files
   review` — paths only, never values; WARNING level when the set holds a privileged path.
9. (PUT) Respond with the new version.

### 5.5 Round-trip editing (`config/yaml_edit.py`)

- **call: a text splice on PyYAML's node positions, no new dependency.** Reason: a round-trip library re-flows and
  re-indents untouched lines and drops comments after a removed key (§3), which breaks G3; PyYAML's `yaml.compose`
  already gives every node's start and end line and column. Cost if wrong: an editor of our own to keep correct —
  bounded by the two guards below, which refuse any save they cannot prove.
- `apply_changes(text: str, changes: list[Change]) -> str`, with `Change(path: str, op: "set" | "unset", value)`:
  - Locate each path by walking `yaml.compose(text)`'s mappings by key.
  - An entry's **span** runs from its key's line to its value's last *content* line: the end of the last scalar or
    flow node inside it, not PyYAML's block end mark, which can run past the comments and blank lines that follow.
    Comments inside the span belong to the entry; comments after it do not.
  - `set` on an existing scalar written on the key's line replaces only the value's characters, so a trailing
    `# comment` on that line stays. Any other `set` on an existing key re-renders the whole span at the key's
    indentation.
  - `set` on a missing key inserts it after the last content line of its parent mapping, at the indentation of the
    parent's other keys (parent indent + 2 when it has none). Missing parents are created the same way. A
    top-level key is appended at the end of the file.
  - `unset` deletes the span, then unsets a parent mapping it left empty. The root mapping is never removed.
  - Rendering: `bool` → `true`/`false`; `int` → digits; a string plain when it reads back as the same string,
    otherwise double-quoted; lists and maps in block style, through `yaml.safe_dump(..., sort_keys=False,
    allow_unicode=True)`, re-indented.
  - The file's newline style (LF or CRLF) and its final newline are kept.
  - Refused with `YamlEditError` (409 "edit this key in the file by hand"): a path through a flow mapping or flow
    sequence that must grow, an alias, an anchor or a merge key (`<<`); a duplicate key on the path; a
    multi-document file.
- **Guard 1, content** (as `telegram_language._check`): `yaml.safe_load(new)` equals `yaml.safe_load(old)` with
  exactly the change set applied. Both are the files as they are on disk, so a file with no final newline is refused
  when an append would give, or an edit would take, a block scalar's own.
- **Guard 2, layout:** a line diff of old → new (`difflib.SequenceMatcher` over lines) may replace or delete only
  lines inside the spans of the changed entries, and may insert only at their insertion points. Every other line is
  byte-identical.
- Either guard failing is a `YamlEditError`, and nothing is written.

### 5.6 Editors per type

- `bool`: a three-way select — *not set (default …)*, *true*, *false*. "Not set" is not "false": the loader's
  default or the organization's value applies.
- `int`: a number input. `str`: a text input. `enum`: a select of `choices` plus *not set*.
- `lines` and `argv`: a textarea, one item per line (`argv` also shows the command joined with shell quoting, read
  only, so the operator sees what will run). An `argv` keeps every operand, an empty one too; a trailing newline adds
  none unless the file's command ends with an empty operand; an operand that runs over lines is edited by hand.
- `yaml`: a textarea holding the YAML of that subtree only; parsed on the server.
- Each field row shows: the label and dotted path, the editor, a state chip (*set here* / *default X* / *from the
  organization X*, the last only for a path `organization` names, §5.3), badges (*secret*, *runs on the host*, *file*, *obsolete*, *ignored here*), its `help` line, and
  a **Reset** link when the file sets it (an `unset` change).
- Sections are collapsible, in this order: Repo, Reviewer (Enabled at the top), Skill flow, VCS, CI, Git, Checks
  (linting/testing/build), Helpers, Parallelism, Defaults, Architecture, General, Other keys (unknown + obsolete,
  each with Remove only; a `by_hand` key, §5.3, read-only with no Remove).
- Companion files: under Reviewer (review, address) and Skill flow (environment) — a textarea per file; when the
  file does not exist, **Create from template** fills it with the template text.

### 5.7 Secrets

`secret` = every `token` field (`vcs.github.token`, `vcs.gitlab.token`, `ci.jenkins.token`) and the `tracker`/
`telegram` credentials (ignored at repo level, still never shown). Rules: §5.3 masking, §5.4 step 3, no values in
logs or responses. `git.clone_url` is `env_ref` (it may embed `${GITHUB_TOKEN}`) and `privileged`.

**Redaction** (one function, `redact_yaml_text(text) -> str`, applied to every YAML text the API returns: `unknown`
snippets, the diff's lines, `yaml` field values):
- A line whose key reads as a secret (`token`, `password`, `secret`, `api_key`, `bot_token`, `apikey`, and also
  `api_token`, `passwd`, `passphrase`, `pat`, `credential`, `credentials`, `private_key`, `secret_key`, `ssh_key`,
  `access_key`, `authorization`, the plurals `tokens`, `secrets`, `passwords`, `api_keys`, but no count of tokens
  (`max_total_tokens`, or any name ending in `tokens` whose value is a plain number);
  alone or ending a longer name; camelCase split; case insensitive) and whose value is not a `${NAME}` reference
  shows `<key>: «hidden»`. Each further line of the value, up to the closing quote of a quoted value or the closing
  bracket of a flow collection wrapped over lines, shows as its indent and `«hidden»` (in a commented-out value,
  its indent, its `#` and the blanks after it, then `«hidden»`; a line right after an empty or a block value that has
  more `#`s than the key's is a line of the value too): the redacted text keeps the file's line count, so
  a diff's line numbers are the file's. After an explicit key (`? token`), the `:` line that follows shows
  `: «hidden»`. `SECRET_NAMES` and the catalogue's `secret` fields are unchanged by this wider list.
- The password part of a URL's user info shows as `***` (`https://user:***@host/…`), so a literal credential in
  `git.clone_url` stays hidden too.
- A backstop checks the result against where the text writes each secret (skipped for a text that does not compose
  as YAML). Take every scalar node under a secret key, at any depth, and every key under one, except an empty value
  and a `${NAME}` reference, and its span in the text (an alias is its anchor's node). Each line a span touches must
  read `«hidden»` in the result: after a head that ends at or before the span's start on its first line, after only
  the indent on each further line (a blank line shows nothing). When one does not, or the result's line count is
  not the text's, the text fails closed: every line shows as its indent and `«hidden»` (a blank line stays blank).
  A scalar under any key whose value holds a URL's credentials (a password, or an http(s) URL's bare user) fails the
  text closed when it is written double-quoted with a `\` (an escape or a line break, which the line scanners cannot
  read); otherwise none of its credentials may still be a URL's credential on a line it is written on. A URL's user
  info runs to the last `@` of its authority, as git reads a password holding a raw `@`. A text that does not compose skips the
  check; any other error fails closed. The check reads the text as written, so an escape, a quote style, a number or
  a tag hides nothing from it, and it runs in linear time.

**One mask for everything sent** (`config/secret_text.py`, `Mask`): `values`, `effective`, YAML texts (after the
function above), the diff, the privileged list, problems, errors and the log line all go through it. It hides:
- **The file's literals**: each value under a secret key, collected once per file, so that one reused through an
  anchor (`token: &gh …`, `*gh` elsewhere) shows nowhere. A whole value is compared at any length; inside a longer
  text only a literal of 8 characters or more is replaced, so that a short one blanks no ordinary word.
- **A URL's credentials**, as above.
- **Token shapes**: GitHub, GitLab, Slack, a Telegram bot, Atlassian, AWS, Anthropic and OpenAI, a JWT, a PEM private
  key. No entropy guess: a commit SHA, a UUID and a path stay.
- **`<secret name>=<value>` and `<secret name>: <value>`** in a comment, a command, a header or a URL's query, with
  Markdown's backticks or `*` around the name or the value too, and a label of several words (`**GitHub token:**`,
  `API key:`). A `${NAME}`, `$NAME`, `$1`, `${{ … }}` or
  `<placeholder>` value stays. After a colon with no blank and no quote only a value of 8 characters or more with a
  digit is hidden: a Gradle task, an npm script and an image are written so (`:design-tokens:test`), and a changed
  command must be readable in the privileged list.
- **`--<secret name> <value>`**, in a text and as the next item of a list (taken as one of the file's literals), unless
  the value starts with `-`, is a `key=value` or is a reference.

A mask is never written: a field shown masked is in no change set until it is edited, and a value or a companion text
that holds `«hidden»` is refused. A companion file is not masked but refused whole (§5.3) when it holds any of these; in
a document `<secret name>: <value>` and `--<secret name> <value>` count only for a value of 8 characters or more with a
digit, so prose that mentions a "token:" is no secret, and neither is code (`token = prefs.token`). A file a change set
only names, and writes nothing to, is not refused for it. A YAML error is told by its line and column, never in
PyYAML's words, which quote the text. All of it runs in linear time: a value is judged by its first 512 characters.

### 5.8 Privileged keys

`privileged` = anything that runs on the host or decides where code and credentials go:
`reviewer.readiness.status_command`, `.threads_command`; `reviewer.poster.review_command`, `.replies_command`,
`.dry_run_flag`, `.confirm_flag`; `reviewer.process.prepare_steps`, `.helper_scripts`; `linting.run_command`,
`testing.run_command`, `build.check_command`; every `helpers.*`; `skill_flow.gates`, `skill_flow.build_env`;
`git.clone_url`; `vcs.github.owner`, `vcs.github.repo`, `vcs.gitlab.url`, `vcs.gitlab.project_id`; every `secret`
field (switching a reference reads another secret). So is each key that guards a push: `vcs.default_branch`,
`vcs.github.default_branch`, `vcs.gitlab.default_branch`, `reviewer.base_branch`, `reviewer.process.address_protected`,
`reviewer.process.lint_paths`, `skill_flow.base_rules` (a rule names the branch that is pushed); these still refuse `${` (§5.4 step 3). Two tests pin the privileged and the other keys, so
a new key of the schema needs a decision.

- The preview lists privileged changes in a separate, highlighted block with old → new. When both values hold hidden
  parts (§5.7) and these differ, the change carries `hidden_change: true`, the block says "The hidden part changes."
  under it, and the diff ends with `<path>: The hidden part changes.`, whatever else the change set holds: two values
  that read the same are no proof of no change. The hidden parts are never sent.
- Save stays disabled until the operator ticks "I have checked the commands and hosts above"; the server refuses a
  change set holding a privileged path without `confirm_privileged: true` (409).
- The save is logged at WARNING (§5.4 step 8).
- **call:** no extra authentication. Reason: the dashboard's existing boundary (IP allow list, Host check,
  cross-site refusal) already guards the restart and every other write; a login is a separate project. Cost if
  wrong: anyone on the operator's tailnet can change host commands — the same reach they already have through other
  routes.

### 5.9 Restart

- **YAML changed.** After a save that changed the YAML, the page shows: "Saved. The daemon still runs the previous
  settings until it restarts." It also offers a **Restart daemon** button: `mountRestart` from `project-wizard.js`,
  already reused by `settings.js`, over the existing `POST /api/daemon/restart` and `GET /api/daemon/started`. The
  same banner shows on load when `changed_since_start` is true.
- **Only a companion file changed, and the YAML already names it.** The page says: "Saved. Applies from the next
  job; no restart needed." A companion that a YAML change newly names, in the same save or an earlier one, waits for
  the restart with the rest of that change; the line under each file says which holds (`live`, §5.3).
- **Repo disabled.** Turning `repo.enabled` off shows a warning: after the restart the repo leaves the dashboard,
  and turning it back on needs the YAML.
- **Auto-refresh.** The Settings tab stops the dashboard's auto-refresh while it is shown (as the global Settings
  view does), so the form is never re-rendered under the operator's edits.

### 5.10 Unsaved changes and failures

- Leaving the page (hash change or unload) with unsaved edits asks for confirmation.
- `409` version: the page offers **Reload** (discarding edits) — no merge.
- `422`: problems show inline at their field, or at the top when not mapped; nothing was written.
- A failure after the backup and before the last `os.replace` leaves a mix of new companions and the old YAML,
  which still loads (companions are only read when the YAML names them); the response names the backup folder and
  says `partial: true`, the page says some files may already be written, and the server logs a WARNING with the
  paths of the change set and of the files written (never a value).

## 6. Testing and verification

- `config/yaml_edit.py`:
  - Every untouched line stays byte-identical after a set, a nested create and an unset, on the example repo YAML.
    It is full of comments, commented-out blocks, flow lists and block lists.
  - The comments after an unset key stay.
  - A trailing comment on a scalar's line stays.
  - CRLF files stay CRLF.
  - Each refusal case refuses.
  - Both guards catch a deliberately broken splice.
- `config/repo_fields.py`: every `RepoConfig` leaf is covered; the `secret` and `privileged` sets are pinned;
  types map as §5.2 says.
- API (Starlette `TestClient`, a temp config dir built from `config-live.example` with dummy env values): GET shape,
  masking of a literal secret, `effective` without secrets, companions and templates, `changed_since_start`; preview
  diff and problems; PUT happy path then a real `load_config` of the result; 409 version, 409 unconfirmed
  privileged, 422 from the loader with the live file untouched; backups; companion files written before the YAML;
  cross-site refusal; the log line carries no values; a review document missing its `Prepare` heading or holding a
  `<<FILL:` mark is refused; a literal token in an unknown key, in a diff line and in `git.clone_url` is hidden.
- JS (`node:test`): the model (catalogue + values → sections and rows; edits → change set; type parsing; dirty
  state), routes (`#/config/<org>/<repo>`), tabs (Settings only on repo nodes, no count).
- Browser: a scratch config dir (from `config-live.example`, dummy env values, its own dashboard port and data
  paths) run with `--dry-run`; never the operator's `config-live` or live daemon.
- Final: a whole-branch code review by a new agent (Opus, xhigh), one fix wave, a scoped re-review.

## 7. Calls made by the builder (for the operator to check)

1. A text splice on PyYAML node positions with two guards, no new dependency; `ruamel.yaml` was tried and is not
   byte-faithful (§5.5).
2. Repo level only; project/global editing later (§2).
3. Schema-generated catalogue with a YAML-snippet editor for complex keys, not a bespoke widget per structure (§5.2).
4. Privileged keys editable behind a preview + confirm + WARNING log; no new authentication (§5.8).
5. Validation by the real loader in a staged copy (`check-config`), not rules duplicated in JS (§5.4).
6. YAML changes apply after a restart, with the restart offered on the page; no hot reload (§5.9).
7. Backups under `<config>/.backups/repo-settings/<stamp>/` (§5.4).
8. Literal secrets in a repo YAML are masked, never shown (§5.3).
9. Companion edits apply at the next job, without a restart, and are checked for what the jobs read, the section
   headings and no `<<FILL:` marks (§5.4, §5.9).
10. New forge-neutral review/address templates, filled with the repo's forge, path and host; the environment file
    starts from the skill's template, marks included (§5.3).
11. Keys this version never reads stay editable, in a last group marked *has no effect* (§5.2).
12. Every YAML text the API returns is redacted: literal secrets and URL passwords hidden (§5.7).

## 8. Left to the builder

Labels and help texts; the visual layout within the existing dashboard style; how the client shows a diff; how the
`ConfigError.field` values map to catalogue paths where they differ; the tree rows shown while Settings is the
current tab; the file mode of a newly created companion file (the repo YAML's mode).
