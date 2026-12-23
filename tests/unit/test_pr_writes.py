"""Tests for orchestrator.pr_writes: the tracker writes once a ticket's PR stands, and the PR's title."""
from __future__ import annotations

import pytest

from config.schemas import GitHubConfig, RepoConfig, RepoInfo, VCSConfig
from orchestrator.pr_writes import pr_title, tracker_writes_for_pr


class FakeTracker:
    def __init__(self, fail=frozenset()):
        self.fail = fail
        self.calls: list[tuple[str, str, str]] = []

    async def transition_ticket(self, ticket_id, status):
        if "transition" in self.fail:
            raise RuntimeError("tracker said no")
        self.calls.append(("transition", ticket_id, status))

    async def add_comment(self, ticket_id, text):
        if "comment" in self.fail:
            raise RuntimeError("tracker said no")
        self.calls.append(("comment", ticket_id, text))


@pytest.fixture
def tracker():
    return FakeTracker()


@pytest.fixture
def repo_cfg():
    return RepoConfig(repo=RepoInfo(id="app"), vcs=VCSConfig(github=GitHubConfig(default_branch="develop")))


async def test_tracker_writes_report_each_failure(repo_cfg):
    tracker = FakeTracker(fail={"transition"})
    assert await tracker_writes_for_pr(tracker, repo_cfg, "ACME-1", "u") == ["move to In Review failed: RuntimeError"]
    assert tracker.calls == [("comment", "ACME-1", "PR opened: u")]


async def test_tracker_writes_report_a_failed_comment(repo_cfg):
    tracker = FakeTracker(fail={"comment"})
    assert await tracker_writes_for_pr(tracker, repo_cfg, "ACME-1", "u") == ['"PR opened" comment failed: RuntimeError']
    assert tracker.calls == [("transition", "ACME-1", "In Review")]


async def test_tracker_writes_report_both_failures_in_order(repo_cfg):
    tracker = FakeTracker(fail={"transition", "comment"})
    assert await tracker_writes_for_pr(tracker, repo_cfg, "ACME-1", "u") == [
        "move to In Review failed: RuntimeError", '"PR opened" comment failed: RuntimeError']
    assert tracker.calls == []


async def test_tracker_writes_report_nothing_when_both_land(repo_cfg, tracker):
    assert await tracker_writes_for_pr(tracker, repo_cfg, "ACME-1", "u") == []
    assert tracker.calls == [("transition", "ACME-1", "In Review"), ("comment", "ACME-1", "PR opened: u")]


async def test_a_note_leaves_the_status_and_follows_the_comment(repo_cfg, tracker):
    # A run published from the skill's stop: its PR may not do what the ticket asks.
    assert await tracker_writes_for_pr(tracker, repo_cfg, "ACME-1", "u", note="Adds a measurement.") == []
    assert tracker.calls == [("comment", "ACME-1", "PR opened: u\n\nAdds a measurement.")]


async def test_a_failed_comment_with_a_note_is_reported_and_nothing_is_moved(repo_cfg):
    tracker = FakeTracker(fail={"comment"})
    assert await tracker_writes_for_pr(tracker, repo_cfg, "ACME-1", "u", note="Adds a measurement.") == [
        '"PR opened" comment failed: RuntimeError']
    assert tracker.calls == []


def test_a_title_fits_both_forges():
    # GitLab takes 255 characters, GitHub 256; a title with no mark is the standalone skill flow's.
    assert len(pr_title("ACME-1", "x" * 400)) == 255 and pr_title("ACME-1", "Login crashes") == "ACME-1: Login crashes"
