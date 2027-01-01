# Reviewer mode on GitLab — Design

Status: approved by the operator, 2026-12-17. Next: the implementation plan.

## Intent and the why

The operator works at Initech on GitLab repos (`gitlab.example.com/team/...`, self-hosted, one organization since
the [organizations design](2026-12-10-organizations-design.md)). Cleave takes their tickets there, but reviewer
mode, which reviews the PRs waiting on them, answers threads and fixes their own PRs, only runs on GitHub: the
config loader refuses `reviewer.enabled: true` on any other forge (`config_loader.py`, "reviewer mode supports only
GitHub repos in this version"). The Reviews tab of such a repo says `Reviews are off for this repo.`

The operator wants reviewer mode on those repos with **everything it does on GitHub**. The repos carry their own
review rules (a review guide and a review command written for people), but none of the tooling the GitHub reviewer
expects in the repo (a status tool that prints the board, a posting tool). And whether a repo carries a process
document in Cleave's format must be up to each repo: the operator asked for that to be flexible.

Words: this document says **PR** for a GitHub pull request and a GitLab merge request alike, as Cleave's code does.

## Goals

- **G1. A GitLab repo can turn reviewer mode on.** Its Reviews tab shows the board of its open merge requests and
  whose turn it is on each, polled like a GitHub repo's.
- **G2. Review.** When it is the operator's turn to review someone's MR, Cleave reviews it unattended, sends the
  numbered findings to Telegram, and posts exactly the numbers the operator names: inline findings as diff threads,
  the summary as a note, an approval when asked.
- **G3. Re-check.** When the MR's author answered the operator's threads, Cleave re-checks them and drafts the
  replies; the operator's reply posts them and resolves the threads named.
- **G4. Address and findings fixes on the operator's own MRs**, as on GitHub: threads answered with a fix in a
  patch the operator pushes, and the confirmed findings of a self-review fixed.
- **G5. The board's moves**: request review, re-request, mark ready, merge, re-run CI.
- **G6. The process document comes from the repo or from Cleave, per repo**, on both forges: a path on the repo's
  base branch (today's only way), or a file beside the repo's YAML in Cleave's config.
- **G7. Every user-facing text names the repo's forge**, in Telegram and on the dashboard, in both languages.

## Non-goals

- **No settings screen.** The repo settings tab on the dashboard is the next project; this one is configured in the
  repo YAML.
- **No change for GitHub repos.** Their board, jobs, posts, texts and config stay as they are; a GitHub repo's YAML
  needs no edit.
- **No command-kind parts on GitLab.** A GitLab repo uses the built-in readiness and poster only; the `command`
  kinds (a repo's own status and posting tools) stay GitHub's.
- **No GitLab.com-only or paid-tier features** are required (suggested reviewers, approval rules, merge trains).
- **No fork MRs.** An MR whose source project is not the repo's own is left off the board, as the ticket flow
  already skips them.
- **Nothing is ever posted without the operator naming it** — the same rule as on GitHub, unchanged.

## Anti-goals (it fails even if it "works" when…)

- a GitHub repo behaves differently in any way the operator can see;
- something lands on GitLab that the operator did not name, or lands at a head other than the job's;
- Cleave says "posted" when GitLab does not show it, or hides what landed in a partial post;
- the forge token reaches a disk, a URL, a git config or the model's session;
- the GitLab repo's own review rules are copied into Cleave and drift from the team's.

## Constraints

- **Self-hosted GitLab of unknown version.** The design uses only REST v4 endpoints that exist in GitLab 15.x and
  later; the builder checks `GET /api/v4/version` on the operator's host first. A feature the instance lacks
  degrades as stated below, never silently.
- **The token is the repo's `vcs.gitlab.token`** (inherited from the organization), the one the ticket flow uses.
  Posting needs the `api` scope; the credential strip's existing GitLab check reports it.
- **The session stays offline.** The model never talks to GitLab; Cleave's code does all reads and writes, as on
  GitHub.
- **The core's checks stay the core's.** The wrapper around posting (head not moved, named numbers only, body
  checks, post-conditions read back) is shared code; only what it reads and writes is per forge.

## Approaches

1. **GitLab behind the existing seams (picked).** The core already calls three parts per repo: a forge reader, a
   readiness part and a poster. Give each a forge-neutral interface and add built-in GitLab implementations. The
   GitHub implementations keep their behavior; GitHub-shaped bits that leak through the seams (error strings,
   review objects, the dry-run text format, URLs) move behind them.
   Trade-off: moderate changes in the core (posting, service, prepare, clone, texts), no duplication, every part
   tested directly.
2. **GitLab as command tools shipped with Cleave.** Scripts that print exactly what the GitHub reference tools
   print, so the core stays as is. Rejected: Cleave would talk to itself through text parsing, and the formats are
   GitHub's (review batches with events, `pullrequestreview` links, `side: RIGHT`), which GitLab would have to fake.
3. **A separate GitLab reviewer.** A copy of service and posting for GitLab. Rejected: about 10,000 lines twice,
   every fix made twice.

The operator picked approach 1.

## Decided with the operator

- GitLab support comes before the repo settings screen (that one is next).
- Scope: everything the GitHub reviewer does (G2–G5).
- The process document's source is chosen per repo: from the repo, or from a file in Cleave beside the repo's YAML
  (G6). Cleave's file may point the model at the repo's own review rules, which it reads from the fresh base branch.
- Approach 1.
- A push does not count as an answer in a thread: only notes people write move a thread's turn (§2).

## Design

### 1. The forge seam

- **A `ForgeReader` Protocol** in `orchestrator/reviewer/` names the methods the core calls today (`open_prs`,
  `details`, `reviewed_by`, `pr_full`, `comments`, `pr_files`, `prior_review_comments`, `approve`,
  `request_reviewers`, `merge`, `mark_ready`, `merge_state`, `merge_methods`, `review_candidates`, plus the post
  checks of §3 and the re-run of §6). `RepoContext.forge` is typed with it. `GitHubForgeReader` keeps every
  method's behavior and gains the two that move behind the seam: the post check (today's `_verify` in
  `posting.py`) and the re-run (today's empty commit in `service.py`).
- **Forge-neutral errors.** `ForgeError` carries the forge's name, the HTTP status as a number and `unavailable`.
  Callers that match strings today (`"GitHub 401"`, `"GitHub 405"`, `"GitHub 409"`, `"GitHub 422"`) match the
  status instead; the text shown is `"<Forge> <status>"`, so GitHub's texts stay the same.
- **Forge-neutral models.** `PRDetails`, `PRFull`, `MergeState`, `Check` keep their fields. `state` is normalized
  to `open` / `closed` / `merged` (GitLab's `opened` → `open`); `closed_at` is the time the PR stopped being open
  (GitLab: `merged_at` or `closed_at`), so retention sweeps merged MRs. `PRFull.head_repo` becomes
  `same_repo: bool`, which is what the fork check needs.
- **`GitLabForgeReader`** (new), over a small GitLab client that, like the GitHub reader, never retries a write.
  It may share the request code of `integrations/gitlab/gitlab_adapter.py` but not its retrying `_request` for
  writes.

| Method | GitLab source |
|---|---|
| `open_prs` | `GET /projects/:id/merge_requests?state=opened` (iid → `updated_at`); fork MRs dropped |
| `details` | `GET …/merge_requests/:iid`: title, `web_url`, author, `sha`, `draft`, assignees, reviewers; `changes_count` parsed (`"1000+"` → 1000); an answer whose `changes_count` is null (GitLab has not computed the diff yet) is not cached, so the next poll reads it again |
| `reviewed_by` | the login approved the MR, or wrote a note on it |
| `pr_full` | the same MR read, plus `description`, `source_branch`, `target_branch`, `source_project_id` |
| `comments` | `GET …/discussions`: positioned notes are inline, other non-system notes conversation; approvals listed as reviews with state `APPROVED` and an empty body |
| `pr_files` | `GET …/merge_requests/:iid/diffs` (`/changes` on an instance without it); `new_file` / `deleted_file` / `renamed_file` mapped to added / removed / renamed |
| `prior_review_comments` | `GET /repository/commits?path=&ref_name=<base>`, `GET /repository/commits/:sha/merge_requests`, their positioned notes on that path |
| `approve` | `POST …/approve` with `sha` = the job's head (GitLab refuses a moved head) |
| `request_reviewers` | login → user id (`GET /users?username=`), `PUT …/merge_requests/:iid` with `reviewer_ids` = the asked ones first, then the current ones (an instance that keeps one reviewer per MR keeps the first) |
| `merge` | `PUT …/merge` with `sha` and `squash` |
| `merge_methods` | from the project's `merge_method` and `squash_option` (§6) |
| `mark_ready` | `PUT …/merge_requests/:iid` with the title less its draft prefix (`Draft:`, `[Draft]`, `(Draft)`) |
| `merge_state` | `detailed_merge_status`, the head pipeline's status and its jobs (§6) |
| `review_candidates` | the reviewers and approvers of the author's 20 newest MRs, with counts |

### 2. Readiness on GitLab (built-in kind `gitlab`)

The part computes the board snapshot and the threads snapshot from the API, in the existing shapes
(`BoardSnapshot`, the threads dict), so the core reads them as today. `me` is `GET /user`'s username.

**Threads snapshot.** One entry per unresolved resolvable discussion: `id` = the discussion id (a string),
`path`/`line` from the first note's position (`new_line`, else `old_line`), `outdated` when its position's
`head_sha` is not the MR's head, `comments` = its non-system notes (`id`, author username, `bot` from the user's
`bot` flag, `body`, `created_at`), `turn` and `awaits_answer` as below. `review_bodies` is empty: GitLab has no
review bodies. `head_sha` is the MR's `sha`.

**Which MRs.** As the GitHub tool does: the open MRs that involve the operator — they are the author, an
assignee or a reviewer, or they wrote a note on it or approved it. Other MRs are not listed, so the To review
column is not flooded and an idle MR costs no per-MR reads.

**Turns are computed for everyone on a listed MR**, not only the operator, with the rules below read for any
person in place of "the operator": the board's "With others" column, the longest-waiting tile and the card's
"whose move it is" come from the other people's turns (`other_turns`), as on GitHub.

A discussion is a person's to answer when it is unresolved and its last note is not theirs. **Only notes people
write count**: GitLab's system notes (such as "changed this line in version N of the diff", added when a push
touches the thread's line) are ignored for turns, so a push alone neither brings a re-check nor answers a thread.

| Action | When |
|---|---|
| `review` | the operator is a reviewer, not the author; the MR is not a draft; the operator has not approved it; and the operator wrote no note after the newest push that brought a commit that is not merge-only (a commit with two or more parents is merge-only) |
| `recheck` | the operator is not the author, and a discussion the operator started is unresolved with a last note by someone else |
| `answer_threads` | the operator is the author, and a discussion someone else started is the operator's to answer |
| `address_review` | the operator is the author, and a reviewer's state is `requested_changes` (an instance whose reviewers carry no state never emits it). GitLab has no review bodies, so this turn alone starts no address job and makes no Fix now: a session would have nothing to answer. The board and its Telegram turn line show it, and Re-request answers it |
| `request_review` | the operator is the author, the MR is not a draft and has no reviewer; or a reviewer's state is `requested_changes` and a push that brought a non-merge-only commit came after the request, dated by that reviewer's newest "requested changes" system note (by their newest note when there is none; a comment since does not ask again) (`reviewer` = that login) |
| `finish_draft` | the operator is the author and the MR is a draft |
| `resolve_conflicts` | the operator is the author and the MR has conflicts |
| `fix_checks` | the operator is the author and the head pipeline failed |
| `merge` | the operator is the author and `detailed_merge_status` is `mergeable` |

A push is dated when GitLab received it, not by its commits' own dates (a commit made before a note may be pushed
after it): by the MR's versions (`GET …/merge_requests/:iid/versions`, one per push), the `created_at` of the newest
version whose head brings a commit that is not merge-only and that the version before did not have (by the parents
of the MR's commits; a version a force push rewrote brings all of its commits).

`resolve_threads` is not emitted on GitLab: once the operator answered, resolving is the reviewer's move.
The reviewers' states come from `GET …/merge_requests/:iid/reviewers`. The poll reads the MR list, then the details
of each MR whose `updated_at` changed (its discussions, approvals, reviewers, commits and versions, cached as on
GitHub), so an idle repo costs one list call per poll. These reads use only the API: the poll reads them after it
released the review clone, which a job's Prepare or a post may be waiting for.

### 3. Posting on GitLab (built-in poster kind `gitlab`)

**The seam becomes structured.** `posting.py` checks a parsed dry run today (`ReviewDryRun`, the replies steps and
results of `poster_output.py`). The poster interface returns those structures instead of text:
`CommandPoster` parses its tool's output into them with today's parsers (GitHub unchanged), and the GitLab poster
builds them directly. A review payload becomes forge-neutral: `{head, event, comments: [{path, line, body}],
body}`; GitHub's `commit_id` / `side` checks stay inside `CommandPoster`.

**A review on GitLab** is, in order: the body (summary and findings without an anchor) as one note, then one diff
discussion per inline item (`POST …/discussions` with a `text` position: `base_sha`, `start_sha`, `head_sha` from the
MR's `diff_refs`, `new_path`, `new_line`, and `old_line` too for a context line), then the approval when the event is
`APPROVE`. Each note is one unit of the plan (M = the number of units), so a partial post lands a prefix of them.

**Events.** `COMMENT` → the body note, then the threads. `APPROVE` → the body note, the threads, then the approval
at the head (`sha`).
`REQUEST_CHANGES` has no portable REST form, so on a GitLab repo the Telegram message offers **Comment** and
**Approve** only, and a report whose suggested event is `REQUEST_CHANGES` is offered as Comment with the
suggestion shown in its text, with no confirmed finding too: a Comment of the Summary alone is one note there.

The approval follows the last note, so a partial post of an `APPROVE` sent none: its retry keeps "approve"
(`post 2 3 approve no summary`), and is `approve no summary` when every note landed and only the approval did not.
An `APPROVE` whose notes the ledger holds all (nothing left to post) still sends the approval.

**Anchors.** The GitHub tools anchor from maps a repo prepare step computes; the GitLab poster needs its own.
On a GitLab repo (a GitHub repo's tools anchor from the repo's own maps, and its Prepare is unchanged) Prepare
writes `anchors.json` into the run directory, where the session reads it so the report's "anchor moves to"
and "outside the diff" notes follow the same map, and a copy into the job directory as `anchors.prepared.json` (kept
after the job, a reserved name the session's run directory cannot replace) for the poster: per changed file, the new-side lines of the diff's hunks (`git diff -U3 MB..HEAD` in the job
clone), each marked added or context. An item on such
a line posts inline; one within 5 lines of one moves there with `(anchor moves to line L)`; anything else goes to
the body under `### Findings without a diff anchor`. The dry run reports `Anchors: I inline, D degraded to body` as
the GitHub tool does.

**Ledger.** The per-head ledger (`ledgers/<project>/<repo>/PR_<n>/posted_<head9>.json`) records each landed item by
number, path, line and title with its note id, the body note and the approval. A re-run skips an item whose path,
line and title it holds (another review at the head numbers its own items from 1), so a partial post is finished
by posting again. A diff note GitLab refuses for what it is (a 4xx other than 401, 403 and 429: a position
it cannot place, say) would be refused again: the answer says GitLab refused it and leaves its number out of the
retry it offers, a partial post's and a "Not posted" one's alike (the refused note was the run's first). A note
GitLab did not answer (no answer, a 5xx) may still land, and the ledger does not hold it: when GitLab does not show
it, the answer is never "Not posted" and no retry it offers names it.

**Post-conditions.** The reader answers "what did the operator post on this PR at this head since T": GitHub from
its reviews (today's `_verify`, moved behind the seam), GitLab from the discussions and the approvals. On GitLab the
check takes the operator's notes whose ids were absent from the read made right before the confirm run, and
matches each planned unit to one of them: a diff discussion's first note by its new-side path and line and its text
(spacing aside), the body note by its text (equal to the planned body). It compares no time, and no note's position
with the head: GitLab moves a position to each new head. The head is a separate check, made before the confirm run.
The approvals need the operator among `approved_by` when the event was `APPROVE`. Telegram says which numbers
landed, which moved anchor, which went into the body, with a link to each note (`web_url#note_<id>`). Anything planned and not shown is "not posted: …", never "done".

**Replies (re-check and address).** A thread reply is `POST …/discussions/:id/notes`; a resolve is
`PUT …/discussions/:id?resolved=true`. Read back with the threads snapshot, as today. The validation of the plan
against `threads.json` is unchanged; `review_id` entries cannot occur (no review bodies) and are refused.

**The second-approve and "reviewed since" guards**: the operator is among the MR's approvers; a note by the operator
created after the report.

### 4. The process document: from the repo or from Cleave

- `reviewer.process.doc` keeps its meaning: a repo-relative path read from the base branch.
- New: `reviewer.process.doc_file`, a file **beside the repo's YAML** (validated like `skill_flow.environment_file`:
  relative, no `..`, the file exists). Exactly one of `doc` and `doc_file` is set. Likewise `address_doc` and new
  `address_doc_file`, at most one.
- A `doc_file` is copied into the job's run directory by Prepare, and the session's prompt names that copy instead
  of "the document in the current directory". The drift alarm hashes its preparation section the same way.
- `doc_missing` keeps applying to `doc` only; a missing `doc_file` is a config error at load, like a missing
  environment file.
- A Cleave-side document may tell the model to read the repo's own rules (for example `docs/REVIEW_GUIDE.md`) from
  the base checkout, so the team's rules are not copied (anti-goal).
- Works on both forges.
- **This project writes the documents.** Cleave ships a template pair in `config-live.example/` (a review document
  and an address document, with English example names) that meets the process contract: the preparation and
  re-check sections, the report format of `report.py`, the replies plan, `verdicts.json` and `tg_lines.json`, the
  use of `anchors.json`, and a line telling the model which repo files hold the team's own review rules. The
  operator's documents for their GitLab repo are written from it as the last step of the plan, in `config-live/`
  (not committed), and proven by one review run on a real MR before reviews are switched on unattended.

### 5. Git and the clone on GitLab

- **Clone URL and auth** reuse `config/skill_forge.clone_target` (GitLab: the https URL, user `oauth2`), and the
  token header binds to the URL's own host as `skillflow/checkout.py` does. `ReviewClone` takes the URL, the user
  and the host instead of assuming GitHub's.
- **The PR head** is fetched from `+refs/merge-requests/N/head:refs/heads/pr-review/N`; the local name stays.
- **Stacked MRs** (target branch other than the base branch) are handled as on GitHub: the target branch is fetched
  beside it.
- **Pushing a fix** is the same git push to the MR's `source_branch`, refused unless `same_repo`.
- **`FILES` and `CHANGED` in `meta.env`** come from `git diff --numstat MB..HEAD` in the job clone on GitLab (the MR
  API has no additions/deletions). The board's file count is `changes_count`.

### 6. The board's moves on GitLab

| Move | GitLab |
|---|---|
| Request review… / Re-request | `PUT` `reviewer_ids`, the asked ones first; re-request uses GitLab's re-request endpoint where the instance has it, else removes and re-adds the reviewer (the dialog says which). Whom it asked again is whom GitLab removed and re-added: the asked logins that were the MR's reviewers already, as the reader reports them. Afterwards the MR's reviewers are read back and the answer names exactly who GitLab shows: an instance that keeps one reviewer per MR (GitLab Free) replaces rather than adds, and Cleave says so instead of "Asked X" |
| Ready | the title less its draft prefix |
| Merge | `PUT …/merge` with `sha`; methods offered: `merge`, plus `squash` unless the project's `squash_option` is `never`, only `squash` when it is `always` |
| Re-run CI | offered on the operator's own MR under `fix_checks` (the head pipeline failed: retry its failed jobs, `POST /pipelines/:id/retry`; when no listed job failed, one allowed to fail aside, so a job GitLab does not list, such as a trigger job, did, which the retry does not run again, create one; not while a listed job but a manual one waits or runs) and when the head has no pipeline (create one: `POST …/merge_requests/:iid/pipelines`, and a branch pipeline, `POST /projects/:id/pipeline?ref=<source_branch>`, on a project that refuses MR pipelines, unless the head has an MR pipeline). No empty commit. On GitHub the move keeps today's trigger |
| Merge state | `detailed_merge_status` mapped onto today's statuses: `mergeable` → clean; `not_approved`, `blocked_status`, `discussions_not_resolved`, `ci_must_pass`, `ci_still_running` → blocked (with the reason in words); `need_rebase` → behind; `conflict` → dirty; `draft_status` → draft; `checking`, `unchecked` → unknown |
| Checks | the head pipeline's jobs: name, state (`success` → passed, `failed` → failed unless `allow_failure`, else pending) |

### 7. Body checks

`report_edit.body_problems` takes the repo's forge. On GitLab it refuses, besides images and `@` mentions: GitLab
references that notify or cross-link (`!N`, `group/project!N`, `#N`, `&N`, `$snippet`), and any GitLab quick
action (a line outside code starting `/command`, which GitLab runs under the operator's token). `~label` and
`%milestone` are allowed: they neither notify nor act, and `~200ms` is common in findings. References inside an
allowed link are not references, but an allowed link GitLab itself reads as a reference is one: a full URL to an
issue, an MR or an epic (`/-/issues/N`, `/-/merge_requests/N`, `/-/epics/N`, or the older forms without `/-`), which
adds "mentioned in" there, is refused unless it links the MR being posted on.
Allowed links are the repo's GitLab group (`https://<host>/<group>/`) and the tracker's host.

### 8. Texts

- One helper gives the forge's name (`GitHub` / `GitLab`) and the PR reference (`#N` / `!N`); every user-facing
  string that names GitHub or writes `#N` for a PR takes them (about 60 strings in `lines.py`, `posting.py`,
  `service.py`, `merge_block.py`, `prepare.py`, `session.py`, the Ukrainian catalogue). GitHub's texts read as
  today. The word "PR" stays on both forges.
- The session prompts' "not GitHub threads" names the forge. The prompts and `prior_comments.md` write a PR as
  the forge does (`PR !12`): on GitLab `#12` is an issue, which the body check refuses in a finding that cites it.

### 9. Dashboard

- `/api/reviews` gives each repo its `forge` and each person on a card an `avatar` URL (GitLab: the user's
  `avatar_url`; GitHub: as today). The board shows the avatar, else initials.
- Links to posts are any URL on the repo's forge host (GitLab: `…#note_<id>`), not only `https://github.com/`.
- Labels, dialogs and the merge-method list name the repo's forge and reference (`Open !12 on GitLab`).
- The Review now / Fix now / Fix findings buttons, the columns and the panel work unchanged on the snapshot's turns,
  but for Fix now on an `address_review` turn alone (§2: no address job for it).

### 10. Config

```yaml
reviewer:
  enabled: true
  base_branch: develop            # defaults to vcs.gitlab.default_branch
  readiness:
    kind: gitlab                  # the default on a GitLab repo; the only kind allowed there
  poster:
    kind: gitlab
  process:
    doc_file: example-repo.review.md        # beside this YAML; or `doc:` for one on the base branch
    run_dir: ".cleave-review/PR_{pr}"
    replies_plan: ".cleave-review/PR_{pr}/replies_{head9}.json"
    worktree_dir: "../review-wt/PR_{pr}"
    prepare_steps: []
    address_doc_file: example-repo.address.md
    address_protected: [".gitlab-ci.yml", ".gitlab/**"]
```

- The provider check at load accepts GitLab; `kind` defaults per forge (`command` on GitHub, `gitlab` on GitLab)
  and the command fields are required only for `command`.
- `address_protected` defaults per forge: `.github/**` on GitHub, `.gitlab-ci.yml` and `.gitlab/**` on GitLab.
- `config-live.example` gains a commented GitLab repo example.

### 11. Credentials and health

The credential strip's GitLab check already exists. A failing token pauses the repo's polls, jobs, moves and posts
exactly as on GitHub. The texts that say "The GitHub token of …" name the forge.

## Designer's calls (not discussed with the operator)

1. The built-in kinds are named `gitlab` (readiness and poster), not the older spec's `rule`.
2. GitLab reviews post as the body note, then one diff discussion per inline item, then the approval: no draft
   notes, which need a newer GitLab and give nothing the post-condition needs.
3. `REQUEST_CHANGES` is not offered on GitLab (Comment / Approve only).
4. `resolve_threads` is not emitted on GitLab; the operator's turn on their own MR is `answer_threads`.
5. A merge-only commit is one with two or more parents; it neither triggers a review nor restarts the quiet window.
6. Re-run CI creates a new MR pipeline instead of pushing an empty commit.
7. Review candidates come from the author's 20 newest MRs only (GitLab Free has no suggestions).
8. The word "PR" stays on GitLab; only the forge's name and the `!N` reference change.
9. Inline anchors: hunk lines with 3 lines of context, moves within 5 lines.
10. Fork MRs are left off the board.
11. The board lists the MRs that involve the operator (as the GitHub tool does) and computes everyone's turns on
    them.
12. Re-run CI on GitLab: retry a failed head pipeline, or create one when the head has none or when the pipeline
    failed in a job GitLab does not list, such as a trigger job.
13. Request review reads the reviewers back and reports what GitLab shows (one-reviewer instances replace).
14. This project writes a template process document pair and the operator's own documents (§4).

## Left to the builder

- The exact GitLab endpoints for the instance's version (`/diffs` vs `/changes`, the reviewers' states, the
  re-request endpoint), checked against `GET /api/v4/version` on the operator's host.
- How the GitHub `_verify` moves behind the reader without changing its behavior; the GitHub tests must pass
  unchanged.
- Caching of the per-MR reads (discussions, reviewers, commits) by `updated_at`.
- Where the forge-name helper lives and how the Ukrainian catalogue takes the forge as a parameter.
- Test doubles for GitLab: `respx` mocks of the REST endpoints, as the existing GitLab adapter tests do.

## Testing

- The existing reviewer tests keep asserting the same GitHub behavior (the no-change anti-goal). Their test doubles
  and constructors are updated to the new seams (a fake poster returns structures, `ForgeError` takes a status,
  `same_repo` replaces `head_repo`); an assertion about what the operator or GitHub sees is never changed.
- Each GitLab reader method, the readiness rules (one test per turn row), the poster's plan, post and verify
  (including a partial post and a moved head), the body checks and the config validation get unit tests with
  mocked REST.
- One end-to-end test drives a GitLab repo from poll to a posted review through the service with a mocked forge.
