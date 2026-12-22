# Unsorted, Move and Hide Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A skill run's card can send its ticket back to the organization's Unsorted list or move it to another repo
of the same organization. An Unsorted card can be hidden.

**Architecture:**
- **SkillActions** gets two actions, `unsort` and `move`, with the same compare-and-set claim as Drop.
- **TicketMoves** (`moves.py`, new) makes the tracker writes and the new take after the claim.
- **AssignedStore** gets a `hidden_tickets` table, which the assigned poll skips.
- **The dashboard** (API and JS) and **the Telegram buttons** show the new actions where `SkillActions.offers()`
  allows them.

**Tech Stack:** Python 3.12, asyncio, sqlite (reviewer.db), Starlette, vanilla JS ES modules, pytest, `node --test`.

**Spec:** `docs/superpowers/specs/2026-12-17-unsorted-and-move-design.md`

## Global Constraints

- **Generic only.** No real company, host, Jira key, repo or person anywhere: code, tests, docs, commit messages.
  Examples use Acme, Initech and example.com. Grep the diff before every commit.
- **Operator-facing strings.** Every Telegram or answer string goes through `tr()` / `N_()` and gets an entry in
  every catalogue under `orchestrator/tg_uk/` (`skillflow.py`). `tests/unit/test_tg_i18n.py` must pass.
- **Tracker comments are English and are not translated.** The session's own text never goes to the tracker.
- **One event loop.** No `await` between a run's read, its `check` and its claim (`SkillActions.take`).
- **Tracker writes are best effort.** Each write that fails is named in the answer, and none is tried again. The run
  stays `dropped` whatever the writes do.
- **Which runs take the actions.** `unsort` and `move` apply to a run in `no_change`, `waiting`, `stopped` or
  `interrupted` whose `pushed` is false and whose `push_branch` is empty.
- **Where Move can go.** Only to another served, unpaused repo of the run's own organization.
- **Hidden tickets.** Kept in reviewer.db only, never written to the tracker, and counted nowhere.
- **Tests.**
  - Python: `.venv/bin/python -m pytest tests/unit -q -x -p no:cacheprovider`. The suite may hang after its summary
    line; the known env failure is `test_build_jql_ands_multiple_trigger_labels`.
  - JS: `node --test 'tests/js/*.test.mjs'`.

## Review Focus

1. **A press from Telegram and one from the dashboard on the same run.** Exactly one is taken, and the other is
   answered "moved on" or with its state. That means one set of tracker writes. The test goes in Task 4.
2. **The target repo is paused or removed between drawing the card and the press.** The press is refused before the
   claim, nothing is written, and the run stays as it was. Test in Task 4.
3. **A tracker write raises in the middle of the sequence.** The writes after it are still tried, and the answer
   lists exactly the ones that failed. Test in Task 3.
4. **A run with no `facts["status"]`** (an older run), **or whose status is the in-progress one.** The transition is
   skipped or falls back to `statuses.todo`, and the answer says which. Test in Task 3.
5. **Move's take refused in a labelled organization.** The target label is removed again, the status is restored,
   and the answer says the ticket is back in Unsorted. Test in Task 3.

---

### Task 1: `remove_labels` on the tracker

**Files:**
- Modify: `integrations/base/tracker.py` (next to `add_labels`, ~line 93)
- Modify: `integrations/jira/jira_adapter.py` (next to `add_labels`, ~line 185)
- Test: `tests/integration/test_jira_adapter.py`

**Interfaces:**
- Produces: `async TrackerInterface.remove_labels(ticket_id: str, labels: list[str]) -> None`. The base raises
  `NotImplementedError`. Jira's version sends `PUT /issue/{ticket_id}` with
  `{"update": {"labels": [{"remove": l} for l in labels]}}`.

- [ ] **Step 1:** Write `test_remove_labels_sends_remove_update`, in the style of the file's other request tests.
  Assert the method is `PUT`, the path ends `/issue/ACME-1`, and the JSON is
  `{"update": {"labels": [{"remove": "app"}]}}`.
- [ ] **Step 2:** Run `.venv/bin/python -m pytest tests/integration/test_jira_adapter.py -q -k remove_labels`.
  Expected: FAIL (AttributeError).
- [ ] **Step 3:** Implement both methods.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(tracker): remove labels from a ticket`.

### Task 2: Hidden tickets in AssignedStore, skipped by the poll

**Files:**
- Modify: `orchestrator/reviewer/db.py`. Append a migration to `MIGRATIONS`:
  `CREATE TABLE hidden_tickets (project TEXT NOT NULL, key TEXT NOT NULL, data TEXT NOT NULL, hidden_at TEXT NOT NULL, PRIMARY KEY (project, key))`.
- Modify: `orchestrator/skillflow/assigned_store.py`
- Modify: `orchestrator/skillflow/assigned.py` (`AssignedPoll._poll`)
- Test: `tests/unit/test_skillflow_assigned_store.py`, `tests/unit/test_skillflow_assigned.py`

**Interfaces:**
- Produces, on `AssignedStore`:
  - `hide(project: str, key: str, now: str) -> bool`. It claims the listed ticket, removes it from
    `assigned_tickets`, and stores its `AssignedTicket` JSON in `hidden_tickets`. It returns False when the ticket is
    not listed.
  - `unhide(project: str, key: str) -> bool`. Deletes the row and returns False when there is none.
  - `hidden(project: str) -> list[AssignedTicket]`, ordered by `hidden_at`.
  - `hidden_keys(project: str) -> set[str]`.

- [ ] **Step 1:** Write the store tests:
  - `test_hide_moves_ticket_out_of_list`: after `replace(p, [t1, t2])` and `hide(p, "ACME-1", now)`, the call
    returns True, `listed(p)` holds only `ACME-2`, and `hidden(p)` holds `ACME-1` with its summary;
  - `test_hide_unlisted_is_false`;
  - `test_unhide_removes_row`: `unhide` returns True once, then False, and `hidden(p) == []`.
- [ ] **Step 2:** Write `test_poll_skips_hidden_keys` in `test_skillflow_assigned.py`: the tracker answers ACME-1
  and ACME-2, ACME-1 is hidden, and after `cycle()` the list holds only ACME-2.
- [ ] **Step 3:** Run both files. Expected: FAIL.
- [ ] **Step 4:** Implement it. The poll filters `kept` by `self._store.hidden_keys(project_id)` before `replace`.
- [ ] **Step 5:** Run both files. Expected: PASS.
- [ ] **Step 6:** Commit with `feat(skillflow): hide a ticket from To do`.

### Task 3: TicketMoves: the tracker writes and Move's take

**Files:**
- Create: `orchestrator/skillflow/moves.py`
- Modify: `orchestrator/skillflow/models.py`. Add
  `MOVABLE_STATES = (*PARKED_STATES, "no_change")`, the states unsort and move take.
- Test: `tests/unit/test_skillflow_moves.py` (new; fakes in the style of `test_skillflow_assigned.py`)

**Interfaces:**
- Consumes:
  - `TrackerInterface.remove_labels` and `add_labels` (Task 1), plus `transition_ticket` and `add_comment`;
  - `ManualTake.__call__(keys)` and `ManualTake.take_into(key, project, repo)`, which answer
    `{"valid": [...], "invalid": ["KEY: reason"]}`;
  - `is_label_free(project)` and `served_repo_ids(project, project_id, served)` from `labelfree.py`.
- Produces:

```python
@dataclass(frozen=True)
class MoveResult:
    taken: bool                 # move: the new run exists; unsort: always False
    problems: tuple[str, ...]   # one short English line per failed write, e.g. "label not removed: HTTPStatusError 403"
    status: str                 # the status restored, "" when skipped
    fell_back: bool             # move only: the take failed and the ticket went back to Unsorted
    reason: str                 # move only: the take's refusal, "" when taken

class TicketMoves:
    def __init__(self, projects: Mapping[str, LoadedProject], tracker_for: Callable[[str], TrackerInterface | None],
                 store: SkillStore, take: ManualTake, *, served: frozenset[str],
                 is_running: Callable[[str, str], bool], runs_dir: Path): ...
    def targets(self, run: SkillRun) -> list[str]   # repo ids, in project order: served, unpaused, not run's repo
    async def unsort(self, run: SkillRun) -> MoveResult
    async def move(self, run: SkillRun, repo_id: str, text: str) -> MoveResult   # text: the session's last text
```

- [ ] **Step 1:** Write the tests, each against a fake tracker that records its calls and can raise per method.
  - `test_targets_exclude_own_paused_and_unserved`: an organization with repos `app`, `parent` and `ios`; the run is
    in `app` and `ios` is paused, so the targets are `["parent"]`. A one-repo organization gives `[]`.
  - `test_unsort_labelled_removes_repo_label_comments_restores_status`: the run has
    `facts={"status": "Open"}` and its repo label is `app`. Assert, in order, `remove_labels("ACME-1", ["app"])`,
    one `add_comment` whose text starts `"Cleave: "`, and `transition_ticket("ACME-1", "Open")`. The result is
    `status == "Open"` and `problems == ()`.
  - `test_unsort_comment_by_state`:
    - for `no_change` with `outcome="no app fix"`, the comment contains `"has nothing to change for this ticket (no app fix)"`;
    - for `stopped` with an empty outcome, it contains `"Cleave stopped work on this ticket in"` and no `"()"`.
  - `test_unsort_label_free_writes_no_label`.
  - `test_unsort_status_falls_back_to_todo`: `facts.status` equals the project's `statuses.in_progress`, so it
    transitions to `statuses.todo`.
  - `test_unsort_without_status_fact_skips_transition`: no `transition_ticket` call, `status == ""`.
  - `test_unsort_keeps_going_after_a_failed_write`: `remove_labels` raises, yet the comment and transition are still
    made, and `problems` has one entry starting `"label not removed"`.
  - `test_move_labelled_swaps_labels_and_takes`:
    - calls: `remove_labels(["app"])`, `add_labels(["parent"])`, `take(["ACME-1"])`;
    - `taken` is True;
    - the new run in `acme/parent` has `facts["status"] == "Open"`, copied from the old run;
    - `runs_dir/<new id>/ticket/handoff.md` exists and contains the old run's text.
  - `test_move_label_free_uses_take_into`: no label writes, and `take_into("ACME-1", "acme", "parent")` is called.
  - `test_move_refused_falls_back_to_unsorted`: the take answers `{"valid": [], "invalid": ["ACME-1: paused"]}`.
    Then `remove_labels(["parent"])`, the comment and the transition follow, with `fell_back` True, `reason` "paused"
    and `taken` False.
- [ ] **Step 2:** Run `.venv/bin/python -m pytest tests/unit/test_skillflow_moves.py -q`. Expected: FAIL (module
  missing).
- [ ] **Step 3:** Implement `moves.py`.
  - **Comment texts**, verbatim from the spec:
    - `no_change`: `"Cleave: {repo name} has nothing to change for this ticket ({outcome}). The ticket is back in its earlier status."`
    - other states: `"Cleave stopped work on this ticket in {repo name}. The ticket is back in its earlier status."`

    Drop ` ({outcome})` when the outcome is empty. Append `"\n\n" + run.status_line` when that is set. The repo name
    is the repo id.
  - **The status** is `run.facts.get("status", "")`. Compare it case-insensitively with the project's Jira
    `statuses.in_progress`; when they are equal, use `statuses.todo`.
  - **After a successful take**, find the new run, which is the newest in `store.runs_for_ticket(target_scope, key)`.
    Set `facts["status"]` on it and `store.save` it with no await in between. Then write `handoff.md` into
    `runs_dir/<id>/ticket/`, giving the old repo, its outcome and `text`.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(skillflow): move a ticket back to unsorted or to another repo`.

### Task 4: The `unsort` and `move` actions in SkillActions

**Files:**
- Modify: `orchestrator/skillflow/actions.py`
- Test: `tests/unit/test_skillflow_actions.py`

**Interfaces:**
- Consumes: `TicketMoves` (Task 3).
- Produces:
  - `SkillActions(..., moves: TicketMoves | None = None)`.
  - `ACTIONS` gains `"unsort"` and `"move"`, and `_TAKES` maps both to `MOVABLE_STATES`.
  - The labels are `N_("Back to Unsorted")` and `N_("Move")`.
  - `act(run_id, what, *, text="", version=None, target="")` and `take(run, what, text="", target="")`.
  - `offers(run)` lists `unsort` only when `moves` is set and the run is never pushed. It lists `move` only when
    `moves.targets(run)` is not empty.
  - `targets(run) -> list[str]` (empty without `moves`).
  - The new outcome codes, all with texts in `outcome_text`:
    - `unsorted` (values `problems`): "Back in Unsorted." plus " Not done: {problems}." when any;
    - `moved` (values `repo`, `problems`): "Moved to {repo}; a new run is queued.";
    - `move_fell_back` (values `repo`, `reason`, `problems`): "Not moved to {repo}: {reason}. The ticket is back in
      Unsorted.";
    - the refusal `no_target` (values `repo`): "{repo} cannot take this ticket now; nothing was done."

- [ ] **Step 1:** Write the tests:
  - `test_unsort_on_no_change_claims_dropped_and_calls_moves`: the run state becomes `dropped`, its reason is
    `"back to unsorted by the operator"`, `moves.unsort` is called once, and the code is `unsorted`.
  - `test_move_claims_with_reason_and_target`: the reason is `"moved to parent by the operator"`, `moves.move` is
    called with `"parent"` and `run.shown["text"]`, and the code is `moved`.
  - `test_unsort_refused_when_pushed`: `pushed=True` gives the code `state`, or a dedicated refusal, and no moves
    call.
  - `test_move_refused_for_target_not_offered`: the target is not in `moves.targets(run)`, so the code is
    `no_target`, the run is unchanged and no moves call is made. This is Review Focus 2.
  - `test_second_press_takes_nothing`: two `act`s with the same version leave `moves.unsort` called once. This is
    Review Focus 1.
  - `test_offers_lists_unsort_and_move`: a `stopped` run with targets offers both, a `running` one offers neither,
    and an empty target list offers no `move`.
- [ ] **Step 2:** Run `.venv/bin/python -m pytest tests/unit/test_skillflow_actions.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement it.
  - `_move` returns `dropped` with the spec's reasons for both actions.
  - `take` claims first, then awaits `moves.unsort`/`moves.move`, then `settle`. Build the Outcome from the
    `MoveResult`.
  - The target check happens in `_refusal`, before any await.
  - The `unsent` check covers both actions, as it does for `close`.
- [ ] **Step 4:** Run the same command, plus `tests/unit/test_tg_i18n.py`, after adding the catalogue entries for
  every new string. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(skillflow): back to unsorted and move actions`.

### Task 5: The Telegram buttons and taps

**Files:**
- Modify: `orchestrator/skillflow/messages.py`. `parked_buttons` becomes
  `run_buttons(run: SkillRun, offers: Sequence[str], targets: Sequence[str]) -> list[Button]`.
- Modify: `orchestrator/skillflow/runner.py`:
  - `_send_outbox` builds buttons with `run_buttons`, using the offers and targets from an injected
    `actions: SkillActions | None`;
  - the `no_change` park gets `buttons=True`.
- Modify: `orchestrator/skillflow/chat.py` (`_drop` uses `run_buttons`).
- Modify: `orchestrator/skillflow/replies.py`:
  - `_TAPS` gains `"sk_un": "unsort"` and `"sk_mv": "move"`;
  - the target `"<run id>:<index>"` is parsed into the run id and an index into `actions.targets(run)`;
  - a missing index is answered `_NOT_LATEST`.
- Modify: `main.py`. `SkillActions` is built after `SkillRunner` (main.py ~1099/1123), so add
  `SkillRunner.set_actions(actions: SkillActions) -> None` and call it right after `skill_actions` is built. Without
  it, `run_buttons` falls back to Approve and Drop for parked states and gives no buttons for `no_change`.
- Test: `tests/unit/test_skillflow_messages.py`, `test_skillflow_replies.py`, `test_skillflow_runner.py`

**Interfaces:**
- Consumes: `SkillActions.offers` and `SkillActions.targets` (Task 4).
- Produces the callback data:
  - `sk_ok:<id>` and `sk_drop:<id>`, unchanged;
  - `sk_un:<id>`;
  - `sk_mv:<id>:<n>`, where `n` is the 0-based index into the targets. Its length is at most 6 + 32 + 1 + 2 bytes,
    so under 64.

- [ ] **Step 1:** Write the tests:
  - `test_run_buttons_for_stopped_with_targets`: the labels are, in order, Approve, Drop, Back to Unsorted and
    "Move → parent", and the data ends `sk_mv:<id>:0`;
  - `test_run_buttons_for_no_change`: only Back to Unsorted, plus the Move buttons;
  - `test_tap_move_index_resolves_target`: a tap with `sk_mv` and target `"<id>:0"` calls
    `actions.take(run, "move", target="parent")`;
  - `test_tap_move_index_out_of_range_answers_not_latest`;
  - `test_no_change_message_has_buttons`: the runner's `no_change` park produces an outbox entry with
    `buttons: True`, and the flush sends the Back to Unsorted button.
- [ ] **Step 2:** Run the three files. Expected: FAIL.
- [ ] **Step 3:** Implement it. Add the catalogue entries for "Move → {repo}".
- [ ] **Step 4:** Run the three files plus `test_skillflow_chat.py` and `test_tg_i18n.py`. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(skillflow): unsort and move buttons in Telegram`.

### Task 6: The dashboard API and board

**Files:**
- Modify: `orchestrator/skillflow/runs_board.py`:
  - the card gains `"targets": actions.targets(run)`;
  - `_todo` adds `"hidden": [{"key","url","summary","status"}...]` per project.
- Modify: `dashboard/runs_api.py`:
  - `_PRESSES` gains `"unsort"` and `"move"`, and `act` passes `target=body.get("repo", "")`. A `move` without a
    string `repo` gets a 400.
  - New routes `POST /api/runs/hide` and `POST /api/runs/unhide`, each with body `{project, key}`. They answer
    `{"state": "done"|"refused", "text"}`, and only when `assigned` is wired.
- Modify: `main.py`:
  - build `TicketMoves(projects, serving.tracker_for, skill_store, board_take, served=served_scopes, is_running=_tickets_running(switches), runs_dir=skill_runs)`
    when `board_take` is not None;
  - pass it to `SkillActions(moves=...)`;
  - pass `assigned_store` to `build_run_routes(..., assigned=...)`.
- Test: `tests/unit/test_skillflow_runs_board.py`, `tests/unit/test_dashboard_runs.py`

- [ ] **Step 1:** Write the tests:
  - `test_card_has_targets`;
  - `test_todo_lists_hidden`;
  - `test_act_move_needs_repo` (400);
  - `test_act_move_passes_target`;
  - `test_hide_and_unhide_routes`, which answers done and then refused for a key not listed.
- [ ] **Step 2:** Run them. Expected: FAIL.
- [ ] **Step 3:** Implement it.
- [ ] **Step 4:** Run them, plus `tests/unit/test_main_skillflow.py`. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(dashboard): unsort, move and hide in the runs API`.

### Task 7: The dashboard view

**Files:**
- Modify: `dashboard/static/js/runs-board.js`:
  - the column title becomes `Unsorted`;
  - the card buttons become `unsort` ("Back to Unsorted") and `move`. One target gives a plain button
    "Move to <repo>"; several give a `<select>` plus a Move button;
  - Unsorted cards get **Hide**;
  - a collapsed **Hidden (n)** section lists each hidden ticket with **Unhide**.
- Modify: `dashboard/static/js/runs.js` and `actions.js` (the presses go through `/api/runs/act` with `repo`, and
  through `/api/runs/hide` and `/api/runs/unhide`; each answer is drawn on its card, as Take's is).
- Modify: `dashboard/static/js/tree.js`. The tree counts stay as they are: hidden tickets are never counted.
- Test: `tests/js/runs-board.test.mjs`

- [ ] **Step 1:** Write the tests:
  - the `todo` column's title is `Unsorted`;
  - a card with `offers: ['unsort','move']` and `targets: ['parent']` renders a `data-run-press="unsort"` button and
    one "Move to parent" button;
  - two targets render a select with both;
  - a todo card has a Hide button;
  - the hidden section renders n Unhide buttons and starts collapsed.

  Presses use the file's existing `data-run-act` attribute.
- [ ] **Step 2:** Run `node --test 'tests/js/*.test.mjs'`. Expected: FAIL.
- [ ] **Step 3:** Implement it.
- [ ] **Step 4:** Run the same command. Expected: PASS.
- [ ] **Step 5:** Commit with `feat(dashboard): Unsorted column with move and hide`.

### Task 8: The docs and a full check

**Files:**
- Modify: `docs/skill-flow.md`. In the section on the board and actions, describe Unsorted, Back to Unsorted, Move
  and Hide, and the comment Cleave writes.

- [ ] **Step 1:** Write the docs section.
- [ ] **Step 2:** Run the full Python suite. Expected: everything passes except
  `test_build_jql_ands_multiple_trigger_labels`.
- [ ] **Step 3:** Run `node --test 'tests/js/*.test.mjs'`. Expected: everything passes.
- [ ] **Step 4:** Grep the branch diff for real names: `git diff master | grep -inE '<the operator's real org, host and key list from config-live>'`.
  Expected: no output.
- [ ] **Step 5:** Commit with `docs(skillflow): unsorted, move and hide`.
