# Lint a reviewer fix before it is offered for push — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An address or findings job's fix is linted with the repo's lint gate before Push is offered; a fix that fails lint is pushed only on "push anyway".

**Architecture:** After `capture_fix` writes a job's patch (`orchestrator/reviewer/runner.py` `_finish`), the job runner makes the worktree exactly the PR head plus the patch (no untracked or ignored file left), then runs the repo's lint gate command (`gate_commands(repo_cfg)["lint"]`: `skill_flow.gates.lint`, or `linting.run_command` when `skill_flow.gates` is empty) in that worktree, inside the daemon's build slot (bounded wait), with the build environment the skill flow's gates get (no forge, tracker or Telegram secret). The result is kept on the fix (`run.fix["lint"]`). The message, the buttons, the dashboard and the push step treat a failed lint as they treat protected files today. A fix that touches build logic (Gradle files, or a repo's `reviewer.process.address_protected` patterns, matched without regard to case) is never linted: linting runs the repo's build scripts, and the fix was written by a session that reads untrusted PR comments in a sandbox without builds.

**Tech Stack:** Python 3, asyncio, pytest; dashboard JS (`tests/js/*.test.mjs`).

**Spec:** none written; this plan holds the decisions. Why: on 2026-12-17 a line pushed by the reviewer's own fix (`push_fix` builds nothing; the message says "not built or tested here") broke the repo's lint on the base branch; every skill run built on that base then failed its lint gate. The operator chose option (a): lint before push, with build files protected and "push anyway" on a failure. The plan was reviewed independently once (2 Critical, 7 Important, 10 Minor, all worked in below).


> **Changed after Task 1's review (controller's ruling, 2026-12-17):** lint is fail-closed. It is active only when `lint_command` is set **and** the new `reviewer.process.lint_paths` (globs, default empty) is non-empty; inactive is exactly today's behaviour (no `"lint"` key, BUILD_LOGIC not added). When active, every fix path must match `lint_paths` (case ignored), else `"not run"` with the reason `"the fix touches files outside reviewer.process.lint_paths: {path}"` and a plain Push. `BUILD_LOGIC` gained `"buildSrc"`, `"build-logic"`, `"*/build-logic/*"`; build-variable values (4+ characters) are masked like the token; `fix.protected_paths` is named `fix.matching_paths`. Task 2's docs paragraph covers `lint_paths` (what to list: the source sets the lint only reads; never a rules, lint-check, processor or build-logic module) instead of a list for `address_protected`. The deploy gate below changes accordingly.

## Global Constraints

- The repo is public: no real ticket keys, company or app names, colleagues' logins, PR numbers, commit hashes or absolute `/Users/...` paths in any committed file. Use `ACME-1`, `acme/app`, `octo`.
- Tests from the worktree root with the main checkout's interpreter: `<main checkout>/.venv/bin/python -m pytest …` under `timeout`; the process may hang after its summary line. JS: as the existing `tests/js/*.test.mjs` are run.
- Every new Telegram text of Cleave's own goes through `tr()` (or `N_` + `detail()`) and gets its Ukrainian entry in `orchestrator/tg_uk/reviewer.py`; the catalogue checks are `tests/unit/test_tg_i18n.py::test_every_text_has_ukrainian` and `::test_every_ukrainian_text_is_used`. Lint output and file paths are relayed untranslated and unmarked (strip the catalogue's mark characters from raw output, see `tg_i18n.py` `fill`).
- A token never reaches a message, the stored run or a log: redact the whole output with `ctx.clone.redact` before any cut.
- Comments say why, docstrings say what; match surrounding style.
- Commits: `fix(reviewer): <what>` (Task 3: `fix(dashboard): <what>`), ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Never touch the main checkout (`~/Cleave`) or the live config. Do not edit `orchestrator/skillflow/*` (another branch changes it): import `gate_commands` and `skill_env` from it only.

## Review Focus

1. A fix that touches build logic in any letter case, nested (`app/gradle.properties`), or via an ignored file (`buildSrc/.gitignore` with `*`): the lint command never starts. Task 1 tests (real git).
2. A gate output or environment that would carry a secret: neither `run.fix["lint"]` nor any message holds the clone token or the rig's `GH_TOKEN`. Task 1 tests.
3. A lint that times out, that Gradle reports it could not run, a missing build variable, a busy build slot, a non-plain PR base, or an exception in the lint step: "not run" with Cleave's reason, never "failed", Push stays plain, the job ends `done` with its fix kept. Task 1 tests.
4. A job's message rebuilt from the stored run (the resend path) shows the same lint line and buttons; the dashboard card and panel agree with Telegram. Tasks 2-3 tests.
5. A lint that rewrites tracked files (auto-correct): "failed", since the pushed patch is not what passed. Task 1 test.

---

### Task 1: Lint the fix in the job

**Files:**
- Modify: `orchestrator/quality_gates.py` (new public `gate_findings`)
- Modify: `orchestrator/reviewer/fix.py` (`capture_fix` matches case-insensitively; new `exact_worktree`; new `lint_changes`)
- Modify: `orchestrator/reviewer/service.py` (`RepoContext`: `lint_command`, `build_env`)
- Modify: `orchestrator/reviewer/runner.py` (`BUILD_LOGIC`, `LINT_TIMEOUT`, `LINT_SLOT_WAIT`; `JobRunner.__init__(build_slot=)`; the lint step in `_finish`)
- Modify: `main.py` (`_reviewer_contexts` fills the fields; `JobRunner(..., build_slot=slot)`)
- Test: the existing test file of `quality_gates`, `tests/unit/test_reviewer_fix.py` (real git), `tests/unit/test_reviewer_runner.py`, `tests/unit/test_main_reviewer.py`

**Interfaces:**
- Produces: `quality_gates.gate_findings(output: str, *, strip_prefix: str = "", limit: int = 20, width: int = 300) -> list[str]` — the lines of `output` that `re.search(r"\S+\.\w+:\d+(?::\d+)?")` matches, stripped, with `strip_prefix` removed where a line contains it, the first `limit`, each cut to `width` with `"…"` appended when cut.
- Produces: `fix.exact_worktree(worktree: Path, *, timeout: float = 300.0) -> str` — after `capture_fix`: `git clean -ffdqx` through the module's hardened `_git`, then `git status --porcelain -z --ignored=matching --untracked-files=all`; returns `""` when no `??` or `!!` entry is left, else the first such path. `fix.lint_changes(worktree: Path, *, timeout: float = 300.0) -> str` — the first tracked path whose worktree content differs from the index (`git diff --name-only -z`), `""` when none.
- Produces: `RepoContext.lint_command: str = ""`, `RepoContext.build_env: tuple[str, ...] = ()`; `runner.BUILD_LOGIC = ("*.gradle", "*.gradle.kts", "gradle.properties", "*/gradle.properties", "gradlew", "gradlew.bat", "gradle/*", "buildSrc/*", "*/buildSrc/*", "build-logic/*")`; `runner.LINT_TIMEOUT = 1800`; `runner.LINT_SLOT_WAIT = 1800` (seconds).
- Produces: `run.fix["lint"]`, present only when a lint command is configured and the fix is non-empty: `{"result": "passed"}`, `{"result": "failed", "reason": str, "lines": list[str]}` or `{"result": "not run", "reason": str, "lines": list[str]}`. `reason` is Cleave's own English text, listed with `N_` (Task 2 translates it); `lines` are raw, redacted output lines (finding lines, or the last lines of the output when none), never translated. Reasons, exactly: `"the lint found problems"`, `"the lint rewrote {path}"`, `"the fix touches protected files"`, `"the job left a file outside the fix: {path}"`, `"build variable {name} is not set in the daemon's environment"`, `"the PR's base is not a plain branch name"`, `"the build slot stayed busy"`, `"the lint timed out"`, `"the lint could not run: {why}"` (`why` = `GateResult.could_not_run`), `"internal error: {cls}"`. Placeholders are filled when stored: `reason` is the filled English text. Task 2 renders it with `tg_i18n.detail()`, the codebase's pattern for reasons composed at run time: the reasons without a field get catalogue entries and so are never sent to the model; a reason with a field (a path, a name, Gradle's why) is marked for translation as `detail()` does today.

- [ ] **Step 1: Write the failing tests.**
  - `gate_findings`: one finding in three lines → that line; 30 → 20; a 400-char line → 300 + `"…"`; `strip_prefix="/w/"` turns `/w/app/A.kt:3:1: x` into `app/A.kt:3:1: x`; none → `[]`.
  - `test_reviewer_fix.py`, real git (as its existing tests build repos): `capture_fix` with protected patterns `BUILD_LOGIC` lists `app/build.gradle`, `gradle/wrapper/gradle-wrapper.properties`, `BUILDSRC/BUILD.GRADLE.KTS`, `app/gradle.properties`; a `.github/**` pattern matches `.GitHub/workflows/x.yml`. `exact_worktree`: after `capture_fix`, an ignored `local.properties` and a `buildSrc/.gitignore` (`*`) with `buildSrc/build.gradle` are removed and `""` is returned; the staged fix is still there. `lint_changes`: a tracked file edited after `git add -A` → its path.
  - Runner (the rig fakes `capture_fix` like `require_clean`: give the context `lint_command`/`build_env` and the runner `build_slot`; make the fake compute `protected` with the real case-insensitive matching; the rig's `ENV` has no `PATH`, so lint commands use shell builtins or the test adds `PATH`). Each test name contains `lint`:
    - `test_lint_passes`: `lint_command=":"` → `{"result": "passed"}`.
    - `test_lint_failure_keeps_the_finding_lines`: `lint_command="echo '<worktree>/app/A.kt:3:1: too long [MaxLineLength]'; exit 1"` → `"failed"`, reason `"the lint found problems"`, lines `["app/A.kt:3:1: too long [MaxLineLength]"]` (prefix stripped).
    - `test_lint_never_runs_on_protected_files`: the fake capture reports a protected path; the lint command would create a marker → no marker, `"not run"`, reason `"the fix touches protected files"`; and `rig.captured` shows the patterns passed are `address_protected + BUILD_LOGIC`.
    - `test_lint_waits_for_an_exact_worktree`: `exact_worktree` returns a path → `"not run"`, `"the job left a file outside the fix: <path>"`, no command; and when it returns `""`, it ran before the command (call order).
    - `test_lint_output_and_environment_hold_no_secret`: `lint_command="echo <clone token>; env; exit 1"` → neither the clone token nor `ghp_not_real` (the rig's `GH_TOKEN`) is in `run.fix` or the stored run.
    - `test_lint_that_cannot_run_is_not_a_failure` (parametrized): `LINT_TIMEOUT` patched small with `sleep 5`; output `Task 'detekt' not found in root project 'x'.` exit 1; a `build_env` name missing; a PR base `x$(touch m)` (and no `m` created); the slot held by the test with `LINT_SLOT_WAIT` patched small; `run_command` raising → each `"not run"` with its reason, the job `done`, `run.fix` files kept, the slot released.
    - `test_lint_that_rewrites_files_fails`: `lint_changes` returns a path → `"failed"`, `"the lint rewrote <path>"`.
    - `test_no_lint_command_no_lint`: `""` → no `"lint"` key; the patterns are `address_protected` alone.
    - `test_lint_holds_the_build_slot`: spy on the runner's command call (as `test_skillflow_publish.py`'s `spy_gates` does) and assert the slot is held during it.
    - `test_lint_base_placeholder`: `{base}` in the command becomes `prepared.pr.base`.
  - `test_main_reviewer.py`: `skill_flow.gates.lint` set → `lint_command`; `skill_flow.gates` empty with `linting.run_command` set → that; gates with test and build but no lint, plus `linting.run_command` → `""`; `build_env` from `skill_flow.build_env`; the recorded `JobRunner` got `build_slot` = the skill runner's slot.

- [ ] **Step 2: Run them to verify they fail.** Run: `timeout 300 <main checkout>/.venv/bin/python -m pytest tests/unit/test_reviewer_runner.py tests/unit/test_reviewer_fix.py tests/unit/test_main_reviewer.py -q -k "lint or protected or exact"` plus the `gate_findings` test. Expected: FAIL.

- [ ] **Step 3: Implement.**
  - `capture_fix`: match `path.casefold()` against `pattern.casefold()` (the host's file system ignores case).
  - `main.py`: `lint_command=gate_commands(repo_cfg).get("lint", "")`, `build_env=tuple(repo_cfg.skill_flow.build_env)`; `JobRunner(..., build_slot=slot)`.
  - `_finish`, FIX_KINDS: protected patterns are `ctx.cfg.process.address_protected` plus `BUILD_LOGIC` when `ctx.lint_command` is set. Then, for a non-empty fix with a lint command, the lint step, wrapped so that any exception becomes `"not run"`, `"internal error: <Class>"` (logged with the class only) and the job goes on to settle as today:
    1. a protected file → not run;
    2. `config.branch_name.not_plain(prepared.pr.base)` (the check the skill flow uses for bases) → not run;
    3. `exact_worktree` returns a path → not run;
    4. environment `skill_env(self._environ, list(ctx.build_env), *ctx.commit_author, cleave_attribution=ctx.cleave_attribution)`; `MissingBuildVariable` → not run;
    5. wait for the slot at most `LINT_SLOT_WAIT` (`asyncio.wait_for(slot.acquire(), …)`; no slot: no wait); timed out → not run; release in `finally`;
    6. run `orchestrator.reviewer.commands.run_command(["/bin/sh", "-c", command], cwd=paths.worktree, env=env, timeout=LINT_TIMEOUT)` with `{base}` replaced; redact the whole stdout+stderr; a timeout → not run; else build a `GateResult("lint", command, returncode, True, output)` for `could_not_run` → not run;
    7. exit 0 → `lint_changes` → a path: failed (rewrote), else passed; non-zero → failed, `"the lint found problems"`;
    8. `lines`: `gate_findings(output, strip_prefix=f"{paths.worktree}/")`, or the last 15 lines of the output (each ≤ 300 chars) when there is none.
  - The lint runs after `capture_fix` and after the run directory is archived, so nothing the build writes reaches the patch or the kept run.

- [ ] **Step 4: Run the reviewer tests.** Run: `timeout 600 <main checkout>/.venv/bin/python -m pytest tests/unit -q -k "reviewer or quality_gates or main"` Expected: PASS.

- [ ] **Step 5: Commit** — `fix(reviewer): lint a fix before it is offered for push`

---

### Task 2: Telegram, the push step, the dashboard data and the docs

**Files:**
- Modify: `orchestrator/reviewer/fix.py` (`needs_anyway`)
- Modify: `orchestrator/reviewer/messages.py` (`_change`, a lint line beside `_protected_line`, `_push_command`, `fix_buttons`)
- Modify: `orchestrator/reviewer/posting.py` (`_push_fix` refusal; the replies-post refusal ~624-629 that tells the operator which push to reply)
- Modify: `orchestrator/reviewer/replies.py` (~225-228, the push-anyway confirmation)
- Modify: `orchestrator/reviewer/service.py` (`_fix_info` ~181-189: add `"needs_anyway"` and `"lint"`)
- Modify: `orchestrator/tg_uk/reviewer.py`
- Modify: `config/schemas.py` comment at `address_protected` (~451: "never pushed" is wrong — pushed only on "push anyway"; and with a lint gate, also never linted)
- Modify: `docs/telegram.md` (examples ~172-174, 254, 270, 555, 566; rows ~410, 411, 429), with a paragraph on what to list in `address_protected` when a lint gate is set: included builds, custom detekt or Android Lint rule modules, in-repo annotation processors — Gradle files are always protected then
- Test: `tests/unit/test_reviewer_messages.py`, the push tests (`test_reviewer_push.py` / `test_reviewer_posting.py`), `tests/unit/test_reviewer_replies.py`, `tests/unit/test_reviewer_service.py`, `tests/unit/test_tg_i18n.py`

**Interfaces:**
- Consumes: `run.fix["lint"]` from Task 1.
- Produces: `fix.needs_anyway(fix: dict) -> bool` — `bool(fix.get("protected")) or fix.get("lint", {}).get("result") == "failed"`; every place that today decides "push anyway" from `fix.get("protected")` uses it. `_fix_info` gains `"needs_anyway": bool` and `"lint": run.fix.get("lint")`.

- [ ] **Step 1: Write the failing tests.**
  - The change summary: passed → `fix: 1 file, +1 −0 — lint passed, not built or tested here`; otherwise today's text.
  - The lint line: failed → `Lint failed on the fix: {why}. Cleave pushes it only on "push anyway".` then at most 5 of `lines`, raw; not run → `Lint not run on the fix: {why}` then at most 5 lines; `{why}` is the stored reason through `detail()` (translated from the catalogue, never by the model); passed or absent → no line. Raw lines carry no translation mark.
  - Buttons: lint failed, no protected files → "Push anyway…" / "Push anyway + reply all…".
  - `push_fix` without `anyway` on a lint-failed fix → `The fix failed lint: Cleave pushes it only on "push anyway". Nothing was done.`; with `anyway` → pushed. The replies-post refusal names `"push anyway"` for it.
  - The confirmation: `Push the fix that failed lint to #{number}?` / `…, then post every drafted reply?`; protected files keep their text (both: the protected one).
  - `_fix_info` carries `needs_anyway` and `lint`.
  - The resend path rebuilds the same lint line and buttons from a stored run.
  - The catalogue tests pass with every new text.

- [ ] **Step 2: Run them to verify they fail.**
- [ ] **Step 3: Implement**, reusing the protected-files paths through `needs_anyway`.
- [ ] **Step 4: Update the docs and the schema comment.**
- [ ] **Step 5: Run.** `timeout 600 <main checkout>/.venv/bin/python -m pytest tests/unit -q -k "reviewer or telegram or tg_i18n"` Expected: PASS.
- [ ] **Step 6: Commit** — `fix(reviewer): hold a fix that failed lint for "push anyway"`

---

### Task 3: The dashboard

**Files:**
- Modify: `dashboard/static/js/review-actions.js` (`fixButtons`, the panel's push ~82-84; `lintConfirm()` beside `protectedConfirm`)
- Modify: `dashboard/static/js/reviews-board.js` (`pushLabel` ~333-336 from `needs_anyway`)
- Modify: `dashboard/static/js/reviews.js` (`fixHtml` ~394-407: the lint result and all its lines, through `esc()`; the "not built or tested by Cleave" wording when lint passed)
- Modify: `docs/dashboard.md` (~294, ~331)
- Test: `tests/js/review-actions.test.mjs`, `tests/js/reviews-board.test.mjs` (and the panel's test file if one exists)

- [ ] **Step 1: Write the failing tests**: lint failed, no protected files → "Push anyway…", `anyway: true`, confirm `The fix failed lint. Push it anyway?`; protected keeps `protectedConfirm`; lint passed → "Push"; the card's push label follows `needs_anyway`; the panel shows the lint result and lines escaped.
- [ ] **Step 2: Run them to verify they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Update `docs/dashboard.md`.**
- [ ] **Step 5: Run the JS tests and the whole Python suite.** Expected: JS pass; Python only the controller's known base failure.
- [ ] **Step 6: Commit** — `fix(dashboard): push anyway for a fix that failed lint`

---

## Deploy gate (controller, not a task)

With this branch, no fix is linted until the live repo's `reviewer.process.lint_paths` is set. Set it to the app module's source sets only (never the repo's detekt rules module or any build-logic module), at the operator's word, with the restart.
