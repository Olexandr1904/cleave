# Feature: GitLab Integration

**Status:** Implemented
**Created:** 2026-04-07
**Updated:** 2026-12-17
**Author:** Oleksandr Brazhenko

## Description

VCS adapter for GitLab. Implements the same `VCSInterface` as the GitHub
adapter, so a project with `vcs.provider: gitlab` runs the full pipeline
end-to-end: clone → branch → push → MR → review-comment loop → CI gate
→ DONE.

## Architecture

- `GitLabAdapter` lives in `integrations/gitlab/gitlab_adapter.py` and
  follows the same shape as `GitHubAdapter`: direct GitLab REST API v4
  via `httpx`, with retries, body-on-failure error surfacing, and an
  async git CLI helper for clone/branch/push.
- Authentication: `Private-Token` header for REST; clone/push uses the
  `https://oauth2:<token>@<host>/<namespace>/<project>.git` URL form so
  workspaces remain authenticated after a token rotation (origin URL is
  rewritten on each push).
- MR ↔ PR mapping: GitLab's MR `iid` is the public identifier and is
  returned by `open_pr`. Discussions with diff-position notes are
  surfaced as `PRComment` objects; general MR notes are skipped. A
  private `_discussion_cache[pr_number]` map records each note's owning
  `discussion_id` so `reply_to_comment` and `resolve_comment` can post
  to the right thread without changing the `VCSInterface` contract.
- CI gate: `check_pr_status` calls `GET /merge_requests/:iid/pipelines`
  and returns `all_passing = (latest.status == "success")`. Latest is
  selected by pipeline `id` (monotonic per project) rather than
  `created_at`, so rapid retries that share a wall-clock second still
  pick the last-created run. No separate `ci.provider: gitlab_ci` is
  added — the VCS adapter owns pipeline status.

## Configuration

`vcs.provider: gitlab` plus a `vcs.gitlab` block — see `GitLabConfig`
in `config/schemas.py`. The dashboard's `+ New organization` wizard renders
the GitLab fields, validates them against the live API via
`validate_gitlab`, and writes the YAML for you.

## Reviewer mode

A GitLab repo can turn reviewer mode on, with everything it does on
GitHub: the Reviews board of its open MRs, unattended reviews and
re-checks, posting the numbers you name, address and findings fixes on
your own MRs, and the board's moves. Its readiness and poster are built
in (`orchestrator/reviewer/readiness_gitlab.py`, `poster_gitlab.py`,
over the GitLab reader `forge_gitlab.py`); a repo's own status and
posting tools (the `command` kinds) stay GitHub's. Only GitLab REST v4
endpoints that exist in GitLab 15.x are used, and a write is one
request, never retried. Set it in the repo's Settings tab on the dashboard
([Repo settings](../dashboard.md#repo-settings)) or by hand in the repo's YAML (the wizard
does not):

```yaml
reviewer:
  enabled: true
  base_branch: develop            # defaults to the repo's default branch
  readiness:
    kind: gitlab                  # the default on GitLab, and the only kind there
  poster:
    kind: gitlab
  process:
    doc_file: example-repo.review.md        # beside this YAML; or doc: for one on the base branch
    run_dir: ".cleave-review/PR_{pr}"
    replies_plan: ".cleave-review/PR_{pr}/replies_{head9}.json"
    worktree_dir: "../review-wt/PR_{pr}"
    prepare_steps: []
    address_doc_file: example-repo.address.md
    address_protected: [".gitlab-ci.yml", ".gitlab/**"]   # the GitLab default
```

- **`doc` or `doc_file`.** Exactly one is set (on GitHub too). `doc` is
  a path in the repo, read from the base branch: a base branch without
  it puts the repo in `doc_missing`. `doc_file` is a file beside the
  repo's YAML (relative, no `..`): it must exist when the config loads,
  else the daemon stops with a config error. Prepare copies it into the
  job's run directory as `process_doc.md`, the session reads that copy,
  and the drift alarm hashes its Prepare section. `address_doc` and
  `address_doc_file` work the same way (at most one; neither means no
  address jobs; the copy is `address_doc.md`).
- **The templates.** `config-live.example/projects/example-project/repos/`
  ships `example-repo.review.md` and `example-repo.address.md`, a pair
  that meets the process contract: the Prepare and Re-check sections,
  the report format of `orchestrator/reviewer/report.py`, the use of
  `anchors.json`, the replies plan, `verdicts.json` and `tg_lines.json`.
  They carry no review rules of their own: one line, `Team rules: read
  docs/REVIEW_GUIDE.md in the base checkout and apply them.`, points the
  model at the repo's own guide, so the team's rules are never copied
  into Cleave. Change that path to the repo's guide.
- **The project.** `vcs.gitlab.project_id` is the project's path
  (`team/example-repo`), or a numeric id together with `git.clone_url`,
  the repo's `https` URL on the host of `vcs.gitlab.url` with no user or
  password (as for the [skill flow](../skill-flow.md#gitlab)). The
  review clone fetches from that URL, and the web links (the MR's URL,
  and the repo's group, `https://<host>/<group>/`, the only GitLab
  prefix a posted text may link to) come from its path. A repo with
  neither is not reviewed: the daemon logs `Reviews enabled for
  <project>/<repo>, but <why>; not reviewed` at start (`its clone URL
  names no project (group/name) under vcs.gitlab.url`, say).
- **The token** is `vcs.gitlab.token`, inherited from the organization,
  the one the ticket flow uses. Posting and the board's moves need the
  `api` scope (`read_api` is not enough). The credential strip's GitLab
  check tells whether the token reaches the project, not its scope; a
  failing token pauses the repo's polls, jobs, moves and posts as on
  GitHub. It never reaches a disk, a URL, a git config or the model's
  session.
- **What differs from GitHub.** Fork MRs are left off the board. A push
  alone neither answers a discussion nor brings a re-check: only notes
  people write move a thread's turn. A push is dated when GitLab
  received it (by the MR's versions), not by its commits' own dates, so
  a commit made before a review note but pushed after it brings a new
  review turn. A review lands as notes (the body
  note with the Summary and the findings outside the diff, then one diff
  discussion per inline finding, then the approval): Cleave does not
  post Request changes on GitLab, so Comment and Approve only. Resolving
  a thread the operator answered is the reviewer's move, so
  `resolve_threads` is never a turn. Re-run CI retries the failed head pipeline, or starts
  one when the head has none or when the pipeline failed only in a job
  GitLab does not list, such as a trigger job. When a listed job failed
  too (one allowed to fail aside), it retries the pipeline, which does not
  run the trigger job again. It pushes no commit.
- **A fix's lint** works as on GitHub ([linting a
  fix](../telegram.md#linting-a-fix)): with the repo's lint gate and a
  non-empty `reviewer.process.lint_paths`, an address or findings fix
  is linted in the job's worktree, inside the build slot, before Push
  is offered. It is a local git and command step that reads and
  writes nothing on GitLab; Gradle's build files then count as
  protected beside `address_protected`.

## References

- Spec: `docs/superpowers/specs/2026-05-12-gitlab-vcs-adapter-design.md`
- Reviewer mode on GitLab: `docs/superpowers/specs/2026-12-17-gitlab-reviewer-design.md`
- Adapter: `integrations/gitlab/gitlab_adapter.py`
- Schema: `config/schemas.py` (`GitLabConfig`, `VCSConfig`)
- Live validator: `integrations/config/config_tools.py` (`validate_gitlab`)

## Out of scope

- GitLab CI as a distinct `ci.provider` (pipeline status is read by the
  VCS adapter).
- MR approval rules, auto-merge, merge-when-pipeline-succeeds.
- Live-network integration tests in CI; manual smoke against a real
  instance is the verification path.
