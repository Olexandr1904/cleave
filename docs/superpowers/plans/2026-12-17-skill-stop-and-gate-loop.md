# Skill stop with a change, and the gate loop — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Two runs parked "waiting for you" loop on every Approve without making progress; make Approve move them on.

**Architecture:** (1) A turn that ends with the skill's own stop (`stopped: <condition>`) while the worktree holds a change parks in the commit step, as a change written before plan approval already does, so Approve publishes it. (2) In the gates step, a fix turn that commits nothing ends the loop at once (after the gates ran again on the same commit, so a flaky gate can still pass), and the stop message carries the finding lines and the session's answer. (3) The fix request allows fixing a failure the base branch already has, in a commit of its own.

**Tech Stack:** Python 3, asyncio, pytest (unit rig `tests/unit/skillflow_rig.py`).

**Spec:** none written; this plan holds the decisions. Why, from two live runs on 2026-12-17:
- Run A: the skill implemented the approved part of a plan, then ended `ACME-1 | stopped: too-large | … | needs user: yes` with the change committed in its worktree. `runner.py` parks every `stopped` outcome in the work step with no reason; Approve then says "ok" to the session, which answers "ready for Cleave to publish" under the same stop line. Six turns, nothing published.
- Run B: the lint gate failed on three findings in a file the change does not touch (they are on the base branch). Each fix turn declined, by the skill's own scope rule, and committed nothing; the loop still ran the gates again for both rounds, and every Approve did the same (8 fix turns, 12 lint runs). The stop message showed only the last 600 characters of Gradle's output: no finding, and not the session's answer, which asked the operator what to do.
- The operator chose (2026-12-17): fix both loops; allow the session to fix failures already on the base, in a commit of its own named in the PR description ("variant a").

## Global Constraints

- The repo is public: no real ticket keys, company or app names, colleagues' logins, PR numbers, commit hashes or absolute `/Users/...` paths in any committed file. Use the tests' names: `ACME-1`, `acme/app`.
- Run tests from the worktree root with the main checkout's interpreter: `<main checkout>/.venv/bin/python -m pytest …`. The suite's process may hang after its summary line: run it under `timeout` and read the summary from a log.
- A stop reason is plain English and is never passed through `tr()` (docs/skill-flow.md, Language). Add no new `tr()` string: reuse existing ones.
- Match the surrounding style: comments say why, docstrings say what; no new module.
- Every behaviour change is reflected in `docs/skill-flow.md` in the same task.
- Commits: `fix(skillflow): <what>`, ending with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Never touch the main checkout (`~/Cleave`): the live daemon reads prompts and dashboard JS from it.

## Review Focus

1. A skill stop whose worktree cannot be read (CheckoutError), whose base is refused or gone: must park exactly as today (work step, empty reason), never fail the run. Task 1 test.
2. A gate that fails once and passes when run again with no new commit (flaky): the run must reach its PR, not stop. Task 2 test.
3. A gate whose output holds hundreds of `file:line` lines: the stop message stays bounded (at most 20 finding lines of at most 300 characters each). Task 2 test.
4. A fix turn that commits (the sha moves) but the gates still fail: the round cap still applies with the old reason. Task 2 test.
5. A reply (not Approve) to a run parked by Task 1 goes back to the session's work step with the reply, as for the existing "wrote code" stop. Task 1 test.

---

### Task 1: The skill's stop with a change parks in the commit step

**Files:**
- Modify: `orchestrator/skillflow/messages.py` (beside `WROTE_CODE`; `wrote_code_message` docstring)
- Modify: `orchestrator/skillflow/runner.py:677-681` (`_read_turn`, the `if end.kind == "stop":` branch)
- Modify: `docs/skill-flow.md` ("A turn's end" bullets, the messages table row "The skill stops")
- Test: `tests/unit/test_skillflow_runner.py`, `tests/unit/test_skillflow_runner_review.py`

**Interfaces:**
- Produces: `messages.stopped_with_change(condition: str) -> str` — returns `"the skill stopped with a change in the worktree: <condition>"`, or `"the skill stopped with a change in the worktree"` when `condition` is empty.

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_skillflow_runner.py`:
  - `test_a_skills_stop_with_a_change_waits_in_the_commit_step`: `Rig(tmp_path, texts=["ACME-1 | stopped: too-large | tested: partial | review: - | needs user: yes\nThe approved part is ready."])`, `rig.checkout.changed = True`. Assert `(run.state, run.phase, run.reason, run.outcome) == ("stopped", "commit", "the skill stopped with a change in the worktree: too-large", "stopped: too-large")`, `len(rig.llm.calls) == 1`, and the last sent text contains `"Approve publishes the change as it is"`.
  - `test_approve_publishes_a_skills_stop_with_a_change`: the same start, then Approve (drive it as the existing Approve tests of `tests/unit/test_skillflow_publish.py` do), with a description written and passing gates. Assert the second LLM call's prompt starts with `"Cleave will now publish this change."` and the run ends `pr_open`.
  - `test_a_reply_to_a_skills_stop_with_a_change_goes_to_the_session`: the same start, then a text reply `"keep going"`. Assert the run is queued back with `phase == "work"` and `pending == "keep going"`.
  - `test_a_skills_stop_whose_worktree_is_not_read_stops_as_before` (parametrized): (a) `rig.checkout.change_error = CheckoutError("boom")`; (b) `rig.checkout.changed = False`. Both: `(run.state, run.phase, run.reason) == ("stopped", "work", "")`.
  - In `tests/unit/test_skillflow_runner_review.py`, beside the test near line 487 (author answers a review with a stop, no change → work step): the same answer with `rig.checkout.changed = True` parks with `(run.state, run.phase) == ("stopped", "commit")` and `run.reason == "the skill stopped with a change in the worktree: low-confidence"`.

- [ ] **Step 2: Run them to verify they fail**

Run: `timeout 300 <main checkout>/.venv/bin/python -m pytest tests/unit/test_skillflow_runner.py tests/unit/test_skillflow_runner_review.py -q -k "stop"`
Expected: the new tests FAIL (phase `work`, reason `""`).

- [ ] **Step 3: Implement.** In the stop branch, before parking, find whether the worktree holds a change the way the result path below it does (`_worktree`, `_refused_base`, `_base_gone`, `repo.checkout.has_change(worktree, self._base(repo, run))`). A refused base, a base gone, or a `CheckoutError` counts as no change here (today's stop, no exception escapes). With a change: the review path calls `self._review_relayed(run, notes, "commit")`, an ordinary turn sets `run.phase = "commit"`; then `self._park(run, "stopped", stopped_with_change(condition), lambda r: wrote_code_message(r, text, notes, review or ""), buttons=True)`. Without one: exactly today's code. `condition` is the outcome with its leading `stopped` stripped, as `stop_message` already does with `_STOPPED`; expose that as a small helper in `messages.py` rather than duplicating the regex. Update `wrote_code_message`'s docstring: it serves both stops that hold a change.

- [ ] **Step 4: Update `docs/skill-flow.md`.** In "A turn's end": the skill's stop with a change in the worktree parks in the commit step with the reason `the skill stopped with a change in the worktree: <condition>`; Approve publishes the change as it is, a reply goes to the session. Add a messages-table row after "The skill stops": `— stopped, waiting for you: the skill stopped with a change in the worktree: <condition>`, its text, the notes path, "Approve publishes the change as it is; a reply goes to the session; Drop ends the run." | Approve, Drop.

- [ ] **Step 5: Run the skill-flow tests**

Run: `timeout 600 <main checkout>/.venv/bin/python -m pytest tests/unit -q -k "skillflow or handler_status or command_handler"`
Expected: PASS.

- [ ] **Step 6: Commit** — `fix(skillflow): publish on Approve when the skill stops with a change`

---

### Task 2: A fix turn that commits nothing ends the gate loop; findings first

**Files:**
- Modify: `orchestrator/skillflow/publish.py` (`_GATE_TAIL` area, `_gate_detail`, `PublishSteps._gates`)
- Modify: `docs/skill-flow.md` (the stop reasons list near "gates still failing after 2 rounds", and the gates part of "What Cleave checks before it publishes")
- Test: `tests/unit/test_skillflow_publish.py`

**Interfaces:**
- Consumes: `messages.relay(text: str, key: str) -> str` (already imported in `publish.py`).
- Produces: stop reason `"gates still failing: <names>; the fix turn committed nothing"` (names joined by `", "`, as the existing reason does).

- [ ] **Step 1: Write the failing tests** in `tests/unit/test_skillflow_publish.py`:
  - `test_a_fix_turn_that_commits_nothing_stops_at_once`: gates `{"test": "echo FAILED LoginTest; exit 1"}`, texts `[FIXED, "Committed.", "Out of scope: not mine to fix."]`, the sha never moves. Assert `(run.state, run.phase) == ("stopped", "gates")`, `run.reason == "gates still failing: test; the fix turn committed nothing"`, `len(rig.llm.calls) == 3`, and the last sent text contains both `"FAILED LoginTest"` and `"Out of scope: not mine to fix."`.
  - `test_a_flaky_gate_passes_when_run_again_after_a_fix_turn_with_no_commit`: gate `{"test": "test -f once.flag || { touch once.flag; exit 1; }"}`, the sha never moves. Assert the run ends `pr_open` with `len(rig.llm.calls) == 3`.
  - Update `test_gates_that_keep_failing_stop_the_run`: each fix turn moves `rig.checkout.sha` (via `rig.llm.after_call`), so the old reason `"gates still failing after 2 rounds: test"` and `len(rig.llm.calls) == 4` still hold; also assert the last sent text contains `"Tried again."` (the session's last answer).
  - `test_the_stop_message_puts_finding_lines_first`: a gate whose output is one line `/w/app/src/Foo.kt:428:34: Argument should be on a separate line [ArgumentListWrapping]` followed by 2000 characters of other text, then exit 1; assert the stop message contains `"Foo.kt:428:34"`.
  - `test_finding_lines_in_the_stop_message_are_bounded`: output of 100 lines `src/F{i}.kt:{i}:1: x [Rule]`; assert at most 20 of them appear in the stop message's finding block and none is longer than 300 characters.
  - Other existing tests that run several fix rounds with a sha that never moves (e.g. near lines 307, 461, 574): where the test means "fix turns that commit", make the sha move; list each changed test and why in your report.

- [ ] **Step 2: Run them to verify they fail**

Run: `timeout 300 <main checkout>/.venv/bin/python -m pytest tests/unit/test_skillflow_publish.py -q`
Expected: the new tests FAIL.

- [ ] **Step 3: Implement.**
  - `_gate_detail(failures)`: for each failure, its header line as today, then the finding lines of `output_tail` — lines matching `re.compile(r"\S+\.\w+:\d+(?::\d+)?")` (search), stripped, the first `_FINDING_LINES = 20`, each cut to `_FINDING_CHARS = 300` — then the tail as today (`[-_GATE_TAIL:]`). No finding line: as today.
  - `_gates`: keep the head the last failing gates judged and the session's last fix answer. When the gates fail on the same head as the previous failing run (the fix turn committed nothing), raise `Stop("gates still failing: <names>; the fix turn committed nothing", detail)` before the round check. The round-cap Stop keeps its reason. In both, `detail` is the redacted gate detail followed, after a blank line, by `relay(answer, run.ticket_id)` when there was a fix turn in this loop. Update the docstring.

- [ ] **Step 4: Update `docs/skill-flow.md`**: add the new reason to the stop reasons list with one sentence (the gates ran again on the same commit after the fix turn and still failed; Approve gives them all their rounds again); say the details are the failing gates' lines that name a file and line, the end of their output, and the session's last answer.

- [ ] **Step 5: Run the skill-flow tests**

Run: `timeout 600 <main checkout>/.venv/bin/python -m pytest tests/unit -q -k "skillflow or handler_status or command_handler"`
Expected: PASS.

- [ ] **Step 6: Commit** — `fix(skillflow): stop the gate loop when a fix turn commits nothing`

---

### Task 3: The fix request allows fixing what the base already fails

**Files:**
- Modify: `orchestrator/skillflow/prompts.py` (`fix_prompt`)
- Modify: `docs/skill-flow.md` (where the fix request is described)
- Test: `tests/unit/test_skillflow_prompts.py`

- [ ] **Step 1: Write the failing tests**:
  - `test_the_fix_request_allows_fixing_what_the_base_already_fails`: `fix_prompt([GateResult("lint", "./gradlew detekt", 1, True, "Foo.kt:1:1: x [Rule]")], Path("/n/d.md"))` contains exactly: `A failure the base branch already has, in code your change does not touch, is fixed too: the operator allows that edit. Make it a separate commit on this branch, apart from the ticket's change (never amend one into the other), and name it in the PR description.` (wording as changed by the final review's fix wave; first written as "A failure in code your change does not touch (the base branch already has it)…")
  - `test_the_fake_tests_fix_request_has_no_base_permission`: a `fix_prompt` with only the fake-tests failure does not contain `"the operator allows that edit"`.

- [ ] **Step 2: Run them to verify they fail**

Run: `timeout 300 <main checkout>/.venv/bin/python -m pytest tests/unit/test_skillflow_prompts.py -q`
Expected: FAIL.

- [ ] **Step 3: Implement**: in `fix_prompt`, when any failure is not the fake-tests check, put that sentence right after `_fix_instruction(failures)`.

- [ ] **Step 4: Update `docs/skill-flow.md`** where the fix request's content is described: one sentence on the permission and why (a base that fails a gate otherwise blocks every branch built on it).

- [ ] **Step 5: Run the whole unit suite**

Run: `timeout 900 <main checkout>/.venv/bin/python -m pytest tests --ignore=tests/e2e -q > <your scratch log> 2>&1; tail -3 <your scratch log>`
Expected: only the base failures the controller names.

- [ ] **Step 6: Commit** — `fix(skillflow): let a gate fix repair what the base already fails`
