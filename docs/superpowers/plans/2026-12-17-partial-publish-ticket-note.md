# A published skill stop tells the ticket and the operator — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When Approve publishes a change the skill stopped on, the ticket's status is not moved, the ticket gets a comment saying what the PR does and leaves open, and the operator gets a suggested ticket update in Telegram.

**Architecture:** A run "published as a stop" is one whose stored outcome is the skill's stop. For such a run, the commit prompt asks the session for two more files beside the PR description, and the commit check requires them. The tracker writes skip the status move and post the comment file's text with the PR link. The PR message says the status was left and relays the update file's text.

**Tech Stack:** Python 3, asyncio, pytest (rig `tests/unit/skillflow_rig.py`).

**Spec:** `docs/superpowers/specs/2026-12-17-partial-publish-ticket-note-design.md` (approved by the operator on 2026-12-17).

## Global Constraints

- The repo is public: no real ticket keys, company or app names, colleagues' logins, PR numbers, commit hashes or absolute `/Users/...` paths in any committed file. Use `ACME-1`, `acme/app`.
- Tests from the worktree root: `<main checkout>/.venv/bin/python -m pytest …` under `timeout`; the process may hang after its summary line.
- New Telegram lines of Cleave's own go through `tr()` and get Ukrainian entries in `orchestrator/tg_uk/skillflow.py`. Check with `tests/unit/test_tg_i18n.py`. The session's text is relayed through `model_text`. Stop and commit-check reasons stay plain English (no `tr()`).
- Text from the session's files reaches the tracker or Telegram only after `repo.checkout.redact`, and only then is cut.
- Comments say why, docstrings say what; no new module; match the surrounding style; `docs/skill-flow.md` covers every behaviour change.
- Commits: `fix(skillflow): <what>`, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Never touch the main checkout (`~/Cleave`).

## Review Focus

1. A `fixed` (or any non-stop) run is published exactly as today: the status moves, the comment is the bare `PR opened: <url>`, and no new file is required. Task 1 and Task 2 tests.
2. A ticket-comment or ticket-update file that is a symlink is never read (as `_description` does). Task 1 test.
3. A token in either file never reaches the tracker comment or Telegram. Task 2 test.
4. A run with no tracker configured still shows the suggested update in its PR message. Task 2 test.
5. A tracker comment that fails for such a run is reported as today, and the status is still not moved. Task 2 test.

---

### Task 1: The commit turn asks for the two files and the commit check requires them

**Files:**
- Modify: `orchestrator/skillflow/status.py` (`is_stop_outcome`; `read_turn_end` uses it)
- Modify: `orchestrator/skillflow/prompts.py` (`TICKET_COMMENT_FILE`, `TICKET_UPDATE_FILE`, `commit_prompt`)
- Modify: `orchestrator/skillflow/publish.py` (`_commit` passes the paths; `_commit_problem` checks the files; a reader like `_description` for each)
- Modify: `docs/skill-flow.md` (the commit step and the commit check's reasons)
- Test: `tests/unit/test_skillflow_status.py`, `tests/unit/test_skillflow_prompts.py`, `tests/unit/test_skillflow_publish.py`

**Interfaces:**
- Produces: `status.is_stop_outcome(outcome: str) -> bool`, the same test `read_turn_end` applies to call an outcome a stop.
- Produces: `prompts.TICKET_COMMENT_FILE = "ticket-comment.md"`, `prompts.TICKET_UPDATE_FILE = "ticket-update.md"`. Both live in the notes directory beside `DESCRIPTION_FILE`.
- Produces: `commit_prompt(description: Path, ticket_files: tuple[Path, Path] | None = None) -> str`. When `ticket_files` (comment, update) is given, this sentence is appended before "Answer with one line when done.", exactly: `The skill stopped before the ticket was done, so this PR is not the whole ticket. Also write, in English: to `{comment}`, a few lines for the ticket on what this PR does and what it leaves open; to `{update}`, how the operator should update the ticket (its summary, description, a split, its status). Cleave posts the first to the ticket with the PR link and sends the second to the operator; it does not move the ticket.`
- Produces: the publish mixin's `_ticket_text(repo, run, name: str) -> str` — the text of that notes file, `""` when it is missing or a symlink. Task 2 uses it.

- [ ] **Step 1: Write the failing tests.**
  - `is_stop_outcome`: `"stopped: too-large"`, `"**stopped:** x"` → True; `"fixed"`, `"unstopped"` → False.
  - `commit_prompt` with `ticket_files` contains the sentence with both paths. Without it, the prompt is unchanged (compare with today's exact text).
  - Publish, a run published as a stop: start from `ACME-1 | stopped: too-large | tested: partial | review: - | needs user: yes` with a change, then Approve, as `test_approve_publishes_a_skills_stop_with_a_change` in `tests/unit/test_skillflow_runner.py` does:
    - the commit turn's prompt names both files;
    - with the description written and no ticket-comment file → `(state, phase, reason) == ("stopped", "commit", "commit check failed: the ticket comment file is missing")`;
    - with the comment written but no update file → `"commit check failed: the ticket update file is missing"`;
    - a ticket-comment file that is a symlink → `"commit check failed: the ticket comment file is a symlink"`;
    - with all three written → the run goes on to its gates.
  - A `fixed` run's commit prompt does not name the files, and its commit check does not ask for them (Review Focus 1).

- [ ] **Step 2: Run them to verify they fail.** Run: `timeout 300 <main checkout>/.venv/bin/python -m pytest tests/unit/test_skillflow_status.py tests/unit/test_skillflow_prompts.py tests/unit/test_skillflow_publish.py -q`. Expected: the new tests FAIL.

- [ ] **Step 3: Implement.** `_commit` passes `ticket_files` when `is_stop_outcome(run.outcome)`. `_commit_problem` checks the two files after the description, with the same symlink and blank rules, only for such a run. The reasons are exactly `the ticket comment file is a symlink`, `the ticket comment file is missing`, `the ticket update file is a symlink` and `the ticket update file is missing`.

- [ ] **Step 4: Update `docs/skill-flow.md`.** Cover the two files and when they are asked for, and add the four reasons to the commit check's list.

- [ ] **Step 5: Run the skill-flow tests.** Run: `timeout 600 <main checkout>/.venv/bin/python -m pytest tests/unit -q -k "skillflow"`. Expected: PASS.

- [ ] **Step 6: Commit:** `fix(skillflow): ask a published skill stop for the ticket's comment and update`

---

### Task 2: No status move, the comment with the note, and the update in the PR message

**Files:**
- Modify: `orchestrator/pr_writes.py` (`tracker_writes_for_pr`: `note=`)
- Modify: `orchestrator/skillflow/publish.py` (`_tracker_writes` passes the note; the PR message gets the update)
- Modify: `orchestrator/skillflow/messages.py` (`pr_message`: `update=`)
- Modify: `orchestrator/tg_uk/skillflow.py` (the new lines)
- Modify: `docs/skill-flow.md` (the tracker writes and the PR message of such a run; the messages table row "The PR is open")
- Test: the existing tests of `pr_writes` (find them), `tests/unit/test_skillflow_publish.py`, `tests/unit/test_skillflow_messages.py`, `tests/unit/test_tg_i18n.py`

**Interfaces:**
- Consumes: `is_stop_outcome`, `_ticket_text`, `TICKET_COMMENT_FILE` and `TICKET_UPDATE_FILE` from Task 1.
- Produces: `tracker_writes_for_pr(tracker, repo_config, ticket_id, pr_url, *, note: str | None = None) -> list[str]`. With `note`, there is no transition, and one comment is posted: `f"PR opened: {pr_url}\n\n{note}"`. Without it, behaviour is as today. Every other caller keeps working unchanged.
- Produces: `pr_message(run, gates, *, tracker=None, cut=False, reviewed=False, update: str = "") -> str`.

- [ ] **Step 1: Write the failing tests.**
  - `tracker_writes_for_pr(..., note="Adds a measurement.")` gives the fake tracker no transition call and exactly one comment, `"PR opened: <url>\n\nAdds a measurement."`. Without `note`, the transition and the bare comment are made as today.
  - Publish, a run published as a stop that reaches `pr_open`, where the session wrote the description, `ticket-comment.md` = `Adds a measurement of the store's creation. The ANR is not fixed.` and `ticket-update.md` = `Rename the ticket to "Measure …".`:
    - the fake tracker got no transition;
    - its one comment is `PR opened: <url>` plus a blank line plus the comment text;
    - the last sent message contains the update text;
    - it also contains the status-left line (below).
  - A token in both files (use the rig's redaction setup, as `test_a_token_in_a_gates_output_is_masked_in_the_stop_message` does) appears in neither the tracker comment nor any sent message.
  - A 3000-character comment file is posted cut to 2000 characters plus `"…"`. The update in the message is cut the same way.
  - With no tracker configured, the message still carries the update.
  - When the comment write fails, it is reported as today ("tracker writes left to you"), and no transition happened.
  - A `fixed` run's message and tracker writes are unchanged: the existing tests stay green.
  - `pr_message` tests for each of the cases below.

- [ ] **Step 2: Run them to verify they fail.**

- [ ] **Step 3: Implement.**
  - `_tracker_writes`: for `is_stop_outcome(run.outcome)`, pass `note` = the comment file's text, redacted, then cut to 2000 with `…`.
  - `pr_message` with `update` (only such a run passes one):
    - where today's line says `Tracker: the "PR opened" comment and the move to review are made.`, it says `Tracker: the "PR opened" comment is made with what the PR does; the status is left as it is: the skill stopped ({condition}).` (`{condition}` from `stop_condition(run.outcome)`; with no tracker, keep `Tracker: none configured.`);
    - then `Suggested ticket update (make it by hand):` and `model_text(update)`.
  - The update is read when the PR message is built, through `_ticket_text`, redacted, then cut to 2000.
  - Add the Ukrainian entries.

- [ ] **Step 4: Update `docs/skill-flow.md`.**

- [ ] **Step 5: Run the whole unit suite.** Run: `timeout 900 <main checkout>/.venv/bin/python -m pytest tests --ignore=tests/e2e -q > <scratch log> 2>&1`. Expected: only the known base failure `tests/integration/test_jira_adapter.py::test_build_jql_ands_multiple_trigger_labels`.

- [ ] **Step 6: Commit:** `fix(skillflow): leave the status and post what the PR does for a published stop`
