# tests/unit/test_reviewer_forge_gitlab.py
from __future__ import annotations

import dataclasses
import json

import httpx
import pytest
import respx

from integrations.gitlab.gitlab_adapter import GitLabAdapter
from orchestrator.reviewer.forge import ForgeError, ReviewCheck, ReviewersAsked, ReviewersRemoved
from orchestrator.reviewer.forge_gitlab import GitLabForgeReader
from orchestrator.reviewer.merge_block import pipeline_to_rerun
from orchestrator.reviewer.models import Check, DryRunPlan, ForgeReview, MergeState, PRComments

API = "https://gitlab.example.com/api/v4"
PROJECT = f"{API}/projects/team%2Fexample-repo"
MRS = f"{PROJECT}/merge_requests"
WEB = "https://gitlab.example.com/team/example-repo"
MR_URL = f"{WEB}/-/merge_requests/12"
HEAD = "a" * 40
T0 = "2026-12-17T10:00:00.000Z"
T1 = "2026-12-17T11:00:00.000Z"
MR = {"iid": 12, "title": "Fix cart sync", "web_url": MR_URL, "author": {"username": "alice"}, "state": "opened",
      "sha": HEAD, "draft": False, "assignees": [{"username": "bob"}], "reviewers": [{"username": "carol"}],
      "changes_count": "14", "updated_at": T0, "description": "Body", "source_branch": "feature/x",
      "target_branch": "develop", "source_project_id": 7, "target_project_id": 7, "closed_at": None,
      "merged_at": None}


def reader() -> GitLabForgeReader:
    return GitLabForgeReader(GitLabAdapter("tok", "team/example-repo", "https://gitlab.example.com"),
                             project="team/example-repo", web_url=WEB)


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr("integrations.gitlab.gitlab_adapter.RETRY_BACKOFF", [0, 0, 0])


def position(path="app/Cart.kt", new_line=5, old_line=None, head_sha=HEAD):
    return {"base_sha": "b" * 40, "start_sha": "b" * 40, "head_sha": head_sha, "old_path": path, "new_path": path,
            "position_type": "text", "old_line": old_line, "new_line": new_line}


def note(note_id, login="carol", body=None, *, system=False, pos=None, created_at=T0):
    n = {"id": note_id, "type": "DiffNote" if pos else None, "body": body or f"n{note_id}",
         "author": {"id": 50, "username": login}, "system": system, "created_at": created_at}
    if pos:
        n["position"] = pos
    return n


def discussion(disc_id, *notes, individual=False):
    return {"id": disc_id, "individual_note": individual, "notes": list(notes)}


# --- name, repo, links ---

def test_name_repo_and_urls():
    r = reader()
    assert (r.name, r.repo) == ("GitLab", "team/example-repo")
    assert r.pr_url(12) == MR_URL
    assert r.commit_url("c" * 40) == f"{WEB}/-/commit/{'c' * 40}"


# --- open_prs ---

@respx.mock
async def test_open_prs_paginates():
    route = respx.get(MRS)
    route.side_effect = [
        httpx.Response(200, json=[{"iid": i, "updated_at": T0, "source_project_id": 7, "target_project_id": 7}
                                  for i in range(100)]),
        httpx.Response(200, json=[{"iid": 100, "updated_at": T1, "source_project_id": 7, "target_project_id": 7}])]
    prs = await reader().open_prs()
    assert len(prs) == 101 and prs[100] == T1
    assert [dict(c.request.url.params) for c in route.calls] == [
        {"state": "opened", "per_page": "100", "page": "1"}, {"state": "opened", "per_page": "100", "page": "2"}]


@respx.mock
async def test_open_prs_drops_forks():
    respx.get(MRS).respond(200, json=[
        {"iid": 1, "updated_at": T0, "source_project_id": 7, "target_project_id": 7},
        {"iid": 2, "updated_at": T0, "source_project_id": 9, "target_project_id": 7}])
    assert await reader().open_prs() == {1: T0}


@respx.mock
async def test_pagination_stops_after_100_pages():
    def full_page(request):
        assert int(request.url.params["page"]) <= 100, "requested a page past the cap"
        return httpx.Response(200, json=[{"iid": 1, "updated_at": T0, "source_project_id": 7,
                                          "target_project_id": 7}] * 100)

    route = respx.get(MRS).mock(side_effect=full_page)
    with pytest.raises(ForgeError, match="^GitLab pagination did not end$"):
        await reader().open_prs()
    assert route.call_count == 100


# --- details ---

@respx.mock
async def test_details():
    respx.get(f"{MRS}/12").respond(200, json=MR)
    d = await reader().details(12, T0)
    assert dataclasses.asdict(d) == {
        "number": 12, "title": "Fix cart sync", "url": MR_URL, "author": "alice", "state": "open", "head_sha": HEAD,
        "draft": False, "assignees": ("bob",), "requested_reviewers": ("carol",), "changed_files": 14,
        "updated_at": T0}


@respx.mock
async def test_details_cached_by_updated_at():
    route = respx.get(f"{MRS}/12").respond(200, json=MR)
    r = reader()
    await r.details(12, T0)
    await r.details(12, T0)
    assert route.call_count == 1
    await r.details(12, T1)
    assert route.call_count == 2


@respx.mock
async def test_details_refetched_while_response_lags_the_list():
    route = respx.get(f"{MRS}/12")
    route.side_effect = [httpx.Response(200, json=MR),
                         httpx.Response(200, json={**MR, "sha": "b" * 40, "updated_at": T1})]
    r = reader()
    assert (await r.details(12, T1)).head_sha == HEAD
    assert (await r.details(12, T1)).head_sha == "b" * 40
    await r.details(12, T1)
    assert route.call_count == 2


@respx.mock
async def test_details_not_cached_while_gitlab_computes_the_diff():
    # changes_count is null until GitLab has the diff, which may not move updated_at: 0 files must not stay.
    route = respx.get(f"{MRS}/12")
    route.side_effect = [httpx.Response(200, json={**MR, "changes_count": None}),
                         httpx.Response(200, json={**MR, "changes_count": "300"})]
    r = reader()
    assert (await r.details(12, T0)).changed_files == 0
    assert (await r.details(12, T0)).changed_files == 300
    assert (await r.details(12, T0)).changed_files == 300
    assert route.call_count == 2


@pytest.mark.parametrize("gitlab_state, state", [
    ("opened", "open"), ("merged", "closed"), ("closed", "closed"), ("locked", "closed")])
@respx.mock
async def test_details_state_normalized(gitlab_state, state):
    respx.get(f"{MRS}/12").respond(200, json={**MR, "state": gitlab_state})
    assert (await reader().details(12, T0)).state == state


@pytest.mark.parametrize("count, files", [("14", 14), ("1000+", 1000), (None, 0)])
@respx.mock
async def test_changes_count_plus(count, files):
    respx.get(f"{MRS}/12").respond(200, json={**MR, "changes_count": count})
    r = reader()
    assert (await r.details(12, T0)).changed_files == files
    assert (await r.pr_full(12)).changed_files == files


# --- reviewed_by ---

@respx.mock
async def test_reviewed_by_an_approval():
    respx.get(f"{MRS}/12/approvals").respond(200, json={"approved_by": [{"user": {"id": 5, "username": "carol"}}]})
    discussions = respx.get(f"{MRS}/12/discussions").respond(200, json=[])
    assert await reader().reviewed_by(12, "carol", T0) is True
    assert not discussions.called


@respx.mock
async def test_reviewed_by_a_note_not_a_system_note():
    respx.get(f"{MRS}/12/approvals").respond(200, json={"approved_by": []})
    respx.get(f"{MRS}/12/discussions").respond(200, json=[
        discussion("d1", note(1, "carol", "changed this line in version 2 of the diff", system=True)),
        discussion("d2", note(2, "dave"), individual=True)])
    r = reader()
    assert await r.reviewed_by(12, "carol", T0) is False
    assert await r.reviewed_by(12, "dave", T0) is True


@respx.mock
async def test_reviewed_by_cached_per_login_and_updated_at():
    approvals = respx.get(f"{MRS}/12/approvals").respond(200, json={"approved_by": []})
    respx.get(f"{MRS}/12/discussions").respond(200, json=[discussion("d", note(1, "dave"), individual=True)])
    r = reader()
    assert await r.reviewed_by(12, "dave", T0) is True
    await r.reviewed_by(12, "dave", T0)
    assert approvals.call_count == 1
    await r.reviewed_by(12, "carol", T0)
    await r.reviewed_by(12, "dave", T1)
    assert approvals.call_count == 3


# --- pr_full ---

@respx.mock
async def test_pr_full():
    route = respx.get(f"{MRS}/12").respond(200, json={**MR, "description": None})
    r = reader()
    full = await r.pr_full(12)
    assert dataclasses.asdict(full) == {
        "number": 12, "title": "Fix cart sync", "body": "", "url": MR_URL, "state": "open", "head_sha": HEAD,
        "base": "develop", "additions": 0, "deletions": 0, "changed_files": 14, "closed_at": "", "author": "alice",
        "head_ref": "feature/x", "head_repo": "team/example-repo"}
    await r.pr_full(12)
    assert route.call_count == 2   # uncached


@respx.mock
async def test_pr_full_of_a_fork_mr_has_no_head_repo():
    respx.get(f"{MRS}/12").respond(200, json={**MR, "source_project_id": 9})
    assert (await reader().pr_full(12)).head_repo == ""


@respx.mock
async def test_merged_closed_at():
    respx.get(f"{MRS}/12").respond(200, json={**MR, "state": "merged", "merged_at": T1, "closed_at": None})
    full = await reader().pr_full(12)
    assert (full.state, full.closed_at) == ("closed", T1)


@respx.mock
async def test_closed_closed_at():
    respx.get(f"{MRS}/12").respond(200, json={**MR, "state": "closed", "merged_at": None, "closed_at": T0})
    assert (await reader().pr_full(12)).closed_at == T0


# --- comments ---

@respx.mock
async def test_comments_all_pages_and_shapes():
    route = respx.get(f"{MRS}/12/discussions")
    route.side_effect = [
        httpx.Response(200, json=[discussion(f"g{i}", note(i, "alice", f"c{i}"), individual=True)
                                  for i in range(100)]),
        httpx.Response(200, json=[
            discussion("d1", note(101, "carol", "rename", pos=position()),
                       note(102, "alice", "done", pos=position())),
            # A removed line: only its old line.
            discussion("d2", note(103, "carol", "why?", pos=position("app/Sync.kt", new_line=None, old_line=8))),
            discussion("s", note(104, "alice", "added 1 commit", system=True), individual=True)])]
    c = await reader().comments(12)
    assert [call.request.url.params["page"] for call in route.calls] == ["1", "2"]
    assert c.inline == (
        {"login": "carol", "path": "app/Cart.kt", "line": 5, "id": 101, "body": "rename"},
        {"login": "alice", "path": "app/Cart.kt", "line": 5, "id": 102, "body": "done"},
        {"login": "carol", "path": "app/Sync.kt", "line": 8, "id": 103, "body": "why?"})
    # GitLab has no review bodies, and an approval has no text: reviews with a body only, as on GitHub.
    assert c.reviews == ()
    assert len(c.conversation) == 100
    assert c.conversation[0] == {"login": "alice", "body": "c0"}
    assert isinstance(c, PRComments)


# --- pr_files ---

DIFFS = [
    {"old_path": "app/New.kt", "new_path": "app/New.kt", "new_file": True, "renamed_file": False,
     "deleted_file": False},
    {"old_path": "app/Old.kt", "new_path": "app/Old.kt", "new_file": False, "renamed_file": False,
     "deleted_file": True},
    {"old_path": "app/A.kt", "new_path": "app/B.kt", "new_file": False, "renamed_file": True, "deleted_file": False},
    {"old_path": "app/Cart.kt", "new_path": "app/Cart.kt", "new_file": False, "renamed_file": False,
     "deleted_file": False}]
FILES = [("app/New.kt", "added"), ("app/Old.kt", "removed"), ("app/B.kt", "renamed"), ("app/Cart.kt", "modified")]


@respx.mock
async def test_pr_files_from_diffs():
    route = respx.get(f"{MRS}/12/diffs")
    route.side_effect = [httpx.Response(200, json=DIFFS * 25), httpx.Response(200, json=DIFFS)]
    files = await reader().pr_files(12)
    assert [c.request.url.params["page"] for c in route.calls] == ["1", "2"]
    assert files == FILES * 26


@respx.mock
async def test_pr_files_from_changes_on_an_instance_without_diffs():
    diffs = respx.get(f"{MRS}/12/diffs").respond(404, json={"message": "404 Not Found"})
    respx.get(f"{MRS}/12/changes").respond(200, json={**MR, "changes": DIFFS})
    assert await reader().pr_files(12) == FILES
    assert diffs.call_count == 1


# --- prior_review_comments ---

@respx.mock
async def test_prior_review_comments():
    respx.get(f"{MRS}/12").respond(200, json=MR)
    commits = {"app/Cart.kt": [{"id": "s1"}, {"id": "s2"}], "app/Sync.kt": [{"id": "s2"}]}
    history = respx.get(f"{PROJECT}/repository/commits").mock(
        side_effect=lambda request: httpx.Response(200, json=commits[request.url.params["path"]]))
    respx.get(f"{PROJECT}/repository/commits/s1/merge_requests").respond(200, json=[
        {"iid": 12, "title": "This one", "project_id": 7}, {"iid": 9, "title": "Old fix", "project_id": 7}])
    s2 = respx.get(f"{PROJECT}/repository/commits/s2/merge_requests").respond(200, json=[
        # Another project's MR: its iid is not this project's.
        {"iid": 11, "title": "In a fork", "project_id": 8}, {"iid": 10, "title": "Newer", "project_id": 7}])
    respx.get(f"{MRS}/10/discussions").respond(200, json=[
        discussion("a", note(1, "carol", "careful", pos=position("app/Cart.kt", new_line=3))),
        discussion("b", note(2, "carol", "elsewhere", pos=position("app/Other.kt"))),
        discussion("c", note(3, "carol", "general"), individual=True),
        discussion("d", note(4, "carol", "changed this line", system=True, pos=position("app/Cart.kt")))])
    respx.get(f"{MRS}/9/discussions").respond(200, json=[
        discussion("e", note(5, "dave", "gone", pos=position("app/Sync.kt", new_line=None, old_line=8)))])
    found = await reader().prior_review_comments(12, ["app/Cart.kt", "app/Sync.kt"])
    assert found == [
        {"pr": 10, "title": "Newer", "login": "carol", "path": "app/Cart.kt", "line": 3, "body": "careful"},
        {"pr": 9, "title": "Old fix", "login": "dave", "path": "app/Sync.kt", "line": 8, "body": "gone"}]
    assert dict(history.calls[0].request.url.params) == {"path": "app/Cart.kt", "ref_name": "develop",
                                                         "per_page": "3"}
    assert s2.call_count == 1   # a commit seen on another path is not read again
    # MR 11 of the other project is never read here: respx refuses a request no route matches.


# --- reviews ---

@respx.mock
async def test_reviews_synthesized_for_guards():
    respx.get(f"{MRS}/12").respond(200, json={**MR, "sha": "b" * 40})
    respx.get(f"{MRS}/12/discussions").respond(200, json=[
        discussion("d1", note(101, "carol", "rename", pos=position(head_sha=HEAD), created_at=T0)),
        discussion("g", note(102, "alice", "summary", created_at=T1), individual=True),
        discussion("s", note(103, "alice", "added 1 commit", system=True), individual=True)])
    respx.get(f"{MRS}/12/approvals").respond(200, json={"approved_by": [{"user": {"id": 5, "username": "carol"}}]})
    assert await reader().reviews(12) == [
        ForgeReview(id=101, login="carol", state="COMMENTED", commit_id=HEAD, submitted_at=T0, body="rename",
                    url=f"{MR_URL}#note_101"),
        ForgeReview(id=102, login="alice", state="COMMENTED", commit_id="", submitted_at=T1, body="summary",
                    url=f"{MR_URL}#note_102"),
        ForgeReview(id=-5, login="carol", state="APPROVED", commit_id="b" * 40, submitted_at="", body="",
                    url=MR_URL)]


# --- raw reads for the readiness and the poster ---

@respx.mock
async def test_discussions_all_pages_raw():
    page = [discussion(f"d{i}", note(i)) for i in range(100)]
    last = [discussion("s", note(200, system=True))]
    route = respx.get(f"{MRS}/12/discussions")
    route.side_effect = [httpx.Response(200, json=page), httpx.Response(200, json=last)]
    assert await reader().discussions(12) == page + last
    assert [dict(c.request.url.params) for c in route.calls] == [{"per_page": "100", "page": "1"},
                                                                 {"per_page": "100", "page": "2"}]


@respx.mock
async def test_reviewers_state():
    reviewers = [{"user": {"id": 5, "username": "carol"}, "state": "requested_changes", "created_at": T0}]
    respx.get(f"{MRS}/12/reviewers").respond(200, json=reviewers)
    assert await reader().reviewers_state(12) == reviewers


@respx.mock
async def test_reviewers_state_empty_on_an_instance_without_it():
    route = respx.get(f"{MRS}/12/reviewers").respond(404, json={"message": "404 Not Found"})
    assert await reader().reviewers_state(12) == []
    assert route.call_count == 1


@respx.mock
async def test_commits_with_parent_ids():
    respx.get(f"{MRS}/12/commits").respond(200, json=[
        {"id": "c3", "title": "Merge develop", "parent_ids": []},
        {"id": "c2", "title": "Fix", "parent_ids": ["c1"]},
        {"id": "c1", "title": "Start"}])
    c3 = respx.get(f"{PROJECT}/repository/commits/c3").respond(200, json={"id": "c3", "parent_ids": ["c2", "m1"]})
    c1 = respx.get(f"{PROJECT}/repository/commits/c1").respond(200, json={"id": "c1", "parent_ids": ["c0"]})
    c2 = respx.get(f"{PROJECT}/repository/commits/c2")
    r = reader()
    expected = [{"id": "c3", "title": "Merge develop", "parent_ids": ["c2", "m1"]},
                {"id": "c2", "title": "Fix", "parent_ids": ["c1"]},
                {"id": "c1", "title": "Start", "parent_ids": ["c0"]}]
    assert await r.commits(12) == expected
    assert await r.commits(12) == expected
    assert (c3.call_count, c1.call_count, c2.call_count) == (1, 1, 0)   # cached by sha; read only when missing


@respx.mock
async def test_versions_all_pages_raw():
    page = [{"id": 200 - i, "head_commit_sha": f"h{i}", "created_at": T0} for i in range(100)]
    last = [{"id": 100, "head_commit_sha": "h100", "created_at": T0}]
    route = respx.get(f"{MRS}/12/versions")
    route.side_effect = [httpx.Response(200, json=page), httpx.Response(200, json=last)]
    assert await reader().versions(12) == page + last
    assert route.call_count == 2


@respx.mock
async def test_approvals():
    respx.get(f"{MRS}/12/approvals").respond(200, json={"approved_by": [
        {"user": {"id": 5, "username": "carol"}}, {"user": {"id": 6, "username": "dave"}}]})
    assert await reader().approvals(12) == ["carol", "dave"]


@respx.mock
async def test_me_is_the_token_user():
    respx.get(f"{API}/user").respond(200, json={"id": 3, "username": "erin", "bot": False})
    assert await reader().me() == "erin"


@respx.mock
async def test_open_mrs_and_mr_as_gitlab_gives_them():
    fork = {**MR, "iid": 13, "source_project_id": 9}
    respx.get(MRS).respond(200, json=[MR, fork])
    respx.get(f"{MRS}/12").respond(200, json=MR)
    r = reader()
    assert await r.open_mrs() == [MR]
    assert await r.mr(12) == MR


# --- errors ---

@pytest.mark.parametrize("status", [401, 403])
@respx.mock
async def test_401_is_forge_error_status(status):
    route = respx.get(f"{MRS}/12").respond(status, json={"message": "401 Unauthorized tok"})
    with pytest.raises(ForgeError, match=f"^GitLab {status}$") as e:
        await reader().details(12, T0)
    assert (e.value.status, e.value.unavailable) == (status, False)
    assert route.call_count == 1


@pytest.mark.parametrize("respond, text, status, unavailable", [
    (lambda route: route.respond(502, text="upstream body tok"), "GitLab 502", 502, True),
    (lambda route: route.respond(404, json={"message": "404 Not Found tok"}), "GitLab 404", 404, False),
    (lambda route: route.mock(side_effect=httpx.ReadTimeout("timed out tok")), "ReadTimeout", None, True),
    (lambda route: route.mock(side_effect=httpx.ConnectError("refused tok")), "ConnectError", None, True),
    (lambda route: route.respond(200, text="<html>not json tok</html>"), "JSONDecodeError", None, False),
])
@respx.mock
async def test_forge_error_tells_whether_gitlab_is_unavailable(respond, text, status, unavailable):
    respond(respx.get(f"{MRS}/12"))
    with pytest.raises(ForgeError, match=f"^{text}$") as e:
        await reader().pr_full(12)
    assert (e.value.status, e.value.unavailable) == (status, unavailable)
    assert e.value.__suppress_context__


# --- the board's moves ---

def users_route():
    """GET /users?username=: GitLab's users carol (5), dave (8) and first.last (9); none of any other name."""
    users = {"carol": 5, "dave": 8, "first.last": 9}
    route = respx.get(f"{API}/users")
    route.side_effect = lambda request: httpx.Response(200, json=[
        {"id": users[name], "username": name}] if (name := request.url.params["username"]) in users else [])
    return route


def with_reviewers(*users):
    return {**MR, "reviewers": [{"id": i, "username": name} for name, i in users]}


@respx.mock
async def test_approve_sends_sha():
    route = respx.post(f"{MRS}/12/approve").respond(201, json={
        "iid": 12, "approved_by": [{"user": {"id": 3, "username": "erin"}}]})
    review = await reader().approve(12, HEAD)
    assert json.loads(route.calls[0].request.content) == {"sha": HEAD}
    assert (review.state, review.commit_id, review.url) == ("APPROVED", HEAD, MR_URL)
    assert route.call_count == 1


@pytest.mark.parametrize("respond, text, status, unavailable", [
    # It may have landed: never tried again.
    (lambda route: route.mock(side_effect=httpx.ReadTimeout("timed out tok")), "ReadTimeout", None, True),
    (lambda route: route.mock(side_effect=httpx.ConnectError("refused tok")), "ConnectError", None, True),
    (lambda route: route.respond(502, text="upstream tok"), "GitLab 502", 502, True),
    # Refused: it did not land. A redirect is not followed.
    (lambda route: route.respond(301, headers={"Location": "https://gitlab.example.com/x"}), "GitLab 301", 301,
     False),
    (lambda route: route.respond(401, json={"message": "401 Unauthorized tok"}), "GitLab 401", 401, False),
    (lambda route: route.respond(409, json={"message": "SHA does not match HEAD tok"}), "GitLab 409", 409, False),
])
@respx.mock
async def test_a_write_is_one_request_never_retried(respond, text, status, unavailable):
    route = respx.post(f"{MRS}/12/approve")
    respond(route)
    with pytest.raises(ForgeError, match=f"^{text}$") as e:
        await reader().approve(12, HEAD)
    assert (e.value.status, e.value.unavailable) == (status, unavailable)
    assert route.call_count == 1


@pytest.mark.parametrize("after, shown", [
    ((("dave", 8),), ["dave"]),  # an instance that keeps one reviewer per MR replaced carol
    ((("carol", 5),), ["carol"]),  # dave is not shown
    ((("carol", 5), ("dave", 8)), None),  # who was asked and who was there: nothing to say
])
@respx.mock
async def test_request_reviewers_reads_back(after, shown):
    """The new reviewers join the current ones in one PUT, first: an instance that keeps one reviewer per MR keeps
    the first id. The answer is who GitLab shows after when an asked login or an earlier reviewer is missing from
    it, else None."""
    users_route()
    reads = respx.get(f"{MRS}/12")
    reads.side_effect = [httpx.Response(200, json=with_reviewers(("carol", 5))),
                         httpx.Response(200, json=with_reviewers(*after))]
    put = respx.put(f"{MRS}/12").respond(200, json={})
    assert await reader().request_reviewers(12, ["dave"]) == ReviewersAsked(
        shown=None if shown is None else tuple(shown))
    assert [json.loads(c.request.content) for c in put.calls] == [{"reviewer_ids": [8, 5]}]


@respx.mock
async def test_request_reviewers_answers_none_when_the_read_back_fails():
    """The writes landed: a failed read after them is no refusal."""
    users_route()
    respx.get(f"{MRS}/12").mock(side_effect=[httpx.Response(200, json=with_reviewers(("carol", 5))),
                                             *[httpx.Response(502, text="upstream tok")] * 3])
    put = respx.put(f"{MRS}/12").respond(200, json={})
    assert await reader().request_reviewers(12, ["dave"]) == ReviewersAsked()
    assert put.call_count == 1


@respx.mock
async def test_request_reviewers_answers_none_shown_when_the_read_back_is_malformed():
    """The writes landed: a read back GitLab answers without its reviewers is no refusal either."""
    users_route()
    respx.get(f"{MRS}/12").mock(side_effect=[httpx.Response(200, json=with_reviewers(("carol", 5))),
                                             httpx.Response(200, json={"iid": 12})])
    put = respx.put(f"{MRS}/12").respond(200, json={})
    assert await reader().request_reviewers(12, ["carol", "dave"]) == ReviewersAsked(again=("carol",))
    assert put.call_count == 2


@respx.mock
async def test_request_reviewers_asks_a_reviewer_again_by_removing_and_adding_them():
    """Re-request: a login that is a reviewer already is removed with one PUT and added back with the next, with the
    new ones."""
    users_route()
    current = with_reviewers(("carol", 5), ("first.last", 9))
    after = with_reviewers(("carol", 5), ("first.last", 9), ("dave", 8))
    respx.get(f"{MRS}/12").mock(side_effect=[httpx.Response(200, json=current), httpx.Response(200, json=after)])
    put = respx.put(f"{MRS}/12").respond(200, json={})
    # GitLab shows them all; carol was asked again.
    assert await reader().request_reviewers(12, ["carol", "dave"]) == ReviewersAsked(again=("carol",))
    assert [json.loads(c.request.content) for c in put.calls] == [{"reviewer_ids": [9]}, {"reviewer_ids": [5, 8, 9]}]


@respx.mock
async def test_request_reviewers_names_who_it_removed_when_adding_back_is_refused():
    users_route()
    respx.get(f"{MRS}/12").respond(200, json=with_reviewers(("carol", 5), ("first.last", 9)))
    put = respx.put(f"{MRS}/12").mock(side_effect=[httpx.Response(200, json={}),
                                                   httpx.Response(422, json={"message": "tok"})])
    with pytest.raises(ReviewersRemoved, match="^GitLab 422$") as e:
        await reader().request_reviewers(12, ["carol", "dave"])
    assert (e.value.removed, e.value.status, e.value.unavailable) == (["carol"], 422, False)
    assert put.call_count == 2


@respx.mock
async def test_request_reviewers_adding_back_unanswered_may_have_landed():
    users_route()
    respx.get(f"{MRS}/12").respond(200, json=with_reviewers(("carol", 5)))
    respx.put(f"{MRS}/12").mock(side_effect=[httpx.Response(200, json={}), httpx.Response(502, text="tok")])
    with pytest.raises(ForgeError, match="^GitLab 502$") as e:
        await reader().request_reviewers(12, ["carol"])
    assert e.value.unavailable and not isinstance(e.value, ReviewersRemoved)


@respx.mock
async def test_request_reviewers_refuses_an_unknown_login():
    users_route()
    respx.get(f"{MRS}/12").respond(200, json=MR)
    put = respx.put(f"{MRS}/12")
    with pytest.raises(ForgeError, match="^no GitLab user nobody$") as e:
        await reader().request_reviewers(12, ["dave", "nobody"])
    assert not e.value.unavailable and not put.called


@respx.mock
async def test_request_reviewers_stops_at_a_failed_write():
    users_route()
    respx.get(f"{MRS}/12").respond(200, json=with_reviewers(("carol", 5)))
    put = respx.put(f"{MRS}/12").respond(502, text="upstream tok")
    with pytest.raises(ForgeError, match="^GitLab 502$") as e:
        await reader().request_reviewers(12, ["carol"])
    assert e.value.unavailable and put.call_count == 1  # the removal may have landed: not re-added blindly


@pytest.mark.parametrize("method, squash", [("squash", True), ("merge", False)])
@respx.mock
async def test_merge_squash_flag(method, squash):
    route = respx.put(f"{MRS}/12/merge").respond(200, json={**MR, "state": "merged"})
    await reader().merge(12, HEAD, method)
    assert json.loads(route.calls[0].request.content) == {"sha": HEAD, "squash": squash}
    route.respond(405, json={"message": "405 Method Not Allowed"})
    with pytest.raises(ForgeError, match="^GitLab 405$") as e:
        await reader().merge(12, HEAD, method)
    assert not e.value.unavailable and route.call_count == 2


@pytest.mark.parametrize("project, methods", [
    ({"squash_option": "never"}, ["merge"]),
    ({"squash_option": "always"}, ["squash"]),
    ({"squash_option": "default_on"}, ["merge", "squash"]),
    ({"squash_option": "default_off"}, ["merge", "squash"]),
    ({}, ["merge", "squash"]),  # not shown to the token: GitLab refuses a squash the project does not allow
])
@respx.mock
async def test_merge_methods_from_squash_option(project, methods):
    respx.get(PROJECT).respond(200, json={"id": 7, "merge_method": "merge", **project})
    assert await reader().merge_methods() == methods


@pytest.mark.parametrize("title", [
    "Draft: Fix cart sync", "[Draft] Fix cart sync", "(draft)Fix cart sync", "DRAFT: [Draft] Fix cart sync"])
@respx.mock
async def test_mark_ready_strips_prefix(title):
    respx.get(f"{MRS}/12").respond(200, json={**MR, "title": title, "draft": True})
    put = respx.put(f"{MRS}/12").respond(200, json=MR)
    await reader().mark_ready(12)
    assert [json.loads(c.request.content) for c in put.calls] == [{"title": "Fix cart sync"}]


@respx.mock
async def test_mark_ready_leaves_an_mr_that_is_not_a_draft_alone():
    respx.get(f"{MRS}/12").respond(200, json={**MR, "title": "Fix Draft: parsing"})
    put = respx.put(f"{MRS}/12")
    await reader().mark_ready(12)
    assert not put.called


@pytest.mark.parametrize("detailed, status, review", [
    ("mergeable", "CLEAN", ""),
    ("not_approved", "BLOCKED", "REVIEW_REQUIRED"),
    ("blocked_status", "BLOCKED", ""),
    ("discussions_not_resolved", "BLOCKED", ""),
    ("ci_must_pass", "BLOCKED", ""),
    ("ci_still_running", "BLOCKED", ""),
    ("need_rebase", "BEHIND", ""),
    ("conflict", "DIRTY", ""),
    ("draft_status", "DRAFT", ""),
    ("checking", "UNKNOWN", ""),
    ("unchecked", "UNKNOWN", ""),
    ("jira_association_missing", "BLOCKED", ""),  # any other: a rule of the project blocks it
])
@respx.mock
async def test_merge_state_mapping(detailed, status, review):
    respx.get(f"{MRS}/12").respond(200, json={**MR, "detailed_merge_status": detailed, "head_pipeline": None})
    assert await reader().merge_state(12) == MergeState(status, "develop", "feature/x", HEAD, False, review, None,
                                                        detail=detailed)


@respx.mock
async def test_merge_state_checks_are_the_head_pipelines_jobs():
    respx.get(f"{MRS}/12").respond(200, json={**MR, "detailed_merge_status": "ci_must_pass", "source_project_id": 9,
                                              "head_pipeline": {"id": 31, "sha": HEAD, "status": "failed"}})
    jobs = respx.get(f"{PROJECT}/pipelines/31/jobs").respond(200, json=[
        {"name": "build", "status": "success", "allow_failure": False},
        {"name": "test", "status": "failed", "allow_failure": False},
        {"name": "lint", "status": "failed", "allow_failure": True},
        {"name": "e2e", "status": "canceled", "allow_failure": False},
        {"name": "docs", "status": "skipped", "allow_failure": False},
        {"name": "deploy", "status": "waiting_for_resource", "allow_failure": False}])
    state = await reader().merge_state(12)
    assert state.checks == (
        Check("build", "passed", "success"), Check("test", "failed", "failed"), Check("lint", "passed", "failed"),
        Check("e2e", "failed", "canceled"), Check("docs", "passed", "skipped"),
        Check("deploy", "pending", "waiting for resource"))
    assert state.cross_repo is True
    assert dict(jobs.calls[0].request.url.params) == {"per_page": "100", "page": "1"}


@pytest.mark.parametrize("pipeline", [None, {"id": 30, "sha": "b" * 40, "status": "failed"}])
@respx.mock
async def test_merge_state_without_a_pipeline_of_the_head_has_no_checks(pipeline):
    respx.get(f"{MRS}/12").respond(200, json={**MR, "detailed_merge_status": "ci_must_pass", "head_pipeline": pipeline})
    jobs = respx.get(path__regex=r"/pipelines/\d+/jobs$")
    assert (await reader().merge_state(12)).checks is None
    assert not jobs.called


@pytest.mark.parametrize("status", ["failed", "canceled"])
@respx.mock
async def test_rerun_retries_failed_pipeline(status):
    respx.get(f"{MRS}/12").respond(200, json={**MR, "head_pipeline": {"id": 31, "sha": HEAD, "status": status}})
    respx.get(f"{PROJECT}/pipelines/31/jobs").respond(200, json=[{"name": "test", "status": status}])
    retry = respx.post(f"{PROJECT}/pipelines/31/retry").respond(201, json={"id": 31, "status": "pending"})
    created = respx.post(f"{MRS}/12/pipelines")
    assert await reader().rerun_ci(12, HEAD) == "Retried the failed jobs of pipeline 31."
    assert retry.call_count == 1 and not created.called


@pytest.mark.parametrize("pipeline", [None, {"id": 30, "sha": "b" * 40, "status": "failed"}])
@respx.mock
async def test_rerun_creates_mr_pipeline(pipeline):
    respx.get(f"{MRS}/12").respond(200, json={**MR, "head_pipeline": pipeline})
    created = respx.post(f"{MRS}/12/pipelines").respond(201, json={"id": 32, "sha": HEAD, "status": "created"})
    branch = respx.post(f"{PROJECT}/pipeline")
    retry = respx.post(path__regex=r"/retry$")
    assert await reader().rerun_ci(12, HEAD) == "Started pipeline 32."
    assert created.call_count == 1 and not branch.called and not retry.called


@pytest.mark.parametrize("jobs", [
    [{"name": "build", "status": "success"}],
    [{"name": "build", "status": "success"}, {"name": "lint", "status": "failed", "allow_failure": True}],
    [],  # the pipeline has only trigger jobs
])
@pytest.mark.parametrize("status", ["failed", "canceled"])
@respx.mock
async def test_pipeline_failed_by_a_job_gitlab_does_not_list_is_started_anew(status, jobs):
    # A trigger job failed: GitLab's jobs list leaves it out, and its retry of the pipeline does not run it again.
    respx.get(f"{MRS}/12").respond(200, json={**MR, "detailed_merge_status": "ci_must_pass", "head_pipeline": {
        "id": 31, "sha": HEAD, "status": status}})
    respx.get(f"{PROJECT}/pipelines/31/jobs").respond(200, json=jobs)
    retry = respx.post(f"{PROJECT}/pipelines/31/retry")
    respx.post(f"{MRS}/12/pipelines").respond(201, json={"id": 32})
    state = await reader().merge_state(12)
    assert state.pipeline == status and all(check.state == "passed" for check in state.checks)
    assert pipeline_to_rerun(state, HEAD)
    assert await reader().rerun_ci(12, HEAD) == "Started pipeline 32."
    assert not retry.called


@pytest.mark.parametrize("other", ["success", "failed"])
@pytest.mark.parametrize("word", ["created", "pending", "running", "waiting_for_resource"])
@respx.mock
async def test_rerun_refuses_a_pipeline_whose_job_runs_again(word, other):
    # Its failed status is an old one: the job was retried on GitLab meanwhile.
    respx.get(f"{MRS}/12").respond(200, json={**MR, "head_pipeline": {"id": 31, "sha": HEAD, "status": "failed"}})
    respx.get(f"{PROJECT}/pipelines/31/jobs").respond(200, json=[
        {"name": "test", "status": word}, {"name": "lint", "status": other}])
    writes = respx.post(path__startswith="/api/v4")
    with pytest.raises(ForgeError, match="^pipeline not failed$"):
        await reader().rerun_ci(12, HEAD)
    assert not writes.called


@pytest.mark.parametrize("ref, branch_started", [
    ("refs/merge-requests/12/head", False),  # GitLab keeps it the head's over any branch pipeline
    ("feature/x", True),
])
@respx.mock
async def test_rerun_starts_a_branch_pipeline_only_beside_no_mr_pipeline(ref, branch_started):
    respx.get(f"{MRS}/12").respond(200, json={**MR, "head_pipeline": {
        "id": 31, "sha": HEAD, "status": "failed", "ref": ref}})
    respx.get(f"{PROJECT}/pipelines/31/jobs").respond(200, json=[
        {"name": "build", "status": "success"}, {"name": "deploy", "status": "manual"}])
    respx.post(f"{MRS}/12/pipelines").respond(400, json={"message": "tok"})
    branch = respx.post(f"{PROJECT}/pipeline").respond(201, json={"id": 33})
    if branch_started:
        assert await reader().rerun_ci(12, HEAD) == "Started pipeline 33."
    else:
        with pytest.raises(ForgeError, match="^GitLab 400$"):
            await reader().rerun_ci(12, HEAD)
    assert branch.called is branch_started


MERGED = "d" * 40  # the merge commit GitLab made of the target branch and the MR's head


def merged_results(**fields) -> dict:
    """A merged-results pipeline of MR 12, as its head_pipeline."""
    return {"id": 31, "sha": MERGED, "ref": "refs/merge-requests/12/merge", "status": "failed", **fields}


@respx.mock
async def test_merged_results_pipeline_of_the_head_is_the_heads():
    respx.get(f"{MRS}/12").respond(200, json={**MR, "head_pipeline": merged_results()})
    commit = respx.get(f"{PROJECT}/repository/commits/{MERGED}").respond(
        200, json={"id": MERGED, "parent_ids": ["e" * 40, HEAD]})
    respx.get(f"{PROJECT}/pipelines/31/jobs").respond(200, json=[{"name": "test", "status": "failed"}])
    retry = respx.post(f"{PROJECT}/pipelines/31/retry").respond(201, json={"id": 31})
    created = respx.post(f"{MRS}/12/pipelines")
    forge = reader()
    assert (await forge.merge_state(12)).checks == (Check("test", "failed", "failed"),)
    assert await forge.rerun_ci(12, HEAD) == "Retried the failed jobs of pipeline 31."
    assert retry.call_count == 1 and not created.called and commit.call_count == 1


@pytest.mark.parametrize("pipeline, status, answer, reads", [
    (merged_results(), 200, {"parent_ids": ["e" * 40, "b" * 40]}, True),  # of an earlier head
    (merged_results(), 200, {"parent_ids": [HEAD, "b" * 40]}, True),  # the head as the target's side: not its MR
    (merged_results(), 404, {"message": "404 Commit Not Found"}, True),  # nothing ties it to the head
    (merged_results(ref="refs/merge-requests/12/head"), 200, {"parent_ids": ["e" * 40, HEAD]}, False),
    (merged_results(ref="feature/x"), 200, {"parent_ids": ["e" * 40, HEAD]}, False),  # not on the merge ref
])
@respx.mock
async def test_merged_results_pipeline_not_of_the_head_is_refused(pipeline, status, answer, reads):
    respx.get(f"{MRS}/12").respond(200, json={**MR, "head_pipeline": pipeline})
    commit = respx.get(f"{PROJECT}/repository/commits/{MERGED}").respond(status, json=answer)
    jobs = respx.get(f"{PROJECT}/pipelines/31/jobs")
    retry = respx.post(f"{PROJECT}/pipelines/31/retry")
    respx.post(f"{MRS}/12/pipelines").respond(201, json={"id": 32})
    assert (await reader().merge_state(12)).checks is None
    assert await reader().rerun_ci(12, HEAD) == "Started pipeline 32."
    assert not jobs.called and not retry.called and commit.called is reads


@pytest.mark.parametrize("status", [400, 403, 405])
@respx.mock
async def test_rerun_falls_back_to_branch_pipeline(status):
    respx.get(f"{MRS}/12").respond(200, json={**MR, "head_pipeline": None})
    created = respx.post(f"{MRS}/12/pipelines").respond(status, json={"message": "tok"})
    branch = respx.post(f"{PROJECT}/pipeline").respond(201, json={"id": 33})
    assert await reader().rerun_ci(12, HEAD) == "Started pipeline 33."
    assert created.call_count == 1 and branch.call_count == 1
    assert dict(branch.calls[0].request.url.params) == {"ref": "feature/x"}


@pytest.mark.parametrize("respond, text", [
    (lambda route: route.respond(502, text="upstream tok"), "GitLab 502"),  # it may have started one
    (lambda route: route.respond(404, json={"message": "404 Not Found"}), "GitLab 404"),
])
@respx.mock
async def test_rerun_falls_back_only_on_a_refused_mr_pipeline(respond, text):
    respx.get(f"{MRS}/12").respond(200, json={**MR, "head_pipeline": None})
    respond(respx.post(f"{MRS}/12/pipelines"))
    branch = respx.post(f"{PROJECT}/pipeline")
    with pytest.raises(ForgeError, match=f"^{text}$"):
        await reader().rerun_ci(12, HEAD)
    assert not branch.called


@respx.mock
async def test_rerun_says_a_pipeline_started_whose_id_it_cannot_read():
    respx.get(f"{MRS}/12").respond(200, json={**MR, "head_pipeline": None})
    respx.post(f"{MRS}/12/pipelines").respond(201, text="")
    assert await reader().rerun_ci(12, HEAD) == "Started a pipeline."


@pytest.mark.parametrize("mr, text", [
    ({**MR, "sha": "b" * 40, "head_pipeline": None}, "head moved"),
    ({**MR, "head_pipeline": {"id": 31, "sha": HEAD, "status": "running"}}, "pipeline not failed"),
    ({**MR, "head_pipeline": {"id": 31, "sha": HEAD, "status": "success"}}, "pipeline not failed"),
])
@respx.mock
async def test_rerun_refuses_moved_head(mr, text):
    respx.get(f"{MRS}/12").respond(200, json=mr)
    writes = respx.post(path__startswith="/api/v4")
    with pytest.raises(ForgeError, match=f"^{text}$") as e:
        await reader().rerun_ci(12, HEAD)
    assert e.value.status is None and not e.value.unavailable and not writes.called


@respx.mock
async def test_review_candidates_from_the_authors_recent_mrs():
    """Who reviewed or approved the author's 20 newest MRs, by how many of them; never the author or a reviewer of
    this MR."""
    respx.get(f"{MRS}/12").respond(200, json=with_reviewers(("carol", 5)))
    listed = respx.get(MRS).respond(200, json=[
        {**MR, "iid": 12, "reviewers": [{"username": "carol"}]},
        {**MR, "iid": 11, "reviewers": [{"username": "dave"}, {"username": "erin"}]},
        {**MR, "iid": 10, "reviewers": [{"username": "dave"}]},
        {**MR, "iid": 9, "reviewers": [{"username": "alice"}]}])
    approvers = {12: [], 11: ["dave", "frank"], 10: ["frank"], 9: ["gina", "carol"]}
    respx.get(path__regex=r"/merge_requests/(?P<iid>\d+)/approvals$").mock(
        side_effect=lambda request, iid: httpx.Response(200, json={"approved_by": [
            {"user": {"id": 1, "username": login}} for login in approvers[int(iid)]]}))
    assert await reader().review_candidates(12, "alice") == [
        {"login": "dave", "reason": "reviewed 2 of the author's recent PRs"},
        {"login": "frank", "reason": "reviewed 2 of the author's recent PRs"},
        {"login": "erin", "reason": "reviewed 1 of the author's recent PRs"},
        {"login": "gina", "reason": "reviewed 1 of the author's recent PRs"}]
    assert dict(listed.calls[0].request.url.params) == {
        "author_username": "alice", "order_by": "created_at", "sort": "desc", "per_page": "20"}


@respx.mock
async def test_review_candidates_are_at_most_ten():
    respx.get(f"{MRS}/12").respond(200, json=with_reviewers())
    respx.get(MRS).respond(200, json=[{**MR, "iid": 11, "reviewers": [{"username": f"r{i:02}"} for i in range(12)]}])
    respx.get(f"{MRS}/11/approvals").respond(200, json={"approved_by": []})
    assert [c["login"] for c in await reader().review_candidates(12, "alice")] == [f"r{i:02}" for i in range(10)]


# --- the post check and the note writes ---

BODY_NOTE = "Summary.\n\n### Findings without a diff anchor\n\n**Untranslated key?** `res/strings.xml:212`"
INLINE_1 = {"path": "app/Cart.kt", "line": 5, "side": "RIGHT", "body": "**NPE**\n\nRead before the check."}
INLINE_2 = {"path": "app/Sync.kt", "line": 9, "side": "RIGHT", "body": "**No backoff**\n\nRetry rule."}


def post_plan(*payloads, reviews=None, batches=None) -> DryRunPlan:
    """The plan of a GitLab post of `payloads` (the body unit first when its comments are empty)."""
    return DryRunPlan(reviews if reviews is not None else len(payloads),
                      sum(len(p["comments"]) for p in payloads),
                      payloads[0].get("body", "") if payloads else "", False, (), (), (), (),
                      batches or tuple((n,) for n, _ in enumerate(payloads, 1)), payloads=payloads)


BODY_UNIT = {"commit_id": HEAD, "event": "COMMENT", "comments": [], "body": BODY_NOTE}
UNIT_1 = {"commit_id": HEAD, "event": "COMMENT", "comments": [INLINE_1]}
UNIT_2 = {"commit_id": HEAD, "event": "COMMENT", "comments": [INLINE_2]}
PLAN_3 = post_plan(BODY_UNIT, UNIT_1, UNIT_2, batches=((5,), (1,), (2,)))


def mocked_post(discussions, approvers=()):
    respx.get(f"{MRS}/12/discussions").respond(200, json=discussions)
    respx.get(f"{MRS}/12/approvals").respond(200, json={"approved_by": [{"user": u} for u in approvers]})


def mine(note_id, body, *, pos=None):
    return note(note_id, "erin", body, pos=pos, created_at=T1)


@respx.mock
async def test_check_review_holds_unit_by_unit():
    mocked_post([discussion("old", note(90, "erin", BODY_NOTE), individual=True),  # listed before: not this post
                 discussion("i1", mine(201, BODY_NOTE.replace("\n", "\r\n") + "\n"), individual=True),
                 discussion("d2", mine(203, INLINE_2["body"], pos=position("app/Sync.kt", 9))),
                 discussion("d1", mine(202, INLINE_1["body"], pos=position("app/Cart.kt", 5)))])
    check = await reader().check_review(12, "erin", {90}, PLAN_3, "COMMENT", HEAD)
    assert check == ReviewCheck(None, ((1, f"{MR_URL}#note_201"), (2, f"{MR_URL}#note_202"),
                                       (3, f"{MR_URL}#note_203")), (201, 202, 203), True)


@respx.mock
async def test_check_review_names_the_first_unit_not_shown():
    mocked_post([discussion("i1", mine(201, BODY_NOTE), individual=True),
                 # Another's note, mine at another line, mine with another title, a reply of mine: none is #1's.
                 discussion("x", note(210, "carol", INLINE_1["body"], pos=position("app/Cart.kt", 5))),
                 discussion("y", mine(211, INLINE_1["body"], pos=position("app/Cart.kt", 6))),
                 discussion("z", mine(212, "**Other**\n\nx", pos=position("app/Cart.kt", 5))),
                 discussion("w", note(213, "carol", "?", pos=position("app/Cart.kt", 5)),
                            mine(214, INLINE_1["body"])),
                 discussion("d2", mine(203, INLINE_2["body"], pos=position("app/Sync.kt", 9)))])
    check = await reader().check_review(12, "erin", set(), PLAN_3, "COMMENT", HEAD)
    assert check == ReviewCheck("GitLab shows no note for #1", ((1, f"{MR_URL}#note_201"),), (201,), True)
    mocked_post([discussion("i1", mine(201, "Another summary."), individual=True)])
    check = await reader().check_review(12, "erin", set(), PLAN_3, "COMMENT", HEAD)
    assert check == ReviewCheck("GitLab shows no note for #5", (), (), True)
    mocked_post([discussion("i0", note(200, "erin", "old"), individual=True)])
    check = await reader().check_review(12, "erin", {200}, post_plan(BODY_UNIT, batches=((),)), "COMMENT", HEAD)
    assert check == ReviewCheck("GitLab shows no note for the Summary", (), (), False)


@respx.mock
async def test_check_review_takes_no_old_side_thread_for_an_inline_unit():
    # During the confirm run the operator opens a thread by hand on the old side of line 5 (a removed line),
    # starting with the same title: it is not the unit's, whose comment is on the new side. Nor is one on the new
    # side whose text differs past the title.
    mocked_post([discussion("x", mine(210, "**NPE**\n\nBy hand.", pos=position("app/Cart.kt", None, 5))),
                 discussion("y", mine(211, INLINE_1["body"], pos=position("app/Cart.kt", None, 5))),
                 discussion("z", mine(212, "**NPE**\n\nBy hand.", pos=position("app/Cart.kt", 5)))])
    check = await reader().check_review(12, "erin", set(), post_plan(UNIT_1), "COMMENT", HEAD)
    assert check == ReviewCheck("GitLab shows no note for #1", (), (), True)
    # The unit's note: on the new side (a context line's has its old line too), its text as GitLab keeps it, with
    # other line endings or spacing.
    for body, pos in ((INLINE_1["body"], position("app/Cart.kt", 5, 4)),
                      (INLINE_1["body"].replace("\n", "\r\n") + "\n", position("app/Cart.kt", 5)),
                      ("**NPE**\n\nRead before the  check.  ", position("app/Cart.kt", 5))):
        mocked_post([discussion("d1", mine(202, body, pos=pos))])
        check = await reader().check_review(12, "erin", set(), post_plan(UNIT_1), "COMMENT", HEAD)
        assert (check.why, check.ids) == (None, (202,)), body


@respx.mock
async def test_check_review_does_not_compare_the_positions_head():
    # GitLab moves a note's position to each new head: the note is the unit's whatever head_sha it shows now.
    mocked_post([discussion("d1", mine(202, INLINE_1["body"], pos=position("app/Cart.kt", 5, head_sha="f" * 40)))])
    check = await reader().check_review(12, "erin", set(), post_plan(UNIT_1), "COMMENT", HEAD)
    assert (check.why, check.ids) == (None, (202,))


@respx.mock
async def test_check_review_approve_needs_my_approval():
    erin = {"id": 3, "username": "erin"}
    approve_1 = post_plan({**UNIT_1, "event": "APPROVE"})
    mocked_post([discussion("d1", mine(202, INLINE_1["body"], pos=position("app/Cart.kt", 5)))],
                approvers=[{"id": 5, "username": "carol"}])
    check = await reader().check_review(12, "erin", set(), approve_1, "APPROVE", HEAD)
    assert check == ReviewCheck("GitLab shows no approval by erin", ((1, f"{MR_URL}#note_202"),), (202,), True)
    mocked_post([discussion("d1", mine(202, INLINE_1["body"], pos=position("app/Cart.kt", 5)))], approvers=[erin])
    check = await reader().check_review(12, "erin", set(), approve_1, "APPROVE", HEAD)
    assert (check.why, check.approved) == (None, True)
    # An approve without a body: the approval is its one unit, its id my user id negated (as reviews() gives it).
    approve_only = DryRunPlan(1, 0, "", False, (), (), (), (), ((),))
    mocked_post([], approvers=[erin])
    check = await reader().check_review(12, "erin", {-5}, approve_only, "APPROVE", HEAD)
    assert check == ReviewCheck(None, ((1, MR_URL),), (-3,), False, approved=True)
    mocked_post([], approvers=[])
    check = await reader().check_review(12, "erin", set(), approve_only, "APPROVE", HEAD)
    assert check == ReviewCheck("GitLab shows no approval by erin", (), (), False)


@respx.mock
async def test_note_writes_are_one_request_each():
    r = reader()
    notes = respx.post(f"{MRS}/12/notes").respond(201, json={"id": 301})
    discussions = respx.post(f"{MRS}/12/discussions").respond(201, json={"id": "d", "notes": [{"id": 302}]})
    replies = respx.post(f"{MRS}/12/discussions/abc%2F1/notes").respond(201, json={"id": 303})
    resolve = respx.put(f"{MRS}/12/discussions/abc%2F1").respond(200, json={"id": "abc/1"})
    pos = position("app/Cart.kt", 5)
    assert await r.add_note(12, "Summary.") == {"id": 301}
    assert await r.add_discussion(12, "**NPE**", pos) == {"id": "d", "notes": [{"id": 302}]}
    assert await r.reply(12, "abc/1", "Fixed.") == {"id": 303}
    await r.resolve(12, "abc/1")
    assert json.loads(notes.calls[0].request.content) == {"body": "Summary."}
    assert json.loads(discussions.calls[0].request.content) == {"body": "**NPE**", "position": pos}
    assert json.loads(replies.calls[0].request.content) == {"body": "Fixed."}
    assert dict(resolve.calls[0].request.url.params) == {"resolved": "true"}
    notes.respond(502)
    with pytest.raises(ForgeError, match="^GitLab 502$"):
        await r.add_note(12, "Summary.")
    assert notes.call_count == 2  # the 502 once: never retried


@respx.mock
async def test_diffs_raw_with_changes_on_an_instance_without_them():
    respx.get(f"{MRS}/12/diffs").respond(404, json={"message": "404 Not Found"})
    respx.get(f"{MRS}/12/changes").respond(200, json={**MR, "changes": DIFFS})
    assert await reader().diffs(12) == DIFFS


@pytest.mark.parametrize("answer", [{**MR}, {**MR, "changes": None}, [], {**MR, "changes": [None]}])
@respx.mock
async def test_diffs_from_changes_not_understood_is_a_forge_error(answer):
    respx.get(f"{MRS}/12/diffs").respond(404, json={"message": "404 Not Found"})
    respx.get(f"{MRS}/12/changes").respond(200, json=answer)
    with pytest.raises(ForgeError, match="^GitLab's answer for the MR's changes is not understood$") as e:
        await reader().diffs(12)
    assert not e.value.unavailable


@respx.mock
async def test_check_review_never_holds_for_a_plan_without_its_units():
    # A plan of reviews whose payloads are not there matches nothing: it fails closed, whatever GitLab shows.
    mocked_post([discussion("d1", mine(202, INLINE_1["body"], pos=position("app/Cart.kt", 5)))],
                approvers=[{"id": 3, "username": "erin"}])
    for plan, event in ((DryRunPlan(1, 1, "", False, (1,), (), (), (), ((1,),)), "COMMENT"),
                        (DryRunPlan(2, 1, "", False, (1,), (), (), (), ((1,), (2,))), "APPROVE"),
                        (post_plan(UNIT_1, reviews=2, batches=((1,), (2,))), "COMMENT")):
        check = await reader().check_review(12, "erin", set(), plan, event, HEAD)
        assert check == ReviewCheck("the plan lists no units", (), (), True, approved=event == "APPROVE")
