# Lint a reviewer fix before it is offered for push — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An address or findings job's fix is linted with the repo's lint gate before Push is offered; a fix that fails lint is pushed only on "push anyway".

**Architecture:** After `capture_fix` writes a job's patch (`orchestrator/reviewer/runner.py` `_finish`), the job runner runs the repo's lint gate command (the skill flow's `gates.lint`, else `linting.run_command`) in the job's worktree, inside the daemon's build slot, with the build environment the skill flow's gates get (no forge, tracker or Telegram secret). The result is kept on the fix (`run.fix["lint"]`). The message, the buttons, the dashboard and the push step treat a failed lint as they treat protected files today. A fix that touches build logic (Gradle files, or a repo's `reviewer.process.address_protected` patterns) is never linted: linting runs the repo's build scripts, and the fix was written by a session that reads untrusted PR comments in a sandbox without builds.

**Tech Stack:** Python 3, asyncio, pytest; dashboard JS (node test runner, `tests/js/*.test.mjs`).

**Spec:** none written; this plan holds the decisions. Why: on 2026-12-17 a line pushed by the reviewer's own fix (`push_fix` builds nothing; the message says "not built or tested here") broke the repo's lint on the base branch; every skill run built on that base then failed its lint gate. The operator chose option (a): lint before push, with build files protected and "push anyway" on a failure.

## Global Constraints

- The repo is public: no real ticket keys, company or app names, colleagues' logins, PR numbers, commit hashes or absolute `/Users/...` paths in any committed file. Use `ACME-1`, `acme/app`, `octo`.
- Tests from the worktree root with the main checkout's interpreter: `<main checkout>/.venv/bin/python -m pytest …` under `timeout`; the process may hang after its summary line. JS: `node --test tests/js/` (see how existing JS tests are run in `tests/js/`).
- Every new Telegram text goes through `tr()` and gets its Ukrainian entry in `orchestrator/tg_uk/reviewer.py` (follow the file's style and the existing entries' wording); lint output and file paths are relayed untranslated.
- A token never reaches a message, the stored run or a log: redact with `ctx.clone.redact` before any cut.
- Comments say why, docstrings say what; match surrounding style.
- Commits: `fix(reviewer): <what>`, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Never touch the main checkout (`~/Cleave`) or the live config. Do not edit `orchestrator/skillflow/*` (another branch changes it): import from it only.

## Review Focus

1. A fix that touches a build-logic or protected file: the lint command never starts (assert the fake command runner saw no call), the fix needs "push anyway". Task 1 test.
2. A gate output carrying the forge token: neither `run.fix["lint"]` nor any message holds it. Task 1 test.
3. A lint that times out, or that Gradle reports it could not run (`GateResult.could_not_run`), or a missing build variable: the result is "not run" with the reason, never "failed", and Push stays a plain Push. Task 1 test.
4. A job's message rebuilt from the stored run after a restart (the resend path) shows the same lint line and buttons. Task 2 test.
5. The build slot is released when the lint command raises. Task 1 test.

---

### Task 1: Lint the fix in the job

**Files:**
- Modify: `orchestrator/quality_gates.py` (new public `gate_findings`)
- Modify: `orchestrator/reviewer/service.py` (`RepoContext`: three new fields)
- Modify: `orchestrator/reviewer/runner.py` (`JobRunner.__init__`: `build_slot`; `_finish`: protected patterns and the lint run)
- Modify: `main.py` (`_reviewer_contexts` fills the new fields; `JobRunner(...)` gets the daemon's build slot `slot`)
- Test: `tests/unit/test_quality_gates.py` (or the existing file that tests `GateResult`), `tests/unit/test_reviewer_runner.py`, `tests/unit/test_main_reviewer.py`

**Interfaces:**
- Produces: `quality_gates.gate_findings(output: str, *, limit: int = 20, width: int = 300) -> list[str]` — the lines of `output` that `re.search(r"\S+\.\w+:\d+(?::\d+)?")` matches, stripped, the first `limit`, each cut to `width` with `"…"` appended when cut.
- Produces: `RepoContext.lint_command: str = ""`, `RepoContext.build_env: tuple[str, ...] = ()`, and the module constant `runner.BUILD_LOGIC = ("*.gradle", "*.gradle.kts", "gradle.properties", "gradlew", "gradlew.bat", "gradle/*", "buildSrc/*", "build-logic/*")`.
- Produces: `run.fix["lint"]`, present only when a lint command is configured and the fix is non-empty: `{"result": "passed"}`, `{"result": "failed", "detail": str}` or `{"result": "not run", "detail": str}`.

- [ ] **Step 1: Write the failing tests.**
  - `gate_findings`: a 3-line output with one `src/Foo.kt:12:5: x [Rule]` line → `["src/Foo.kt:12:5: x [Rule]"]`; 30 finding lines → 20; a 400-char finding line → 300 chars + `"…"`; no finding → `[]`.
  - Runner (model on the existing fix-job tests in `tests/unit/test_reviewer_runner.py`; the lint command is a real `/bin/sh` command in the test, as the skill flow's gate tests do):
    - `test_a_fix_is_linted_and_passes`: `lint_command="true"` → `run.fix["lint"] == {"result": "passed"}`.
    - `test_a_fix_that_fails_lint_keeps_the_findings`: `lint_command="echo 'app/A.kt:3:1: too long [MaxLineLength]'; exit 1"` → result `"failed"`, detail contains `app/A.kt:3:1`.
    - `test_a_fix_touching_build_logic_is_never_linted`: the session's change edits `app/build.gradle`; `lint_command` writes a marker file → the marker does not exist, `run.fix["protected"]` contains `app/build.gradle`, `run.fix["lint"] == {"result": "not run", "detail": "the fix touches protected files"}`.
    - `test_lint_output_is_redacted`: the lint command echoes the clone's token and fails → the token is in neither `run.fix["lint"]["detail"]` nor the stored run.
    - `test_lint_that_cannot_run_is_not_a_failure` (parametrized): a timeout (patch the timeout small, command `sleep 5`), output `Task 'detekt' not found in root project` with exit 1, and a `build_env` name missing from the environment → `"not run"` with a detail naming why.
    - `test_no_lint_command_no_lint`: `lint_command=""` → no `"lint"` key; Gradle files are not added to the protected patterns.
    - `test_the_build_slot_is_held_during_lint_and_released_after_an_error`: a semaphore of 1 passed as `build_slot`; the lint command checks it is held (as `test_the_slot_is_held_during_the_gates` does for the skill flow); a lint that raises releases it.
    - `{base}` in `lint_command` becomes the PR's base branch (`prepared.pr.base`).
  - `test_main_reviewer.py`: a repo with `skill_flow.gates.lint` set gets it as `lint_command` and its `skill_flow.build_env` as `build_env`; with only `linting.run_command`, that is used; with neither, `""`.

- [ ] **Step 2: Run them to verify they fail.** Run: `timeout 300 <main checkout>/.venv/bin/python -m pytest tests/unit/test_reviewer_runner.py tests/unit/test_main_reviewer.py -q -k "lint"` (and the `gate_findings` test). Expected: FAIL.

- [ ] **Step 3: Implement.**
  - `main.py` `_reviewer_contexts`: `lint_command=gate_commands(repo_cfg).get("lint", "")` (`orchestrator.skillflow.gates.gate_commands`), `build_env=tuple(repo_cfg.skill_flow.build_env)`. `JobRunner(..., build_slot=slot)`; `slot` is already built before the runner (`build_env.build_slot(global_config)`).
  - `JobRunner.__init__(..., build_slot: asyncio.Semaphore | None = None)`.
  - `_finish`, FIX_KINDS: patterns for `capture_fix` are `ctx.cfg.process.address_protected` plus `BUILD_LOGIC` when `ctx.lint_command` is set. Then, when the fix is non-empty and `ctx.lint_command` is set: a protected file in the fix → `{"result": "not run", "detail": "the fix touches protected files"}` and no command runs; otherwise the environment is `skill_env(self._environ, list(ctx.build_env), *ctx.commit_author, cleave_attribution=ctx.cleave_attribution)` (`orchestrator.skillflow.session`; `MissingBuildVariable` → "not run: build variable <NAME> is not set in the daemon's environment"), the command is `ctx.lint_command.replace("{base}", prepared.pr.base)`, and it runs once through `orchestrator.skillflow.gates.run_gates(paths.worktree, {"lint": command}, env, changed_files=[])` inside `self._build_slot` (none: no slot). The result: passed → `{"result": "passed"}`; `could_not_run` or a timeout → `{"result": "not run", "detail": <why>}`; otherwise `{"result": "failed", "detail": <the redacted output's gate_findings joined by newlines, or its last 600 characters when none>}`. Redact (`ctx.clone.redact`) the whole output before `gate_findings` or the cut. Save with the run as `run.fix` is saved today.
  - The lint runs after `capture_fix`, so nothing the build writes reaches the patch.

- [ ] **Step 4: Run the reviewer tests.** Run: `timeout 600 <main checkout>/.venv/bin/python -m pytest tests/unit -q -k "reviewer or quality_gates or main"` Expected: PASS.

- [ ] **Step 5: Commit** — `fix(reviewer): lint a fix before it is offered for push`

---

### Task 2: Telegram, the push step and the docs

**Files:**
- Modify: `orchestrator/reviewer/messages.py` (`_change`, a lint line beside `_protected_line`, `_push_command`, `fix_buttons`)
- Modify: `orchestrator/reviewer/posting.py` (`_push_fix` refusal)
- Modify: `orchestrator/reviewer/replies.py` (~225-228, the push-anyway confirmation)
- Modify: `orchestrator/tg_uk/reviewer.py` (Ukrainian entries)
- Modify: `docs/telegram.md` (the message examples ~254/270/555 and the `push` row ~410), the reviewer config doc that describes `address_protected` (find it), with one sentence that Gradle files count as protected when a lint gate is configured
- Test: `tests/unit/test_reviewer_messages.py`, `tests/unit/test_reviewer_push.py` or `test_reviewer_posting.py`, `tests/unit/test_reviewer_replies.py`, `tests/unit/test_reviewer_language.py`

**Interfaces:**
- Consumes: `run.fix["lint"]` from Task 1.
- Produces: `fix.needs_anyway(fix: dict) -> bool` in `orchestrator/reviewer/fix.py` — `bool(fix.get("protected")) or fix.get("lint", {}).get("result") == "failed"`; every place that today checks `fix.get("protected")` to decide "push anyway" uses it.

- [ ] **Step 1: Write the failing tests.**
  - The change summary: lint passed → `fix: 1 file, +1 −0 — lint passed, not built or tested here`; failed or not run or no lint → today's `… — not built or tested here`.
  - The lint line: failed → `Lint failed on the fix: Cleave pushes it only on "push anyway".` followed by the detail lines; not run → `Lint not run on the fix: <detail>`; passed or absent → no line.
  - Buttons: a fix whose lint failed (no protected files) gets "Push anyway…" (and "Push anyway + reply all…" with replies), never a plain Push.
  - `push_fix` without `anyway` on a lint-failed fix → refused with `The fix failed lint: Cleave pushes it only on "push anyway". Nothing was done.`; with `anyway` → pushed.
  - The confirmation for a lint-failed fix: `Push the fix that failed lint to #{number}?` / `Push the fix that failed lint to #{number}, then post every drafted reply?` (protected files keep their text; both protected and failed: the protected text).
  - Every new string has a Ukrainian entry (the language test that checks the catalogue).
  - Review Focus 4: the job's message rebuilt from a stored run that has `fix["lint"]` (the resend path) carries the same line and buttons.

- [ ] **Step 2: Run them to verify they fail.**

- [ ] **Step 3: Implement**, reusing the existing protected-files code paths through `needs_anyway`.

- [ ] **Step 4: Update the docs** (examples show the lint part; the `push` row names the lint refusal).

- [ ] **Step 5: Run the reviewer and Telegram tests.** Run: `timeout 600 <main checkout>/.venv/bin/python -m pytest tests/unit -q -k "reviewer or telegram or language"` Expected: PASS.

- [ ] **Step 6: Commit** — `fix(reviewer): hold a fix that failed lint for "push anyway"`

---

### Task 3: The dashboard

**Files:**
- Modify: `dashboard/static/js/review-actions.js` (`fixButtons`, the panel's push at ~82-84)
- Modify: `docs/dashboard.md` (the Reviews view's push buttons)
- Test: `tests/js/review-actions.test.mjs`

- [ ] **Step 1: Write the failing tests**: a `detail.fix` with `lint: {result: "failed", detail: "…"}` and no protected files → the button is "Push anyway…" with `anyway: true` and the confirm text `The fix failed lint. Push it anyway?`; protected files keep `protectedConfirm`; lint passed → plain "Push".
- [ ] **Step 2: Run them to verify they fail.**
- [ ] **Step 3: Implement** (a `lintConfirm()` beside `protectedConfirm`; the dashboard's API already passes `run.fix` through — check `dashboard/reviews_api.py` and pass `lint` if it filters keys).
- [ ] **Step 4: Update `docs/dashboard.md`.**
- [ ] **Step 5: Run the JS tests and the whole Python suite.** Expected: JS pass; Python only the controller's known base failures.
- [ ] **Step 6: Commit** — `fix(dashboard): push anyway for a fix that failed lint`
