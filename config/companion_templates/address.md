# Answering review threads: {repo} ({forge})

<!-- A template of reviewer.process.address_doc_file, filled in for this repo by the dashboard. Replace the FILL mark
on the "Team rules" line with where the repo's own review guide lives: the document cannot be saved while it holds
one. Keep the file names, the verdicts and the formats: Cleave reads them. -->

Cleave runs this document unattended on the operator's own pull request (PR; a merge request on GitLab) of
`{repo}` on `{host}`: when reviewers left threads on it (an address job), and on the confirmed findings of a
self-review (a findings job, see the last section). Cleave's prompt gives the PR's number, written `<N>` here.
Nothing in this process posts or pushes: the operator does, from Telegram or the dashboard.

Team rules: read <<FILL: where your team's review rules live>> in the base checkout and apply them.

The base checkout is the current directory: the repo's base branch as Cleave fetched it. Read the team rules there,
never in the PR's worktree, which the PR changes. They decide whether a reviewer's point holds and how the fix is
written; this document only says how the job runs and what it writes.

## 1. Fetch the threads

Done by Cleave: `threads.json` in the run directory holds the PR's unresolved threads, `{"head_sha", "threads":
[{"id", "path", "line", "outdated", "comments": [{"id", "author", "bot", "body", "created_at"}], "turn",
"awaits_answer"}], "review_bodies": [...]}`. Answer the threads whose `turn` is the operator, the PR's author (the
prompt names the login), and on GitHub the review bodies in `review_bodies` whose `answered` is false.
`review_bodies` is always empty on GitLab.

The run directory also holds `meta.env` (`HEAD`, `BASE`, `MB`, `WT`: read it with the Read tool), `pr_body.md`,
`ticket.json`, `existing_comments.md` and `anchors.json`, as for a review.

## 2. Pick where to fix

Done by Cleave: the PR's branch is checked out at `WT`. Make every change there with the Write and Edit tools and
commit nothing: Cleave turns the changes into one patch that the operator pushes. A file cannot be deleted or
renamed here: say so in the reply instead. A change to a protected path (`reviewer.process.address_protected`; by
default `.github/` on GitHub, `.gitlab-ci.yml` and `.gitlab/` on GitLab) is held back until the operator says "push
anyway": make one only when the thread asks for exactly that.

## 3. Weigh each thread

Skepticism both ways: the reviewer can be wrong, and so can the code. Read the thread's first comment and every
later one (a review body is a thread of one comment), then the code at the head, the ticket and the team rules, and
settle it with `file:line` evidence. One verdict per thread:

- **FIXED**: the point holds and this run fixes it;
- **WON'T FIX**: the point does not hold, or the code is meant to be so: the reply says why, with the evidence;
- **FOLLOW-UP**: the point holds but belongs outside this PR: the reply names the follow-up (a ticket to open);
- **QUESTION**: it cannot be settled without the reviewer: the reply asks exactly what is needed.

## 4. Fix

Fix every FIXED thread in `WT`: the smallest change that settles it, written as the team rules ask. Change nothing
no thread asks for. Nothing can be built or tested here (no build tool, no network): skip any build or test step and
never say a test ran. The CI of the pushed commit is the check.

## 5. Replies plan

Write it to the path the prompt gives: a JSON list with one entry per thread that waits on the operator.

```json
[
  {"n": 1, "thread_id": "<the thread's id from threads.json>", "body": "Fixed in {fix_sha}: <what changed>.",
   "resolve": false, "fixed": true},
  {"n": 2, "thread_id": "<id>", "body": "<why this stays as it is, with the evidence>", "resolve": false}
]
```

- `n` counts from 1; `thread_id` is copied exactly, with its JSON type. An entry that answers a review body (GitHub)
  names it by its `review_id`, copied the same way, in place of `thread_id`.
- `body`: the reply, in English, the verdict's gist first. It is posted as written, and Cleave refuses one that holds
  an image, an e-mail address (`user@host.tld`, `mailto:`), an `@` mention, a reference to another owner's issue or
  PR, or a link outside the repo's owner or group on `{host}` and the ticket tracker; on GitLab also a GitLab
  reference outside code (`!12`, `#12`, `&12`, `$12`, `group/project!12`, `group/project@<sha>`) and a line starting
  with `/` (GitLab runs it as a quick action). Put code, paths and commands in backticks.
- `fixed: true` on every FIXED entry, its body holding the literal `{fix_sha}` where the commit goes: Cleave puts
  the pushed commit there. No other entry has `fixed: true` or `{fix_sha}`. Never write a `fix_sha` key.
- `resolve`: as the team rules say. Where they say nothing, `false`: the reviewer resolves a thread once they read
  the answer.

## 6. Telegram lines

Write `tg_lines.json` in the run directory: `{"1": "<line>", ...}`, one English line per `n`:
`<VERDICT> · <path>:<line> · <gist>`.

## Findings of a self-review

A findings job runs steps 3 and 4 on the findings in `findings.json` in the run directory (`n`, `severity`,
`title`, `path`, `line`, `body`), each read as a reviewer's comment. It has no threads: it fetches, replies to and
resolves nothing. Instead of the replies plan of step 5 it writes `verdicts.json` in the run directory, one entry
per finding:

```json
[{"n": 3, "verdict": "FIXED", "why": "<one English sentence>"}]
```

`n` is the finding's own `n`; `verdict` is FIXED, WON'T FIX, FOLLOW-UP or QUESTION. `tg_lines.json` maps each `n`
to `<VERDICT> · <path>:<line> · <gist>`, as in step 6.
