# tests/unit/test_reviewer_readiness_gitlab.py
from __future__ import annotations

import json

import pytest
import respx

from integrations.gitlab.gitlab_adapter import GitLabAdapter
from orchestrator.reviewer.forge_gitlab import GitLabForgeReader
from orchestrator.reviewer.merge_block import pipeline_to_rerun
from orchestrator.reviewer.models import SnapshotPR, Turn
from orchestrator.reviewer.readiness import parse_threads_snapshot
from orchestrator.reviewer.readiness_gitlab import GitLabReadiness, involves, thread_entry, turns_for

API = "https://gitlab.example.com/api/v4"
PROJECT = f"{API}/projects/team%2Fexample-repo"
MRS = f"{PROJECT}/merge_requests"
WEB = "https://gitlab.example.com/team/example-repo"
HEAD, OLD = "a" * 40, "b" * 40
T0, T1, T2, T3 = (f"2026-12-17T1{h}:00:00.000Z" for h in range(4))


def reader() -> GitLabForgeReader:
    return GitLabForgeReader(GitLabAdapter("tok", "team/example-repo", "https://gitlab.example.com"),
                             project="team/example-repo", web_url=WEB)


def user(login: str) -> dict:
    return {"username": login, "avatar_url": f"https://gitlab.example.com/uploads/{login}.png"}


def mr(iid=12, author="alice", reviewers=("bob",), assignees=(), **fields) -> dict:
    """An MR as GET …/merge_requests/:iid gives it (the fields the readiness reads)."""
    return {"iid": iid, "title": "Fix cart sync", "web_url": f"{WEB}/-/merge_requests/{iid}", "author": user(author),
            "reviewers": [user(r) for r in reviewers], "assignees": [user(a) for a in assignees], "draft": False,
            "sha": HEAD, "has_conflicts": False, "detailed_merge_status": "not_approved",
            "head_pipeline": {"id": 90, "sha": HEAD, "status": "success"}, "updated_at": T0,
            "source_project_id": 7, "target_project_id": 7, **fields}


def note(note_id, login, at=T1, *, system=False, resolvable=True, pos=None, body=None, bot=None) -> dict:
    n = {"id": note_id, "body": body or f"n{note_id}", "author": {"username": login}, "system": system,
         "created_at": at, "resolvable": resolvable and not system, "resolved": False}
    if bot is not None:
        n["author"]["bot"] = bot
    if pos:
        n["position"] = pos
    return n


def thread(disc_id, *notes, resolved=False) -> dict:
    return {"id": disc_id, "individual_note": False,
            "notes": [{**n, "resolved": resolved and n["resolvable"]} for n in notes]}


def position(path="app/Cart.kt", new_line=5, old_line=None, head_sha=HEAD) -> dict:
    return {"base_sha": "c" * 40, "start_sha": "c" * 40, "head_sha": head_sha, "old_path": path, "new_path": path,
            "position_type": "text", "old_line": old_line, "new_line": new_line}


def commit(sha, at, parents=1) -> dict:
    return {"id": sha, "committed_date": at, "created_at": at, "parent_ids": [f"{sha}p{i}" for i in range(parents)]}


def version(version_id, head, at) -> dict:
    """An MR version as GET …/merge_requests/:iid/versions gives it: GitLab makes one per push."""
    return {"id": version_id, "head_commit_sha": head, "base_commit_sha": "c" * 40, "start_commit_sha": "c" * 40,
            "created_at": at, "state": "collected"}


def pushed_one_by_one(commits) -> list[dict]:
    """The versions of commits (newest first) each pushed alone when it was made."""
    return [version(i, c["id"], c["committed_date"]) for i, c in enumerate(reversed(list(commits)), 1)][::-1]


def reviewer(login, state="unreviewed") -> dict:
    return {"user": user(login), "state": state, "created_at": T0}


PUSHED = (commit("c1", T0),)  # one commit, before every note


def turns(the_mr=None, discussions=(), reviewers=None, commits=PUSHED, approvals=(), versions=None):
    the_mr = the_mr or mr()
    if reviewers is None:
        reviewers = [reviewer(r["username"]) for r in the_mr["reviewers"]]
    if versions is None:
        versions = pushed_one_by_one(commits)
    return turns_for(the_mr, list(discussions), list(reviewers), list(commits), list(versions), list(approvals),
                     the_mr["head_pipeline"])


def actions(found, action):
    return [t for t in found if t.action == action]


# --- the turn table, one row per test ---

def test_review_turn():
    assert turns() == (Turn("bob", "review"),)
    assert actions(turns(approvals=["bob"]), "review") == []  # approved
    assert actions(turns(mr(draft=True)), "review") == []
    assert actions(turns(mr(reviewers=("alice",))), "review") == []  # the author asked for her own review


def test_review_turn_not_after_my_note():
    noted = [thread("d1", note(1, "bob", T2, resolvable=False))]  # a plain comment
    assert actions(turns(discussions=noted, commits=[commit("c1", T1)]), "review") == []
    assert actions(turns(discussions=noted, commits=[commit("c2", T3), commit("c1", T1)]), "review") == [
        Turn("bob", "review")]
    # Instants, not strings: 12:30+02:00 is 10:30 UTC, before a note at 11:00 UTC.
    early = [thread("d1", note(1, "bob", "2026-12-17T11:00:00.000Z", resolvable=False))]
    assert actions(turns(discussions=early, commits=[commit("c1", "2026-12-17T12:30:00.000+02:00")]), "review") == []
    # A system note bob caused is not a note he wrote.
    system = [thread("s1", note(1, "bob", T2, system=True, body="requested review from @carol"))]
    assert actions(turns(discussions=system, commits=[commit("c1", T1)]), "review") == [Turn("bob", "review")]


def test_merge_only_commit_ignored():
    noted = [thread("d1", note(1, "bob", T2, resolvable=False))]
    merged_in = [commit("m1", T3, parents=2), commit("c1", T1)]  # the target branch merged in after the note
    assert actions(turns(discussions=noted, commits=merged_in), "review") == []


def test_push_dated_when_gitlab_received_it():
    # c2 was committed at 10:00, bob noted at 10:30, c2 was pushed at 11:00: c2 is new to bob.
    at = "2026-12-17T10:{}:00.000Z".format
    commits = [{"id": "c2", "committed_date": at("00"), "parent_ids": ["c1"]},
               {"id": "c1", "committed_date": "2026-12-17T09:00:00.000Z", "parent_ids": ["base"]}]
    versions = [version(2, "c2", "2026-12-17T11:00:00.000Z"), version(1, "c1", "2026-12-17T09:05:00.000Z")]
    noted = [thread("d1", note(1, "bob", at("30"), resolvable=False))]
    assert actions(turns(discussions=noted, commits=commits, versions=versions), "review") == [Turn("bob", "review")]
    # The same for the author's re-request row: the changes bob asked for at 10:30 came at 11:00.
    asked = [reviewer("bob", "requested_changes")]
    found = turns(discussions=noted, reviewers=asked, commits=commits, versions=versions)
    assert actions(found, "request_review") == [Turn("alice", "request_review", reviewer="bob")]
    # Pushed at 10:20, before the note: no new review turn.
    early = [version(2, "c2", at("20")), version(1, "c1", "2026-12-17T09:05:00.000Z")]
    assert actions(turns(discussions=noted, commits=commits, versions=early), "review") == []


def test_push_of_merge_only_commits_is_no_push():
    noted = [thread("d1", note(1, "bob", T2, resolvable=False))]
    commits = [{"id": "m1", "committed_date": T0, "parent_ids": ["c1", "dev"]},
               {"id": "c1", "committed_date": T0, "parent_ids": ["base"]}]
    # The target branch merged in and pushed after the note: the version brings m1 alone.
    merged = [version(2, "m1", T3), version(1, "c1", T1)]
    assert actions(turns(discussions=noted, commits=commits, versions=merged), "review") == []
    # A version at the same head (the target branch moved) brings no commit.
    same = [version(3, "m1", T3), version(2, "m1", T2), version(1, "c1", T0)]
    assert actions(turns(discussions=noted, commits=commits, versions=same), "review") == []
    # A force push: the head before it is not among the MR's commits now, so all of them are new.
    forced = [version(2, "m1", T3), version(1, "gone", T0)]
    assert actions(turns(discussions=noted, commits=commits, versions=forced), "review") == [Turn("bob", "review")]


def test_recheck_turn():
    found = turns(discussions=[
        thread("d1", note(1, "bob"), note(2, "alice", T2)),  # answered by the author: bob re-checks
        thread("d2", note(3, "bob"), note(4, "alice", T2), resolved=True),
        thread("d3", note(5, "bob")),  # bob wrote last: the author's
        thread("d4", note(6, "bob", resolvable=False), note(7, "alice", T2, resolvable=False)),  # not a thread
        thread("d5", note(8, "bob"), note(9, "alice", T2)),
    ])
    assert actions(found, "recheck") == [Turn("bob", "recheck", ("d1", "d5"))]


def test_answer_threads_turn():
    found = turns(discussions=[
        thread("d1", note(1, "bob")),
        thread("d2", note(2, "bob"), note(3, "alice", T2)),  # answered
        thread("d3", note(4, "alice"), note(5, "bob", T2)),  # the author's own: nobody's turn
        thread("d4", note(6, "carol"), note(7, "alice", T2), note(8, "carol", T3)),
    ])
    assert actions(found, "answer_threads") == [Turn("alice", "answer_threads", ("d1", "d4"))]
    assert actions(found, "recheck") == [Turn("bob", "recheck", ("d2",))]


def test_system_note_ignored():
    pushed = note(3, "alice", T3, system=True, body="changed this line in version 2 of the diff")
    answered = thread("d1", note(1, "bob", pos=position()), note(2, "alice", T2), pushed)
    found = turns(discussions=[answered])
    assert actions(found, "recheck") == [Turn("bob", "recheck", ("d1",))] and actions(found, "answer_threads") == []
    # A push alone answers nothing.
    found = turns(discussions=[thread("d1", note(1, "bob", pos=position()), pushed)])
    assert actions(found, "answer_threads") == [Turn("alice", "answer_threads", ("d1",))]
    assert actions(found, "recheck") == []
    entry = thread_entry(answered, HEAD, "alice", "bob")
    assert [c["id"] for c in entry["comments"]] == [1, 2] and (entry["turn"], entry["awaits_answer"]) == ("bob", True)


def test_address_review_turn():
    found = turns(mr(reviewers=("bob", "carol")),
                  reviewers=[reviewer("bob", "requested_changes"), reviewer("carol", "requested_changes")])
    assert actions(found, "address_review") == [Turn("alice", "address_review", reviewer="bob"),
                                                Turn("alice", "address_review", reviewer="carol")]
    assert actions(turns(reviewers=[reviewer("bob", "reviewed")]), "address_review") == []
    assert actions(turns(reviewers=[]), "address_review") == []  # an instance whose reviewers carry no state


def test_request_review_no_reviewer():
    assert actions(turns(mr(reviewers=())), "request_review") == [Turn("alice", "request_review", reviewer="")]
    assert actions(turns(mr(reviewers=(), draft=True)), "request_review") == []
    assert actions(turns(), "request_review") == []


def test_request_review_after_changes():
    asked = [reviewer("bob", "requested_changes")]
    review = [thread("d1", note(1, "bob", T1, pos=position()))]
    fixed = turns(discussions=review, reviewers=asked, commits=[commit("c2", T2), commit("c1", T0)])
    assert actions(fixed, "request_review") == [Turn("alice", "request_review", reviewer="bob")]
    assert actions(turns(discussions=review, reviewers=asked, commits=[commit("m1", T2, parents=2),
                                                                         commit("c1", T0)]), "request_review") == []
    assert actions(turns(discussions=review, reviewers=asked, commits=[commit("c1", T0)]), "request_review") == []
    # Changes requested with no comment: GitLab's "requested changes" note by bob dates the request.
    silent = [thread("s1", note(1, "bob", T1, system=True, body="requested changes"))]
    assert actions(turns(discussions=silent, reviewers=asked, commits=[commit("c2", T2)]), "request_review") == [
        Turn("alice", "request_review", reviewer="bob")]
    assert actions(turns(discussions=silent, reviewers=asked, commits=[commit("c1", T0)]), "request_review") == []
    # Any other system note of bob's after the push (a label, a title, a mention) does not date the request.
    for body in ('added ~"needs work" label', "changed title from **Fix** to **Fix cart sync**", "requested changes!",
                 "mentioned in merge request !13"):
        later = [*review, thread("s2", note(2, "bob", T3, system=True, body=body))]
        assert actions(turns(discussions=later, reviewers=asked, commits=[commit("c2", T2), commit("c1", T0)]),
                       "request_review") == [Turn("alice", "request_review", reviewer="bob")], body


def test_request_dated_by_its_own_note_not_a_later_comment():
    # Bob asks for changes at T1, alice pushes at T2, bob comments at T3 and still asks for them: the push came
    # after the request, so alice may re-request. Bob's comment does count as reviewing since the push.
    asked = [reviewer("bob", "requested_changes")]
    later = [thread("s1", note(1, "bob", T1, system=True, body="requested changes")),
             thread("d1", note(2, "bob", T3, resolvable=False))]
    found = turns(discussions=later, reviewers=asked, commits=[commit("c2", T2), commit("c1", T0)])
    assert actions(found, "request_review") == [Turn("alice", "request_review", reviewer="bob")]
    assert actions(found, "address_review") == [Turn("alice", "address_review", reviewer="bob")]
    assert actions(found, "review") == []
    # Asked again at T3, after the push: the push is not after the newest request.
    again = [*later, thread("s2", note(3, "bob", T3, system=True, body="requested changes"))]
    found = turns(discussions=again, reviewers=asked, commits=[commit("c2", T2), commit("c1", T0)])
    assert actions(found, "request_review") == []


def test_silent_request_for_changes_is_a_review():
    # Changes requested with no comment end bob's own review turn, until a commit comes after them.
    asked = [reviewer("bob", "requested_changes")]
    silent = [thread("s1", note(1, "bob", T1, system=True, body="requested changes"))]
    before = turns(discussions=silent, reviewers=asked, commits=[commit("c1", T0)])
    assert actions(before, "review") == [] and actions(before, "request_review") == []
    after = turns(discussions=silent, reviewers=asked, commits=[commit("c2", T2), commit("c1", T0)])
    assert actions(after, "review") == [Turn("bob", "review")]
    assert actions(after, "request_review") == [Turn("alice", "request_review", reviewer="bob")]


def test_finish_draft():
    assert actions(turns(mr(draft=True)), "finish_draft") == [Turn("alice", "finish_draft")]
    assert actions(turns(), "finish_draft") == []


def test_resolve_conflicts():
    assert actions(turns(mr(has_conflicts=True)), "resolve_conflicts") == [Turn("alice", "resolve_conflicts")]
    assert actions(turns(), "resolve_conflicts") == []


def test_fix_checks_failed_pipeline():
    failed = mr(head_pipeline={"id": 90, "sha": HEAD, "status": "failed"})
    assert actions(turns(failed), "fix_checks") == [Turn("alice", "fix_checks")]
    canceled = mr(head_pipeline={"id": 90, "sha": HEAD, "status": "canceled"})
    assert actions(turns(canceled), "fix_checks") == [Turn("alice", "fix_checks")]
    assert actions(turns(), "fix_checks") == []


def test_fix_checks_no_pipeline_ci_must_pass():
    must = mr(head_pipeline=None, detailed_merge_status="ci_must_pass")
    assert actions(turns(must), "fix_checks") == [Turn("alice", "fix_checks")]
    assert actions(turns(mr(head_pipeline=None)), "fix_checks") == []  # no pipeline required
    running = mr(head_pipeline={"id": 90, "sha": HEAD, "status": "running"}, detailed_merge_status="ci_must_pass")
    assert actions(turns(running), "fix_checks") == []


def test_merge_turn():
    assert actions(turns(mr(detailed_merge_status="mergeable")), "merge") == [Turn("alice", "merge")]
    assert actions(turns(), "merge") == []


def test_other_peoples_turns():
    found = turns(
        mr(reviewers=("bob", "carol"), detailed_merge_status="mergeable"),
        discussions=[thread("d1", note(1, "bob"), note(2, "alice", T2)),
                     thread("d2", note(3, "dave"))],
        approvals=["bob"],
    )
    assert found == (Turn("carol", "review"), Turn("bob", "recheck", ("d1",)),
                     Turn("alice", "answer_threads", ("d2",)), Turn("alice", "merge"))


def test_three_people_thread_is_both_and_mine_in_the_snapshot():
    # bob started it, carol wrote last: bob re-checks and the author answers.
    three = thread("d1", note(1, "bob"), note(2, "carol", T2))
    found = turns(discussions=[three])
    assert actions(found, "recheck") == [Turn("bob", "recheck", ("d1",))]
    assert actions(found, "answer_threads") == [Turn("alice", "answer_threads", ("d1",))]
    assert thread_entry(three, HEAD, "alice", "alice")["turn"] == "alice"
    assert thread_entry(three, HEAD, "alice", "bob")["turn"] == "bob"
    assert thread_entry(three, HEAD, "alice", "erin")["turn"] == "bob"


def test_involves():
    assert involves(mr(author="erin"), "erin", [], [])
    assert involves(mr(assignees=("erin",)), "erin", [], [])
    assert involves(mr(reviewers=("erin",)), "erin", [], [])
    assert involves(mr(), "erin", [], ["erin"])
    assert involves(mr(), "erin", [thread("d1", note(1, "erin", resolvable=False))], [])
    assert not involves(mr(), "erin", [thread("s1", note(1, "erin", system=True))], [])
    assert not involves(mr(), "erin", [], [])


# --- the board ---

def serve(me: str, *entries: dict) -> dict[str, respx.Route]:
    """GitLab for a board: GET /user, the open MR list and each MR's reads. An entry: {"mr", and optionally
    "discussions", "approvals" (logins), "reviewers" (states), "commits", "versions"}."""
    routes = {"user": respx.get(f"{API}/user").respond(json={"username": me}),
              "list": respx.get(MRS).respond(json=[e["mr"] for e in entries])}
    for e in entries:
        n = e["mr"]["iid"]
        states = e.get("reviewers", [reviewer(r["username"]) for r in e["mr"]["reviewers"]])
        commits = e.get("commits", [commit("c1", T0)])
        for path, body in ((f"{n}", e["mr"]), (f"{n}/discussions", e.get("discussions", [])),
                           (f"{n}/approvals", {"approved_by": [{"user": user(a)} for a in e.get("approvals", [])]}),
                           (f"{n}/reviewers", states), (f"{n}/commits", commits),
                           (f"{n}/versions", e.get("versions", pushed_one_by_one(commits)))):
            routes[path] = respx.get(f"{MRS}/{path}").respond(json=body)
    return routes


@respx.mock
async def test_uninvolved_mr_not_listed(tmp_path):
    routes = serve(
        "erin",
        {"mr": mr(11, author="erin", reviewers=())},
        {"mr": mr(12)},  # nothing of erin's
        {"mr": mr(13, assignees=("erin",))},
        {"mr": mr(14), "discussions": [thread("d1", note(1, "erin", resolvable=False))]},
        {"mr": mr(15), "approvals": ["erin"]},
        {"mr": mr(16, author="erin", source_project_id=9)},  # from a fork
    )
    snapshot = await GitLabReadiness(reader()).board(tmp_path)
    assert snapshot.me == "erin"
    assert [pr.number for pr in snapshot.prs] == [15, 14, 13, 11]
    # An MR that does not involve erin costs its discussions and approvals only.
    assert [routes[f"12{path}"].call_count
            for path in ("", "/discussions", "/approvals", "/reviewers", "/commits", "/versions")] == [0, 1, 1, 0, 0, 0]
    assert routes["16"].call_count == routes["16/discussions"].call_count == 0


@respx.mock
async def test_board_pr_with_turns_and_avatars(tmp_path):
    serve("bob", {"mr": mr(12, assignees=("carol",), detailed_merge_status="mergeable"),
                  "discussions": [thread("d1", note(1, "bob"), note(2, "alice", T2))]})
    readiness = GitLabReadiness(reader())
    assert readiness.repo == "team/example-repo"
    snapshot = await readiness.board(tmp_path)
    assert snapshot.prs == (SnapshotPR(
        number=12, title="Fix cart sync", url=f"{WEB}/-/merge_requests/12", author="alice", draft=False,
        threads_truncated=False,
        turns=(Turn("bob", "recheck", ("d1",)), Turn("alice", "merge")),  # bob noted after the commit: no review
        extra={"avatars": {login: user(login)["avatar_url"] for login in ("alice", "bob", "carol")}}),)


@respx.mock
async def test_board_reads_cached_by_updated_at(tmp_path):
    mine = mr(12, author="bob", reviewers=("carol",))
    routes = serve("bob", {"mr": mine})
    readiness = GitLabReadiness(reader())
    reads = ("user", "list", "12", "12/discussions", "12/approvals", "12/reviewers", "12/commits", "12/versions")
    await readiness.board(tmp_path)
    await readiness.board(tmp_path)
    # The MR itself is read each time: its pipeline and merge status change with no new updated_at.
    assert [routes[r].call_count for r in reads] == [2, 2, 2, 1, 1, 1, 1, 1]
    routes["list"].respond(json=[{**mine, "updated_at": T1}])
    await readiness.board(tmp_path)
    assert [routes[r].call_count for r in reads] == [3, 3, 3, 2, 2, 2, 2, 2]


@respx.mock
async def test_board_drops_the_turn_of_a_thread_resolved_with_no_new_updated_at(tmp_path):
    # GitLab leaves the MR's updated_at alone when a discussion is resolved without a note.
    asked = thread("d1", note(1, "bob"))
    theirs = {"mr": mr(13, author="carol", reviewers=("bob",)), "discussions": [asked]}  # not alice's: not shown
    routes = serve("alice", {"mr": mr(12), "discussions": [asked]}, theirs)
    readiness = GitLabReadiness(reader())
    [row] = (await readiness.board(tmp_path)).prs
    assert actions(row.turns, "answer_threads") == [Turn("alice", "answer_threads", ("d1",))]
    assert routes["12/discussions"].call_count == 1  # a read made in this poll is not made again
    [row] = (await readiness.board(tmp_path)).prs  # still unresolved: the turn stays, for one more read
    assert actions(row.turns, "answer_threads") and routes["12/discussions"].call_count == 2
    routes["12/discussions"].respond(json=[thread("d1", note(1, "bob"), resolved=True)])
    [row] = (await readiness.board(tmp_path)).prs
    assert actions(row.turns, "answer_threads") == [] and routes["12/discussions"].call_count == 3
    await readiness.board(tmp_path)  # no turn left to go stale: from the cache again
    assert routes["12/discussions"].call_count == 3
    assert routes["13/discussions"].call_count == 1 and routes["12/approvals"].call_count == 1


@respx.mock
async def test_board_reads_no_thread_again_that_is_nobodys_turn(tmp_path):
    # The author's own open thread is nobody's to answer: resolving it takes no turn away.
    routes = serve("alice", {"mr": mr(12), "discussions": [thread("d1", note(1, "alice"), note(2, "bob", T2))]})
    readiness = GitLabReadiness(reader())
    for _ in range(3):
        await readiness.board(tmp_path)
    assert routes["12/discussions"].call_count == 1 and routes["12"].call_count == 3


@pytest.mark.parametrize("source, status, turn, checks", [
    (HEAD, "failed", True, True), (HEAD, "running", False, True),
    (OLD, "failed", True, False),  # of an earlier head: the head has none, and GitLab blocks the merge on CI
])
@respx.mock
async def test_board_and_forge_agree_on_a_merged_results_pipeline(tmp_path, source, status, turn, checks):
    # Its sha is the merge commit GitLab made of the target branch and the MR's head: the head's only while the
    # commit's second parent is the head.
    pipeline = {"id": 91, "sha": "d" * 40, "ref": "refs/merge-requests/12/merge", "status": status}
    serve("alice", {"mr": mr(12, head_pipeline=pipeline, detailed_merge_status="ci_must_pass",
                             target_branch="develop", source_branch="feature/x")})
    merge_commit = respx.get(f"{PROJECT}/repository/commits/{'d' * 40}").respond(
        json={"id": "d" * 40, "parent_ids": ["e" * 40, source]})
    respx.get(f"{PROJECT}/pipelines/91/jobs").respond(json=[{"name": "test", "status": status}])
    forge = reader()
    readiness = GitLabReadiness(forge)
    for _ in range(2):
        [row] = (await readiness.board(tmp_path)).prs
        assert bool(actions(row.turns, "fix_checks")) is turn
    assert ((await forge.merge_state(12)).checks is not None) is checks
    assert merge_commit.call_count == 1  # a commit's parents never change: read once


@respx.mock
async def test_board_and_forge_agree_on_a_pipeline_failed_by_a_trigger_job(tmp_path):
    # GitLab's jobs list leaves the failed trigger job out: the pipeline's own status says it failed.
    pipeline = {"id": 91, "sha": "d" * 40, "ref": "refs/merge-requests/12/merge", "status": "failed"}
    serve("alice", {"mr": mr(12, head_pipeline=pipeline, target_branch="develop", source_branch="feature/x")})
    respx.get(f"{PROJECT}/repository/commits/{'d' * 40}").respond(
        json={"id": "d" * 40, "parent_ids": ["e" * 40, HEAD]})
    respx.get(f"{PROJECT}/pipelines/91/jobs").respond(json=[{"name": "build", "status": "success"}])
    respx.post(f"{MRS}/12/pipelines").respond(201, json={"id": 92})
    forge = reader()
    [row] = (await GitLabReadiness(forge).board(tmp_path)).prs
    assert actions(row.turns, "fix_checks") == [Turn("alice", "fix_checks")]
    assert pipeline_to_rerun(await forge.merge_state(12), HEAD)
    assert await forge.rerun_ci(12, HEAD) == "Started pipeline 92."


@respx.mock
async def test_board_failed_merged_results_pipeline_is_a_turn_by_itself(tmp_path):
    # The merge status names another reason, so only the pipeline itself says that the checks failed.
    for source, turn in ((HEAD, True), (OLD, False)):
        pipeline = {"id": 91, "sha": "d" * 40, "ref": "refs/merge-requests/12/merge", "status": "failed"}
        serve("alice", {"mr": mr(12, head_pipeline=pipeline)})
        respx.get(f"{PROJECT}/repository/commits/{'d' * 40}").respond(
            json={"id": "d" * 40, "parent_ids": ["e" * 40, source]})
        [row] = (await GitLabReadiness(reader()).board(tmp_path)).prs
        assert bool(actions(row.turns, "fix_checks")) is turn


@respx.mock
async def test_board_ignores_a_pipeline_of_an_earlier_head(tmp_path):
    for status, detail, turn in (("failed", "not_approved", False), ("success", "ci_must_pass", True)):
        serve("alice", {"mr": mr(12, head_pipeline={"id": 80, "sha": OLD, "status": status},
                                 detailed_merge_status=detail)})
        [row] = (await GitLabReadiness(reader()).board(tmp_path)).prs
        assert bool(actions(row.turns, "fix_checks")) is turn


# --- the threads snapshot ---

@respx.mock
async def test_threads_snapshot_valid(tmp_path):
    respx.get(f"{API}/user").respond(json={"username": "bob"})
    respx.get(f"{MRS}/12").respond(json=mr(12))
    respx.get(f"{MRS}/12/discussions").respond(json=[
        thread("d1", note(1, "bob", T1, pos=position()), note(2, "alice", T2),
               note(3, "alice", T3, system=True, body="changed this line in version 2 of the diff")),
        thread("d2", note(4, "bob", pos=position()), resolved=True),
        thread("d3", note(5, "carol", resolvable=False)),  # a plain comment
        thread("d4", note(6, "bob", T1, pos=position("app/Old.kt", new_line=None, old_line=9, head_sha=OLD))),
        thread("d5", note(7, "lint-bot", T2, bot=True)),  # a thread on the MR, at no line
    ])
    snapshot = await GitLabReadiness(reader()).threads(tmp_path, 12)
    assert parse_threads_snapshot(json.dumps(snapshot)) == snapshot

    def comment(note_id, login, at, bot=False):
        return {"id": note_id, "author": login, "bot": bot, "body": f"n{note_id}", "created_at": at}

    assert snapshot == {"number": 12, "author": "alice", "head_sha": HEAD, "review_bodies": [], "threads": [
        {"id": "d1", "outdated": False, "path": "app/Cart.kt", "line": 5,
         "comments": [comment(1, "bob", T1), comment(2, "alice", T2)], "turn": "bob", "awaits_answer": True},
        {"id": "d4", "outdated": True, "path": "app/Old.kt", "line": 9,
         "comments": [comment(6, "bob", T1)], "turn": "alice", "awaits_answer": True},
        {"id": "d5", "outdated": False, "path": None, "line": None,
         "comments": [comment(7, "lint-bot", T2, bot=True)], "turn": "alice", "awaits_answer": True},
    ]}


def test_thread_entry_of_the_authors_own_thread_is_nobodys_turn():
    entry = thread_entry(thread("d1", note(1, "alice"), note(2, "bob", T2)), HEAD, "alice", "alice")
    assert (entry["turn"], entry["awaits_answer"]) == ("", False)
    assert thread_entry(thread("d1", note(1, "bob"), resolved=True), HEAD, "alice", "bob") is None
    assert thread_entry(thread("d1", note(1, "bob", resolvable=False)), HEAD, "alice", "bob") is None
