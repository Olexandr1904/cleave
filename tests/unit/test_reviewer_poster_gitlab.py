# tests/unit/test_reviewer_poster_gitlab.py
from __future__ import annotations

import copy
import itertools
import json
from pathlib import Path

import httpx
import pytest
import respx

from integrations.gitlab.gitlab_adapter import GitLabAdapter
from orchestrator.reviewer.anchors import ANCHORS_PREPARED, anchor_map
from orchestrator.reviewer.forge_gitlab import GitLabForgeReader
from orchestrator.reviewer.poster_gitlab import GitLabPoster, _position
from orchestrator.reviewer.poster_output import DryItem, ReviewDryRun
from orchestrator.reviewer.posting import check_dry_run
from orchestrator.reviewer.report import parse_report
from orchestrator.reviewer.report_edit import drop_summary, tick
from tests.unit.test_reviewer_report import HEAD, REPORT

API = "https://gitlab.example.com/api/v4"
PROJECT = f"{API}/projects/team%2Fexample-repo"
MRS = f"{PROJECT}/merge_requests"
WEB = "https://gitlab.example.com/team/example-repo"
MR_URL = f"{WEB}/-/merge_requests/12"
ALLOWED = ("https://gitlab.example.com/team/",)
N = 12
ME, AUTHOR, ME_ID = "octo", "alice", 77
BASE, START = "b" * 40, "c" * 40
NEW_HEAD = "8f01a2b3c" + "d" * 31
NAME = f"report_{HEAD[:9]}.md"
CREATED = "2026-12-17T10:30:00.000Z"  # when the fake GitLab says a note was written
MR = {"iid": N, "title": "Fix cart sync", "web_url": MR_URL, "author": {"username": AUTHOR}, "state": "opened",
      "draft": False, "assignees": [], "reviewers": [{"username": ME}], "changes_count": "5",
      "updated_at": "2026-12-17T09:00:00.000Z", "description": "", "source_branch": "feature/x",
      "target_branch": "develop", "source_project_id": 7, "target_project_id": 7, "closed_at": None,
      "merged_at": None}

# Each changed file's hunks as GitLab's diffs and `git diff -U3` show them. CartRepository.kt:88 is added, :89 a
# context line (old 88); SyncWorker.kt's nearest line to 41 is 43; CartMapper.kt:17 is a context line (old 15).
FILES = {
    "app/src/main/CartRepository.kt": "@@ -85,6 +85,7 @@\n a\n b\n c\n+d\n e\n f\n g\n",
    "app/src/main/SyncWorker.kt": "@@ -42,0 +43,1 @@\n+retry()\n",
    "app/src/main/CartMapper.kt": "@@ -14,4 +14,6 @@\n p\n+q\n+r\n s\n t\n u\n",
    "app/src/main/CartViewModel.kt": "@@ -60,1 +60,2 @@\n x\n+y\n",
    "app/src/main/LegacySync.kt": "@@ -299,2 +299,3 @@\n a\n b\n+c\n",
}
SUMMARY = "Two real problems in the sync path."
BODY = (f"{SUMMARY}\n\n### Findings without a diff anchor\n\n"
        "**Untranslated key?** `app/src/main/res/values/strings.xml:212`")
C1 = {"path": "app/src/main/CartRepository.kt", "line": 88, "side": "RIGHT",
      "body": "**NPE on an empty list**\n\nThe list is read before the null check."}
C2 = {"path": "app/src/main/SyncWorker.kt", "line": 43, "side": "RIGHT",
      "body": "**Retry without backoff**\n\nNetwork retry rule.\n\n_(anchor moves to line 43)_"}
# The ledger's identity of items 1, 2 and 5: the report's path, line and title.
NPE = {"path": "app/src/main/CartRepository.kt", "line": 88, "title": "NPE on an empty list"}
RETRY = {"path": "app/src/main/SyncWorker.kt", "line": 41, "title": "Retry without backoff"}
STRINGS = {"path": "app/src/main/res/values/strings.xml", "line": 212, "title": "Untranslated key?"}


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr("integrations.gitlab.gitlab_adapter.RETRY_BACKOFF", [0, 0, 0])


def reader() -> GitLabForgeReader:
    return GitLabForgeReader(GitLabAdapter("tok", "team/example-repo", "https://gitlab.example.com"),
                             project="team/example-repo", web_url=WEB)


def git_diff(files: dict[str, str]) -> str:
    return "".join(f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n{d}" for p, d in files.items())


def anchors_json(files: dict[str, str]) -> str:
    """anchors.json as Prepare writes it from the same diff."""
    amap = anchor_map(git_diff(files))
    return json.dumps({path: {str(n): kind for n, kind in lines.items()} for path, lines in amap.items()})


def note(note_id, login, body, *, position=None, resolvable=False, resolved=False, system=False,
         created_at=CREATED):
    n = {"id": note_id, "type": "DiffNote" if position else None, "body": body,
         "author": {"id": ME_ID if login == ME else 50, "username": login}, "system": system,
         "created_at": created_at, "resolvable": resolvable, "resolved": resolved}
    if position:
        n["position"] = position
    return n


def position(path, new_line, old_line=None, head_sha=HEAD):
    return {"base_sha": BASE, "start_sha": START, "head_sha": head_sha, "position_type": "text", "old_path": path,
            "new_path": path, "new_line": new_line, "old_line": old_line}


def thread(disc_id, *notes):
    return {"id": disc_id, "individual_note": False, "notes": list(notes)}


class FakeGitLab:
    """GitLab's REST for MR 12 over respx: the MR (its head per read from `heads`, the last repeating), its
    discussions and approvals as state the writes change. `fail`: the writes (1-based, in order) answered with
    `fail_status` instead; `lands`: a failed diff discussion lands all the same (GitLab took it, then failed to
    answer); `reads_down_after`: once that many writes landed, a discussions read answers 502."""

    def __init__(self, *, heads=(HEAD,), discussions=(), approvers=(), files=FILES, fail=(), fail_status=500,
                 lands=False, reads_down_after=None):
        self.heads = list(heads)
        self.discussions = copy.deepcopy(list(discussions))
        self.approvers = list(approvers)
        self.files = files
        self.fail, self.fail_status, self.lands = set(fail), fail_status, lands
        self.reads_down_after = reads_down_after
        self.writes: list[tuple[str, str, dict]] = []  # (method, path after the MR's, JSON body or query)
        self._ids = itertools.count(1001)

    def mount(self, mock) -> None:
        mock.get(f"{MRS}/{N}").mock(side_effect=self._mr)
        mock.get(f"{MRS}/{N}/discussions").mock(side_effect=self._discussions)
        mock.get(f"{MRS}/{N}/approvals").mock(side_effect=lambda request: httpx.Response(
            200, json={"approved_by": [{"user": user} for user in self.approvers]}))
        mock.get(f"{MRS}/{N}/diffs").mock(side_effect=lambda request: httpx.Response(200, json=[
            {"old_path": p, "new_path": p, "diff": d, "new_file": False, "deleted_file": False,
             "renamed_file": False} for p, d in self.files.items()]))
        mock.get(f"{API}/user").respond(200, json={"id": ME_ID, "username": ME})
        mock.post(f"{MRS}/{N}/notes").mock(side_effect=self._add_note)
        mock.post(f"{MRS}/{N}/discussions").mock(side_effect=self._add_discussion)
        mock.post(f"{MRS}/{N}/approve").mock(side_effect=self._approve)
        mock.route(method="POST", url__regex=rf"{MRS}/{N}/discussions/[^/]+/notes$").mock(side_effect=self._reply)
        mock.route(method="PUT", url__regex=rf"{MRS}/{N}/discussions/[^/]+$").mock(side_effect=self._resolve)

    def head(self) -> str:
        return self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]

    def _mr(self, request):
        sha = self.head()
        return httpx.Response(200, json={**MR, "sha": sha,
                                         "diff_refs": {"base_sha": BASE, "start_sha": START, "head_sha": sha}})

    def _discussions(self, request):
        if self.reads_down_after is not None and len(self.writes) >= self.reads_down_after:
            return httpx.Response(502)
        page = int(request.url.params.get("page", "1"))
        return httpx.Response(200, json=copy.deepcopy(self.discussions) if page == 1 else [])

    def _write(self, request, what: dict) -> httpx.Response | None:
        self.writes.append((request.method, request.url.path.split(f"/merge_requests/{N}", 1)[1], what))
        if len(self.writes) in self.fail:
            return httpx.Response(self.fail_status, json={"message": "no"})
        return None

    def _note(self, body: str, pos: dict | None = None) -> dict:
        return note(next(self._ids), ME, body, position=pos, resolvable=pos is not None)

    def _add_note(self, request):
        data = json.loads(request.content)
        if (refused := self._write(request, data)) is not None:
            return refused
        n = self._note(data["body"])
        self.discussions.append({"id": f"ind{n['id']}", "individual_note": True, "notes": [n]})
        return httpx.Response(201, json=n)

    def _add_discussion(self, request):
        data = json.loads(request.content)
        if (refused := self._write(request, data)) is not None and not self.lands:
            return refused
        pos = {"old_line": None, **data["position"]}
        discussion = {"id": f"disc{len(self.discussions) + 1}", "individual_note": False,
                      "notes": [self._note(data["body"], pos)]}
        self.discussions.append(discussion)
        return refused if refused is not None else httpx.Response(201, json=discussion)

    def _approve(self, request):
        data = json.loads(request.content)
        if (refused := self._write(request, data)) is not None:
            return refused
        self.approvers.append({"id": ME_ID, "username": ME})
        return httpx.Response(201, json={"approved_by": [{"user": user} for user in self.approvers]})

    def _find(self, request) -> dict:
        disc_id = request.url.path.split("/discussions/", 1)[1].split("/", 1)[0]
        return next(d for d in self.discussions if d["id"] == disc_id)

    def _reply(self, request):
        data = json.loads(request.content)
        if (refused := self._write(request, data)) is not None:
            return refused
        n = self._note(data["body"])
        self._find(request)["notes"].append({**n, "resolvable": True})
        return httpx.Response(201, json=n)

    def _resolve(self, request):
        if (refused := self._write(request, dict(request.url.params))) is not None:
            return refused
        discussion = self._find(request)
        for n in discussion["notes"]:
            if n.get("resolvable"):
                n["resolved"] = True
        return httpx.Response(200, json=discussion)


def job(tmp_path: Path, numbers, *, event="COMMENT", ledger=None, files=FILES, no_summary=False) -> dict:
    """A job copy holding the report ticked on `numbers` and Prepare's anchor map, and the values posting.py passes
    the poster."""
    job_dir = tmp_path / "job"
    (job_dir / "posting").mkdir(parents=True)
    (job_dir / ANCHORS_PREPARED).write_text(anchors_json(files), encoding="utf-8")
    ticked = tick(REPORT, set(numbers))
    (job_dir / NAME).write_text(drop_summary(ticked) if no_summary else ticked, encoding="utf-8")
    ledger_path = tmp_path / "ledgers" / f"posted_{HEAD[:9]}.json"
    ledger_path.parent.mkdir(parents=True)
    if ledger is not None:
        ledger_path.write_text(json.dumps(ledger), encoding="utf-8")
    return {"repo": "team/example-repo", "pr": str(N), "head9": HEAD[:9], "report": str(job_dir / NAME),
            "plan": str(job_dir / "posting" / f"replies_{HEAD[:9]}.json"), "job_dir": str(job_dir),
            "ledger": str(ledger_path), "event": event}


async def dry_run(tmp_path, numbers, fake=None, **kwargs):
    values = job(tmp_path, numbers, **kwargs)
    with respx.mock(assert_all_called=False) as mock:
        (fake or FakeGitLab()).mount(mock)
        run = await GitLabPoster(reader()).review(tmp_path, values, confirm=False)
    assert (run.timed_out, run.returncode, run.failure, run.unknown) == (False, 0, "", "")
    return run.parsed


def ledger_of(values) -> list[dict]:
    return json.loads(Path(values["ledger"]).read_text(encoding="utf-8"))


# --- the review's dry run ---

def test_repo_is_the_readers():
    assert GitLabPoster(reader()).repo == "team/example-repo"


async def test_dry_run_units_body_first(tmp_path):
    dry = await dry_run(tmp_path, (1, 2, 5))
    assert dry == ReviewDryRun(
        event="COMMENT", summary=True,
        items=(DryItem(1, "app/src/main/CartRepository.kt", 88, "NPE on an empty list"),
               DryItem(2, "app/src/main/SyncWorker.kt", 41, "Retry without backoff"),
               DryItem(5, "app/src/main/res/values/strings.xml", 212, "Untranslated key?")),
        head=HEAD, skipped=0, comments=2, reviews=3,
        payloads=({"commit_id": HEAD, "event": "COMMENT", "comments": [], "body": BODY},
                  {"commit_id": HEAD, "event": "COMMENT", "comments": [C1]},
                  {"commit_id": HEAD, "event": "COMMENT", "comments": [C2]}))
    # The core takes it as it takes the GitHub tool's: inline 1 2 (2 moved), 5 in the body note, unit by unit.
    plan = check_dry_run(dry, parse_report(REPORT, HEAD), (1, 2, 5), "COMMENT", HEAD, ALLOWED)
    assert (plan.reviews, plan.comments, plan.first_body, plan.summary) == (3, 2, BODY, True)
    assert (plan.inline, plan.moved, plan.in_body, plan.skipped) == ((1, 2), (2,), (5,), ())
    assert plan.batches == ((5,), (1,), (2,))


async def test_dry_run_moved_anchor_note(tmp_path):
    dry = await dry_run(tmp_path, (2,), no_summary=True)
    assert dry.payloads == ({"commit_id": HEAD, "event": "COMMENT", "comments": [C2]},)
    assert (dry.summary, dry.comments, dry.reviews) == (False, 1, 1)


async def test_dry_run_far_item_goes_to_body(tmp_path):
    # CartViewModel.kt's nearest diff line to 60 is 100: too far to move there. The item's text without its
    # **File:** line goes under the findings heading, after its title and place.
    files = {**FILES, "app/src/main/CartViewModel.kt": "@@ -98,1 +100,2 @@\n x\n+y\n"}
    dry = await dry_run(tmp_path, (4, 6), files=files, no_summary=True)
    assert dry.payloads[0] == {"commit_id": HEAD, "event": "COMMENT", "comments": [], "body": (
        "### Findings without a diff anchor\n\n**Double refresh on rotation?** `app/src/main/CartViewModel.kt:60`")}
    # LegacySync.kt:300 is a context line: it posts inline, its **Ticket:** line left out.
    assert dry.payloads[1]["comments"] == [{"path": "app/src/main/LegacySync.kt", "line": 300, "side": "RIGHT",
                                            "body": "**Cursor leak**"}]
    assert (dry.summary, dry.comments, dry.reviews) == (False, 1, 2)


async def test_dry_run_skips_ledger(tmp_path):
    ledger = [{"body": BODY, "summary": True, "note_id": 501}, {"number": 5, "note_id": 501, **STRINGS},
              {"number": 1, "note_id": 502, **NPE}]
    dry = await dry_run(tmp_path, (1, 2, 5), ledger=ledger)
    assert [item.number for item in dry.items] == [1, 2, 5]
    assert (dry.summary, dry.skipped, dry.comments, dry.reviews) == (False, 2, 1, 1)
    assert dry.payloads == ({"commit_id": HEAD, "event": "COMMENT", "comments": [C2]},)
    plan = check_dry_run(dry, parse_report(REPORT, HEAD), (1, 2, 5), "COMMENT", HEAD, ALLOWED)
    assert (plan.inline, plan.in_body, plan.skipped) == ((2,), (), (1, 5))


async def test_dry_run_nothing_left(tmp_path):
    ledger = [{"body": BODY, "summary": True, "note_id": 501}, {"number": 5, "note_id": 501, **STRINGS}]
    dry = await dry_run(tmp_path, (5,), ledger=ledger, event="APPROVE")
    assert (dry.event, dry.summary, dry.skipped, dry.reviews, dry.payloads) == ("APPROVE", False, 1, 0, ())


async def test_dry_run_posts_another_finding_under_a_landed_number(tmp_path):
    # Review now at the same head: an earlier report's #1 landed, another finding. This report's #1 still posts.
    ledger = [{"number": 1, "note_id": 502, "path": "app/src/main/LegacySync.kt", "line": 301,
               "title": "Cursor never closed"}]
    dry = await dry_run(tmp_path, (1,), ledger=ledger, no_summary=True)
    assert (dry.skipped, dry.comments, dry.reviews) == (0, 1, 1)
    assert dry.payloads == ({"commit_id": HEAD, "event": "COMMENT", "comments": [C1]},)


async def test_dry_run_skips_a_landed_finding_under_another_number(tmp_path):
    # The same finding landed as #3 of an earlier report at this head: it is posted already.
    dry = await dry_run(tmp_path, (1,), ledger=[{"number": 3, "note_id": 502, **NPE}], no_summary=True)
    assert (dry.skipped, dry.reviews, dry.payloads) == (1, 0, ())


@pytest.mark.parametrize("fake, why", [
    (FakeGitLab(heads=(NEW_HEAD,)), "report is for head 26c4929c5aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, not 8f01a2b3c"),
])
async def test_dry_run_fails_on_another_head(tmp_path, fake, why):
    values = job(tmp_path, (1,))
    with respx.mock(assert_all_called=False) as mock:
        fake.mount(mock)
        run = await GitLabPoster(reader()).review(tmp_path, values, confirm=False)
    assert (run.returncode, run.dry_failure, run.parsed) == (1, why, None)
    assert fake.writes == []


async def test_dry_run_needs_the_anchors(tmp_path):
    values = job(tmp_path, (1,))
    (Path(values["job_dir"]) / ANCHORS_PREPARED).unlink()
    with respx.mock(assert_all_called=False) as mock:
        FakeGitLab().mount(mock)
        run = await GitLabPoster(reader()).review(tmp_path, values, confirm=False)
    assert (run.returncode, run.dry_failure) == (1, "Prepare's anchors.prepared.json is not in the job's copy")


# --- the review's confirm run ---

async def confirm(tmp_path, numbers, fake, **kwargs):
    values = job(tmp_path, numbers, **kwargs)
    with respx.mock(assert_all_called=False) as mock:
        fake.mount(mock)
        run = await GitLabPoster(reader()).review(tmp_path, values, confirm=True)
    return values, run


async def test_confirm_posts_in_order_and_ledgers(tmp_path):
    fake = FakeGitLab()
    values, run = await confirm(tmp_path, (1, 2, 5), fake)
    assert (run.returncode, run.failure, run.unknown) == (0, "", "")
    assert run.parsed == [(1, 3, f"{MR_URL}#note_1001"), (2, 3, f"{MR_URL}#note_1002"),
                          (3, 3, f"{MR_URL}#note_1003")]
    refs = {"base_sha": BASE, "start_sha": START, "head_sha": HEAD, "position_type": "text"}
    assert fake.writes == [
        ("POST", "/notes", {"body": BODY}),
        ("POST", "/discussions", {"body": C1["body"], "position": {
            **refs, "old_path": C1["path"], "new_path": C1["path"], "new_line": 88}}),
        ("POST", "/discussions", {"body": C2["body"], "position": {
            **refs, "old_path": C2["path"], "new_path": C2["path"], "new_line": 43}}),
    ]
    assert ledger_of(values) == [
        {"body": BODY, "summary": True, "note_id": 1001}, {"number": 5, "note_id": 1001, **STRINGS},
        {"number": 1, "note_id": 1002, **NPE}, {"number": 2, "note_id": 1003, **RETRY}]


async def test_confirm_stops_at_failure(tmp_path):
    fake = FakeGitLab(fail={2})
    values, run = await confirm(tmp_path, (1, 2, 5), fake)
    assert (run.timed_out, run.returncode, run.failure, run.unanswered) == (False, 1, "GitLab 500 on unit 2", True)
    assert run.parsed == [(1, 3, f"{MR_URL}#note_1001")]
    assert [path for _, path, _ in fake.writes] == ["/notes", "/discussions"]  # unit 3 never tried
    assert ledger_of(values) == [{"body": BODY, "summary": True, "note_id": 1001},
                                 {"number": 5, "note_id": 1001, **STRINGS}]


@pytest.mark.parametrize("fail, status, refused", [
    (2, 400, (1,)), (3, 422, (2,)),  # GitLab refuses the note itself (a position it cannot place, say)
    (2, 401, ()), (2, 403, ()), (2, 429, ()), (2, 500, ()),  # the token's rights, a rate limit, GitLab itself
    (1, 400, ()),  # the body note: no inline unit
])
async def test_confirm_names_the_items_of_a_note_gitlab_refuses(tmp_path, fail, status, refused):
    fake = FakeGitLab(fail={fail}, fail_status=status)
    _, run = await confirm(tmp_path, (1, 2, 5), fake)
    assert (run.returncode, run.failure, run.refused) == (1, f"GitLab {status} on unit {fail}", refused)
    assert run.unanswered is (status >= 500)   # GitLab itself failed: the note may have landed
    assert len(fake.writes) == fail


async def test_confirm_approves_last(tmp_path):
    fake = FakeGitLab()
    values, run = await confirm(tmp_path, (1,), fake, event="APPROVE", no_summary=True)
    assert run.returncode == 0 and run.parsed == [(1, 1, f"{MR_URL}#note_1001")]
    assert [(method, path) for method, path, _ in fake.writes] == [("POST", "/discussions"), ("POST", "/approve")]
    assert fake.writes[-1][2] == {"sha": HEAD}
    assert ledger_of(values)[-1] == {"approval": HEAD}


async def test_confirm_says_a_refused_approval(tmp_path):
    fake = FakeGitLab(fail={2}, fail_status=409)
    _, run = await confirm(tmp_path, (1,), fake, event="APPROVE", no_summary=True)
    assert (run.returncode, run.failure, run.unanswered) == (1, "GitLab 409 on the approval", False)
    assert run.parsed == [(1, 1, f"{MR_URL}#note_1001")]


async def test_confirm_posts_nothing_at_another_head(tmp_path):
    fake = FakeGitLab(heads=(NEW_HEAD,))
    values, run = await confirm(tmp_path, (1, 2, 5), fake)
    assert (run.returncode, run.parsed) == (1, [])
    assert fake.writes == [] and not Path(values["ledger"]).exists()


async def test_context_line_position_has_old_line(tmp_path):
    # CartMapper.kt:17 is a context line, old line 15; LegacySync.kt:300 one too, old line 300.
    fake = FakeGitLab()
    _, run = await confirm(tmp_path, (3, 6), fake, no_summary=True)
    assert run.returncode == 0
    positions = [data["position"] for _, _, data in fake.writes]
    assert [(p["new_path"], p["new_line"], p.get("old_line")) for p in positions] == [
        ("app/src/main/CartMapper.kt", 17, 15), ("app/src/main/LegacySync.kt", 300, 300)]


def test_context_line_position_of_a_path_git_quotes_has_old_line():
    # A tab in the file's name: the old line is read from the file's own diff, whatever its name.
    path = "app/src/main/Cart\tMapper.kt"
    diff = {"old_path": path, "new_path": path, "diff": FILES["app/src/main/CartMapper.kt"]}
    refs = {"base_sha": BASE, "start_sha": START, "head_sha": HEAD}
    assert _position({"path": path, "line": 17}, refs, diff, True)["old_line"] == 15


async def test_renamed_file_position_has_its_old_path(tmp_path):
    # GitLab's diffs name the file's path before the rename: a position on it needs both.
    fake = FakeGitLab()
    renamed = {"old_path": "app/src/main/CartMapperOld.kt", "new_path": "app/src/main/CartMapper.kt",
               "diff": FILES["app/src/main/CartMapper.kt"], "new_file": False, "deleted_file": False,
               "renamed_file": True}
    with respx.mock(assert_all_called=False) as mock:
        fake.mount(mock)
        mock.get(f"{MRS}/{N}/diffs").respond(200, json=[renamed])
        values = job(tmp_path, (3,), no_summary=True)
        run = await GitLabPoster(reader()).review(tmp_path, values, confirm=True)
    assert run.returncode == 0
    [(_, _, data)] = fake.writes
    position = data["position"]
    assert (position["old_path"], position["new_path"], position["new_line"], position["old_line"]) == (
        "app/src/main/CartMapperOld.kt", "app/src/main/CartMapper.kt", 17, 15)


async def test_confirm_posts_nothing_while_the_diff_is_not_at_the_head(tmp_path):
    # GitLab computes an MR's new diff after a push: positions at the older head would land there.
    fake = FakeGitLab()
    with respx.mock(assert_all_called=False) as mock:
        fake.mount(mock)
        mock.get(f"{MRS}/{N}").respond(200, json={**MR, "sha": HEAD, "diff_refs": {
            "base_sha": BASE, "start_sha": START, "head_sha": NEW_HEAD}})
        values = job(tmp_path, (1, 2, 5))
        run = await GitLabPoster(reader()).review(tmp_path, values, confirm=True)
    assert (run.returncode, run.failure, run.parsed) == (1, "GitLab's diff of the MR is not at its head yet", [])
    assert fake.writes == [] and not Path(values["ledger"]).exists()


@pytest.mark.parametrize("mr, why", [
    ({**MR, "diff_refs": None}, "GitLab's answer for the MR names no diff refs"),
    ({**MR, "diff_refs": {"base_sha": BASE, "head_sha": HEAD}}, "GitLab's answer for the MR names no diff refs"),
])
async def test_confirm_posts_nothing_without_the_diff_refs(tmp_path, mr, why):
    fake = FakeGitLab()
    with respx.mock(assert_all_called=False) as mock:
        fake.mount(mock)
        mock.get(f"{MRS}/{N}").respond(200, json={**mr, "sha": HEAD})
        run = await GitLabPoster(reader()).review(tmp_path, job(tmp_path, (1,)), confirm=True)
    assert (run.returncode, run.failure, run.parsed) == (1, why, [])
    assert fake.writes == []


async def test_an_mr_answer_without_a_head_posts_nothing(tmp_path):
    with respx.mock(assert_all_called=False) as mock:
        FakeGitLab().mount(mock)
        mock.get(f"{MRS}/{N}").respond(200, json={**MR, "sha": None})
        values = job(tmp_path, (1,))
        for confirm_run, parsed in ((False, None), (True, [])):
            run = await GitLabPoster(reader()).review(tmp_path, values, confirm=confirm_run)
            assert (run.returncode, run.failure, run.parsed) == (1, "GitLab's answer for the MR names no head", parsed)


async def test_a_ledger_that_cannot_be_written_ends_the_run_with_the_unit_landed(tmp_path, monkeypatch):
    # The unit is on GitLab; the run stops there and says so, so the core reads GitLab for what landed.
    fake = FakeGitLab()

    def refuse(path, text):
        raise PermissionError("no")

    monkeypatch.setattr("orchestrator.reviewer.poster_gitlab.write_atomic", refuse)
    _, run = await confirm(tmp_path, (1, 2, 5), fake)
    assert (run.returncode, run.failure) == (1, "the ledger could not be written (PermissionError)")
    assert run.parsed == [(1, 3, f"{MR_URL}#note_1001")]
    assert [path for _, path, _ in fake.writes] == ["/notes"]


async def test_an_answer_not_understood_ends_the_run_with_the_unit_landed(tmp_path):
    fake = FakeGitLab()
    with respx.mock(assert_all_called=False) as mock:
        fake.mount(mock)
        route = mock.post(f"{MRS}/{N}/discussions")
        route.side_effect = [httpx.Response(201, json={"id": "d1", "notes": []}), httpx.Response(201, json={})]
        values = job(tmp_path, (1, 2), no_summary=True)
        run = await GitLabPoster(reader()).review(tmp_path, values, confirm=True)
    assert (run.returncode, run.failure) == (1, "GitLab's answer on unit 1 is not understood")
    assert run.parsed == [(1, 2, MR_URL)]
    assert route.call_count == 1
    assert ledger_of(values) == [{"number": 1, "note_id": None, **NPE}]  # it landed: a run again skips it


# --- replies ---

PLAN = [
    {"n": 1, "thread_id": "d1", "comment_id": 11, "body": "Fixed.", "resolve": True},
    {"n": 2, "thread_id": "d2", "comment_id": 21, "body": "Done.", "resolve": False},
    {"n": 3, "thread_id": "d3", "comment_id": 31, "body": "Fixed.", "resolve": True},
    {"n": 4, "thread_id": "d4", "comment_id": 41, "body": "Fixed.", "resolve": False, "fix_sha": HEAD},
]
CART = position("app/src/main/CartRepository.kt", 88)
DISCUSSIONS = [
    thread("d1", note(11, ME, "Null check?", position=CART, resolvable=True),
           note(12, AUTHOR, "Where?", resolvable=True)),
    # My reply is in already: nothing to post.
    thread("d2", note(21, ME, "Rename it?", position=CART, resolvable=True),
           note(22, AUTHOR, "Why?", resolvable=True), note(23, ME, "Done.", resolvable=True),
           note(24, "gitlab-bot", "changed this line in version 2 of the diff", system=True)),
    # Replied and resolved by an earlier run of this post: left out.
    thread("d3", note(31, ME, "Log it?", position=CART, resolvable=True, resolved=True),
           note(32, AUTHOR, "Logged.", resolvable=True, resolved=True),
           note(33, ME, "Fixed.", resolvable=True, resolved=True)),
    # The same words of mine from an earlier round, answered since: the reply is posted again.
    thread("d4", note(41, ME, "Retry?", position=CART, resolvable=True), note(42, ME, "Fixed.", resolvable=True),
           note(43, AUTHOR, "Not quite.", resolvable=True)),
]


def replies_job(tmp_path, plan) -> dict:
    job_dir = tmp_path / "job"
    (job_dir / "posting").mkdir(parents=True)
    path = job_dir / "posting" / f"replies_{HEAD[:9]}.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    return {"repo": "team/example-repo", "pr": str(N), "head9": HEAD[:9], "plan": str(path),
            "job_dir": str(job_dir)}


async def test_replies_steps_and_results(tmp_path):
    values = replies_job(tmp_path, PLAN)
    fake = FakeGitLab(discussions=DISCUSSIONS)
    with respx.mock(assert_all_called=False) as mock:
        fake.mount(mock)
        dry = await GitLabPoster(reader()).replies(tmp_path, values, confirm=False)
        assert fake.writes == []
        done = await GitLabPoster(reader()).replies(tmp_path, values, confirm=True)
    assert (dry.returncode, dry.unknown) == (0, "")
    assert dry.parsed == [
        {"step": "reply", "n": 1, "target": "d1 @octo", "body": "Fixed."},
        {"step": "resolve", "n": 1, "target": "d1 @octo", "body": "Fixed."},
        {"step": "reply", "n": 4, "target": "d4 @octo", "body": "Fixed."},
    ]
    assert (done.returncode, done.failure) == (0, "")
    assert done.parsed == [{"n": 1, "replied": f"{MR_URL}#note_1001"}, {"n": 1, "resolved": True},
                           {"n": 4, "replied": f"{MR_URL}#note_1002"}]
    assert fake.writes == [("POST", "/discussions/d1/notes", {"body": "Fixed."}),
                           ("PUT", "/discussions/d1", {"resolved": "true"}),
                           ("POST", "/discussions/d4/notes", {"body": "Fixed."})]


async def test_replies_dry_run_fails_on_a_thread_resolved_without_the_reply(tmp_path):
    # Resolved after the reply was drafted, and the reply is not in it: posting must hear of it (it then names the
    # number as resolved since the replies were drafted), never take the reply for posted.
    entry = {"n": 5, "thread_id": "d5", "comment_id": 51, "body": "Not fixed.", "resolve": False}
    values = replies_job(tmp_path, [PLAN[0], entry])
    discussions = [*DISCUSSIONS, thread("d5", note(51, ME, "Close it?", position=CART, resolvable=True, resolved=True),
                                        note(52, AUTHOR, "Closed.", resolvable=True, resolved=True))]
    fake = FakeGitLab(discussions=discussions)
    with respx.mock(assert_all_called=False) as mock:
        fake.mount(mock)
        for confirm_run in (False, True):
            run = await GitLabPoster(reader()).replies(tmp_path, values, confirm=confirm_run)
            assert (run.returncode, run.dry_failure) == (1, "thread d5 is resolved without your reply")
    assert fake.writes == []


async def test_replies_stop_at_failure(tmp_path):
    values = replies_job(tmp_path, PLAN)
    fake = FakeGitLab(discussions=DISCUSSIONS, fail={2}, fail_status=403)
    with respx.mock(assert_all_called=False) as mock:
        fake.mount(mock)
        done = await GitLabPoster(reader()).replies(tmp_path, values, confirm=True)
    assert (done.returncode, done.failure, done.unanswered) == (1, "GitLab 403 on the resolve for #1", False)
    assert done.parsed == [{"n": 1, "replied": f"{MR_URL}#note_1001"}]
    assert len(fake.writes) == 2


async def test_replies_say_a_write_gitlab_did_not_answer(tmp_path):
    values = replies_job(tmp_path, PLAN)
    fake = FakeGitLab(discussions=DISCUSSIONS, fail={1}, fail_status=502)
    with respx.mock(assert_all_called=False) as mock:
        fake.mount(mock)
        done = await GitLabPoster(reader()).replies(tmp_path, values, confirm=True)
    assert (done.returncode, done.failure, done.unanswered, done.parsed) == (
        1, "GitLab 502 on the reply for #1", True, [])


async def test_replies_refuse_review_id(tmp_path):
    values = replies_job(tmp_path, [*PLAN[:1], {"n": 3, "review_id": 456, "body": "Agreed."}])
    fake = FakeGitLab(discussions=DISCUSSIONS)
    with respx.mock(assert_all_called=False) as mock:
        fake.mount(mock)
        for confirm_run in (False, True):
            run = await GitLabPoster(reader()).replies(tmp_path, values, confirm=confirm_run)
            assert (run.returncode, run.dry_failure, run.failure) == (
                1, "GitLab has no review bodies", "GitLab has no review bodies")
    assert fake.writes == []


async def test_replies_fail_on_a_thread_not_on_the_mr(tmp_path):
    values = replies_job(tmp_path, [{"n": 7, "thread_id": "d9", "body": "Gone?", "resolve": False}])
    with respx.mock(assert_all_called=False) as mock:
        FakeGitLab(discussions=DISCUSSIONS).mount(mock)
        run = await GitLabPoster(reader()).replies(tmp_path, values, confirm=False)
    assert (run.returncode, run.dry_failure, run.parsed) == (1, "thread d9 is not a discussion of !12", None)
