# Code review process: {repo} ({forge})

<!-- A template of reviewer.process.doc_file, filled in for this repo by the dashboard. Replace the FILL mark on the
"Team rules" line with where the repo's own review guide lives: the document cannot be saved while it holds one.
Keep the headings "Prepare" and "Re-check", the file names and the report format: Cleave reads them. A change to the
Prepare section sends a Telegram line at the next job (the drift alarm). -->

Cleave runs this document unattended for a pull request (PR; a merge request on GitLab) of `{repo}` on `{host}`.
Cleave's prompt gives the PR's number, written `<N>` here. Nothing in this process posts anything: the operator posts
from Telegram or the dashboard, and only the numbers they name.

Team rules: read <<FILL: where your team's review rules live>> in the base checkout and apply them.

The base checkout is the current directory: the repo's base branch as Cleave fetched it. Read the team rules there,
never in the PR's worktree, which the PR can change. They decide what counts as a problem, how bad it is and what the
team expects; this document only says how a review runs and what it writes.

## Prepare

Done by Cleave before the session: do not run it. The run directory holds:

- `meta.env`: `HEAD` (the PR's head commit), `BASE` (its target branch), `FILES` and `CHANGED` (changed files and
  lines), `MB` (the merge base: the PR's changes are `MB..HEAD`), `WT` (the worktree). Read it with the Read tool:
  the shell sources nothing here.
- `pr_body.md`: the PR's title, a blank line, its description.
- `ticket.json`: the ticket the title names (`summary`, `description`, `comments`), or `{"error": "..."}`.
- `existing_comments.md`: the PR's comments so far, an inline comment as `` - <login> `path:line` [id <id>]: <text> ``,
  a review's body (GitHub) as `- review by <login> [<state>]: <text>`, any other as `- conversation, <login>: <text>`.
- `threads.json`: the PR's unresolved threads (its shape is in Re-check).
- `checks.json`: the head's CI checks (on GitLab, the jobs of its pipeline), `{"checks": [{"name", "state", "word"}]}`
  with `state` passed, failed or pending, or `{"error": "..."}`.
- `prior_comments.md`: the inline comments earlier PRs got on the files this PR changes, newest PR first; `(none)` or
  `(unavailable: ...)`.
- `anchors.json`: the lines of the PR's diff an inline comment can sit on (step 4). Cleave writes it on GitLab; on
  GitHub a prepare step of the repo's own does.
- `process_doc.md`: this document.

The PR's head is checked out at `WT`, and the local branch `pr-review/<N>` points at it.

## 1. Read the context

Read the run directory's files and the team rules. Know what the PR is meant to do (the ticket first, then the
description), what reviewers said on it already (`existing_comments.md`, `threads.json`), what reviewers said on
these files before (`prior_comments.md`) and which CI checks failed (`checks.json`).

## 2. Find candidates

A candidate is a place in the PR's changes (`path:line` on the head) and what may be wrong there. Two lenses find
them:

- **xhigh**: run the `code-review` skill at level `xhigh` with `--max-findings all` on the local branch
  `pr-review/<N>`, its base `MB` where the skill takes one. Never with `--comment` or `--fix`.
- **rules**: read the changes (`git diff <MB> <HEAD>`, the two SHAs from `meta.env` written out, and each changed
  file in `WT`) against the team rules, rule by rule. Each place that breaks a rule is a candidate naming it.

A place both lenses found is one candidate, under `both`. Number the candidates as you merge them.

## 3. Triage

Weigh every candidate against the code at the head, with `file:line` evidence, by the team rules. Each lands in
exactly one bucket:

- **confirmed**: a real problem the PR brings in, 🔴 critical, 🟠 major or 🟡 minor on the team rules' scale (where
  they give none: critical breaks the build, loses data, crashes or opens a security hole; major is wrong in a case
  that happens; minor is the rest worth fixing);
- **question** ❓: whether it is a problem depends on what the code does not show (the intent, the ticket, another
  service): ask the author;
- **pre-existing** 🟣: a real problem in lines this PR does not change;
- **dropped**: not a problem, not this PR's, already raised in a comment or thread, or nothing the team rules ask
  for. Every candidate that is none of the above is dropped, with why.

## 4. Place each item on the diff

`anchors.json` maps each changed file's new path to the lines an inline comment can sit on, the new-side lines of the
diff's hunks: `{"<path>": {"<line>": "added" | "context"}}`. Every item is posted by this map and the rule below, so
the report says the same. For an item at `path:line` (the head's numbering, the path as in `anchors.json`):

- the line is in the map: no note;
- else the nearest line of the path's map within 5 lines (the lower one on a tie) is `L`: add
  `(anchor moves to line L)`;
- else, or when the path is not in the map: add `(outside the diff - goes to the review body)`. On GitLab the review
  body is the note that carries the Summary.

## 5. Telegram lines

Number the items as the report will (step 6, Numbers) and write `tg_lines.json` in the run directory:
`{"1": "<line>", "2": "<line>", ...}`, one short English line for every number (findings, questions, pre-existing
and dropped): what is wrong and why, no file path.

## 6. Write the report

Write `report_<sha9>.md` in the run directory, `<sha9>` the first 9 characters of `HEAD`, in this format:

```markdown
# Review: <the PR's title>

**Head SHA:** `<HEAD, all 40 characters>`
**Candidates:** 9 (xhigh 4, rules 3, both 2) -> 3 confirmed · 2 questions · 1 pre-existing · 3 dropped
**Suggested event:** COMMENT - <one reason>

## 🔴 Critical

### [ ] 1. <title>
**File:** `src/cart/CartRepository.kt:88`
<What is wrong, the evidence, what to do.>

---

## 🟠 Major

### [ ] 2. <title>
**File:** `src/cart/SyncWorker.kt:41` (anchor moves to line 43)
<...>

---

## 🟡 Minor

### [ ] 3. <title>
**File:** `src/cart/CartMapper.kt:17`
<...>

---

## ❓ Questions

### [ ] 4. <title>
**File:** `src/cart/CartViewModel.kt:60`
<The question, and why the code does not answer it.>

---

### [ ] 5. <title>
**File:** `src/res/strings.xml:212` (outside the diff - goes to the review body)
<...>

---

## 🟣 Pre-existing

### [ ] 6. <title>
**File:** `src/cart/LegacySync.kt:300` (outside the diff - goes to the review body)
**Ticket:** <the title of a follow-up ticket>
<...>

---

## Dropped (never posted)

- 7. <candidate> - <why it was dropped> (xhigh)
- 8. <candidate> - <why it was dropped> (rules)
- 9. <candidate> - <why it was dropped> (both)

## ✅ Looks Good

- <what the PR does well>

## Summary

Process: <the path followed, and everything that did not run as written>
<What the PR does, whether it does what the ticket asks, the verdict, the failed CI checks.>
```

- **Header**, before the first `##`: the title line, `**Head SHA:**` with the whole `HEAD`, `**Candidates:**` as
  `N (xhigh a, rules b, both o) -> c confirmed · q questions · p pre-existing · d dropped` (N = a + b + o =
  c + q + p + d), and `**Suggested event:**` with `APPROVE`, `COMMENT` or `REQUEST_CHANGES`, ` - ` and one reason.
  The team rules' bar decides; where they give none, `REQUEST_CHANGES` when a critical or major finding must be
  fixed before the merge, `APPROVE` when nothing is confirmed and no question blocks it, else `COMMENT`. GitLab has
  no request-changes review: there Cleave offers a suggested `REQUEST_CHANGES` as a comment and shows the suggestion.
- **Sections**, in this order: `## 🔴 Critical`, `## 🟠 Major`, `## 🟡 Minor`, `## ❓ Questions`,
  `## 🟣 Pre-existing`, `## Dropped (never posted)`, `## ✅ Looks Good`, `## Summary`. Leave out a section of items
  that has none. An item's kind is the emoji its section's heading starts with; no `### [ ]` heading goes anywhere
  else.
- **Numbers**: one sequence across the report, the confirmed findings first (critical, major, minor), then the
  questions, the pre-existing problems and the dropped candidates. A number is never used twice.
- **An item**: the heading `### [ ] N. <title>` with its box empty (Cleave ticks the numbers the operator names) and
  a short title, which starts the posted comment in bold; then `**File:**` with the backticked `path:line` and the
  note of step 4; a pre-existing item adds a `**Ticket:**` line (never posted); then the text that is posted: what is
  wrong, the evidence, what to do. A `---` line ends the item.
- **Dropped**: one bullet per candidate, `- N. <candidate> - <why dropped> (<lens>)`, the lens `xhigh`, `rules` or
  `both`. Never posted.
- **Looks Good**: a few bullets. Never posted.
- **Summary**: posted in the review body (on GitLab, a note on the PR), with the items outside the diff. Its first
  line is the `Process:` line Cleave's prompt asks for.

Cleave checks every text it posts (an item's title and text, the Summary) and refuses one that holds an image, an
e-mail address (`user@host.tld`, `mailto:`), an `@` mention, a reference to another owner's issue or PR, or a link
outside the repo's owner or group on `{host}` and the ticket tracker. On GitLab it also refuses a GitLab reference
outside code (`!12`, `#12`, `&12`, `$12`, `group/project!12`, `group/project@<sha>`) and a line starting with `/`
(GitLab runs it as a quick action); `~label` and `%milestone` are fine. Write numbers of items as words
("finding 3"), and code, paths and commands in backticks or a fenced block.

Stop once the report is written: the review is done. The Re-check section is another job's.

## Re-check

Cleave runs this section on its own when the PR's author answered threads the operator started.

1. **The threads.** Done by Cleave: `threads.json` in the run directory holds the PR's unresolved threads,
   `{"head_sha", "threads": [{"id", "path", "line", "outdated", "comments": [{"id", "author", "bot", "body",
   "created_at"}], "turn", "awaits_answer"}], "review_bodies": [...]}`. `review_bodies` lists GitHub's review
   bodies and is always empty on GitLab; a re-check answers threads only. Keep the threads whose `turn` is the
   operator (the prompt names the login).
2. **Weigh each one.** Its first comment is the operator's point, the later ones the answers. Read the code at the
   head (`WT`; `outdated` true means the line changed since the point was made) and decide, with `file:line`
   evidence and by the team rules: `fixed` (the head fixes it), `not fixed`, `convinced` (the answer shows the point
   does not hold) or `not convinced` (it still holds: say why).
3. **Draft a reply** for each: short, English, the verdict first, the evidence after. It is posted in the thread as
   written, so the text rules of step 6 apply.
4. **The replies plan.** Write it to the path the prompt gives, a JSON list with one entry per kept thread:
   `[{"n": 1, "thread_id": "<the thread's id from threads.json>", "body": "<the reply>", "resolve": true}]`. `n`
   counts from 1; `thread_id` is copied exactly, with its JSON type; `resolve` is true when the thread is settled
   (`fixed` or `convinced`) unless the team rules say who resolves. Never a `review_id`, never a `fix_sha`.
5. **Telegram lines.** `tg_lines.json` in the run directory maps each `n` to one English line:
   `<verdict> · <path>:<line> · <gist>`.
