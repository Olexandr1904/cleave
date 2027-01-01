"""Readiness part of kind `gitlab`: the board and threads snapshots, computed from the GitLab API (a GitLab repo has
no tool that prints them)."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path

from orchestrator.reviewer.forge_gitlab import GitLabForgeReader, _login, _notes, _where
from orchestrator.reviewer.models import BoardSnapshot, SnapshotPR, Turn

# The body of the system note GitLab adds when a reviewer requests changes: all such a request leaves when made
# without a comment. The only system note that counts for a turn; matched whole, so no other one passes for it.
_REQUESTED_CHANGES = "requested changes"


def _time(stamp: str) -> datetime:
    # GitLab writes notes in UTC with a Z, commits with their committer's offset; 3.10 reads no Z.
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def _usernames(users: list[dict]) -> list[str]:
    return [u["username"] for u in users]


def _newest(notes: list[dict], login: str) -> datetime | None:
    return max((_time(n["created_at"]) for n in notes if _login(n) == login), default=None)


def _review_notes(discussions: list[dict]) -> list[dict]:
    """The notes that show a person reviewed: the ones people wrote, and GitLab's "requested changes" note."""
    return [n for d in discussions for n in d["notes"] if not n["system"] or n["body"] == _REQUESTED_CHANGES]


def _newest_push(versions: list[dict], commits: list[dict]) -> datetime | None:
    """When GitLab received the newest push that brought a commit that is not merge-only, None without one: the
    created_at of the MR's newest version (GitLab makes one per push) whose head has such a commit the version before
    did not have. A commit's own date is when it was made, which may be long before its push. A commit with two or
    more parents only merges, so it neither brings a review nor counts as one coming after changes were asked for.
    `commits` are the MR's now, with their parents: a version whose commits a force push rewrote has none of them."""
    parents = {c["id"]: c["parent_ids"] for c in commits}
    pushed, had = None, set()
    for version in sorted(versions, key=lambda v: v["id"]):  # oldest first
        has = _history(version["head_commit_sha"], parents)
        if any(len(parents[sha]) < 2 for sha in has - had):
            pushed = _time(version["created_at"])
        had = has
    return pushed


def _history(head: str, parents: dict[str, list[str]]) -> set[str]:
    """`head` and its ancestors among the MR's commits (`parents`, by sha)."""
    found: set[str] = set()
    todo = [head]
    while todo:
        sha = todo.pop()
        if sha in parents and sha not in found:
            found.add(sha)
            todo.extend(parents[sha])
    return found


def _is_thread(discussion: dict) -> bool:
    """An unresolved thread: its first note is resolvable (a plain comment is not), and not every resolvable note
    is resolved."""
    notes = discussion["notes"]
    return bool(notes[0].get("resolvable")) and not all(n["resolved"] for n in notes if n.get("resolvable"))


def _to_answer(discussion: dict, author: str) -> list[str]:
    """Who is to answer a thread of the MR by `author`, from the notes people wrote in it (a system note, as GitLab
    adds when a push changes the thread's line, answers nothing): whoever started it once someone else wrote last,
    then the author once the last note is not theirs. The author's own threads are nobody's turn."""
    notes = _notes([discussion])
    starter, last = _login(notes[0]), _login(notes[-1])
    if starter == author:
        return []
    return [login for login in (starter, author) if login != last]


def _checks_failed(mr: dict, pipeline: dict | None) -> bool:
    """The head's `pipeline` failed, or the head has none while GitLab will not merge without one passing."""
    if pipeline:
        return pipeline["status"] in ("failed", "canceled")
    return mr.get("detailed_merge_status") == "ci_must_pass"


def turns_for(mr: dict, discussions: list[dict], reviewers: list[dict], commits: list[dict], versions: list[dict],
              approvals: list[str], pipeline: dict | None) -> tuple[Turn, ...]:
    """Every person's turns on the MR, by the GitLab turn rules read for each of them: `reviewers` as
    GET …/reviewers gives them (with their states), `commits` with their parent_ids, `versions` as GET …/versions
    gives them (one per push), `approvals` who approved it, `pipeline` its head's (the reader's head_pipeline)."""
    author, draft = _login(mr), mr["draft"]
    # When each reviewer last reviewed: their newest note of these.
    reviewed_at = _review_notes(discussions)
    pushed = _newest_push(versions, commits)
    turns = []
    for login in _usernames(mr["reviewers"]):
        noted = _newest(reviewed_at, login)
        reviewed = noted is not None and (pushed is None or noted > pushed)
        if login != author and not draft and login not in approvals and not reviewed:
            turns.append(Turn(login, "review"))
    threads = [(d["id"], _to_answer(d, author)) for d in discussions if _is_thread(d)]
    rechecks: dict[str, list[str]] = {}
    for thread_id, logins in threads:
        for login in logins:
            if login != author:
                rechecks.setdefault(login, []).append(thread_id)
    turns += [Turn(login, "recheck", tuple(ids)) for login, ids in rechecks.items()]
    answers = tuple(thread_id for thread_id, logins in threads if author in logins)
    if answers:
        turns.append(Turn(author, "answer_threads", answers))
    changes = [r["user"]["username"] for r in reviewers if r.get("state") == "requested_changes"]
    turns += [Turn(author, "address_review", reviewer=login) for login in changes]
    if not draft and not mr["reviewers"]:
        turns.append(Turn(author, "request_review"))
    # When changes were asked for: the reviewer's newest "requested changes" note (a comment since does not ask
    # again), else, without one, their newest note.
    requests = [n for n in reviewed_at if n["system"]]
    for login in changes:
        asked = _newest(requests, login) or _newest(reviewed_at, login)
        if asked is not None and pushed is not None and pushed > asked:
            turns.append(Turn(author, "request_review", reviewer=login))
    if draft:
        turns.append(Turn(author, "finish_draft"))
    if mr["has_conflicts"]:
        turns.append(Turn(author, "resolve_conflicts"))
    if _checks_failed(mr, pipeline):
        turns.append(Turn(author, "fix_checks"))
    if mr.get("detailed_merge_status") == "mergeable":
        turns.append(Turn(author, "merge"))
    return tuple(turns)


def thread_entry(discussion: dict, mr_head: str, author: str, me: str) -> dict | None:
    """The threads-snapshot entry of a discussion on the MR by `author` at `mr_head`, None for one that is not an
    unresolved thread. Its comments are the notes people wrote; its turn is one login: `me` when the thread is
    theirs to answer (so the board's turns and a job's threads agree), else the first who is to answer, "" for
    none."""
    if not _is_thread(discussion):
        return None
    logins = _to_answer(discussion, author)
    position = discussion["notes"][0].get("position")
    return {
        "id": discussion["id"],
        "outdated": bool(position) and position["head_sha"] != mr_head,
        **(_where(position) if position else {"path": None, "line": None}),  # a thread on the MR, at no line
        "comments": [{"id": n["id"], "author": _login(n), "bot": bool(n["author"].get("bot")), "body": n["body"],
                      "created_at": n["created_at"]} for n in _notes([discussion])],
        "turn": me if me in logins else next(iter(logins), ""),
        "awaits_answer": bool(logins),
    }


def involves(mr: dict, me: str, discussions: list[dict], approvals: list[str]) -> bool:
    """Whether `me` is the MR's author, an assignee or a reviewer, approved it or wrote a note on it."""
    return (_login(mr) == me or me in _usernames(mr["assignees"]) or me in _usernames(mr["reviewers"])
            or me in approvals or any(_login(n) == me for n in _notes(discussions)))


def _avatars(mr: dict) -> dict[str, str]:
    users = [mr["author"], *mr["reviewers"], *mr["assignees"]]
    return {u["username"]: u["avatar_url"] for u in users if u.get("avatar_url")}


class GitLabReadiness:
    """Computes the board snapshot (the open MRs that involve the token's user, everyone's turns on each) and an
    MR's threads snapshot through the GitLab reader."""

    def __init__(self, reader: GitLabForgeReader) -> None:
        self.repo = reader.repo
        self._reader = reader
        # (MR, read) -> (the MR's updated_at in the list, what the read gave then).
        self._reads: dict[tuple[int, str], tuple[str, list]] = {}

    def _is_cached(self, listed: dict, read: Callable[[int], Awaitable[list]]) -> bool:
        cached = self._reads.get((listed["iid"], read.__name__))
        return cached is not None and cached[0] == listed["updated_at"]

    async def _cached(self, listed: dict, read: Callable[[int], Awaitable[list]], *, again: bool = False) -> list:
        """What `read` gives of the MR, read when its updated_at in the list changed, or `again`."""
        key = (listed["iid"], read.__name__)
        if again or not self._is_cached(listed, read):
            self._reads[key] = (listed["updated_at"], await read(listed["iid"]))
        return self._reads[key][1]

    async def board(self, clone_dir: Path) -> BoardSnapshot:
        """The open MRs that involve the token's user, by number from the newest. `clone_dir` is not read."""
        me = await self._reader.me()
        listed = await self._reader.open_mrs()
        numbers = {mr["iid"] for mr in listed}
        self._reads = {key: value for key, value in self._reads.items() if key[0] in numbers}
        prs = []
        for item in sorted(listed, key=lambda mr: mr["iid"], reverse=True):
            kept = self._is_cached(item, self._reader.discussions)
            discussions = await self._cached(item, self._reader.discussions)
            approvals = await self._cached(item, self._reader.approvals)
            if not involves(item, me, discussions, approvals):
                continue
            # Resolving a thread without a note leaves updated_at as it was: threads that are someone's turn are read
            # again, once per poll, so no turn outlives its thread.
            if kept and any(_is_thread(d) and _to_answer(d, _login(item)) for d in discussions):
                discussions = await self._cached(item, self._reader.discussions, again=True)
            # Read every time: its head pipeline is not in the list, and it and the merge status change without a
            # new updated_at.
            mr = await self._reader.mr(item["iid"])
            reviewers = await self._cached(item, self._reader.reviewers_state)
            commits = await self._cached(item, self._reader.commits)
            versions = await self._cached(item, self._reader.versions)
            prs.append(SnapshotPR(
                number=mr["iid"], title=mr["title"], url=mr["web_url"], author=_login(mr), draft=mr["draft"],
                threads_truncated=False,  # every discussion is read
                turns=turns_for(mr, discussions, reviewers, commits, versions, approvals,
                                await self._reader.head_pipeline(mr)),
                extra={"avatars": _avatars(mr)},
            ))
        return BoardSnapshot(me=me, prs=tuple(prs))

    async def threads(self, clone_dir: Path, pr: int) -> dict:
        """MR `pr`'s threads snapshot: its unresolved threads, and no review bodies (GitLab has none). `clone_dir`
        is not read."""
        me = await self._reader.me()
        mr = await self._reader.mr(pr)
        author = _login(mr)
        entries = [thread_entry(d, mr["sha"], author, me) for d in await self._reader.discussions(pr)]
        return {"number": mr["iid"], "author": author, "head_sha": mr["sha"],
                "threads": [e for e in entries if e is not None], "review_bodies": []}
