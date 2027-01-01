# tests/unit/test_reviewer_posting_gitlab.py
"""Posting driven with a GitLab repo's context: the real GitLab reader, poster and readiness over a fake GitLab."""
from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx

from config.schemas import ReviewerConfig
from orchestrator.reviewer.anchors import ANCHORS_PREPARED
from orchestrator.reviewer.clone import ReviewClone
from orchestrator.reviewer.db import connect
from orchestrator.reviewer.forge_words import forge_texts
from orchestrator.reviewer.grammar import ReplyCommand
from orchestrator.reviewer.models import JobRun, RepoState
from orchestrator.reviewer.poster_gitlab import GitLabPoster
from orchestrator.reviewer.posting import Posting
from orchestrator.reviewer.prepare import prepare
from orchestrator.reviewer.readiness_gitlab import GitLabReadiness
from orchestrator.reviewer.report import parse_report
from orchestrator.reviewer.service import RepoContext
from orchestrator.reviewer.store import ReviewerStore
from tests.unit.test_reviewer_poster_gitlab import (
    ALLOWED,
    AUTHOR,
    CART,
    ME,
    ME_ID,
    MR_URL,
    MRS,
    NEW_HEAD,
    FakeGitLab,
    anchors_json,
    note,
    reader,
    thread,
)
from tests.unit.test_reviewer_prepare import origin, world  # noqa: F401 (fixtures)
from tests.unit.test_reviewer_report import HEAD, NPE_BODY, REPORT

T0 = datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc)  # the run's start; the fake's notes come after it
T1 = T0 + timedelta(hours=2)
SCOPE = "example/example-repo"
N = 12


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr("integrations.gitlab.gitlab_adapter.RETRY_BACKOFF", [0, 0, 0])


class Rig:
    """A done job of MR 12 at HEAD in a real store, its copy holding the report (a review) or Prepare's threads
    snapshot and the replies plan (a re-check); a GitLab context of the real reader, poster and readiness over
    `fake`."""

    def __init__(self, tmp_path, fake: FakeGitLab, *, kind="review", replies=(), report=REPORT, head=HEAD,
                 anchors=True):
        self.fake = fake
        self.store = ReviewerStore(connect(tmp_path / "rv" / "reviewer.db"))
        self.store.save_repo_state(RepoState(SCOPE, first_poll_done=True, me=ME))
        self.job = self.store.add_job(SCOPE, N, kind, head, head if kind == "review" else f"recheck:{head}",
                                      T0.isoformat())
        self.store.set_job_state(self.job.id, "done", "", T0.isoformat())
        self.job_dir = tmp_path / "rv" / "jobs" / self.job.id
        self.job_dir.mkdir(parents=True)
        parsed = {}
        if kind == "review":
            (self.job_dir / f"report_{head[:9]}.md").write_text(report, encoding="utf-8")
            if anchors:  # as Prepare writes them in the job copy
                (self.job_dir / ANCHORS_PREPARED).write_text(anchors_json(fake.files), encoding="utf-8")
            parsed = parse_report(report, head).to_dict()
        self.store.save_run(JobRun(self.job.id, started_at=T0.isoformat(), job_dir=str(self.job_dir), url=MR_URL,
                                   report=parsed, replies=list(replies)))
        self.reader = reader()
        self.clone = ReviewClone(tmp_path / "clone", "file:///nowhere", "develop", "tok")
        self.ctx = RepoContext("example", "example-repo", ReviewerConfig(), self.clone, GitLabReadiness(self.reader),
                               self.reader, poster=GitLabPoster(self.reader), allowed_links=ALLOWED)
        self.posting = Posting(self.store, ledgers_dir=tmp_path / "rv" / "ledgers", now=lambda: T1,
                               sleep=self._sleep)

    async def _sleep(self, seconds):
        pass

    async def post(self, cmd):
        with respx.mock(assert_all_called=False) as mock, forge_texts("GitLab"):
            self.fake.mount(mock)
            if self.job.kind == "review":
                out = await self.posting.post_review(self.ctx, self.job, cmd)
            else:
                out = await self.posting.post_replies(self.ctx, self.job, cmd)
            self.methods = [call.request.method for call in mock.calls]  # every request that reached GitLab
            return out

    def posts(self):
        return self.store.posts(SCOPE, N)


def urls(*ids):
    return " ".join(f"{MR_URL}#note_{i}" for i in ids)


async def test_gitlab_post_review_posted(tmp_path):
    rig = Rig(tmp_path, FakeGitLab())
    out = await rig.post(ReplyCommand("post", (1, 2, 5), "COMMENT"))
    assert (out.state, out.text) == ("posted", (
        f"Posted on !12 at 26c4929c5 — COMMENT, 3 notes: {urls(1001, 1002, 1003)}\n"
        "inline: 1 2 · moved anchor: 2 · in the body note: 5"))
    assert [path for _, path, _ in rig.fake.writes] == ["/notes", "/discussions", "/discussions"]
    [post] = rig.posts()
    assert (post.state, post.review_ids, post.summary_posted, post.comments) == (
        "posted", [1001, 1002, 1003], True, 2)
    assert rig.store.job(rig.job.id).state == "posted"


async def test_gitlab_post_that_stopped_after_everything_landed_says_why(tmp_path, monkeypatch):
    # The note lands, its ledger entry cannot be written: GitLab shows it all, and the answer says where Cleave
    # stopped (the ledger holds nothing of this post), not a tool's exit code.
    def refuse(path, text):
        raise PermissionError("no")

    monkeypatch.setattr("orchestrator.reviewer.poster_gitlab.write_atomic", refuse)
    rig = Rig(tmp_path, FakeGitLab())
    out = await rig.post(ReplyCommand("post", (1,), "COMMENT", no_summary=True))
    assert (out.state, out.text, out.brief) == ("posted", (
        f"Posted on !12 at 26c4929c5 — COMMENT, 1 note: {urls(1001)}\ninline: 1\n"
        "Cleave stopped on: the ledger could not be written (PermissionError), but GitLab shows everything posted."),
        None)


async def test_gitlab_comment_of_the_summary_alone(tmp_path):
    # Comment with no number: the Summary as one note (GitLab's stand-in for a request for changes).
    rig = Rig(tmp_path, FakeGitLab())
    out = await rig.post(ReplyCommand("post", (), "COMMENT"))
    assert (out.state, out.text) == ("posted", f"Posted on !12 at 26c4929c5 — COMMENT, 1 note: {urls(1001)}\n"
                                                "Summary only")
    assert rig.fake.writes == [("POST", "/notes", {"body": "Two real problems in the sync path."})]


async def test_gitlab_post_review_approves(tmp_path):
    rig = Rig(tmp_path, FakeGitLab())
    out = await rig.post(ReplyCommand("post", (1,), "APPROVE", no_summary=True))
    assert (out.state, out.text) == ("posted", (
        f"Posted on !12 at 26c4929c5 — APPROVE, 1 note: {urls(1001)}\ninline: 1"))
    assert [path for _, path, _ in rig.fake.writes] == ["/discussions", "/approve"]


async def test_gitlab_post_refuses_moved_head(tmp_path):
    # The MR read before the dry run, the reviews' read and the dry run's at HEAD; the read right before the
    # confirm run at a new head.
    fake = FakeGitLab(heads=(HEAD, HEAD, HEAD, NEW_HEAD))
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (1, 2, 5), "COMMENT"))
    assert (out.state, out.text) == ("refused", ('Head moved (26c4929c5 → 8f01a2b3c): nothing posted.'
                                                 ' Reply "review again" for a review of the new head.'))
    assert fake.writes == [] and rig.posts() == []


async def test_gitlab_partial_post_names_landed(tmp_path):
    # Six units: the body note (5), then 1 2 3 4 6 inline; GitLab refuses the third discussion (unit 4, #3) with a
    # 400, which it would answer again: the retry leaves #3 out.
    fake = FakeGitLab(fail={4}, fail_status=400)
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (1, 2, 3, 4, 5, 6), "COMMENT"))
    assert (out.state, out.text) == ("partial", (
        f"Partly posted on !12 at 26c4929c5: note 1, 2, 3 of 6 landed ({urls(1001, 1002, 1003)}); landed 1 2 5;"
        " not landed 3 4 6 — GitLab shows no note for #3; GitLab 400 on unit 4. GitLab refused the note of 3, so"
        " Cleave does not try it again: post it on GitLab yourself.\n"
        'Reply "post 4 6 no summary" to post the rest.'))
    assert len(fake.writes) == 4
    [post] = rig.posts()
    assert (post.state, post.review_ids) == ("partial", [1001, 1002, 1003])
    assert sorted(item["n"] for item in post.landed) == [1, 2, 5]


async def test_gitlab_retry_after_a_refused_note_starts_past_it(tmp_path):
    # GitLab refuses #1's position (unit 2) with a 400: the offered retry no longer starts at #1, which would be
    # refused again, and it posts the rest.
    fake = FakeGitLab(fail={2}, fail_status=400)
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (1, 2, 3, 4, 5, 6), "COMMENT"))
    assert (out.state, out.text) == ("partial", (
        f"Partly posted on !12 at 26c4929c5: note 1 of 6 landed ({urls(1001)}); landed 5; not landed 1 2 3 4 6 —"
        " GitLab shows no note for #1; GitLab 400 on unit 2. GitLab refused the note of 1, so Cleave does not try"
        " it again: post it on GitLab yourself.\n"
        'Reply "post 2 3 4 6 no summary" to post the rest.'))
    out = await rig.post(ReplyCommand("post", (2, 3, 4, 6), "COMMENT", no_summary=True))
    assert out.state == "posted"
    assert [path for _, path, _ in fake.writes] == ["/notes", *["/discussions"] * 5]
    assert sum(write[2]["body"].startswith("**NPE on an empty list**") for write in fake.writes) == 1


@pytest.mark.parametrize("status", [401, 403, 429])
async def test_gitlab_retry_keeps_a_note_refused_for_another_cause(tmp_path, status):
    # The token's rights or a rate limit: the note may land on a retry.
    fake = FakeGitLab(fail={2}, fail_status=status)
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (1, 2, 5), "COMMENT"))
    assert out.state == "partial" and "refused the note" not in out.text and "did not answer" not in out.text
    assert out.text.endswith('Reply "post 1 2 no summary" to post the rest.')


@pytest.mark.parametrize("status", [500, 502])
async def test_gitlab_partial_post_leaves_a_note_gitlab_did_not_answer_out_of_its_retry(tmp_path, status):
    # GitLab itself failed on #1's note (unit 2) after the body note landed: the note may still land after the
    # check, so the answer says so and its retry leaves #1 out, which could post it twice.
    fake = FakeGitLab(fail={2}, fail_status=status)
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (1, 2, 5), "COMMENT"))
    assert (out.state, out.text) == ("partial", (
        f"Partly posted on !12 at 26c4929c5: note 1 of 3 landed ({urls(1001)}); landed 5; not landed 1 2 — GitLab"
        f" shows no note for #1; GitLab {status} on unit 2. GitLab did not answer the note of 1, which may still"
        " land, so Cleave does not try it again: check the PR on GitLab before you post it yourself.\n"
        'Reply "post 2 no summary" to post the rest.'))
    [post] = rig.posts()
    assert (post.state, [item["n"] for item in post.landed]) == ("partial", [5])
    out = await rig.post(ReplyCommand("post", (2,), "COMMENT", no_summary=True))
    assert out.state == "posted"
    assert [path for _, path, _ in fake.writes] == ["/notes", "/discussions", "/discussions"]
    assert sum(write[2]["body"].startswith("**NPE on an empty list**") for write in fake.writes) == 1


async def test_gitlab_partial_post_counts_a_note_gitlab_did_not_answer_once_gitlab_shows_it(tmp_path):
    # GitLab took #1's note but its answer was a 502: the post check shows it, so it landed (the forge alone says
    # what landed), and the retry is #2 alone.
    fake = FakeGitLab(fail={2}, fail_status=502, lands=True)
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (1, 2, 5), "COMMENT"))
    assert (out.state, out.text) == ("partial", (
        f"Partly posted on !12 at 26c4929c5: note 1, 2 of 3 landed ({urls(1001, 1002)}); landed 1 5; not landed 2"
        " — GitLab shows no note for #2; GitLab 502 on unit 2.\n"
        'Reply "post 2 no summary" to post the rest.'))
    [post] = rig.posts()
    assert (post.state, post.review_ids) == ("partial", [1001, 1002])


REFUSED_1 = "GitLab refused the note of 1, so Cleave does not try it again: post it on GitLab yourself."


async def test_gitlab_refused_first_note_with_nothing_landed_offers_the_rest(tmp_path):
    # No body note: GitLab refuses #1, the run's first unit, and nothing lands. The answer still names the refused
    # note and offers the rest, "approve" kept: GitLab approves after the last note, and none was sent.
    fake = FakeGitLab(fail={1}, fail_status=400)
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (1, 2, 3), "APPROVE", no_summary=True))
    assert (out.state, out.text) == ("failed", (
        f"Not posted on !12: GitLab shows no note for #1; GitLab 400 on unit 1. {REFUSED_1}\n"
        'Reply "post 2 3 approve no summary" to post the rest.'))
    [post] = rig.posts()
    assert post.state == "failed"
    out = await rig.post(ReplyCommand("post", (2, 3), "APPROVE", no_summary=True))
    assert out.state == "posted" and fake.approvers == [{"id": ME_ID, "username": ME}]
    assert [path for _, path, _ in fake.writes] == ["/discussions"] * 3 + ["/approve"]


async def test_gitlab_two_refused_notes_in_a_row_each_leave_the_retry(tmp_path):
    # GitLab refuses #1 and #2 (writes 2 and 3): the retry each answer offers starts past the note it refused.
    fake = FakeGitLab(fail={2, 3}, fail_status=400)
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (1, 2, 3, 4, 5, 6), "COMMENT"))
    assert out.state == "partial" and out.text.endswith(
        f'{REFUSED_1}\nReply "post 2 3 4 6 no summary" to post the rest.')
    out = await rig.post(ReplyCommand("post", (2, 3, 4, 6), "COMMENT", no_summary=True))
    assert (out.state, out.text) == ("failed", (
        "Not posted on !12: GitLab shows no note for #2; GitLab 400 on unit 1. GitLab refused the note of 2, so"
        " Cleave does not try it again: post it on GitLab yourself.\n"
        'Reply "post 3 4 6 no summary" to post the rest.'))
    out = await rig.post(ReplyCommand("post", (3, 4, 6), "COMMENT", no_summary=True))
    assert out.state == "posted"
    assert [path for _, path, _ in fake.writes] == ["/notes", *["/discussions"] * 5]


async def test_gitlab_no_summary_post_starting_with_a_refused_note(tmp_path):
    fake = FakeGitLab(fail={1}, fail_status=422)
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (1, 2), "COMMENT", no_summary=True))
    assert (out.state, out.text) == ("failed", (
        f"Not posted on !12: GitLab shows no note for #1; GitLab 422 on unit 1. {REFUSED_1}\n"
        'Reply "post 2 no summary" to post the rest.'))
    # The refused note alone: nothing else to offer.
    rig = Rig(tmp_path / "alone", FakeGitLab(fail={1}, fail_status=400))
    out = await rig.post(ReplyCommand("post", (1,), "COMMENT", no_summary=True))
    assert (out.state, out.text) == ("failed", (
        f"Not posted on !12: GitLab shows no note for #1; GitLab 400 on unit 1. {REFUSED_1}"))


@pytest.mark.parametrize("status", [401, 403, 429])
async def test_gitlab_first_note_refused_for_another_cause_reads_as_before(tmp_path, status):
    rig = Rig(tmp_path, FakeGitLab(fail={1}, fail_status=status))
    out = await rig.post(ReplyCommand("post", (1, 2), "COMMENT", no_summary=True))
    assert (out.state, out.text) == ("failed", (
        f"Not posted on !12: GitLab shows no note for #1; GitLab {status} on unit 1."))


@pytest.mark.parametrize("status", [500, 502])
async def test_gitlab_first_note_gitlab_did_not_answer_may_have_landed(tmp_path, status):
    # GitLab itself failed on the run's first write: the note may still land after the check, so the post is never
    # "Not posted", whose retry could post it twice; the next post needs "anyway".
    rig = Rig(tmp_path, FakeGitLab(fail={1}, fail_status=status))
    out = await rig.post(ReplyCommand("post", (1, 2), "COMMENT", no_summary=True))
    assert (out.state, out.text) == ("unverified", (
        f"Posting on !12 ran, but GitLab does not show it as planned (GitLab shows no note for #1; GitLab {status} on"
        f" unit 1). Check the PR on GitLab before posting again: {MR_URL}"))
    [post] = rig.posts()
    assert post.state == "unverified"


async def test_gitlab_the_refused_note_alone_left_offers_no_retry(tmp_path):
    fake = FakeGitLab(fail={3}, fail_status=422)
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (1, 2, 5), "COMMENT"))
    assert (out.state, out.text) == ("partial", (
        f"Partly posted on !12 at 26c4929c5: note 1, 2 of 3 landed ({urls(1001, 1002)}); landed 1 5; not landed 2"
        " — GitLab shows no note for #2; GitLab 422 on unit 3. GitLab refused the note of 2, so Cleave does not try"
        " it again: post it on GitLab yourself."))


async def test_gitlab_partial_approve_keeps_the_approval_in_its_retry(tmp_path):
    # GitLab approves after the last note: a post cut short at #2 sent no approval, so its retry still approves.
    # GitLab did not answer #2's note, which may still land: the retry leaves #2 out.
    fake = FakeGitLab(fail={3}, fail_status=504)
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (1, 2, 3), "APPROVE"))
    assert (out.state, out.text) == ("partial", (
        f"Partly posted on !12 at 26c4929c5: note 1, 2 of 4 landed ({urls(1001, 1002)}); landed 1;"
        " not landed 2 3 — GitLab shows no note for #2; GitLab 504 on unit 3. GitLab did not answer the note of 2,"
        " which may still land, so Cleave does not try it again: check the PR on GitLab before you post it"
        ' yourself.\nReply "post 3 approve no summary" to post the rest.'))
    assert fake.approvers == []
    out = await rig.post(ReplyCommand("post", (3,), "APPROVE", no_summary=True))
    assert out.state == "posted"
    assert fake.writes[-1][:2] == ("POST", "/approve") and fake.approvers == [{"id": ME_ID, "username": ME}]
    assert sum(write[2].get("body", "").startswith("**Retry without backoff**") for write in fake.writes) == 1


async def test_gitlab_partial_approve_with_only_the_approval_left(tmp_path):
    # Every note landed and only the approval failed: the retry is the approval alone.
    fake = FakeGitLab(fail={3}, fail_status=400)
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (1,), "APPROVE"))
    assert (out.state, out.text) == ("partial", (
        f"Partly posted on !12 at 26c4929c5: note 1, 2 of 2 landed ({urls(1001, 1002)}); landed 1;"
        " not landed none — GitLab shows no approval by octo; GitLab 400 on the approval.\n"
        'Reply "approve no summary" to post the rest.'))
    out = await rig.post(ReplyCommand("post", (), "APPROVE", no_summary=True))
    assert (out.state, out.text) == ("posted", f"Approved !12 at 26c4929c5 without a body: {MR_URL}")
    assert fake.writes[-1] == ("POST", "/approve", {"sha": HEAD})


async def test_gitlab_nothing_left_still_approves(tmp_path):
    # The notes landed, the approval failed and the check could not be read: unverified, nothing recorded. Posted
    # again, the ledger skips every note: on GitLab the approval is still to send.
    fake = FakeGitLab(fail={3}, fail_status=400, reads_down_after=2)
    rig = Rig(tmp_path, fake)
    first = await rig.post(ReplyCommand("post", (1,), "APPROVE"))
    assert first.state == "unverified" and fake.approvers == []
    fake.reads_down_after = None
    out = await rig.post(ReplyCommand("post", (1,), "APPROVE", anyway=True))
    assert (out.state, out.text) == ("posted", f"Approved !12 at 26c4929c5 without a body: {MR_URL}")
    assert [path for _, path, _ in fake.writes] == ["/notes", "/discussions", "/approve", "/approve"]
    assert fake.approvers == [{"id": ME_ID, "username": ME}]


async def test_gitlab_changes_not_understood_posts_nothing(tmp_path):
    # An instance without /diffs whose /changes answer is not understood: nothing was written, so "Not posted".
    fake = FakeGitLab()
    rig = Rig(tmp_path, fake)
    with respx.mock(assert_all_called=False) as mock, forge_texts("GitLab"):
        fake.mount(mock)
        mock.get(f"{MRS}/{N}/diffs").respond(404, json={"message": "404 Not Found"})
        mock.get(f"{MRS}/{N}/changes").respond(200, json={"iid": N})
        out = await rig.posting.post_review(rig.ctx, rig.job, ReplyCommand("post", (1,), "COMMENT"))
    assert out.state == "failed" and "is not understood" in out.text
    assert fake.writes == [] and [post.state for post in rig.posts()] == ["failed"]


async def test_gitlab_repost_skips_ledger(tmp_path):
    # The first post lands the body note (5) and #1, GitLab refuses #2, and its check cannot be read: unverified,
    # so Cleave records nothing landed. The tool's ledger holds what landed.
    fake = FakeGitLab(fail={3}, reads_down_after=3)
    rig = Rig(tmp_path, fake)
    first = await rig.post(ReplyCommand("post", (1, 2, 5), "COMMENT"))
    assert first.state == "unverified"
    fake.reads_down_after = None
    # My notes are new since the run started and not recorded as Cleave's: "anyway".
    again = await rig.post(ReplyCommand("post", (1, 2, 5), "COMMENT"))
    assert again.state == "refused" and again.text.startswith("You already submitted a review on this PR")
    out = await rig.post(ReplyCommand("post", (1, 2, 5), "COMMENT", anyway=True))
    assert (out.state, out.text) == ("posted", (
        f"Posted on !12 at 26c4929c5 — COMMENT, 1 note: {urls(1003)}\n"
        "inline: 2 · moved anchor: 2 · already posted, skipped: 1 5"))
    assert [path for _, path, _ in fake.writes] == ["/notes", "/discussions", "/discussions", "/discussions"]


async def test_gitlab_second_review_at_the_head_posts_its_own_first_item(tmp_path):
    # Review now at the same head: the new report numbers from 1 again, and its #1 is another finding. The ledger
    # holds the first review's #1 by what it is, so this one posts.
    fake = FakeGitLab()
    first = await Rig(tmp_path, fake).post(ReplyCommand("post", (1,), "COMMENT", no_summary=True))
    assert first.state == "posted"
    report = REPORT.replace(
        "### [ ] 1. NPE on an empty list\n**File:** `app/src/main/CartRepository.kt:88`\n"
        "The list is read before the null check.",
        "### [ ] 1. Cursor never closed\n**File:** `app/src/main/LegacySync.kt:301`\nThe cursor is never closed.")
    rig = Rig(tmp_path, fake, report=report)
    out = await rig.post(ReplyCommand("post", (1,), "COMMENT", no_summary=True))
    assert (out.state, out.text) == ("posted", f"Posted on !12 at 26c4929c5 — COMMENT, 1 note: {urls(1002)}\n"
                                               "inline: 1")
    assert [(path, data["position"]["new_path"], data["position"]["new_line"]) for _, path, data in fake.writes] == [
        ("/discussions", "app/src/main/CartRepository.kt", 88), ("/discussions", "app/src/main/LegacySync.kt", 301)]


async def test_gitlab_approve_only(tmp_path):
    fake = FakeGitLab()
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (), "APPROVE", no_summary=True))
    assert (out.state, out.text) == ("posted", f"Approved !12 at 26c4929c5 without a body: {MR_URL}")
    assert fake.writes == [("POST", "/approve", {"sha": HEAD})]
    [post] = rig.posts()
    assert (post.kind, post.state, post.review_ids, post.urls) == ("approve", "posted", [-ME_ID], [MR_URL])


APPROVE_ONLY = ReplyCommand("post", (), "APPROVE", no_summary=True)
APPROVE_UNKNOWN = ('An approve of !12 at 26c4929c5 may have landed: check the PR, then add "anyway" to your reply to'
                   " approve again. Nothing was done.")


@pytest.mark.parametrize("answer, said", [
    (httpx.Response(502), "GitLab 502"), (httpx.ReadTimeout("slow"), "ReadTimeout")])
async def test_gitlab_unanswered_approval_is_unverified(tmp_path, monkeypatch, answer, said):
    # GitLab did not answer the approve and its reads do not show it (yet): it may have landed.
    fake = FakeGitLab()

    def approve(request):
        fake.writes.append(("POST", "/approve", {}))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(fake, "_approve", approve)
    rig = Rig(tmp_path, fake)
    out = await rig.post(APPROVE_ONLY)
    assert out.state == "unverified" and out.text == (
        f"Posting on !12 ran, but GitLab does not show it as planned (GitLab shows no approval by octo; {said} on the"
        f" approval). Check the PR on GitLab before posting again: {MR_URL}")
    assert [post.state for post in rig.posts()] == ["unverified"]
    again = await rig.post(APPROVE_ONLY)
    assert (again.state, again.text) == ("refused", APPROVE_UNKNOWN)
    assert len(fake.writes) == 1


@pytest.mark.parametrize("cmd, text", [
    (APPROVE_ONLY, f"Approved !12 at 26c4929c5 without a body: {MR_URL}"),
    (ReplyCommand("post", (1,), "APPROVE"), f"Posted on !12 at 26c4929c5 — APPROVE, 2 notes: {urls(1001, 1002)}\n"),
])
async def test_gitlab_unanswered_approval_that_gitlab_shows_is_posted(tmp_path, monkeypatch, cmd, text):
    # GitLab took the approval, then failed to answer: its approvals show it, alone or after the notes.
    fake = FakeGitLab()
    land = fake._approve

    def approve(request):
        land(request)
        return httpx.Response(502)

    monkeypatch.setattr(fake, "_approve", approve)
    rig = Rig(tmp_path, fake)
    out = await rig.post(cmd)
    assert out.state == "posted" and out.text.startswith(text)
    assert [post.state for post in rig.posts()] == ["posted"] and fake.writes[-1][1] == "/approve"


async def test_gitlab_refused_approval_is_failed(tmp_path):
    rig = Rig(tmp_path, FakeGitLab(fail={1}, fail_status=401))
    out = await rig.post(APPROVE_ONLY)
    assert (out.state, out.text) == ("failed", "Not posted on !12: GitLab said GitLab 401.")
    assert [post.state for post in rig.posts()] == ["failed"]
    assert (await rig.post(APPROVE_ONLY)).state == "posted"  # a refused one can be tried again


async def test_gitlab_unanswered_approval_after_the_notes_is_unverified(tmp_path):
    # The notes landed and stay recorded; the approval may still land, so no plain retry of it is offered or taken.
    fake = FakeGitLab(fail={3}, fail_status=502)
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (1,), "APPROVE"))
    assert (out.state, out.text) == ("unverified", (
        f"Partly posted on !12 at 26c4929c5: note 1, 2 of 2 landed ({urls(1001, 1002)}); landed 1;"
        " not landed none — GitLab shows no approval by octo; GitLab 502 on the approval.\n"
        f"Check the PR on GitLab before posting again: {MR_URL}"))
    [post] = rig.posts()
    assert (post.state, post.review_ids) == ("unverified", [1001, 1002])
    assert rig.store.posted_count(SCOPE, N, HEAD) == (1, True)
    assert rig.store.posted_numbers(rig.job, parse_report(REPORT, HEAD)) == {1}
    again = await rig.post(APPROVE_ONLY)
    assert (again.state, again.text) == ("refused", APPROVE_UNKNOWN)
    assert len(fake.writes) == 3
    out = await rig.post(dataclasses.replace(APPROVE_ONLY, anyway=True))
    assert out.state == "posted" and fake.approvers == [{"id": ME_ID, "username": ME}]


async def test_gitlab_second_approve_refused(tmp_path):
    fake = FakeGitLab(approvers=[{"id": ME_ID, "username": ME}])
    rig = Rig(tmp_path, fake)
    for cmd in (ReplyCommand("post", (), "APPROVE", no_summary=True), ReplyCommand("post", (1,), "APPROVE")):
        out = await rig.post(cmd)
        assert (out.state, out.text) == ("refused", "Already approved !12 at 26c4929c5. Nothing was done.")
    assert fake.writes == []


async def test_gitlab_approval_does_not_count_as_reviewed_since(tmp_path):
    # My approval (GitLab gives it no time) is not a review submitted after the report.
    fake = FakeGitLab(approvers=[{"id": ME_ID, "username": ME}])
    rig = Rig(tmp_path, fake)
    out = await rig.post(ReplyCommand("post", (1,), "COMMENT", no_summary=True))
    assert out.state == "posted"


async def test_gitlab_replies_posted_and_resolved(tmp_path):
    discussions = [
        thread("d1", note(11, ME, "Null check?", position=CART, resolvable=True),
               note(12, AUTHOR, "Where?", resolvable=True)),
        thread("d2", note(21, ME, "Rename it?", position=CART, resolvable=True),
               note(22, AUTHOR, "Why?", resolvable=True)),
    ]
    plan = [{"n": 1, "thread_id": "d1", "comment_id": 11, "body": "Fixed.", "resolve": True},
            {"n": 2, "thread_id": "d2", "comment_id": 21, "body": "Thanks, done.", "resolve": False}]
    fake = FakeGitLab(discussions=discussions)
    rig = Rig(tmp_path, fake, kind="recheck", replies=plan)
    with respx.mock(assert_all_called=False) as mock:  # Prepare's threads snapshot, as Prepare reads it
        fake.mount(mock)
        prepared = await GitLabReadiness(reader()).threads(tmp_path, N)
    (rig.job_dir / "threads.prepared.json").write_text(json.dumps(prepared), encoding="utf-8")
    out = await rig.post(ReplyCommand("post_replies", (1, 2)))
    assert (out.state, out.text) == ("posted", (
        f"Posted replies on !12:\n1: replied {MR_URL}#note_1001 · resolved (reply not seen on GitLab: resolved"
        f" threads are not listed)\n2: replied {MR_URL}#note_1002"))
    assert fake.writes == [("POST", "/discussions/d1/notes", {"body": "Fixed."}),
                           ("PUT", "/discussions/d1", {"resolved": "true"}),
                           ("POST", "/discussions/d2/notes", {"body": "Thanks, done."})]
    [post] = rig.posts()
    assert (post.kind, post.state) == ("replies", "posted")


class ReadsDownAfterOne(FakeGitLab):
    """Once `writes` writes landed, the first discussions read answers and every later one is a 502."""

    def __init__(self, *, writes, **kwargs):
        super().__init__(**kwargs)
        self.after, self.reads = writes, 0

    def _discussions(self, request):
        if len(self.writes) >= self.after:
            self.reads += 1
            if self.reads > 1:
                return httpx.Response(502)
        return super()._discussions(request)


async def prepared_rig(tmp_path, fake, plan) -> Rig:
    rig = Rig(tmp_path, fake, kind="recheck", replies=plan)
    with respx.mock(assert_all_called=False) as mock:  # Prepare's threads snapshot, as Prepare reads it
        fake.mount(mock)
        prepared = await GitLabReadiness(reader()).threads(tmp_path, N)
    (rig.job_dir / "threads.prepared.json").write_text(json.dumps(prepared), encoding="utf-8")
    return rig


THREE_THREADS = [thread(f"d{i}", note(10 * i + 1, ME, f"Q{i}?", position=CART, resolvable=True),
                        note(10 * i + 2, AUTHOR, f"A{i}.", resolvable=True)) for i in (1, 2, 3)]
THREE_REPLIES = [{"n": i, "thread_id": f"d{i}", "comment_id": 10 * i + 1, "body": f"Reply {i}.", "resolve": False}
                 for i in (1, 2, 3)]


def resolve(fake: FakeGitLab, disc_id: str) -> None:
    """The discussion resolved on GitLab, with no note."""
    for n in next(d for d in fake.discussions if d["id"] == disc_id)["notes"]:
        if n.get("resolvable"):
            n["resolved"] = True


async def test_gitlab_reply_whose_thread_was_resolved_since_it_was_drafted_is_left_out(tmp_path):
    # The author resolved d2 without a note after the re-check drafted reply 2: it was never posted, so it is not
    # "already posted".
    fake = FakeGitLab(discussions=THREE_THREADS)
    rig = await prepared_rig(tmp_path, fake, THREE_REPLIES)
    resolve(fake, "d2")
    out = await rig.post(ReplyCommand("post_replies", (2,)))
    assert (out.state, out.text) == ("nothing", ("Nothing posted on !12: the threads of 2 were resolved on GitLab"
                                                 " after the replies were drafted."))
    assert fake.writes == [] and rig.posts() == []


async def test_gitlab_reply_resolved_since_drafted_is_left_out_beside_one_that_posts(tmp_path):
    fake = FakeGitLab(discussions=THREE_THREADS)
    rig = await prepared_rig(tmp_path, fake, THREE_REPLIES)
    resolve(fake, "d2")
    out = await rig.post(ReplyCommand("post_replies", (1, 2)))
    assert (out.state, out.text) == ("posted", (
        f"Posted replies on !12:\n1: replied {MR_URL}#note_1001\n"
        "Left out 2: their threads were resolved on GitLab after the replies were drafted."))
    assert fake.writes == [("POST", "/discussions/d1/notes", {"body": "Reply 1."})]


async def test_gitlab_replies_read_failure_keeps_what_landed(tmp_path):
    # Replies 1 and 2 land, GitLab refuses 3; the first check read shows 1 and 2, the next one is a 502: what landed
    # is recorded, never an internal error.
    fake = ReadsDownAfterOne(writes=3, discussions=THREE_THREADS, fail={3}, fail_status=400)
    rig = await prepared_rig(tmp_path, fake, THREE_REPLIES)
    out = await rig.post(ReplyCommand("post_replies", (1, 2, 3)))
    assert out.state == "unverified" and "internal error" not in out.text
    assert "GitLab 502" in out.text
    [post] = rig.posts()
    assert post.state == "unverified" and [item["n"] for item in post.landed] == [1, 2]


async def test_gitlab_reply_gitlab_did_not_answer_may_have_landed(tmp_path):
    # GitLab itself failed on the first reply: it may still land after the check, so it is never "Not posted".
    fake = FakeGitLab(discussions=THREE_THREADS, fail={1}, fail_status=502)
    rig = await prepared_rig(tmp_path, fake, THREE_REPLIES)
    out = await rig.post(ReplyCommand("post_replies", (1, 2, 3)))
    assert (out.state, out.text) == ("unverified", (
        "Posting on !12 ran, but GitLab does not show it as planned (#1: no new reply of yours in thread d1; #2: no"
        " new reply of yours in thread d2; #3: no new reply of yours in thread d3; GitLab 502 on the reply for #1)."
        f" Check the PR on GitLab before posting again: {MR_URL}"))
    [post] = rig.posts()
    assert post.state == "unverified"


async def test_gitlab_partial_replies_with_a_reply_gitlab_did_not_answer(tmp_path):
    # Reply 1 lands, GitLab fails on reply 2 with a 502: unverified, as for a tool that timed out. Its retry reads
    # GitLab's discussions first, so reply 2, landed meanwhile, is not posted twice.
    fake = FakeGitLab(discussions=THREE_THREADS, fail={2}, fail_status=502)
    rig = await prepared_rig(tmp_path, fake, THREE_REPLIES)
    out = await rig.post(ReplyCommand("post_replies", (1, 2, 3)))
    assert (out.state, out.text) == ("unverified", (
        "Partly posted replies on !12 — #2: no new reply of yours in thread d2; #3: no new reply of yours in thread"
        f" d3; GitLab 502 on the reply for #2.\n1: replied {MR_URL}#note_1001\n"
        f"Check the PR on GitLab before posting again: {MR_URL}\n"
        'Reply "post replies 2 3" to post the rest.'))
    [post] = rig.posts()
    assert (post.state, [item["n"] for item in post.landed]) == ("unverified", [1])
    late = note(1099, ME, "Reply 2.", resolvable=True)
    next(d for d in fake.discussions if d["id"] == "d2")["notes"].append(late)
    out = await rig.post(ReplyCommand("post_replies", (2, 3)))
    assert out.state == "posted"
    assert [path for _, path, _ in fake.writes] == ["/discussions/d1/notes", "/discussions/d2/notes",
                                                    "/discussions/d3/notes"]


async def test_gitlab_replies_read_failure_before_the_confirm_run_posts_nothing(tmp_path):
    # The threads read right before the confirm run is a 502: nothing posted, and said so.
    fake = FakeGitLab(discussions=THREE_THREADS)
    rig = await prepared_rig(tmp_path, fake, THREE_REPLIES)
    reads = []

    def discussions(request, real=fake._discussions):
        reads.append(request)
        # The dry run's read answers; the threads read before the confirm run is a 502.
        return real(request) if len(reads) == 1 else httpx.Response(502)

    fake._discussions = discussions
    out = await rig.post(ReplyCommand("post_replies", (1, 2, 3)))
    assert (out.state, out.text) == ("refused", "GitLab could not be read for !12 (reading the discussions failed:"
                                                " GitLab 502): nothing posted.")
    assert fake.writes == [] and rig.posts() == []


async def test_gitlab_post_after_prepare(tmp_path, world, origin):  # noqa: F811 (fixtures)
    """Prepare's files in the job copy, then a post: the poster places the finding by Prepare's anchor map, and
    posting makes its own posting directory (Prepare once put the anchors there, which refused every post)."""
    world.forge.name = "GitLab"
    head = origin.head  # Prepare's PR adds feature.txt: its line 1 is an added line
    report = (f"# Review: PR !12 Feature\n\n**Head SHA:** `{head}`\n**Candidates:** 1 -> 1 confirmed\n"
              "**Suggested event:** COMMENT - one finding\n\n## 🔴 Critical\n\n### [ ] 1. Flag never read\n"
              "**File:** `feature.txt:1`\nNothing reads the flag.\n\n## Summary\nOne finding.\n")
    fake = FakeGitLab(heads=(head,), files={"feature.txt": "@@ -0,0 +1 @@\n+feature\n"})
    rig = Rig(tmp_path / "post", fake, report=report, head=head, anchors=False)
    clone_dir = world.next_job_dir()
    await prepare(world.ctx, world.job, dataclasses.replace(world.paths, job_dir=rig.job_dir), store=world.store,
                  tracker=world.tracker, now=T0.isoformat(), job_clone_dir=clone_dir)
    assert not (rig.job_dir / "posting").exists()
    out = await rig.post(ReplyCommand("post", (1,), "COMMENT"))
    assert (out.state, out.text) == ("posted", (
        f"Posted on !12 at {head[:9]} — COMMENT, 2 notes: {urls(1001, 1002)}\ninline: 1"))
    assert fake.writes[1][2]["position"]["new_path"] == "feature.txt"
    assert fake.writes[1][2]["position"]["new_line"] == 1


# GitLab runs a quick action from any line of a note that starts with one: each is refused before any write.

async def test_gitlab_item_with_a_quick_action_refused_before_any_write(tmp_path):
    fake = FakeGitLab()
    rig = Rig(tmp_path, fake, report=REPORT.replace(NPE_BODY, NPE_BODY + "/approve\n"))
    out = await rig.post(ReplyCommand("post", (1,), "COMMENT"))
    assert (out.state, out.text) == (
        "refused", '#1: its text has a GitLab quick action (/approve): nothing posted. Fix it with "edit 1: …".')
    assert fake.writes == [] and set(rig.methods) == {"GET"} and rig.posts() == []


async def test_gitlab_item_linking_another_issue_refused_before_any_write(tmp_path):
    # A full URL to another issue is a reference: GitLab would note "mentioned in" there. One to this MR is not.
    issue = "https://gitlab.example.com/team/example-repo/-/issues/5"
    fake = FakeGitLab()
    rig = Rig(tmp_path, fake, report=REPORT.replace(NPE_BODY, NPE_BODY + f"As in {issue}.\n"))
    out = await rig.post(ReplyCommand("post", (1,), "COMMENT"))
    assert (out.state, out.text) == (
        "refused", f'#1: its text has a GitLab reference ({issue}): nothing posted. Fix it with "edit 1: …".')
    assert fake.writes == [] and rig.posts() == []
    rig = Rig(tmp_path / "own", FakeGitLab(), report=REPORT.replace(NPE_BODY, NPE_BODY + f"See {MR_URL}#note_5.\n"))
    assert (await rig.post(ReplyCommand("post", (1,), "COMMENT"))).state == "posted"


async def test_gitlab_reply_linking_another_mr_refused_before_any_write(tmp_path):
    other = "https://gitlab.example.com/team/example-repo/-/merge_requests/13"
    discussions = [thread("d1", note(11, ME, "Null check?", position=CART, resolvable=True),
                          note(12, AUTHOR, "Where?", resolvable=True))]
    plan = [{"n": 1, "thread_id": "d1", "comment_id": 11, "body": f"Done in {other}.", "resolve": False}]
    fake = FakeGitLab(discussions=discussions)
    rig = await prepared_rig(tmp_path, fake, plan)
    out = await rig.post(ReplyCommand("post_replies", (1,)))
    assert out.state == "refused" and f"has a GitLab reference ({other})" in out.text
    assert fake.writes == [] and rig.posts() == []


async def test_gitlab_summary_with_a_quick_action_refused_before_any_write(tmp_path):
    fake = FakeGitLab()
    summary = "Two real problems in the sync path.\n"
    rig = Rig(tmp_path, fake, report=REPORT.replace(summary, summary + "/merge\n"))
    out = await rig.post(ReplyCommand("post", (1,), "COMMENT"))
    assert (out.state, out.text) == (
        "refused", "Not posted on !12: the review body has a GitLab quick action (/merge).")
    assert fake.writes == [] and set(rig.methods) == {"GET"} and rig.posts() == []


async def test_gitlab_reply_with_a_quick_action_refused_before_any_write(tmp_path):
    discussions = [thread("d1", note(11, ME, "Null check?", position=CART, resolvable=True),
                          note(12, AUTHOR, "Where?", resolvable=True))]
    plan = [{"n": 1, "thread_id": "d1", "comment_id": 11, "body": "Fixed.\n/close", "resolve": False}]
    fake = FakeGitLab(discussions=discussions)
    rig = Rig(tmp_path, fake, kind="recheck", replies=plan)
    with respx.mock(assert_all_called=False) as mock:  # Prepare's threads snapshot, as Prepare reads it
        fake.mount(mock)
        prepared = await GitLabReadiness(reader()).threads(tmp_path, N)
    (rig.job_dir / "threads.prepared.json").write_text(json.dumps(prepared), encoding="utf-8")
    out = await rig.post(ReplyCommand("post_replies", (1,)))
    assert (out.state, out.text) == (
        "refused", "#1: its text has a GitLab quick action (/close): nothing posted. A re-check reply cannot be"
                   " edited here: answer that thread on GitLab yourself.")
    assert fake.writes == [] and set(rig.methods) == {"GET"} and rig.posts() == []
