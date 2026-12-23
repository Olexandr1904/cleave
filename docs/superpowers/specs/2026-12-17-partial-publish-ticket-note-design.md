# A published skill stop: tell the ticket what the PR does, and the operator how to update it

Date: 2026-12-17. Status: for approval. Size: a small change on the branch `fix/skill-stop-and-gates`.

## Why

That branch lets Approve publish a change the skill stopped on (`ACME-1 | stopped: too-large | …` with a change in the worktree). Such a PR often does something other than what the ticket asks. In the live case, the ticket asked to fix an ANR; the operator approved a plan to measure first whether the ANR is real. Today, when the PR opens, Cleave moves the ticket to its review status and comments only `PR opened: <url>`. Anyone reading the ticket then believes the ANR is fixed.

## Goals

- When a run whose outcome is the skill's stop is published:
  - Cleave does not move the ticket's status;
  - the comment says what the PR does and what it leaves open;
  - the operator gets a suggested update of the ticket (summary, description, a split, the status) in Telegram, and makes it by hand.
- Every other run is published as today.

## Non-goals

- Cleave never edits the ticket's summary, description or status for such a run, and never splits it. Those are the operator's decisions.
- No change to `fixed` / `no app fix` runs or to reviewer mode.

## Approaches

The operator weighed three:
1. the ticket comment only;
2. a suggested update to the operator only;
3. both.

They chose 3 on 2026-12-17. The facts of what the PR does are safe to publish automatically. Renaming, splitting or closing the ticket stays with the person.

## Design

- **Which runs.** A run is published "as a stop" when its stored outcome is the skill's stop (`status.read_turn_end` would call it `stop`). Only a run that Approve published from a stop with a change gets there: the new park `the skill stopped with a change in the worktree: <condition>`, or `WROTE_CODE` after a plan-review answer that was a stop.
- **The commit turn.** For such a run, the commit prompt also asks the session for two files beside the PR description, in English:
  - `ticket-comment.md`: what this PR does and what it leaves open, for the ticket;
  - `ticket-update.md`: how the operator should update the ticket.
  The commit check requires both, as it requires the PR description: not a symlink, not blank. A missing one stops the run in the commit step with `commit check failed: the ticket comment file is missing` (or `the ticket update file is missing`). Approve asks again.
- **The tracker writes.** For such a run:
  - no status move;
  - one comment: `PR opened: <url>`, a blank line, then the `ticket-comment.md` text, redacted with the checkout's redact and cut to 2000 characters with `…`.
  The same for every tracker provider.
- **The operator's PR message.** The tracker part says the status was left as it is because the skill stopped (`<condition>`), then shows the `ticket-update.md` text: redacted, cut to 2000 characters, marked as model text so it is translated like the rest of the skill's text. A failed comment write is reported as today.
- **Docs.** `docs/skill-flow.md` covers:
  - the two files;
  - the commit check's two reasons;
  - the tracker writes of such a run;
  - the PR message.

## Left to the builder

- Where the "published as a stop" test lives (a helper beside `stop_condition`).
- The exact English of the new prompt sentence and the message line. New Telegram lines go through `tr()` with Ukrainian entries.
