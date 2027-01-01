"""GitLab reads for the reviews board, review jobs and posting: open MRs, MR details, whether a login has reviewed,
the full MR, its comments, its changed files, the diff notes earlier MRs got on them, and its notes and approvals as
reviews; the raw reads the GitLab readiness and poster build on: the token's user, the open MRs and an MR as GitLab
gives them, its diffs, discussions, the reviewers' states, commits with their parents, versions (one per push) and
approvals; the one approve call; the board's moves on an MR: request reviewers (and who to ask), mark ready, merge (and
the methods the project allows, and what blocks a merge), and Re-run CI (retry its failed pipeline, or start one);
and the poster's writes (a note, a diff discussion, a reply in a discussion and its resolve) and the post check of a
review post."""
from __future__ import annotations

import re
from urllib.parse import quote

from integrations.gitlab.gitlab_adapter import GitLabAdapter
from orchestrator.reviewer.forge import (
    ForgeError,
    ReviewCheck,
    ReviewersAsked,
    ReviewersRemoved,
    forge_error,
    forge_write,
    normal_body,
)
from orchestrator.reviewer.merge_block import runs_again
from orchestrator.reviewer.models import (
    Check,
    DryRunPlan,
    ForgeReview,
    MergeState,
    PRComments,
    PRDetails,
    PRFull,
)

_PAGE = 100
_MAX_PAGES = 100
_MAX_CANDIDATES = 10
_CANDIDATE_MRS = 20  # the author's newest MRs whose reviewers and approvers are suggested
# The prefixes that make an MR a draft, as GitLab reads its title: any number of them, leading only.
_DRAFT_PREFIX = re.compile(r"(?:\s*(?:draft:|\[draft\]|\(draft\)))+\s*", re.IGNORECASE)
# detailed_merge_status onto GitHub's merge states; any status not here blocks the merge for a reason of its own.
_MERGE_STATUS = {"mergeable": "CLEAN", "need_rebase": "BEHIND", "conflict": "DIRTY", "draft_status": "DRAFT",
                 "checking": "UNKNOWN", "unchecked": "UNKNOWN"}
_FAILED = ("failed", "canceled")  # a head pipeline Re-run CI retries
# A refused MR pipeline (a project whose CI configuration runs none, or that does not allow them) is started as a
# pipeline of the MR's branch.
_NO_MR_PIPELINE = (400, 403, 405)
# The diff notes of earlier MRs on an MR's files: the last commits of each file on the base branch, and of the MRs
# they came from only the newest, so an MR of hundreds of files stays within a few hundred reads.
_PRIOR_COMMITS_PER_PATH = 3
_PRIOR_MAX_PRS = 10


def _state(mr: dict) -> str:
    # As GitHub's: a merged MR is closed too. A locked MR is one being merged.
    return "open" if mr["state"] == "opened" else "closed"


def _changed_files(mr: dict) -> int:
    # A string, "1000+" past GitLab's diff limit; null while GitLab has not computed the diff.
    count = mr["changes_count"]
    return int(count.rstrip("+")) if count else 0


def _same_project(mr: dict) -> bool:
    return mr["source_project_id"] == mr["target_project_id"]


def _login(item: dict) -> str:
    return item["author"]["username"]


def _notes(discussions: list[dict]) -> list[dict]:
    """The notes people wrote, in discussion order: GitLab's system notes ("added 1 commit", "changed this line in
    version 2 of the diff") left out."""
    return [n for d in discussions for n in d["notes"] if not n["system"]]


def _where(position: dict) -> dict:
    # A removed line has only its old line; an image note has neither.
    return {"path": position["new_path"] or position["old_path"],
            "line": position.get("new_line") or position.get("old_line")}


def _shows(note: dict, payload: dict, starters: set[int]) -> bool:
    """Whether `note` is the one a planned unit posts (check_review); `starters`: the first note of each
    discussion. An inline unit's comment is on the new side: its note is at that new path and line, its text the
    comment's word for word (any spacing or line ending GitLab may change aside)."""
    position = note.get("position")
    if not payload["comments"]:  # the body note
        return not position and normal_body(note["body"]) == normal_body(payload.get("body", ""))
    comment = payload["comments"][0]
    return (note["id"] in starters and bool(position)
            and (position.get("new_path"), position.get("new_line")) == (comment["path"], comment["line"])
            and note["body"].split() == comment["body"].split())


def _unit(numbers: tuple[int, ...]) -> str:
    """A planned unit in a post check's text: its numbers, or the Summary for a body note that holds none."""
    return "#" + " ".join(map(str, numbers)) if numbers else "the Summary"


def _file_status(diff: dict) -> str:
    if diff["new_file"]:
        return "added"
    if diff["deleted_file"]:
        return "removed"
    return "renamed" if diff["renamed_file"] else "modified"


def _check(job: dict) -> Check:
    """A pipeline job as a check: passed when it succeeded, was skipped or may fail; failed when it failed or was
    canceled (a canceled head pipeline is retried as a failed one); else pending."""
    status = job["status"]
    if status in ("success", "skipped"):
        state = "passed"
    elif status in _FAILED:
        state = "passed" if job.get("allow_failure") else "failed"
    else:
        state = "pending"
    return Check(job["name"], state, status.replace("_", " "))


class GitLabForgeReader:
    name = "GitLab"

    def __init__(self, adapter: GitLabAdapter, *, project: str, web_url: str) -> None:
        self._adapter = adapter
        self.repo = project  # the path with its namespace: team/example-repo
        self._web_url = web_url
        self._project = f"/projects/{adapter._project_path}"
        self._mrs = f"{self._project}/merge_requests"
        # One entry per MR (per MR and login), valid while its updated_at stamp matches.
        self._details: dict[int, tuple[str, PRDetails]] = {}
        self._reviewed: dict[tuple[int, str], tuple[str, bool]] = {}
        self._parents: dict[str, list[str]] = {}  # a commit's parents, by sha: they never change

    def pr_url(self, number: int) -> str:
        return f"{self._web_url}/-/merge_requests/{number}"

    def commit_url(self, sha: str) -> str:
        return f"{self._web_url}/-/commit/{sha}"

    async def _get(self, path: str, *, missing_ok: bool = False, **kwargs) -> dict | list | None:
        try:
            return await self._adapter._request("GET", path, missing_ok=missing_ok, **kwargs)
        except Exception as e:
            # The adapter raises HTTPStatusError for a 401/403, a RuntimeError naming the status once its retries
            # are spent.
            raise forge_error("GitLab", e) from None

    async def _write(self, method: str, path: str, body: dict | None = None, *, params: dict | None = None) -> dict:
        """One write, never retried, and GitLab's answer (forge_write)."""
        return await forge_write(self._adapter._client, "GitLab", method, path, json=body, params=params)

    async def _all_pages(self, path: str, *, missing_ok: bool = False, **params) -> list | None:
        """Every page of a list read; None when GitLab answers 404 and `missing_ok`."""
        items: list = []
        # Capped: a server that ignores `page` would otherwise be read forever.
        for page in range(1, _MAX_PAGES + 1):
            batch = await self._get(path, missing_ok=missing_ok, params={**params, "per_page": _PAGE, "page": page})
            if batch is None:
                return None
            items.extend(batch)
            if len(batch) < _PAGE:
                return items
        raise ForgeError("GitLab pagination did not end")

    async def me(self) -> str:
        """The username of the token's user."""
        return (await self._get("/user"))["username"]

    async def mr(self, number: int) -> dict:
        """The MR as GitLab gives it."""
        return await self._get(f"{self._mrs}/{number}")

    async def open_mrs(self) -> list[dict]:
        """The open MRs as GitLab lists them, but those from a fork."""
        mrs = await self._all_pages(self._mrs, state="opened")
        # An MR from a fork is left off the board: its branch is not on this project.
        return [mr for mr in mrs if _same_project(mr)]

    async def open_prs(self) -> dict[int, str]:
        return {mr["iid"]: mr["updated_at"] for mr in await self.open_mrs()}

    async def details(self, number: int, updated_at: str) -> PRDetails:
        cached = self._details.get(number)
        if cached is None or cached[0] != updated_at:
            mr = await self.mr(number)
            # Stamped with the response's own updated_at: a read that lags the list
            # keeps the older stamp and is fetched again on the next call.
            cached = (mr["updated_at"], PRDetails(
                number=mr["iid"],
                title=mr["title"],
                url=mr["web_url"],
                author=_login(mr),
                state=_state(mr),
                head_sha=mr["sha"],
                draft=mr["draft"],
                assignees=tuple(a["username"] for a in mr["assignees"]),
                requested_reviewers=tuple(r["username"] for r in mr["reviewers"]),
                changed_files=_changed_files(mr),
                updated_at=mr["updated_at"],
            ))
            # Not kept while GitLab has not computed the diff (changes_count null): its being ready may not move
            # updated_at, and the 0 files would stay.
            if mr["changes_count"] is not None:
                self._details[number] = cached
        return cached[1]

    async def reviewed_by(self, number: int, login: str, updated_at: str) -> bool:
        """Whether `login` approved the MR or wrote a note on it."""
        key = (number, login)
        cached = self._reviewed.get(key)
        if cached is None or cached[0] != updated_at:
            done = login in await self.approvals(number) or any(
                _login(n) == login for n in _notes(await self.discussions(number)))
            cached = self._reviewed[key] = (updated_at, done)
        return cached[1]

    async def pr_full(self, number: int) -> PRFull:
        # Uncached: a job reads the MR once, right before it starts.
        mr = await self.mr(number)
        return PRFull(
            number=mr["iid"],
            title=mr["title"],
            body=mr["description"] or "",
            url=mr["web_url"],
            state=_state(mr),
            head_sha=mr["sha"],
            base=mr["target_branch"],
            # The MR API counts no lines: Prepare counts them in the job clone.
            additions=0,
            deletions=0,
            changed_files=_changed_files(mr),
            # GitLab leaves closed_at null on a merged MR: it stopped being open when it was merged.
            closed_at=mr["closed_at"] or mr["merged_at"] or "",
            author=_login(mr),
            head_ref=mr["source_branch"],
            head_repo=self.repo if _same_project(mr) else "",
        )

    async def comments(self, number: int) -> PRComments:
        notes = _notes(await self.discussions(number))
        return PRComments(
            inline=tuple({"login": _login(n), **_where(n["position"]), "id": n["id"], "body": n["body"]}
                         for n in notes if n.get("position")),
            # Reviews with a body only, as GitHub's: GitLab has no review bodies, and an approval has no text.
            reviews=(),
            conversation=tuple({"login": _login(n), "body": n["body"]} for n in notes if not n.get("position")),
        )

    async def diffs(self, number: int) -> list[dict]:
        """The MR's changed files as GitLab gives them (old_path, new_path, diff, …). ForgeError, as a failed read is,
        when an instance without /diffs answers /changes with no list of files."""
        files = await self._all_pages(f"{self._mrs}/{number}/diffs", missing_ok=True)
        if files is None:  # /diffs came in GitLab 15.7; an older instance lists the files in /changes
            answer = await self._get(f"{self._mrs}/{number}/changes")
            files = answer.get("changes") if isinstance(answer, dict) else None
            if not isinstance(files, list) or not all(isinstance(f, dict) for f in files):
                raise ForgeError("GitLab's answer for the MR's changes is not understood")
        return files

    async def pr_files(self, number: int) -> list[tuple[str, str]]:
        """Each changed file of the MR as (path, status: added, removed, renamed or modified)."""
        return [(f["new_path"], _file_status(f)) for f in await self.diffs(number)]

    async def prior_review_comments(self, number: int, paths: list[str]) -> list[dict]:
        """The diff notes that earlier MRs got on these paths, newest MR first: the MRs of this project the last
        commits of each path on the base branch came from, but this one. Each {"pr", "title", "login", "path",
        "line", "body"}; line is where the note was made."""
        mr = await self.mr(number)
        titles: dict[int, str] = {}
        seen: set[str] = set()
        for path in paths:
            commits = await self._get(f"{self._project}/repository/commits", params={
                "path": path, "ref_name": mr["target_branch"], "per_page": _PRIOR_COMMITS_PER_PATH})
            for sha in (c["id"] for c in commits if c["id"] not in seen):
                seen.add(sha)
                for other in await self._get(f"{self._project}/repository/commits/{sha}/merge_requests"):
                    # Another project's MR (a fork's own) numbers its iid there, not here.
                    if other["project_id"] == mr["target_project_id"] and other["iid"] != number:
                        titles.setdefault(other["iid"], other["title"])
        wanted = set(paths)
        found = []
        for iid in sorted(titles, reverse=True)[:_PRIOR_MAX_PRS]:
            for n in _notes(await self.discussions(iid)):
                if n.get("position") and (where := _where(n["position"]))["path"] in wanted:
                    found.append({"pr": iid, "title": titles[iid], "login": _login(n), **where, "body": n["body"]})
        return found

    async def reviews(self, number: int) -> list[ForgeReview]:
        """For the posting guards: each note people wrote on the MR as a COMMENTED review (commit_id: the head a
        diff note was made at, "" for any other note), then each approval as an APPROVED one at the MR's head, with
        no time (GitLab says neither when nor at which commit) and the approver's user id negated as its id, so it
        never meets a note's. Uncached: posting compares the reviews before and after a post."""
        mr = await self.mr(number)
        notes = _notes(await self.discussions(number))
        approvers = await self._approvers(number)
        return [ForgeReview(id=n["id"], login=_login(n), state="COMMENTED",
                            commit_id=(n.get("position") or {}).get("head_sha") or "", submitted_at=n["created_at"],
                            body=n["body"], url=f"{mr['web_url']}#note_{n['id']}") for n in notes] + [
            ForgeReview(id=-user["id"], login=user["username"], state="APPROVED", commit_id=mr["sha"],
                        submitted_at="", body="", url=mr["web_url"]) for user in approvers]

    async def discussions(self, number: int) -> list[dict]:
        """The MR's discussions as GitLab gives them, system notes included."""
        return await self._all_pages(f"{self._mrs}/{number}/discussions")

    async def reviewers_state(self, number: int) -> list[dict]:
        """The MR's reviewers as GitLab gives them ({"user", "state", …}); [] on an instance without the read."""
        return await self._all_pages(f"{self._mrs}/{number}/reviewers", missing_ok=True) or []

    async def commits(self, number: int) -> list[dict]:
        """The MR's commits as GitLab gives them, newest first, each with its parent_ids: the MR's list leaves them
        empty on some versions, so such a commit is read on its own, once per sha."""
        out = []
        for commit in await self._all_pages(f"{self._mrs}/{number}/commits"):
            if not commit.get("parent_ids"):
                sha = commit["id"]
                if sha not in self._parents:
                    self._parents[sha] = (await self._get(f"{self._project}/repository/commits/{sha}"))["parent_ids"]
                commit = {**commit, "parent_ids": self._parents[sha]}
            out.append(commit)
        return out

    async def versions(self, number: int) -> list[dict]:
        """The MR's versions as GitLab gives them (id, head_commit_sha, created_at, …): GitLab makes one per push, so
        its created_at is when the push came in."""
        return await self._all_pages(f"{self._mrs}/{number}/versions")

    async def head_pipeline(self, mr: dict) -> dict | None:
        """The MR's head pipeline when it ran on the MR's head, else None (GitLab keeps showing one of an earlier
        head). A merged-results pipeline ran on the merge commit GitLab made of the target branch and the head: it is
        the head's when that commit's second parent, the source side, is the head. The commit is read once per sha;
        one GitLab does not have ties the pipeline to no head."""
        pipeline = mr.get("head_pipeline")
        if not pipeline or pipeline["sha"] == mr["sha"]:
            return pipeline or None
        if pipeline.get("ref") != f"refs/merge-requests/{mr['iid']}/merge":
            return None
        sha = pipeline["sha"]
        if sha not in self._parents:
            commit = await self._get(f"{self._project}/repository/commits/{sha}", missing_ok=True)
            if commit is None:
                return None
            self._parents[sha] = commit["parent_ids"]
        return pipeline if self._parents[sha][1:] == [mr["sha"]] else None

    async def _approvers(self, number: int) -> list[dict]:
        return [a["user"] for a in (await self._get(f"{self._mrs}/{number}/approvals"))["approved_by"]]

    async def approvals(self, number: int) -> list[str]:
        """The usernames of who approved the MR."""
        return [user["username"] for user in await self._approvers(number)]

    async def approve(self, number: int, head: str) -> ForgeReview:
        """Approve the MR at `head` with exactly one POST, never retried: GitLab refuses it (409) when the MR's head
        moved. A ForgeError's `unavailable` as _write's. GitLab answers the MR's approvals, not this one: the review
        returned names no login or id (posting reads the approvals back)."""
        await self._write("POST", f"{self._mrs}/{number}/approve", {"sha": head})
        return ForgeReview(id=0, login="", state="APPROVED", commit_id=head, submitted_at="", body="",
                           url=self.pr_url(number))

    async def add_note(self, number: int, body: str) -> dict:
        """A note on the MR at no line: one POST, never retried, and GitLab's answer (the note). ForgeError as
        _write's."""
        return await self._write("POST", f"{self._mrs}/{number}/notes", {"body": body})

    async def add_discussion(self, number: int, body: str, position: dict) -> dict:
        """A diff discussion on the MR at `position` (a text position): one POST, never retried, and GitLab's
        answer (the discussion, its note first). ForgeError as _write's."""
        return await self._write("POST", f"{self._mrs}/{number}/discussions", {"body": body, "position": position})

    async def reply(self, number: int, discussion_id: str, body: str) -> dict:
        """A note in the MR's discussion `discussion_id`: one POST, never retried, and GitLab's answer (the note).
        ForgeError as _write's."""
        return await self._write("POST", f"{self._discussion(number, discussion_id)}/notes", {"body": body})

    async def resolve(self, number: int, discussion_id: str) -> None:
        """Resolve the MR's discussion `discussion_id`: one PUT, never retried. ForgeError as _write's."""
        await self._write("PUT", self._discussion(number, discussion_id), params={"resolved": "true"})

    def _discussion(self, number: int, discussion_id: str) -> str:
        return f"{self._mrs}/{number}/discussions/{quote(discussion_id, safe='')}"

    async def check_review(self, number: int, me: str, before: set[int], plan: DryRunPlan, event: str,
                           head: str) -> ReviewCheck:
        """One read of a review post's post-condition: the MR's discussions, then its approvals. Each planned unit
        (plan.payloads, in order) is shown by a note of mine that GitLab did not list before the post (`before`)
        and no earlier unit took: the body unit's by a note at no line with the planned text, an inline unit's by
        the first note of a discussion on the new side at its comment's path and line, with its text (`_shows`). A
        note's position is not compared with `head`: GitLab moves it to each new head, and posting refuses a moved
        head before it posts. `landed` holds the units shown up to the first that is not; an APPROVE also needs me
        among the approvers (`approved`), and one with no unit (an approve without a body) lands as that approval, its id my
        user id negated as reviews() gives it. Any other plan whose units are not its payloads never holds. A
        ForgeError is raised."""
        discussions = await self.discussions(number)
        approvers = await self._approvers(number)
        starters = {d["notes"][0]["id"] for d in discussions if d["notes"]}
        new = [n for n in _notes(discussions) if _login(n) == me and n["id"] not in before]
        url = self.pr_url(number)
        approve_only = event == "APPROVE" and not plan.payloads and (
            plan.reviews, plan.comments, plan.first_body) == (1, 0, "")
        why: str | None = None
        landed: list[tuple[int, str]] = []
        ids: list[int] = []
        if len(plan.payloads) != plan.reviews and not approve_only:
            why = "the plan lists no units"  # nothing to match the post against: it never holds
        for i, payload in enumerate(plan.payloads if why is None else (), 1):
            shown = next((n for n in new if n["id"] not in ids and _shows(n, payload, starters)), None)
            if shown is None:
                why = f"GitLab shows no note for {_unit(plan.batches[i - 1])}"
                break
            ids.append(shown["id"])
            landed.append((i, f"{url}#note_{shown['id']}"))
        mine = None
        if event == "APPROVE":
            mine = next((user for user in approvers if user["username"] == me), None)
            if mine is None:
                why = why or f"GitLab shows no approval by {me}"
            elif approve_only:
                landed, ids = [(1, url)], [-mine["id"]]
        return ReviewCheck(why=why, landed=tuple(landed), ids=tuple(ids), new=bool(new),
                           approved=mine is not None)

    async def _user_id(self, login: str) -> int:
        users = await self._get("/users", params={"username": login})
        if not users:
            raise ForgeError(f"no GitLab user {login}")
        return users[0]["id"]

    async def request_reviewers(self, number: int, logins: list[str]) -> ReviewersAsked:
        """Ask `logins` to review the MR, beside its reviewers: one PUT of the reviewers with the asked ones first (an
        instance that keeps one reviewer per MR keeps the first). One who is a reviewer already is asked again by
        removing them (a PUT) and adding them back (the next one), which GitLab notifies as a new request: the
        answer's `again` names them as asked. Then the reviewers are read back: `shown` the usernames GitLab shows
        when an asked login or an earlier reviewer is missing from them, else None, as when the read fails or is not
        understood (the writes landed). ForgeError for a login GitLab has no user of (nothing written), and as
        _write's: a failed write is not followed by the next; ReviewersRemoved when GitLab refused adding back the
        ones it removed."""
        ids = [await self._user_id(login) for login in logins]
        asked = list(dict.fromkeys(ids))
        reviewers = {user["id"]: user["username"] for user in (await self.mr(number))["reviewers"]}
        current = list(reviewers)
        again = [user_id for user_id in asked if user_id in reviewers]
        if again:
            await self._write("PUT", f"{self._mrs}/{number}", {
                "reviewer_ids": [user_id for user_id in current if user_id not in again]})
        try:
            await self._write("PUT", f"{self._mrs}/{number}", {
                "reviewer_ids": asked + [user_id for user_id in current if user_id not in asked]})
        except ForgeError as e:
            if not again or e.unavailable:  # nothing removed, or the adding back may have landed
                raise
            raise ReviewersRemoved(str(e), [reviewers[user_id] for user_id in again], status=e.status) from None
        done = ReviewersAsked(again=tuple(login for login, user_id in zip(logins, ids) if user_id in again))
        try:
            after = [(user["id"], user["username"]) for user in (await self.mr(number))["reviewers"]]
        except (ForgeError, KeyError, TypeError):
            return done
        if {*asked, *current} <= {user_id for user_id, _ in after}:
            return done
        return ReviewersAsked(again=done.again, shown=tuple(login for _, login in after))

    async def merge(self, number: int, head: str, method: str) -> None:
        """Merge the MR, squashed when `method` is squash, only while its head is `head` (GitLab answers 409
        otherwise)."""
        await self._write("PUT", f"{self._mrs}/{number}/merge", {"sha": head, "squash": method == "squash"})

    async def mark_ready(self, number: int) -> None:
        """Mark a draft MR ready: its title less its draft prefixes. One that is not a draft is left alone."""
        title = (await self.mr(number))["title"]
        prefix = _DRAFT_PREFIX.match(title)
        if prefix:
            await self._write("PUT", f"{self._mrs}/{number}", {"title": title[prefix.end():]})

    async def merge_state(self, number: int) -> MergeState:
        """What GitLab says of merging the MR: its detailed_merge_status mapped onto GitHub's merge states (kept as
        `detail`), a review required while it is not approved, and the checks of its head pipeline's jobs (None when
        the head has no pipeline: one of an earlier head is not the head's) and that pipeline's own status."""
        mr = await self.mr(number)
        detail = mr.get("detailed_merge_status") or ""
        pipeline = await self.head_pipeline(mr)
        checks = await self._pipeline_checks(pipeline) if pipeline else None
        return MergeState(status=_MERGE_STATUS.get(detail, "BLOCKED"), base=mr["target_branch"],
                          head_ref=mr["source_branch"], head_sha=mr["sha"], cross_repo=not _same_project(mr),
                          review="REVIEW_REQUIRED" if detail == "not_approved" else "", checks=checks, detail=detail,
                          pipeline=pipeline["status"] if pipeline else "")

    async def _pipeline_checks(self, pipeline: dict) -> tuple[Check, ...]:
        """The pipeline's jobs as checks. GitLab leaves some out of the list, such as its trigger jobs."""
        return tuple(_check(job) for job in await self._all_pages(
            f"{self._project}/pipelines/{pipeline['id']}/jobs"))

    async def rerun_ci(self, number: int, head: str) -> str:
        """Start the MR's CI again at `head`, in words: retry the failed (or canceled) jobs of its head pipeline, or
        create a pipeline where its head has none, or one that no listed job failed (a job GitLab does not list,
        such as a trigger job, did, which its retry does not run again): an MR pipeline, or one of its branch on a
        project that refuses that (400, 403, 405), unless the head has an MR pipeline, which GitLab would keep as the
        head's. ForgeError("head moved") when the MR's head is not `head`, ForgeError("pipeline not failed") when its
        head pipeline neither failed nor was canceled, or a listed job of it runs again; each write as _write's."""
        mr = await self.mr(number)
        if mr["sha"] != head:
            raise ForgeError("head moved")
        pipeline = await self.head_pipeline(mr)
        if pipeline:
            if pipeline["status"] not in _FAILED:
                raise ForgeError("pipeline not failed")
            checks = await self._pipeline_checks(pipeline)
            if runs_again(checks):  # retried meanwhile: the status is an old one
                raise ForgeError("pipeline not failed")
            if any(check.state == "failed" for check in checks):
                await self._write("POST", f"{self._project}/pipelines/{pipeline['id']}/retry")
                return f"Retried the failed jobs of pipeline {pipeline['id']}."
        try:
            started = await self._write("POST", f"{self._mrs}/{number}/pipelines")
        except ForgeError as e:
            of_mr = pipeline is not None and (pipeline.get("ref") or "").startswith("refs/merge-requests/")
            if e.status not in _NO_MR_PIPELINE or of_mr:
                raise
            started = await self._write("POST", f"{self._project}/pipeline", params={"ref": mr["source_branch"]})
        pipeline_id = started.get("id")
        # Started either way: an answer without the id is no failure.
        return f"Started pipeline {pipeline_id}." if isinstance(pipeline_id, int) else "Started a pipeline."

    async def merge_methods(self) -> list[str]:
        """The merge methods the project allows, by its squash_option: merge, and squash unless it never squashes;
        only squash when it always does. A token that does not see the option is offered both: GitLab refuses a
        squash the project does not allow."""
        option = (await self._get(self._project)).get("squash_option")
        if option == "never":
            return ["merge"]
        return ["squash"] if option == "always" else ["merge", "squash"]

    async def review_candidates(self, number: int, author: str) -> list[dict]:
        """Who to ask for a review of the MR: who reviewed or approved the author's 20 newest MRs, by how many of
        them, then by login; never the author or one asked already. At most 10, each with its reason."""
        mr = await self.mr(number)
        skip = {author, _login(mr), *(user["username"] for user in mr["reviewers"])}
        recent = await self._get(self._mrs, params={"author_username": author, "order_by": "created_at",
                                                     "sort": "desc", "per_page": _CANDIDATE_MRS})
        counts: dict[str, int] = {}
        for other in recent:
            people = {user["username"] for user in other["reviewers"]} | set(await self.approvals(other["iid"]))
            for login in people - skip:  # MRs, not reviews: one MR reviewed and approved counts once
                counts[login] = counts.get(login, 0) + 1
        ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:_MAX_CANDIDATES]
        return [{"login": login, "reason": f"reviewed {count} of the author's recent PRs"} for login, count in ranked]
