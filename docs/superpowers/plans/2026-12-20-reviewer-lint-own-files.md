# A reviewer fix fails lint only on findings in its own files — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A base branch that already fails lint no longer makes every reviewer fix "lint failed". Only findings in the files the fix changes hold it for "push anyway"; findings elsewhere are reported but do not hold it.

**Architecture:** In `orchestrator/reviewer/runner.py` `_run_lint`, after a non-zero exit, the finding lines are split into the fix's own (a line that names one of the fix's paths followed by `:<line>`) and the rest. Own findings → `failed`. Only findings elsewhere → the rewrite check, then `passed` with how many findings are elsewhere and their first lines. Telegram, the dashboard panel and the docs say so.

**Tech Stack:** Python 3, asyncio, pytest; dashboard JS (`tests/js/*.test.mjs`, `node --test tests/js/*.test.mjs`).

**Spec:** none written; the operator's word on 2026-12-20 ("роби зміну для lint") answered this proposal: count as a failure only findings in the fix's own files, and show the rest as "the base already has N". Why: the live lint on clean develop failed on 2 findings in a test file the fix would not touch, so with `lint_paths` set every fix would read "lint failed" and need "push anyway".

## Global Constraints

- The repo is public: no real ticket keys, company or app names, colleagues' logins, PR numbers, commit hashes or absolute `/Users/...` paths in any committed file. Use `ACME-1`, `acme/app`, `app/src/A.kt`.
- Tests from the worktree root: `<main checkout>/.venv/bin/python -m pytest …` under `timeout`; the process may hang after its summary line.
- New Telegram texts go through `tr()` (counts through `count(n, "finding")`, as elsewhere) with Ukrainian in `orchestrator/tg_uk/reviewer.py`; `tests/unit/test_tg_i18n.py` stays green. Lint lines stay raw, unmarked (`fill(line, {})`), as today.
- Lint text on the dashboard always through `esc()`.
- Comments say why, docstrings say what; match surrounding style.
- Commits: `fix(reviewer): <what>`, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Never touch the main checkout (`~/Cleave`) or the live config.

## Review Focus

1. A finding in a fix file named by an absolute path (detekt prints the worktree's path) or with a `file://` prefix (Kotlin compiler `e:`/`w:` lines) counts as the fix's own.
2. A path that is a suffix or prefix of another (`A.kt` vs `BA.kt`, `app/src/A.kt` vs `app/src/A.kt.bak`) is not mistaken for the fix's file.
3. A non-zero exit with no finding line at all stays `failed` ("the lint found problems"), unless the build tool reports it could not run (unchanged).
4. Only-elsewhere findings plus a lint that rewrote a tracked file → `failed` (the rewrite check runs on that path too).
5. A stored fix from before this change (`{"result": "passed"}` with no count) renders exactly as today in Telegram and on the dashboard.

---

### Task 1: Split findings into the fix's own and the rest

**Files:**
- Modify: `orchestrator/reviewer/runner.py` (`_run_lint`; a small module helper)
- Modify: `orchestrator/reviewer/messages.py` (`_change`, the lint line)
- Modify: `orchestrator/tg_uk/reviewer.py`
- Modify: `dashboard/static/js/reviews-board.js` (`lintHtml`) and, if the panel's sub-line lives there, `dashboard/static/js/reviews.js`
- Modify: `docs/telegram.md` (the "Linting a fix" section and the examples), `docs/dashboard.md` (the panel's lint block)
- Test: `tests/unit/test_reviewer_runner.py`, `tests/unit/test_reviewer_messages.py`, `tests/js/reviews-board.test.mjs`

**Interfaces:**
- Produces: `runner.names_a_path(line: str, paths: Iterable[str]) -> bool` — True when `line` holds one of `paths` immediately followed by `:` and a digit, and the character before it is the line's start, whitespace, `/` or `(`.
- Produces: `run.fix["lint"]` gains a shape: `{"result": "passed", "elsewhere": int, "lines": [str]}` — `elsewhere` is the number of finding lines in other files (all of them, not capped), `lines` their first 20 (as `gate_findings` gives them). A plain `{"result": "passed"}` stays valid. A `failed` for own findings has the reason `"the lint found problems in the fix's files"` (listed with `N_`) and only the own finding lines.

- [ ] **Step 1: Write the failing tests.**
  - `names_a_path`: `"app/src/A.kt:3:1: x"` with `["app/src/A.kt"]` → True; `"e: file://app/src/A.kt:3:5 y"` → True; `"(A.kt:3)"` with `["A.kt"]` → True; `"app/src/BA.kt:3:1"` with `["app/src/A.kt"]` → False; `"app/src/A.kt.bak:3:1"` → False; `"see app/src/A.kt here"` → False.
  - Runner (each name contains `lint`), with the fix's file `app/src/A.kt` and a command that prints `$PWD/<path>:<n>:1: msg [Rule]` lines and exits 1:
    - `test_lint_fails_on_a_finding_in_the_fixs_file`: one line on `app/src/A.kt`, one on `app/src/test/B.kt` → `failed`, reason `"the lint found problems in the fix's files"`, lines only the `A.kt` one.
    - `test_lint_passes_when_findings_are_only_elsewhere`: two lines on `app/src/test/B.kt` → `{"result": "passed", "elsewhere": 2, "lines": [both]}`.
    - `test_lint_counts_all_findings_elsewhere`: 25 lines elsewhere → `elsewhere == 25`, 20 lines kept.
    - `test_lint_elsewhere_with_a_rewrite_fails`: only elsewhere findings and `lint_changes` returns a path → `failed`, `"the lint rewrote <path>"`.
    - `test_lint_without_finding_lines_still_fails`: exit 1, no finding line, nothing the build tool calls could-not-run → `failed`, `"the lint found problems"` (unchanged).
  - Messages: passed with `elsewhere=2` → the change summary says `lint passed on its files (2 findings elsewhere), not built or tested here` and a line `Lint findings in other files:` follows with at most 5 raw lines; plain passed → today's text and no line (Review Focus 5); Ukrainian entries present.
  - JS: `lintHtml({result: "passed", elsewhere: 2, lines: [...]})` shows `Lint passed on the fix's files; 2 findings in other files:` and the lines, escaped; `lintHtml({result: "passed"})` → `''` as today.

- [ ] **Step 2: Run them to verify they fail.**

- [ ] **Step 3: Implement.** In `_run_lint`, after `findings` and the could-not-run check: on a non-zero exit with findings, split with `names_a_path(line, changed)` (the lines already have the worktree prefix stripped; count the elsewhere lines from an uncapped `gate_findings` call). Own → `failed` with the own lines. None own → `lint_changes` → a path: `failed` (rewrote); else `passed` with `elsewhere` and the lines. A non-zero exit with no finding line keeps today's `failed`.

- [ ] **Step 4: Update the docs** (`docs/telegram.md`, `docs/dashboard.md`): what counts as the fix's own finding, and what "passed on its files" means.

- [ ] **Step 5: Run.** Focused files, `node --test tests/js/*.test.mjs`, then the whole Python suite once. Expected: only the known base failure `tests/integration/test_jira_adapter.py::test_build_jql_ands_multiple_trigger_labels` (and `test_config_organization` only if pytest's tmp dir number contains `12`).

- [ ] **Step 6: Commit** — `fix(reviewer): a fix fails lint only on findings in its own files`
