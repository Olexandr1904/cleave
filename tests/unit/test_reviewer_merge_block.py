from __future__ import annotations

import dataclasses

import pytest

from orchestrator.reviewer.forge_words import forge_texts
from orchestrator.reviewer.merge_block import GENERIC, no_checks, pipeline_to_rerun, refusal_text, rerun_message
from orchestrator.reviewer.models import Check, MergeState

A = "a" * 40
STATE = MergeState(status="BLOCKED", base="develop", head_ref="feature/x", head_sha=A, cross_repo=False,
                   review="APPROVED", checks=(Check("lint", "passed", "success"),))


def state(**changes):
    return dataclasses.replace(STATE, **changes)


@pytest.mark.parametrize("changes, text", [
    ({"status": "DIRTY"}, "GitHub refused the merge: #7 has conflicts with develop."),
    ({"status": "BEHIND"}, "GitHub refused the merge: #7 is behind develop: update its branch."),
    ({"status": "DRAFT"}, "GitHub refused the merge: #7 is a draft."),
    ({"checks": None}, "GitHub refused the merge: no checks ran on aaaaaaaaa, and develop waits for them (a base "
                       "that changed starts none): Re-run CI on its card starts them."),
    ({"checks": ()}, "GitHub refused the merge: no checks ran on aaaaaaaaa, and develop waits for them (a base "
                     "that changed starts none): Re-run CI on its card starts them."),
    # A missing review is what to fix first: an empty commit would start nothing it needs.
    ({"checks": None, "review": "REVIEW_REQUIRED"}, "GitHub refused the merge: #7 needs an approving review."),
    ({"checks": (Check("build", "pending", "queued"), Check("scan", "pending", "in progress"),
                 Check("lint", "passed", "success"))},
     "GitHub refused the merge: checks still run on aaaaaaaaa: build (queued), scan (in progress). "
     "Merge once they pass."),
    # A failed check outweighs a running one: the merge will not pass when they end.
    ({"checks": (Check("build", "pending", "queued"), Check("tests", "failed", "failure"),
                 Check("e2e", "failed", "cancelled"))},
     "GitHub refused the merge: checks failed on aaaaaaaaa: tests (failure), e2e (cancelled)."),
    ({"review": "CHANGES_REQUESTED"}, "GitHub refused the merge: changes were requested on #7."),
    ({"review": "REVIEW_REQUIRED"}, "GitHub refused the merge: #7 needs an approving review."),
    ({"status": "UNKNOWN"}, "GitHub refused the merge: GitHub is still working out whether #7 can merge: "
                            "try again in a minute."),
    ({}, "GitHub refused the merge: a rule of develop blocks it, though no check on aaaaaaaaa runs or failed: "
         "see #7 on GitHub."),
])
def test_refusal_text_says_what_blocks_the_merge(changes, text):
    assert refusal_text(state(**changes), 7) == text


def test_the_no_checks_text_names_re_run_ci_only_where_the_card_offers_it():
    blocked = state(checks=None)
    tail = "no checks ran on aaaaaaaaa, and develop waits for them (a base that changed starts none): "
    assert refusal_text(blocked, 7, rerun=False) == f"GitHub refused the merge: {tail}push a commit to start them."
    assert refusal_text(blocked, 7) == f"GitHub refused the merge: {tail}Re-run CI on its card starts them."


def test_refusal_text_without_a_state_is_the_generic_text():
    assert refusal_text(None, 7) == GENERIC.format(forge="GitHub") == (
        "GitHub refused the merge (GitHub 405): checks, reviews or conflicts block it.")


def test_check_names_are_cleaned_cut_and_counted():
    checks = (Check("bad\x1b[31m\nname‮", "pending", "queued"), Check("x" * 300, "pending", "queued"),
              *(Check(f"c{i}", "pending", "queued") for i in range(5)))
    text = refusal_text(state(checks=checks), 7)
    assert text == ("GitHub refused the merge: checks still run on aaaaaaaaa: bad[31m name (queued), "
                    f"{'x' * 39}… (queued), c0 (queued), c1 (queued), c2 (queued) and 2 more. Merge once they pass.")


def test_a_base_name_is_cleaned_too():
    assert refusal_text(state(status="DIRTY", base="dev\x07elop"), 7) == (
        "GitHub refused the merge: #7 has conflicts with develop.")


@pytest.mark.parametrize("changes, expected", [
    ({"checks": None}, True),
    ({"checks": ()}, True),
    ({}, False),  # a check ran
    ({"checks": None, "status": "CLEAN"}, False),  # nothing blocks it: a PR into a branch no workflow runs for
    ({"checks": None, "status": "UNKNOWN"}, False),  # GitHub still computes: the next poll tells
    ({"checks": None, "head_sha": "b" * 40}, False),  # another head than the board's
    ({"checks": None, "cross_repo": True}, False),  # a fork's branch: Cleave cannot push to it
    ({"checks": None, "review": "REVIEW_REQUIRED"}, False),  # a review blocks it: an empty commit starts nothing
    ({"checks": None, "review": "CHANGES_REQUESTED"}, False),
])
def test_no_checks(changes, expected):
    assert no_checks(state(**changes), A) is expected


def test_rerun_message():
    assert rerun_message("ABC-12", A) == "ABC-12: re-run CI (no checks ran on aaaaaaaaa)"
    assert rerun_message("", A) == "Re-run CI (no checks ran on aaaaaaaaa)"


# GitLab: the MR's detailed_merge_status (detail) says what blocks it when the other fields do not.
@pytest.mark.parametrize("changes, text", [
    ({"detail": "discussions_not_resolved"}, "GitLab refused the merge: !7 has unresolved threads."),
    ({"detail": "blocked_status"}, "GitLab refused the merge: !7 depends on a PR that is not merged yet."),
    ({"detail": "not_approved", "review": "REVIEW_REQUIRED"},
     "GitLab refused the merge: !7 needs an approving review."),
    ({"detail": "ci_must_pass", "checks": None},
     "GitLab refused the merge: no pipeline ran on aaaaaaaaa, and develop needs one to pass: Re-run CI on its card "
     "starts one."),
    ({"detail": "ci_must_pass", "checks": (Check("test", "failed", "failed"),)},
     "GitLab refused the merge: checks failed on aaaaaaaaa: test (failed)."),
    ({"detail": "ci_still_running", "checks": (Check("test", "pending", "running"),)},
     "GitLab refused the merge: checks still run on aaaaaaaaa: test (running). Merge once they pass."),
    ({"detail": "jira_association_missing"},
     "GitLab refused the merge: a rule of develop blocks it, though no check on aaaaaaaaa runs or failed: see !7 "
     "on GitLab."),
    # No pipeline on the head while GitLab does not wait for one: the text blames no pipeline, offers no Re-run CI.
    ({"detail": "checking", "status": "UNKNOWN", "checks": None},
     "GitLab refused the merge: GitLab is still working out whether !7 can merge: try again in a minute."),
    ({"detail": "jira_association_missing", "checks": None},
     "GitLab refused the merge: a rule of develop blocks it, though no check on aaaaaaaaa runs or failed: see !7 "
     "on GitLab."),
])
def test_gitlab_refusal_text_says_what_blocks_the_merge(changes, text):
    with forge_texts("GitLab"):
        assert refusal_text(state(**changes), 7) == text


_UNLISTED = ("GitLab refused the merge: the pipeline of aaaaaaaaa failed or was canceled, though no job GitLab lists"
             " did (a trigger job, which it does not list, may have): ")


@pytest.mark.parametrize("changes", [
    {"detail": "ci_must_pass"},
    {"detail": "ci_must_pass", "checks": ()},  # it ran: not "no pipeline ran"
    {"detail": "ci_must_pass", "checks": (Check("deploy", "pending", "manual"),)},  # no job still runs
    {"detail": "ci_must_pass", "pipeline": "canceled"},
])
def test_gitlab_refusal_text_says_the_pipeline_failed_in_a_job_not_listed(changes):
    refused = state(**{"pipeline": "failed", **changes})
    with forge_texts("GitLab"):
        assert refusal_text(refused, 7, rerun=True) == _UNLISTED + "Re-run CI on its card starts a new one."
        assert refusal_text(refused, 7, rerun=False) == _UNLISTED + "see !7 on GitLab."


def test_gitlab_refusal_text_leaves_the_failed_pipeline_out_where_gitlab_names_another_reason():
    with forge_texts("GitLab"):
        assert refusal_text(state(checks=(), detail="requested_changes", pipeline="failed"), 7, rerun=True) == (
            "GitLab refused the merge: a rule of develop blocks it, though no check on aaaaaaaaa runs or failed: see !7"
            " on GitLab.")


@pytest.mark.parametrize("checks, text", [
    ((Check("test", "failed", "failed"),), "checks failed on aaaaaaaaa: test (failed)."),
    ((Check("test", "pending", "running"),), "checks still run on aaaaaaaaa: test (running). Merge once they pass."),
])
def test_gitlab_refusal_text_names_a_listed_job_first(checks, text):
    with forge_texts("GitLab"):
        assert refusal_text(state(checks=checks, pipeline="failed"), 7) == f"GitLab refused the merge: {text}"


def test_the_gitlab_no_pipeline_text_names_re_run_ci_only_where_the_card_offers_it():
    with forge_texts("GitLab"):
        assert refusal_text(state(checks=None, detail="ci_must_pass"), 7, rerun=False) == (
            "GitLab refused the merge: no pipeline ran on aaaaaaaaa, and develop needs one to pass: start one on "
            "GitLab.")


@pytest.mark.parametrize("changes, expected", [
    ({"checks": (Check("test", "failed", "failed"), Check("lint", "passed", "success"))}, True),
    ({"checks": (Check("test", "failed", "canceled"), Check("deploy", "pending", "manual"))}, True),
    ({"checks": None, "detail": "ci_must_pass"}, True),  # no pipeline on the head, and GitLab waits for one
    ({"checks": (), "detail": "ci_must_pass"}, True),  # a pipeline with no job: it failed to start
    ({"checks": None}, False),  # GitLab waits for no pipeline: nothing to start
    ({"checks": None, "detail": "checking"}, False),
    ({}, False),  # it passed
    ({"checks": (Check("test", "pending", "running"),)}, False),
    # The pipeline failed by a job GitLab does not list (a trigger job): every listed one passed.
    ({"checks": (Check("lint", "passed", "success"),), "pipeline": "failed"}, True),
    ({"checks": (Check("lint", "passed", "success"),), "pipeline": "canceled"}, True),
    ({"checks": (Check("lint", "passed", "success"),), "pipeline": "success"}, False),
    ({"checks": (Check("lint", "passed", "success"),), "pipeline": "running"}, False),
    ({"checks": (Check("lint", "passed", "success"),), "pipeline": "failed", "head_sha": "b" * 40}, False),
    ({"checks": (Check("lint", "passed", "success"),), "pipeline": "failed", "cross_repo": True}, False),
    ({"checks": (), "pipeline": "failed"}, True),  # a pipeline of trigger jobs alone: none is listed
    ({"checks": (), "pipeline": "canceled"}, True),
    ({"checks": ()}, False),  # no status: only while GitLab waits for a pipeline
    # A listed job waits or runs: the pipeline runs again, its failed status is an old one.
    *[({"checks": (Check("test", "pending", word), Check("lint", *other)), "pipeline": "failed"}, False)
      for word in ("created", "pending", "running", "waiting for resource")
      for other in (("passed", "success"), ("failed", "failed"))],
    ({"checks": (Check("deploy", "pending", "manual"),), "pipeline": "failed"}, True),
    ({"checks": None, "detail": "ci_must_pass", "head_sha": "b" * 40}, False),  # another head than the board's
    ({"checks": None, "detail": "ci_must_pass", "cross_repo": True}, False),  # a fork's MR
])
def test_pipeline_to_rerun(changes, expected):
    assert pipeline_to_rerun(state(**changes), A) is expected
