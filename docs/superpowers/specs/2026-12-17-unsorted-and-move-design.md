# Unsorted tickets, moving a ticket between repos, hiding a ticket

Date: 2026-12-17. Status: approved approach (A); this document for approval.

## Why

One tracker board often carries several apps. Acme's Jira project `ACME` holds tickets for the Acme Android app, the
Acme Parent app and the Acme iOS app, and an organization in Cleave reads the whole project. Today:

1. A ticket taken into a repo it does not belong to has nowhere to go. The skill ends it as `no_change` ("this
   screen belongs to the Parent app, not to this repo"), the operator presses Close, and the ticket stays
   `In Progress` in Jira, assigned to them, with the repo label Cleave wrote.
2. The organization's To do column fills with tickets of apps that are not in Cleave, and nothing hides them.
3. A ticket cannot be moved from one repo of an organization to another.

## Goals

- **Unsorted.** The organization's To do column becomes **Unsorted**: the operator's assigned tickets that are in
  no repo yet. It is the same list, from the same poll, under a new name.
- **Back to Unsorted** on a run's card takes the ticket out of its repo and puts the ticket back as it was before the
  take.
- **Move to `<repo>`** on a run's card ends the run and takes the ticket into another repo of the same organization.
- **Hide** on an Unsorted card keeps the ticket out of Unsorted from then on. A collapsed **Hidden** section lists the
  hidden tickets, each with **Unhide**.

## Non-goals

- Moving a ticket to another organization. Moves stay inside one organization, as the operator asked.
- A Cleave-side Unsorted list that outlives the Jira assignment (approach B, rejected below).
- Writing anything to the tracker when a ticket is hidden. Hiding is kept in Cleave only (the operator's decision).
- Hide in Telegram. Unsorted has no Telegram message.

## Anti-goals

- A ticket that ends with two repo labels, or with a label that routes it back to the repo it left.
- Text in the operator's Telegram language posted to the tracker. Tracker comments stay English.
- A run whose branch or PR is on the forge that disappears into Unsorted. Drop stays the only way out for those.

## Approaches

- **A. Unsorted is the organization's To do (chosen).** Back to Unsorted only undoes what the take wrote: the repo
  label and the status. The next assigned poll (at most `interval_seconds`, 5 min) lists the ticket again, because it
  is still assigned to the operator and has no run that has not ended. Hidden tickets go in a new table that the
  poll skips. Move uses the take path that exists. Drawback: Unsorted shows only tickets assigned to the operator,
  as To do does today.
- **B. A separate Unsorted list kept by Cleave.** A returned ticket would live there whatever Jira says. That is a
  second ticket state next to Jira, which needs syncing (what happens when the ticket is closed in Jira?), for about
  twice the code. It helps only for tickets not assigned to the operator, which nobody asked for. Rejected.

## Design

### Which runs take the two new actions

`unsort` (Back to Unsorted) and `move` are taken on a run that is parked and never pushed:

- the state is one of `no_change`, `stopped`, `waiting` or `interrupted`;
- `run.pushed` is false and `run.push_branch` is empty.

They go in `SkillActions` next to approve, text, drop and close (`orchestrator/skillflow/actions.py`), with the same
check, compare-and-set claim, `settle` and `announce`. `offers()` lists them, so the dashboard card and the Telegram
buttons show them only when they would be taken.

`move` is offered only when its target list is not empty. The targets are the organization's other repos that a
skill runner serves (`served_repo_ids` without the run's repo). The list is empty when the organization has one
served repo, and then no Move button shows at all. That covers the operator's "hide it if that project is not in
Cleave yet".

### Back to Unsorted

The steps, in order:

1. **Claim.** The run goes to `dropped` with reason `back to unsorted by the operator`, so a second press finds
   nothing to take.
2. **Remove the label.** In a labelled organization, remove the run's repo label (`tracker_label`) from the ticket.
   Trigger labels stay. Without a repo label the poll's `ticket_of` routes the ticket nowhere, so it lists the ticket
   in Unsorted with every repo offered, and the label scan does not take it. A label-free organization writes no
   label, so nothing is removed.
3. **Comment.** Post one English comment, written by Cleave, not by the skill. The text depends on the state (my
   call):
   - `no_change`: `Cleave: <repo name> has nothing to change for this ticket (<run.outcome>). The ticket is back in
     its earlier status.`
   - any other state: `Cleave stopped work on this ticket in <repo name>. The ticket is back in its earlier status.`

   Leave out the parentheses when `run.outcome` is empty. Add the skill's status line (`run.status_line`) when there
   is one. The session's own text is not posted, because it is written in the operator's language.
4. **Restore the status.** Move the ticket to the status it had before Cleave took it. Use the adapter's
   `transition_ticket`, which already walks `transition_via`. That status (my call):
   - is `run.facts["status"]`, recorded by the intake before its move to in progress;
   - for a run made by Move, is the status carried over from the run it replaced (see Move, step 4), so that Move
     followed by Back to Unsorted still restores the status from before the first take;
   - falls back to the tracker's `statuses.todo` when the recorded status is the in-progress status (a re-take such
     as Take again, or an older run);
   - is skipped for a run stored without the fact.

   A ticket restored to an in-progress status would never be listed: `list_assigned_todo` reads only the To Do
   category.

Every tracker write is best effort. A write that fails is named on the card's answer and in the line of the run's
Telegram message ("the label stayed: HTTPStatusError 403; move the ticket by hand"). It is never tried again, as with
the PR writes. The run stays `dropped` whatever the writes do.

### Move to another repo

1. **Claim.** The run goes to `dropped` with reason `moved to <repo> by the operator`.
2. **Hand over.** Write the previous session's last text to `handoff.md` in the old run's directory. The new run's
   first prompt names it as context (see What is left to the builder). Nothing goes to the tracker, so the operator's
   language is fine here.
3. **Swap the label.** In a labelled organization, remove the old repo label and add the target's label.
4. **Take.** Call the intake's take, explicit, into the target repo. In a labelled organization this is the same call
   that To do's Take makes after it labels. In a label-free one it is `take_into`. The ticket's status stays
   `In Progress`: the intake moves it there again, which is a no-op. The intake gets a way to carry facts over, and
   the new run's `facts["status"]` is the old run's (see Back to Unsorted, step 4).

Move is not offered into a repo whose tickets are paused (the take would refuse it).

If the take is still refused or raises, Move finishes as Back to Unsorted does (my call): remove the target's label
again, post the comment, restore the status. The answer says the take failed and that the ticket is back in
Unsorted. Without that, a labelled ticket would be in neither place. `ticket_of` leaves a fully labelled ticket to the
label scan, and the scan refuses a ticket that has any run, even an ended one.

### Hide and Unhide

- A new table `hidden_tickets (project, key, hidden_at)` lives in reviewer.db next to `assigned_tickets`, and
  `AssignedStore` reads and writes it.
- `Hide` claims the card, removes it from the stored list, and records the key as hidden.
- The assigned poll drops hidden keys before `replace`, so a hidden ticket never comes back on its own.
- `/api/runs` answers each project's hidden tickets with the To do list.
- The dashboard draws them in a collapsed **Hidden (n)** section under Unsorted, each with **Unhide**.
- Unhide deletes the row. The next poll lists the ticket again, if it is still assigned and in a To Do status.
  Unhide does not re-read Jira itself.
- Hidden tickets count nowhere: not on the tree, not on the Tickets tab.

### The tracker

`TrackerInterface.remove_labels(ticket_id, labels)` sits next to `add_labels`. It raises `NotImplementedError`,
which the actions treat as a failed write. Jira's version is `PUT /issue/<key>` with
`{"update": {"labels": [{"remove": label}]}}`. Trello gets the same stub as `add_labels` today.

### The dashboard

- The column title `To do` becomes `Unsorted`, together with the column key's label, the tile and any text naming
  it. The card's Take keeps its repo picker.
- A run card shows **Back to Unsorted** and, when there are targets, **Move to** with a repo picker (one target: a
  plain button "Move to <repo>").
- Unsorted cards get **Hide**.
- Presses go through `/api/runs/act` (`unsort`, and `move` with the target repo id) and a new
  `/api/runs/hide` / `/api/runs/unhide`.
- Every press is answered on its card, as the dashboard's other presses are.

### Telegram

- The run's parked message gets **Back to Unsorted** and one **Move → <repo>** button per target.
- A run in `no_change` has no buttons today, so its message gains them.
- The tap's outcome settles the message as Drop's does, and the line names the writes that failed.
- The callback data must fit Telegram's 64 bytes, so the builder picks an encoding: an index into the target list,
  checked again against `version_of(run)` and the current targets on the tap.

## Constraints

- Generic: no project, company, host or Jira key of any real user in code, tests, docs or messages. Examples use
  Acme or Initech.
- Every string the operator sees goes through `tr()` / `N_()` and gets a catalogue entry for every language the
  catalogue has.
- One event loop: no await between a run's read, its check and its claim (see `SkillActions.take`).
- Tests for each action's states and refusals, the tracker writes and their failures, the poll skipping hidden
  keys, the store's hidden table, the board's offers, the Telegram buttons and their callback data, and the dashboard
  presses (the existing JS tests' style).

## What is left to the builder

- How `handoff.md` reaches the new session. One way: write it into the new run's `ticket/` directory, which the
  prompt already points the session at. The file says that a run in `<repo>` ended with `<outcome>` and gives that
  session's last text.
- The callback-data encoding for Move, within 64 bytes.
- The exact wording of the new strings, in the style of the existing ones.
- Whether `interrupted` is in the parked states the actions take. It should be, if Drop takes it today.

## Changed after review

- Back to Unsorted, in a labelled organization, removes the trigger labels with the repo label, in one write
  (Unsorted's Take writes them again); a Move that falls back removes them with the target's label. Its order is
  labels, status, then the comment, which ends `The ticket is back in its earlier status.` only when the status came
  back, `The ticket's earlier status could not be restored.` when its transition raised, else `The ticket's status
  was not changed.`. A run with no recorded status names that as a failure (`status not restored: no earlier status
  recorded`).
- Move whose old label was not removed (or with no tracker) writes nothing more: no target label, no comment, no
  status; it answers `the old label stayed; move the ticket by hand`.
- The claim's reason is neutral (`returning to unsorted by the operator`, `moving to <repo> by the operator`); after
  the writes it names the outcome (`back to unsorted by the operator`, `…; not all done`, `moved to <repo> by the
  operator`, `move to <repo> failed; back to unsorted`, `…; not all done`, `move to <repo> not done`). Take again is hidden only for the
  two clean ones.
- A hidden ticket stays only while the tracker lists it: each successful assigned read forgets the project's hidden
  keys it did not return; a project that loses its Unsorted list keeps its hidden tickets.
- Move's take is bound to the chosen repo (`ManualTake.take_placed`), in a labelled organization too: it reads no
  label, so a third repo label on the ticket does not route it elsewhere.
- From the claim until the writes end the ticket is held in the intake (`SkillIntake.hold`): every other take of it
  is refused (`being moved back or to another repo`); Move's own take passes (`held_ok`).
