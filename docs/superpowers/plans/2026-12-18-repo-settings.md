# Repo Settings Tab Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Settings tab on each repo in the dashboard that shows and edits every key of the repo's YAML and its
companion files, validated by the daemon's own loader before anything is written.

**Architecture:**
- A schema-generated field catalogue (`config/repo_fields.py`) describes every leaf key.
- A text-splice YAML editor (`config/yaml_edit.py`) changes only the edited keys' lines, behind two guards.
- A service (`dashboard/repo_settings.py`) reads, previews and saves. It validates in a staged copy through the
  existing `check-config` subprocess. Thin routes (`dashboard/repo_settings_api.py`) expose it.
- On the client, a pure model module plus a DOM module render a third tab, `#/config/<org>/<repo>`.

**Tech Stack:** Python 3 (dataclasses, PyYAML 6.0.2, Starlette), vanilla ES modules (no build step), pytest, node:test.

**Spec:** `docs/superpowers/specs/2026-12-18-repo-settings-design.md` — read it first. Its §7 lists the calls already
made; do not reopen them.

## Execution notes (controller)

- **Branch.** Create `feat/repo-settings` off `feat/gitlab-reviewer`, since this work needs PR #3's `doc_file` keys:
  `git switch feat/gitlab-reviewer && git switch -c feat/repo-settings`. Do not push.
- **No commits** (the operator's rule). The operator asks for commits at the end. Track per-task diffs with an SDD
  shadow snapshot repo, as `.superpowers/sdd/2026-12-17-gitlab-reviewer/snap` did: copy that script into this
  plan's workspace and point it at a new `shadow.git` there.
- **Decisions.** The operator delegated every open question to the executor: decide, record a `Ruling:` line in the
  ledger, and keep going. Stop only for something irreversible or outside this repo.
- **Baseline.** Before Task 1, run the suites and record the result:
  - `.venv/bin/python -m pytest -q -p no:cacheprovider` must give exactly 4 known failures:
    - `test_build_jql_ands_multiple_trigger_labels`
    - `test_deep_nesting_is_not_understood`
    - `test_unusable_paths_are_checkout_errors`
    - `test_remove_worktree_tells_a_path_it_cannot_resolve`
  - `node --test tests/js/*.test.mjs` must pass entirely.
- **After Task 10:** the final review (last section).

## Global Constraints

- **Language and traces.** All repo content is in English. Nothing may name an employer, a company host or a real
  repo; use `example-project`, `example-repo`, `gitlab.example.com`.
- **Off limits.** Never read or write `config-live/` or `.env`. Never touch the operator's running daemon (port
  8080) or `~/CleaveData`.
- **Dependencies.** None new: PyYAML only. Do not add `ruamel.yaml` (spec §5.5).
- **G3 is strict.** Every line of a repo YAML outside the changed keys stays byte-identical.
- **Secrets.** A secret value never reaches a response, a log line or an error message (spec §5.3, §5.7).
- **Write routes.** Every write route refuses cross-site requests through `dashboard/reviews_api.py: _body` (403)
  and accepts JSON only.
- **Do not break what exists.** Existing behaviour (GitHub/GitLab reviewer, wizard, Settings view) is unchanged,
  and the full suites stay at the baseline.
- **Run commands.** Python: `.venv/bin/python -m pytest -q -p no:cacheprovider [paths]`. JS:
  `node --test tests/js/*.test.mjs`. (`node --test tests/js/` with a directory fails on this Node.)
- **Style.** Match the codebase: docstrings that say what and why, type hints, `esc()` for every value put into
  HTML on the client, and no new framework.

## Review Focus

1. **Odd hand-written layout.** A blank line inside a block, a value on the next line, a block scalar (`|`), a quoted
   key, or a comment between keys: the editor either edits exactly or refuses. It never writes a file that differs
   elsewhere. (Task 1, `test_odd_layouts_edit_exactly_or_refuse`.)
2. **Two tabs editing one repo.** The second save gets 409 and the file holds the first save. (Task 5,
   `test_second_save_with_stale_version_is_refused`.)
3. **A save while the wizard is staging.** The two staging dirs never copy or clobber each other. (Task 4,
   `test_settings_staging_is_its_own_dir`.)
4. **A repo whose `repo.id` differs from its file stem.** The tab opens and saves the right file. (Task 3,
   `test_repo_found_by_source_file_not_stem`.)
5. **Turning the reviewer on together with a new review document in one save.** It validates as one change; the
   document is written before the YAML that names it. (Task 5, `test_enable_reviewer_with_new_doc_in_one_save`.)

---

### Task 1: The text-splice YAML editor

**Files:**
- Create: `config/yaml_edit.py`
- Test: `tests/unit/test_yaml_edit.py`

**Interfaces:**
- Produces:
  - `Change` — a frozen dataclass: `path: str`, `op: str` (`"set"` | `"unset"`), `value: Any = None`.
  - `class YamlEditError(ValueError)` — its message is operator-facing ("edit this key in the file by hand: …").
  - `apply_changes(text: str, changes: list[Change]) -> str`.
  - `_check_content(old: str, new: str, changes: list[Change]) -> None` and
    `_check_layout(old: str, new: str, allowed: set[int], inserts: set[int]) -> None` — the two guards; both raise
    `YamlEditError`.

- [ ] **Step 1: Write the failing tests** (in `tests/unit/test_yaml_edit.py`)

```python
from pathlib import Path
import pytest, yaml
from config.yaml_edit import Change, YamlEditError, apply_changes, _check_content, _check_layout

EXAMPLE = Path("config-live.example/projects/example-project/repos/example-repo.yaml")

def test_set_scalar_keeps_every_other_line():
    text = "a: 1  # one\nb:\n  c: x\n# tail comment\n"
    assert apply_changes(text, [Change("b.c", "set", "y")]) == "a: 1  # one\nb:\n  c: y\n# tail comment\n"

def test_set_keeps_trailing_comment_on_the_scalar_line():
    assert apply_changes("a: 1  # keep\n", [Change("a", "set", 2)]) == "a: 2  # keep\n"

def test_unset_keeps_the_comments_after_the_key():
    text = "r:\n  x: 1\n  y: 2\n# after y\n# more\nz: 3\n"
    assert apply_changes(text, [Change("r.y", "unset")]) == "r:\n  x: 1\n# after y\n# more\nz: 3\n"

def test_unset_prunes_a_parent_left_empty():
    assert apply_changes("a: 1\nr:\n  p:\n    q: 1\n", [Change("r.p.q", "unset")]) == "a: 1\n"

def test_set_creates_missing_parents_at_the_files_indent_step():
    text = "reviewer:\n    enabled: true\n"
    assert apply_changes(text, [Change("reviewer.process.doc_file", "set", "x.md")]) == \
        "reviewer:\n    enabled: true\n    process:\n        doc_file: x.md\n"

def test_new_top_level_key_is_appended_after_trailing_comments():
    text = "a: 1\n# commented:\n#   block\n"
    assert apply_changes(text, [Change("reviewer.enabled", "set", True)]) == \
        "a: 1\n# commented:\n#   block\nreviewer:\n  enabled: true\n"

def test_set_list_replaces_a_multiline_flow_list_with_a_block_list():
    text = 'p:\n  cmd: ["a",\n        "b"]\n  k: 1\n'
    assert apply_changes(text, [Change("p.cmd", "set", ["x", "y z"])]) == "p:\n  cmd:\n  - x\n  - y z\n  k: 1\n"

def test_crlf_file_stays_crlf():
    assert apply_changes("a: 1\r\nb: 2\r\n", [Change("b", "set", 3)]) == "a: 1\r\nb: 3\r\n"

@pytest.mark.parametrize("value, written", [
    ("true", '"true"'), ("123", '"123"'), ("", '""'), ("Привіт: світ", '"Привіт: світ"'), ("plain", "plain"),
])
def test_strings_are_quoted_only_when_they_must_be(value, written):
    assert apply_changes("a: x\n", [Change("a", "set", value)]) == f"a: {written}\n"

@pytest.mark.parametrize("text, change", [
    ("p: {a: 1}\n", Change("p.b", "set", 2)),            # a flow mapping must grow
    ("a: &x 1\nb: *x\n", Change("b", "set", 2)),           # alias
    ("base: &b {k: 1}\nr:\n  <<: *b\n", Change("r.k", "set", 2)),  # merge key
    ("a: 1\na: 2\n", Change("a", "set", 3)),               # duplicate key
    ("a: 1\n---\nb: 2\n", Change("a", "set", 3)),          # multi-document
])
def test_refuses_what_it_cannot_edit_exactly(text, change):
    with pytest.raises(YamlEditError):
        apply_changes(text, [change])

def test_example_yaml_edits_touch_only_their_lines():
    old = EXAMPLE.read_text()
    new = apply_changes(old, [Change("reviewer.quiet_minutes", "set", 45),
                              Change("reviewer.poster.confirm_flag", "unset"),
                              Change("reviewer.poster.review_command", "set", ["python3", "post.py", "{pr}"])])
    comments = lambda t: [l for l in t.splitlines() if l.lstrip().startswith("#")]
    assert comments(new) == comments(old)                      # the commented GitLab block after confirm_flag stays
    assert yaml.safe_load(new)["reviewer"]["quiet_minutes"] == 45
    assert "confirm_flag" not in yaml.safe_load(new)["reviewer"]["poster"]

@pytest.mark.parametrize("text, change", [
    ("a:\n  b: 1\n\n  c: 2\n", Change("a.b", "set", 5)),            # blank line inside a block
    ("a:\n  b:\n    1\n", Change("a.b", "set", 5)),                  # value on the next line
    ("a:\n  s: |\n    one\n    two\n  t: 1\n", Change("a.s", "set", "x")),  # block scalar
    ('"a":\n  b: 1\n', Change("a.b", "set", 5)),                    # quoted key
    ("a:\n  b: 1\n  # between\n  c: 2\n", Change("a.b", "unset")),   # comment between keys
])
def test_odd_layouts_edit_exactly_or_refuse(text, change):
    try:
        new = apply_changes(text, [change])
    except YamlEditError:
        return
    untouched = [l for l in text.splitlines() if "b" not in l and "s:" not in l and "one" not in l and "two" not in l]
    assert all(l in new.splitlines() for l in untouched)

def test_content_guard_catches_a_wrong_value():
    with pytest.raises(YamlEditError):
        _check_content("a: 1\nb: 2\n", "a: 1\nb: 9\n", [Change("b", "set", 3)])

def test_layout_guard_catches_a_changed_line_outside_the_span():
    with pytest.raises(YamlEditError):
        _check_layout("a: 1  # c\nb: 2\n", "a: 1\nb: 3\n", allowed={1}, inserts=set())
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/python -m pytest -q -p no:cacheprovider tests/unit/test_yaml_edit.py`
Expected: FAIL with `ModuleNotFoundError: config.yaml_edit`.

- [ ] **Step 3: Implement `config/yaml_edit.py`** — follow spec §5.5 exactly.
  - Locate paths with `yaml.compose(text)`: walk `MappingNode.value` pairs and compare key scalars by value.
  - Spans follow spec §5.5. An entry's last content line is the greatest end line over its scalar and flow
    descendants. A block scalar's end mark at column 0 means its previous line.
  - Split the text into lines with `keepends=True`, so CRLF survives.
  - The indent step for a new child is the parent's existing child indent minus the parent's own indent, else 2.
  - Render lists through `yaml.safe_dump(value, default_flow_style=False, sort_keys=False, allow_unicode=True)`,
    re-indented to the key.
  - A string is written plain when `yaml.safe_load(plain) == value` and it is not empty. Otherwise it is
    double-quoted with `json.dumps(value, ensure_ascii=False)`.
  - Run `_check_content` and `_check_layout` before returning. Collect the allowed old line numbers and insertion
    points while splicing.

- [ ] **Step 4: Run the tests and see them pass**

Run: `.venv/bin/python -m pytest -q -p no:cacheprovider tests/unit/test_yaml_edit.py`
Expected: PASS (all).

- [ ] **Step 5: Snapshot** — `snap commit "Task 1: yaml_edit"`.

---

### Task 2: The field catalogue and value checks

**Files:**
- Create: `config/repo_fields.py`
- Test: `tests/unit/test_repo_fields.py`

**Interfaces:**
- Consumes: `config.schemas.RepoConfig` and its section dataclasses; `config.obsolete.OBSOLETE`.
- Produces:
  - `FieldSpec` — a frozen dataclass:
    - `path: str`, `section: str`, `type: str` (`bool|int|str|enum|lines|argv|yaml`), `default: Any`;
    - `choices: tuple[str, ...] = ()`, `forge_defaults: dict[str, Any] = {}`;
    - `secret: bool`, `env_ref: bool`, `privileged: bool`, `file_ref: bool`, `obsolete: bool`, `ignored: bool`,
      `unused: bool`;
    - `label: str`, `help: str`;
    - `to_json() -> dict`.
  - `repo_fields() -> tuple[FieldSpec, ...]` — cached.
  - `field_by_path(path: str) -> FieldSpec | None`.
  - `check_value(spec: FieldSpec, value: Any) -> str | None` — a problem text, or None when the value is
    acceptable. A `yaml`-type value arrives as text: it parses and is checked for shape.
  - `SECRET_NAMES = frozenset({"token", "api_key", "bot_token", "password", "api_token", "apikey", "secret"})`.

- [ ] **Step 1: Write the failing tests**

```python
import dataclasses, typing
from config.repo_fields import repo_fields, field_by_path, check_value, SECRET_NAMES
from config.schemas import RepoConfig

EXCLUDED = {"env_refs", "skill_flow_set"}

def _leaves(cls, prefix=""):
    hints = typing.get_type_hints(cls)
    for f in dataclasses.fields(cls):
        if not f.init or (not prefix and f.name in EXCLUDED):
            continue
        t = hints[f.name]
        if dataclasses.is_dataclass(t):
            yield from _leaves(t, f"{prefix}{f.name}.")
        else:
            yield f"{prefix}{f.name}"

def test_every_repo_leaf_is_in_the_catalogue():
    assert {s.path for s in repo_fields()} == set(_leaves(RepoConfig))

def test_types():
    t = lambda p: field_by_path(p).type
    assert (t("reviewer.enabled"), t("reviewer.poll_interval_seconds")) == ("bool", "int")
    assert t("reviewer.readiness.status_command") == "argv"
    assert t("reviewer.process.prepare_steps") == "yaml"
    assert t("skill_flow.bug_types") == "lines"
    assert t("skill_flow.gates") == "yaml" and t("skill_flow.base_rules") == "yaml"
    assert field_by_path("vcs.provider").choices == ("github", "gitlab")

def test_forge_defaults():
    assert field_by_path("reviewer.readiness.kind").forge_defaults == {"gitlab": "gitlab"}
    assert field_by_path("reviewer.poster.kind").forge_defaults == {"gitlab": "gitlab"}
    assert field_by_path("reviewer.process.address_protected").forge_defaults == \
        {"gitlab": [".gitlab-ci.yml", ".gitlab/**"]}

def test_secret_set_follows_the_names():
    secret = {s.path for s in repo_fields() if s.secret}
    assert {"vcs.github.token", "vcs.gitlab.token", "ci.jenkins.token", "telegram.bot_token"} <= secret
    assert secret == {s.path for s in repo_fields() if s.path.rsplit(".", 1)[-1] in SECRET_NAMES}

def test_privileged_set_is_pinned():
    privileged = {s.path for s in repo_fields() if s.privileged}
    helpers = {s.path for s in repo_fields() if s.path.startswith("helpers.")}
    secret = {s.path for s in repo_fields() if s.secret}
    assert privileged == {
        "reviewer.readiness.status_command", "reviewer.readiness.threads_command",
        "reviewer.poster.review_command", "reviewer.poster.replies_command",
        "reviewer.poster.dry_run_flag", "reviewer.poster.confirm_flag",
        "reviewer.process.prepare_steps", "reviewer.process.helper_scripts",
        "linting.run_command", "testing.run_command", "build.check_command",
        "skill_flow.gates", "skill_flow.build_env", "git.clone_url",
        "vcs.github.owner", "vcs.github.repo", "vcs.gitlab.url", "vcs.gitlab.project_id",
    } | helpers | secret

def test_flags():
    assert field_by_path("git.clone_url").env_ref and field_by_path("git.clone_url").privileged
    assert field_by_path("reviewer.process.doc_file").file_ref
    assert field_by_path("skill_flow.environment_file").file_ref
    assert field_by_path("ticket_flow").obsolete and field_by_path("tracker_label").obsolete is False
    assert field_by_path("telegram.language").ignored
    assert field_by_path("parallelism.max_concurrent_tickets").unused and field_by_path("git.depth").unused

def test_check_value():
    p = field_by_path
    assert check_value(p("vcs.gitlab.token"), "${GITLAB_TOKEN}") is None
    assert check_value(p("vcs.gitlab.token"), "") is None
    assert check_value(p("vcs.gitlab.token"), "glpat-abc") is not None
    assert check_value(p("reviewer.base_branch"), "${BRANCH}") is not None          # `$` would be substituted
    assert check_value(p("git.clone_url"), "https://x:${T}@h/r.git") is None        # env_ref
    assert check_value(p("reviewer.quiet_minutes"), "5") is not None                # a string is not an int
    assert check_value(p("reviewer.quiet_minutes"), True) is not None               # nor is a bool
    assert check_value(p("vcs.provider"), "bitbucket") is not None
    assert check_value(p("skill_flow.bug_types"), ["Bug", "Defect"]) is None
    assert check_value(p("reviewer.process.prepare_steps"), "- [make, deps]\n") is None
    assert check_value(p("reviewer.process.prepare_steps"), "make deps\n") is not None  # not list[list[str]]
    assert check_value(p("skill_flow.gates"), "test: make test\n") is None
    assert check_value(p("telegram.language"), "uk") is not None                    # ignored: unset only
```

- [ ] **Step 2: Run them and see them fail** — `.venv/bin/python -m pytest -q -p no:cacheprovider
  tests/unit/test_repo_fields.py`. Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement `config/repo_fields.py`.**
  - **Generate the leaves** by walking `RepoConfig` with `dataclasses.fields` and `typing.get_type_hints`. Skip
    `init=False` fields, `env_refs` and `skill_flow_set`.
  - **Map types:**
    - `bool`, `int` and `str` map to themselves.
    - `list[str]` maps to `argv` when the field holds a command (`*_command`), else to `lines`.
    - Every other type is `yaml`.
    - A string with choices is `enum`: `vcs.provider` (`github`, `gitlab`); `reviewer.readiness.kind` and
      `reviewer.poster.kind`; `ci.provider`; `ticket_flow` (`staged`, `both`, `skill`); `skill_flow.effort`.
    - Take the choices from the loader's own constants where they exist. Where a check only names them inline,
      copy them and cite the line in a comment.
  - **Flags:**
    - `privileged`: the pinned set in the test.
    - `unused`: spec §3. Before pinning each path, confirm with `grep -rn` that no runtime code reads it.
    - `obsolete`: from `OBSOLETE`.
    - `ignored`: everything under `tracker.` and `telegram.`.
  - **`check_value` rules:** follow spec §5.4 step 3. A secret value is `""` or matches `^\$\{[A-Z_][A-Z0-9_]*\}$`.
    A non-`env_ref` string refuses `${`. A `yaml` text must `yaml.safe_load` to the dataclass field's shape.
    `check_value` is called only for a `set`: it refuses every value of an `ignored` spec (only `unset` is
    allowed). A path not in the catalogue is the service's check (Task 4).

- [ ] **Step 4: Run the tests and see them pass.** Expected: PASS.
- [ ] **Step 5: Snapshot** — `snap commit "Task 2: repo_fields"`.

---

### Task 3: Reading — the loader's `source_file`, the read service, `GET` and the wiring

**Files:**
- Modify:
  - `config/schemas.py` — `RepoConfig`, plus `source_file: str = field(default="", init=False)`.
  - `config/config_loader.py` — `_load_repo_config` sets the absolute path.
  - `dashboard/web.py` — a new `create_app(..., repo_settings_routes: list | None = None)`, extended like
    `restart_routes`.
  - `main.py` — build the routes beside `restart_routes`.
- Create:
  - `dashboard/repo_settings.py` — the service.
  - `dashboard/repo_settings_api.py` — `build_repo_settings_routes(service) -> list[Route]`.
  - `config/companion_templates/review.md` and `address.md`.
- Test:
  - `tests/unit/repo_settings_fixture.py` — a shared fixture.
  - `tests/unit/test_repo_settings_read.py`.

**Interfaces:**
- Consumes: Task 2's `repo_fields`, `FieldSpec.to_json`; `config.config_loader.load_config`.
- Produces:
  - `RepoSettings` — the service class. `RepoSettings(projects: Callable[[], dict], config_dir: Path,
    env_path: Path, repo_root: Path, started_at: str)`; it holds `self.lock = asyncio.Lock()`.
  - `RepoSettings.read(org: str, repo: str) -> dict | None` returns the spec §5.3 payload, or None for an unknown
    repo. Its keys are:
    - `file`, `version`;
    - `fields`, `values`, `effective`, `env_refs`, `unknown`;
    - `companions` — `{review|address|environment: {name, exists, text}}`;
    - `templates` — `{review, address, environment}`;
    - `changed_since_start`.
  - `redact_yaml_text(text: str) -> str` — module level.
  - `sha(text_bytes: bytes) -> str` — sha256 hex.
  - Route: `GET /api/repo-settings/{org}/{repo}` → 200 with the payload, or 404 `{"error": "unknown repo"}`.

- [ ] **Step 1: Write the fixture and the failing tests.**

  `tests/unit/repo_settings_fixture.py: make_config(tmp_path, monkeypatch) -> tuple[Path, dict]`:
  - copy `config-live.example` to `tmp_path / "config"`;
  - for every `${NAME}` found in its YAML files, write `NAME=dummy-NAME` to `tmp_path / ".env"` **and**
    `monkeypatch.setenv` it. `check-config` refuses a variable the shell has but the env file lacks, so the file is
    required for the staged check of Tasks 4 and 5;
  - set the global `reviewer.db_path` and the `workspaces.base_dir` under `tmp_path`;
  - return `(config_dir, projects)` from `load_config(config_dir)`.

  It also provides `repo_yaml(config_dir) -> Path`, the example repo file. The env file is always
  `config_dir.parent / ".env"`.

```python
# tests/unit/test_repo_settings_read.py
import json
from pathlib import Path
from dashboard.repo_settings import RepoSettings, redact_yaml_text
from tests.unit.repo_settings_fixture import make_config, repo_yaml

def _svc(config_dir, projects, started_at="2000-01-01T00:00:00+00:00"):
    return RepoSettings(lambda: projects, config_dir, config_dir.parent / ".env", Path.cwd(), started_at)

def test_read_splits_set_values_from_effective(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    assert out["values"]["reviewer.quiet_minutes"] == 30          # set in the example file
    assert "reviewer.max_files_auto" not in out["values"]          # not set there…
    assert out["effective"]["reviewer.max_files_auto"] == 40       # …so shown as the running value
    assert out["version"] and out["file"].endswith("repos/example-repo.yaml")

def test_literal_secret_never_leaves_the_server(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text() + "jira:\n  token: abc123\n  url: x\n")
    path.write_text(path.read_text().replace("vcs:\n", "vcs:\n  github:\n    token: ghp_literal\n", 1))
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    dumped = json.dumps(out)
    assert "ghp_literal" not in dumped and "abc123" not in dumped
    assert out["values"]["vcs.github.token"] == {"masked": True}
    assert not any(k.endswith("token") for k in out["effective"])

def test_redaction():
    assert redact_yaml_text("  token: abc\n") == "  token: «hidden»\n"
    assert redact_yaml_text("  token: ${GITHUB_TOKEN}\n") == "  token: ${GITHUB_TOKEN}\n"
    assert redact_yaml_text("clone_url: https://u:pw@h/r.git\n") == "clone_url: https://u:***@h/r.git\n"

def test_companions_and_templates(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    assert out["companions"]["review"]["name"] == "example-repo.review.md"
    assert out["companions"]["review"]["exists"] is True
    assert out["companions"]["environment"]["name"] == "example-repo.environment.md"
    assert "{forge}" not in out["templates"]["review"] and "{repo}" not in out["templates"]["review"]
    assert "<<FILL:" in out["templates"]["review"]                  # team rules are the operator's to write
    skill_template = open("plugins/cleave/skills/fix-this/environment.example.md").read()
    assert out["templates"]["environment"] == skill_template

def test_changed_since_start_counts_the_yaml_only(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    later = "2999-01-01T00:00:00+00:00"
    assert _svc(config_dir, projects, later).read("example-project", "example-repo")["changed_since_start"] is False
    assert _svc(config_dir, projects).read("example-project", "example-repo")["changed_since_start"] is True

def test_repo_found_by_source_file_not_stem(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    old = repo_yaml(config_dir)
    # the id must come from the file, not the stem: set repo.id first if the example leaves it to the stem
    new = old.with_name("renamed.yaml"); old.rename(new)          # repo.id stays "example-repo"
    from config.config_loader import load_config
    _, projects = load_config(str(config_dir))
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    assert out["file"].endswith("repos/renamed.yaml")

def test_get_route(tmp_path, monkeypatch):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from dashboard.repo_settings_api import build_repo_settings_routes
    config_dir, projects = make_config(tmp_path, monkeypatch)
    client = TestClient(Starlette(routes=build_repo_settings_routes(_svc(config_dir, projects))))
    assert client.get("/api/repo-settings/example-project/example-repo").status_code == 200
    assert client.get("/api/repo-settings/example-project/nope").status_code == 404
```

Adjust the literal values to the example file as it stands. Example: if the example repo's `repo.id` is not
`example-repo`, use its actual id. Keep each assertion's meaning.

- [ ] **Step 2: Run them and see them fail** —
  `.venv/bin/python -m pytest -q -p no:cacheprovider tests/unit/test_repo_settings_read.py`. Expected: FAIL.

- [ ] **Step 3: Implement.**
  - **Finding the repo.** Find org and repo the way `dashboard/tree_api.py` names nodes. Read the YAML from
    `RepoConfig.source_file`.
  - **`values`** come from `yaml.safe_load(raw_text)`, flattened to catalogue paths:
    - a `yaml`-type value is sent as its YAML text, redacted;
    - `lines` and `argv` values are sent as lists;
    - a secret that is not a `${NAME}` reference is sent as `{"masked": True}`;
    - `git.clone_url` is redacted.
  - **`effective`** reads the live `RepoConfig` for every path the file does not set, and leaves out every secret.
  - **`unknown`** lists the paths in the file that are not in the catalogue, with their redacted YAML text.
  - **Templates:**
    - Write `config/companion_templates/review.md` and `address.md` from the example review and address files.
    - Replace every GitLab-specific fact with `{forge}`, `{repo}` or `{host}`, and the team-rules pointer with
      `<<FILL: where your team's review rules live>>`.
    - Fill them with `str.replace` for those three tokens only. Values: `{forge}` is GitHub or GitLab; `{repo}` is
      `owner/repo`, or the GitLab project path; `{host}` is `github.com`, or the GitLab URL's host.
  - **`changed_since_start`:** compare the YAML file's `mtime` with `started_at`.
  - **Wiring:**
    - In `main.py`, beside `restart_routes`, build `RepoSettings(lambda: projects, Path(args.config).absolute(),
      Path(__file__).parent / ".env", Path(__file__).parent, started_at)` and pass its routes to `create_app`.
    - Test that wiring in `tests/unit/test_main_*` style only if one already covers `restart_routes`; otherwise
      the route test above is enough.

- [ ] **Step 4: Run the tests and see them pass.** Then run the full Python suite: the result must equal the
  baseline.
- [ ] **Step 5: Snapshot** — `snap commit "Task 3: read"`.

---

### Task 4: Preview — checks, companion files, staging and diff

**Files:**
- Modify:
  - `dashboard/repo_settings.py`
  - `dashboard/repo_settings_api.py`
  - `orchestrator/setup/write.py` — `_NOT_COPIED` gains `".settings-staging"`.
- Test: `tests/unit/test_repo_settings_preview.py`

**Interfaces:**
- Consumes:
  - Task 1's `apply_changes`, `Change`, `YamlEditError`; Task 2's `check_value`, `field_by_path`.
  - `orchestrator.setup.write.check_config`.
  - `orchestrator.reviewer.prepare.section_text(doc, heading) -> str | None`.
  - `config.environment_file.FILL_MARK`.
- Produces:
  - `Plan` — a dataclass:
    - `problems: list[dict]` — each `{path: str | None, message}`;
    - `diff: str` — redacted;
    - `privileged: list[dict]` — each `{path, old, new}`, redacted;
    - `writes: dict[Path, str]` — the companions first, then the YAML;
    - `yaml_changed: bool`;
    - `companions_live: list[str]` — companion keys whose name the running config already uses;
    - `version_ok: bool`.
  - `async RepoSettings.plan(org: str, repo: str, body: dict) -> Plan | None` — None for an unknown repo. It holds
    `self.lock` while staging.
  - `parse_body(body: dict) -> tuple[str, list[Change], dict[str, str], bool] | str` — `(version, changes, files,
    confirm_privileged)`, or an error text.
  - Route: `POST /api/repo-settings/{org}/{repo}/preview`:
    - 200 `{ok: true, diff, privileged}` when there are no problems;
    - 422 `{ok: false, problems, diff}`;
    - 409 on a version mismatch;
    - 400 for a malformed body;
    - 403 for a cross-site request.

- [ ] **Step 1: Write the failing tests**

```python
import pytest
from tests.unit.repo_settings_fixture import make_config, repo_yaml
from tests.unit.test_repo_settings_read import _svc
from starlette.applications import Starlette
from starlette.testclient import TestClient
from dashboard.repo_settings_api import build_repo_settings_routes

URL = "/api/repo-settings/example-project/example-repo"

def _client(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    svc = _svc(config_dir, projects)
    return TestClient(Starlette(routes=build_repo_settings_routes(svc))), svc, config_dir

def _body(client, changes, files=None, **kw):
    version = client.get(URL).json()["version"]
    return {"version": version, "changes": changes, "files": files or {}, "confirm_privileged": False, **kw}

def test_preview_diff_and_nothing_written(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    before = repo_yaml(config_dir).read_bytes()
    r = client.post(URL + "/preview", json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}]))
    assert r.status_code == 200 and "+  quiet_minutes: 45" in r.json()["diff"]
    assert repo_yaml(config_dir).read_bytes() == before
    assert not (config_dir / ".settings-staging").exists()

def test_bad_value_is_a_problem_at_its_path(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    r = client.post(URL + "/preview", json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": "x"}]))
    assert r.status_code == 422 and r.json()["problems"][0]["path"] == "reviewer.quiet_minutes"

def test_loader_refusal_comes_back_as_a_problem(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    changes = [{"path": "reviewer.enabled", "op": "set", "value": True},
               {"path": "reviewer.readiness.status_command", "op": "set", "value": []},
               {"path": "reviewer.readiness.kind", "op": "set", "value": "command"}]
    r = client.post(URL + "/preview", json=_body(client, changes))
    assert r.status_code == 422 and r.json()["problems"]

def test_review_doc_without_its_prepare_section_is_refused(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    # enable the reviewer with a doc_file whose text has no "Prepare" section
    ...  # set reviewer.enabled, reviewer.process.doc unset, doc_file "example-repo.review.md", files.review="# Other\n"
    # assert 422 and a problem message naming "Prepare"

def test_review_doc_with_a_fill_mark_is_refused(tmp_path, monkeypatch): ...   # files.review holds "<<FILL: x>>" -> 422

def test_companion_name_must_be_beside_the_yaml(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    r = client.post(URL + "/preview", json=_body(client, [{"path": "reviewer.process.doc_file", "op": "set", "value": "../x.md"}]))
    assert r.status_code == 422

def test_privileged_changes_are_listed(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    r = client.post(URL + "/preview", json=_body(client, [{"path": "reviewer.poster.review_command", "op": "set",
                                                            "value": ["python3", "x.py", "{pr}"]}]))
    assert [p["path"] for p in r.json()["privileged"]] == ["reviewer.poster.review_command"]

def test_stale_version_409_and_cross_site_403(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    assert client.post(URL + "/preview", json={"version": "0", "changes": [], "files": {}}).status_code == 409
    assert client.post(URL + "/preview", content="{}", headers={"content-type": "text/plain"}).status_code == 403

def test_unknown_path_may_only_be_unset(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    r = client.post(URL + "/preview", json=_body(client, [{"path": "no.such", "op": "set", "value": 1}]))
    assert r.status_code == 422

def test_settings_staging_is_its_own_dir():
    from orchestrator.setup.write import _NOT_COPIED
    assert ".settings-staging" in _NOT_COPIED and ".setup-staging" in _NOT_COPIED
```

  Fill in the two `...` tests with the same shape as their neighbours. Their assertions are stated in the comments.

- [ ] **Step 2: Run them and see them fail.** Expected: FAIL (no route).

- [ ] **Step 3: Implement `RepoSettings.plan` in this order:** version, per-change checks, `apply_changes`,
  companion names and texts, staging plus `check_config`, diff, privileged list.
  - **Staging** is `<config>/.settings-staging`. It is recreated fresh for each check, built with
    `shutil.copytree`, which skips `.setup-staging`, `.backups` and `.settings-staging` at the top level. It is
    removed in a `finally`.
  - **Mapping a loader `field`** to a catalogue path: when the field is a dotted path in the catalogue, or ends
    with one, use that path. Otherwise the problem's `path` is None.
  - **What the jobs read** (spec §5.4 step 5): call `section_text` on the candidate review document for
    `prepare_section`, `recheck_section` and, when set, `sharded_section`, but only when the candidate config has
    the reviewer enabled with a `doc_file`. Check every review and address document text being written for
    `FILL_MARK`.

- [ ] **Step 4: Run the tests and see them pass,** then the full suite at baseline.
- [ ] **Step 5: Snapshot** — `snap commit "Task 4: preview"`.

---

### Task 5: Save — conflict, confirm, backups, atomic writes, log

**Files:**
- Modify: `dashboard/repo_settings.py`, `dashboard/repo_settings_api.py`
- Test: `tests/unit/test_repo_settings_save.py`

**Interfaces:**
- Consumes: Task 4's `plan`.
- Produces:
  - `async RepoSettings.save(org: str, repo: str, body: dict, client: str) -> tuple[int, dict]` — an HTTP status
    and a JSON body.
  - Route: `PUT /api/repo-settings/{org}/{repo}`. Answers:
    - 200 `{version, restart_needed: bool, live_now: list[str], backup: str}`;
    - 409 `{error}` for a stale version, or `{error: "confirm the privileged changes", privileged}` for an
      unconfirmed privileged change;
    - 422 `{problems}`;
    - 400 for a malformed body, 403 for a cross-site request.
  - `write_atomic(path: Path, text: str, mode: int) -> None` — module level; it handles a new file.

- [ ] **Step 1: Write the failing tests**

```python
import logging
from config.config_loader import load_config
from tests.unit.test_repo_settings_preview import _client, _body, URL
from tests.unit.repo_settings_fixture import repo_yaml

def test_save_writes_loads_and_backs_up(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}]))
    assert r.status_code == 200 and r.json()["restart_needed"] is True
    _, projects = load_config(str(config_dir))
    repo = next(r for p in projects.values() for r in p.repos if r.repo.id == "example-repo")
    assert repo.reviewer.quiet_minutes == 45
    backups = list((config_dir / ".backups" / "repo-settings").rglob("example-repo.yaml"))
    assert len(backups) == 1 and b"quiet_minutes: 30" in backups[0].read_bytes()

def test_second_save_with_stale_version_is_refused(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    stale = _body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 50}])
    assert client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}])).status_code == 200
    assert client.put(URL, json=stale).status_code == 409
    assert b"quiet_minutes: 45" in repo_yaml(config_dir).read_bytes()

def test_privileged_change_needs_confirmation_and_logs_a_warning(tmp_path, monkeypatch, caplog):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    change = [{"path": "reviewer.poster.review_command", "op": "set", "value": ["python3", "x.py", "{pr}"]}]
    assert client.put(URL, json=_body(client, change)).status_code == 409
    with caplog.at_level(logging.INFO):
        assert client.put(URL, json=_body(client, change, confirm_privileged=True)).status_code == 200
    line = next(r for r in caplog.records if "repo settings saved" in r.getMessage())
    assert line.levelno == logging.WARNING and "reviewer.poster.review_command" in line.getMessage()
    assert "x.py" not in line.getMessage()                          # paths only, never values

def test_refused_save_writes_nothing(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    before = repo_yaml(config_dir).read_bytes()
    r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": "x"}]))
    assert r.status_code == 422 and repo_yaml(config_dir).read_bytes() == before
    assert not (config_dir / ".backups" / "repo-settings").exists()

def test_enable_reviewer_with_new_doc_in_one_save(tmp_path, monkeypatch):
    client, svc, config_dir = _client(tmp_path, monkeypatch)
    order = []
    import dashboard.repo_settings as rs
    real = rs.write_atomic
    monkeypatch.setattr(rs, "write_atomic", lambda p, t, m: (order.append(p.name), real(p, t, m)))
    doc = "# Review\n\n## Prepare\n\nsteps\n\n## Re-check\n\nsteps\n"
    changes = [{"path": "reviewer.enabled", "op": "set", "value": True},
               {"path": "reviewer.process.doc", "op": "unset"},
               {"path": "reviewer.process.doc_file", "op": "set", "value": "new.review.md"}]
    r = client.put(URL, json=_body(client, changes, files={"review": doc}, confirm_privileged=True))
    assert r.status_code == 200, r.json()
    assert order == ["new.review.md", "example-repo.yaml"]

def test_companion_only_save_is_live_without_restart(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    # the example names no doc_file; make it name one first, then edit only that file
    ...  # save 1: doc_file + files.review (as above); save 2: files.review only -> restart_needed False, live_now == []
         # (the running config does not name it yet); with a projects() whose repo names it -> live_now == ["review"]
```

  Complete `test_companion_only_save_is_live_without_restart` as its comment states. `test_enable_reviewer_…`
  may need the example's other reviewer keys (`run_dir`, the commands) filled in so that the reviewer validates.
  Set them in `changes` as the loader asks.

- [ ] **Step 2: Run them and see them fail.**

- [ ] **Step 3: Implement `RepoSettings.save` and the PUT route.**
  - Order: `plan`, then problems, then the privileged confirm, then, under `self.lock`, the sha256 check again.
  - **Backups** go to `<config>/.backups/repo-settings/<UTC %Y%m%dT%H%M%SZ>/<path relative to config>` and copy
    each existing file that will change.
  - **Writes** go through `write_atomic`: the companions first, then the YAML. A new file takes the YAML's mode.
  - **Log** one line from `dashboard.repo_settings`, `repo settings saved: <org>/<repo> by <client>: set a, b;
    unset c; files review`. It is at WARNING when a privileged path is in the set, else at INFO.
  - **`client`** is `request.client.host`.

- [ ] **Step 4: Run the tests and see them pass,** then the full suite at baseline.
- [ ] **Step 5: Snapshot** — `snap commit "Task 5: save"`.

---

### Task 6: The client model (pure)

**Files:**
- Create: `dashboard/static/js/repo-settings-model.js`
- Test: `tests/js/repo-settings-model.test.mjs`

**Interfaces:**
- Consumes: the GET payload of Task 3.
- Produces (ES exports):
  - `SECTION_ORDER` — `['repo', 'reviewer', 'skill_flow', 'vcs', 'ci', 'git', 'checks', 'helpers', 'parallelism',
    'defaults', 'architecture', 'general', 'unused', 'other']`. `checks` groups `linting`, `testing` and `build`.
  - `sectionsOf(payload) -> [{id, title, rows: [{spec, set: bool, value, inherited}]}]`:
    - `unused` specs go to `unused`;
    - `unknown` paths and obsolete specs go to `other`;
    - `ignored` specs appear only when the file sets them, and then in `other`.
  - `editText(spec, value) -> string` gives the editor text:
    - `lines` and `argv`: joined with `\n`;
    - `yaml`: as sent;
    - `bool`: `'true'`, `'false'`, or `''` for not set;
    - everything else: `String(value)`.
  - `parseEdit(spec, text) -> {ok: true, value} | {ok: false, error}`:
    - `int` takes `/^-?\d+$/` only;
    - `lines` trims each line and drops empty ones;
    - `argv` keeps lines as written but drops empty ones;
    - `bool`: `''` means not set, an `{ok: true, value: undefined}` that the caller turns into an `unset`;
    - `yaml` passes the text through.
  - `changeSet(rows, edits) -> [{path, op, value?}]` — `edits` is a `Map` of path → text. A row whose parsed value
    equals its baseline is not a change. An empty edit on a set row is an `unset`.
  - `shellJoin(argv) -> string` — POSIX single-quote quoting where needed.

- [ ] **Step 1: Write the failing tests** (`node:test`, as `tests/js/routes.test.mjs` does):

```js
import test from 'node:test';
import assert from 'node:assert/strict';
import { sectionsOf, parseEdit, changeSet, editText, shellJoin, SECTION_ORDER } from
  '../../dashboard/static/js/repo-settings-model.js';

const spec = (path, type, extra = {}) => ({ path, type, section: path.split('.')[0], default: null, choices: [],
  secret: false, env_ref: false, privileged: false, file_ref: false, obsolete: false, ignored: false, unused: false,
  label: path, help: '', forge_defaults: {}, ...extra });

test('rows split set from inherited, unused and unknown go last', () => {
  const p = { fields: [spec('reviewer.enabled', 'bool'), spec('reviewer.quiet_minutes', 'int'),
                       spec('git.depth', 'int', { unused: true })],
              values: { 'reviewer.enabled': true }, effective: { 'reviewer.quiet_minutes': 30, 'git.depth': 0 },
              unknown: [{ path: 'jira', text: 'jira: {}' }] };
  const s = sectionsOf(p);
  const reviewer = s.find(x => x.id === 'reviewer');
  assert.deepEqual(reviewer.rows.map(r => [r.spec.path, r.set]), [['reviewer.enabled', true], ['reviewer.quiet_minutes', false]]);
  assert.deepEqual(s.slice(-2).map(x => x.id), ['unused', 'other']);
});

test('parseEdit', () => {
  assert.deepEqual(parseEdit(spec('a', 'int'), '45'), { ok: true, value: 45 });
  assert.equal(parseEdit(spec('a', 'int'), '4.5').ok, false);
  assert.deepEqual(parseEdit(spec('a', 'lines'), ' Bug \n\nDefect\n'), { ok: true, value: ['Bug', 'Defect'] });
  assert.deepEqual(parseEdit(spec('a', 'argv'), 'python3\n{pr}\n'), { ok: true, value: ['python3', '{pr}'] });
  assert.deepEqual(parseEdit(spec('a', 'bool'), ''), { ok: true, value: undefined });
});

test('changeSet: unchanged is no change, emptied is unset', () => {
  const rows = [{ spec: spec('a', 'int'), set: true, value: 30 }, { spec: spec('b', 'str'), set: true, value: 'x' }];
  assert.deepEqual(changeSet(rows, new Map([['a', '30'], ['b', '']])), [{ path: 'b', op: 'unset' }]);
  assert.deepEqual(changeSet(rows, new Map([['a', '45']])), [{ path: 'a', op: 'set', value: 45 }]);
});

test('shellJoin quotes what needs it', () => {
  assert.equal(shellJoin(['python3', 'a b.py', "it's"]), `python3 'a b.py' 'it'"'"'s'`);
});

test('editText', () => {
  assert.equal(editText(spec('a', 'argv'), ['x', 'y']), 'x\ny');
  assert.equal(editText(spec('a', 'bool'), undefined), '');
});
```

- [ ] **Step 2: Run them and see them fail** — `node --test tests/js/repo-settings-model.test.mjs`.
- [ ] **Step 3: Implement the module.** It is pure: no DOM, no fetch.
- [ ] **Step 4: Run all JS tests and see them pass** — `node --test tests/js/*.test.mjs`.
- [ ] **Step 5: Snapshot** — `snap commit "Task 6: client model"`.

---

### Task 7: Route and tab

**Files:**
- Modify:
  - `dashboard/static/js/routes.js` — `VIEWS` gains `'config'`.
  - `dashboard/static/js/tree-view.js` — `TABS` and `tabsHtml`.
  - `dashboard/static/js/app.js` — `routeFromHash`, `loadView`, and a new `showRepoSettings`.
- Test: `tests/js/routes.test.mjs`, `tests/js/tree-view.test.mjs` (add cases).

**Interfaces:**
- Produces:
  - `#/config/<org>/<repo>` routes to `showRepoSettings(node, fromHash)`. That function sets `state.view =
    'config'`, calls `stopAutoRefresh()`, paints the nav and tabs, and calls
    `import('./repo-settings.js').then(m => m.renderRepoSettings(node))`.
  - A config hash whose node is not a repo node falls back to `showNodeView('tickets', node, …)`.
  - `tabsHtml(node, tab, counts)` adds a third tab, `['config', 'Settings']`, only when `node.repo` is set. That tab
    shows no count, and `counts` needs no `config` key.

- [ ] **Step 1: Write the failing tests.**

```js
// routes.test.mjs
test('config view keeps its node', () => {
  assert.deepEqual(routeOf('#/config/example-project/example-repo'), { view: 'config', arg: 'example-project/example-repo' });
});
// tree-view.test.mjs
test('Settings tab only on a repo node, without a count', () => {
  const counts = { tickets: new Map(), reviews: new Map() };
  const repoTabs = tabsHtml({ org: 'o', repo: 'r' }, 'tickets', counts);
  assert.match(repoTabs, /href="#\/config\/o\/r"[^>]*>Settings<\/a>/);
  assert.doesNotMatch(tabsHtml({ org: 'o', repo: null }, 'tickets', counts), /Settings/);
});
```

  Match the node shape `tree.js` uses (`nodeOf`, `nodeHash`), and adjust the literals to it.

- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement it.** In `loadView`, `state.view === 'config'` loads the nav only, as the global
  Settings view does. `renderRepoSettings` is Task 8's job; until then, create `repo-settings.js` with an exported
  stub that renders "Loading…".
- [ ] **Step 4: Run all JS tests and see them pass.**
- [ ] **Step 5: Snapshot** — `snap commit "Task 7: route and tab"`.

---

### Task 8: The Settings page (DOM)

**Files:**
- Modify:
  - `dashboard/static/js/repo-settings.js` — the full page.
  - `dashboard/static/style.css`
- Test: none at unit level (DOM modules are not unit-tested in this repo). Task 10 verifies it in the browser.

**Interfaces:**
- Consumes:
  - Task 6's model; Task 3, 4 and 5's routes.
  - `mountRestart(container, onBack)` from `project-wizard.js`, as `settings.js` uses it.
  - `esc` from the module where `settings.js` takes it.
- Produces: `renderRepoSettings(node) -> Promise<void>`. It also registers a dirty check that `app.js` consults on a
  hash change. Leaving the page with unsaved edits asks `confirm('Discard unsaved changes?')`, and
  `beforeunload` does the same.

- [ ] **Step 1: Implement the page** per spec §5.6, §5.8, §5.9 and §5.10.
  - **Header.**
    - The file path.
    - The banner "Saved. The daemon still runs the previous settings until it restarts." with `mountRestart`,
      when `changed_since_start` is true.
  - **Sections.** One collapsible block per section, in `SECTION_ORDER`.
  - **Each row:**
    - the label and the dotted path in `<code>`;
    - the editor for its type: three-way select, number, text, select, textarea; `argv` also shows the
      `shellJoin` preview;
    - the state chip: *set here*, *default X* or *from the organization X*;
    - badges: *secret*, *runs on the host*, *file*, *obsolete*, *ignored here*, *has no effect*;
    - the help line;
    - **Reset** when set.
  - **A masked secret** shows "literal value hidden — replace it with ${VAR}" and an empty input. Leaving it empty
    is no change.
  - **Companion editors** go under Reviewer (`review`, `address`) and Skill flow (`environment`). A missing file
    gets a **Create from template** button that fills the textarea from `templates`.
  - **Sticky footer.** "N changes" and **Preview & save**:
    - `POST …/preview` opens a modal with the problems inline at their fields (or at the top), the redacted diff
      in `<pre>`, and the privileged block. That block has old → new rows and the checkbox "I have checked the
      commands and hosts above".
    - **Save** stays disabled until the checkbox is ticked, when privileged changes exist. It sends `PUT`.
  - **After a 200:**
    - with `restart_needed`, the restart banner;
    - otherwise "Saved. Applies from the next job; no restart needed.";
    - then the payload is reloaded.
  - **A 409 for a stale version** offers **Reload**, which discards edits.
  - **Turning `repo.enabled` off** shows the warning of spec §5.9.
- [ ] **Step 2: Add the styles** in `dashboard/static/style.css`, using the existing variables and classes. Give
  new classes a `rs-` prefix.
- [ ] **Step 3: Run all JS tests and the full Python suite** (both at baseline).
- [ ] **Step 4: Snapshot** — `snap commit "Task 8: page"`.

---

### Task 9: Docs

**Files:**
- Modify:
  - `docs/dashboard.md` — a "Repo settings" section after the Reviews view, plus the three routes in the API list
    and a guard note.
  - `docs/features/configuration-cascade.md` — repo-level edits through the tab: the YAML takes effect after a
    restart; companions at the next job.
  - `docs/features/gitlab-integration.md` and `docs/skill-flow.md` — one sentence each, pointing to the tab for
    turning on the reviewer and for editing the environment file.
- Remove the sentence at `docs/dashboard.md:364` that says reviewer mode must be "set by hand", or replace it.

- [ ] **Step 1: Write the docs.** They must state:
  - YAML changes need a restart, and the page offers one;
  - companion edits apply at the next job;
  - privileged keys need a confirmation and are logged;
  - secrets stay `${VAR}` references;
  - the strict line-preserving editor refuses what it cannot edit exactly ("edit this key in the file by hand").
- [ ] **Step 2: Run the traces grep** (`grep -rn -i` over docs/ for any employer or real repo name). It must print
  nothing.
- [ ] **Step 3: Snapshot** — `snap commit "Task 9: docs"`.

---

### Task 10: Browser verification on a scratch config

**Files:** none in the repo. Everything lives under the session scratchpad.

- [ ] **Step 1: Build a scratch config.**
  - Copy `config-live.example` to `<scratch>/config`.
  - In its `global.yaml`, set `dashboard.port: 8097`, the reviewer `db_path` and `workspaces.base_dir` under
    `<scratch>`, and `dashboard.allowed_networks` to localhost only.
  - Export a dummy value for every `${NAME}` it reads.
- [ ] **Step 2: Start the daemon on it.** Run `.venv/bin/python main.py --config <scratch>/config --dry-run` in the
  background. Wait until `http://localhost:8097/api/tree` answers. Never use port 8080 or `config-live`.
- [ ] **Step 3: Drive the page.** With the browser tools, open `http://localhost:8097/#/config/<org>/<repo>` and
  check each of these, taking a screenshot of each state:
  - (a) the tab shows on the repo node and not on the organization node;
  - (b) the sections render in order, set and inherited values are told apart, and the badges show;
  - (c) change `reviewer.quiet_minutes`: Preview shows a one-line diff, Save gives the restart banner, and the file
    on disk changed in that line only (`diff` against the copy);
  - (d) an invalid int shows an inline problem and the file is unchanged;
  - (e) a privileged change keeps Save disabled until the checkbox is ticked;
  - (f) Create from template for the review document, then turn the reviewer on with it in one save: it saves;
  - (g) a companion-only edit shows "applies from the next job";
  - (h) edit the file on disk between load and save: the page says it changed and offers Reload;
  - (i) leaving with unsaved edits asks first;
  - (j) the browser console has no errors.
- [ ] **Step 4: Stop the scratch daemon** by its own pid.
- [ ] **Step 5:** Write the results to the ledger, with the screenshot paths.

---

## Final review (controller, after Task 10)

1. Snapshot the whole branch. Build one review package of the branch against its base, `feat/gitlab-reviewer`.
2. Dispatch a **new** general-purpose agent with model **opus** and effort **xhigh**. It runs the `code-review` skill
   at `xhigh` over the whole branch (`/code-review xhigh` over the uncommitted diff plus the untracked files). Then
   it checks each finding against the code, and writes the findings to the workspace, each with file:line,
   defect, scenario and fix. It is read-only and dispatches no agents.
3. One fix wave: send every Critical, Important and minor finding to an implementer, with rulings recorded in the
   ledger. Then a scoped re-review by a fresh agent (opus).
4. Run the full suites at baseline and repeat the Task 10 browser check (c), (e) and (f).
5. Report to the operator. Do not commit or push until the operator asks.
