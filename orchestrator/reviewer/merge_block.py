"""What blocks a PR's merge, in Cleave's words (the forge's own text is never shown), and when Re-run CI applies: on
GitHub a merge GitHub blocks while no check ran on the PR's head, as after a stacked PR's base merged and GitHub
retargeted it (a base change starts no workflow); on GitLab an MR whose head pipeline failed or is missing."""
from __future__ import annotations

import unicodedata
from collections.abc import Iterable

from orchestrator.reviewer.forge_words import GITLAB, forge_name, pr_ref
from orchestrator.reviewer.models import Check, MergeState

GENERIC = "{forge} refused the merge ({forge} 405): checks, reviews or conflicts block it."  # str.format template
_NAME_CHARS = 40
_BASE_CHARS = 60
_NAMED = 5
REVIEW_BLOCKS = ("REVIEW_REQUIRED", "CHANGES_REQUESTED")  # a merge blocked on a review: no commit starts what it needs
_NEEDS_PIPELINE = "ci_must_pass"  # a GitLab MR that merges only once a pipeline of its head passed
_PIPELINE_FAILED = ("failed", "canceled")  # a GitLab pipeline's own status: Re-run CI applies to it
# What blocks a GitLab MR, by its detailed_merge_status, where neither its review nor its checks say it.
_GITLAB_BLOCKS = {
    "discussions_not_resolved": "{ref} has unresolved threads.",
    "blocked_status": "{ref} depends on a PR that is not merged yet.",
}


def _clean(text: str, limit: int) -> str:
    """GitHub's text on one line: control and format characters dropped, whitespace runs one space, cut to `limit`."""
    kept = "".join(" " if ch.isspace() else ch for ch in text
                   if ch.isspace() or not unicodedata.category(ch).startswith("C"))
    kept = " ".join(kept.split())
    return kept if len(kept) <= limit else kept[:limit - 1] + "…"


def _names(checks: list[Check]) -> str:
    named = ", ".join(f"{_clean(c.name, _NAME_CHARS)} ({c.word})" for c in checks[:_NAMED])
    more = len(checks) - _NAMED
    return f"{named} and {more} more" if more > 0 else named


def refusal_text(state: MergeState | None, number: int, *, rerun: bool | None = None) -> str:
    """Why the forge refused the merge (405), from the PR's merge state; the generic text without one. With no check
    on the head it points to Re-run CI where the card offers it (`rerun`; by default no_checks), else to a push (on
    GitLab, to a pipeline started there)."""
    forge, ref = forge_name(), pr_ref(number)
    if state is None:
        return GENERIC.format(forge=forge)
    if rerun is None:
        rerun = no_checks(state, state.head_sha)
    base, sha = _clean(state.base, _BASE_CHARS), state.head_sha[:9]
    refused = f"{forge} refused the merge: "
    if state.status == "DIRTY":
        return f"{refused}{ref} has conflicts with {base}."
    if state.status == "BEHIND":
        return f"{refused}{ref} is behind {base}: update its branch."
    if state.status == "DRAFT":
        return f"{refused}{ref} is a draft."
    if state.review == "CHANGES_REQUESTED":
        return f"{refused}changes were requested on {ref}."
    if state.review == "REVIEW_REQUIRED":
        return f"{refused}{ref} needs an approving review."
    if state.detail in _GITLAB_BLOCKS:
        return refused + _GITLAB_BLOCKS[state.detail].format(ref=ref)
    checks = state.checks or ()  # GitLab: no pipeline on the head, which it does not wait for
    failed = [c for c in checks if c.state == "failed"]
    needs = forge == GITLAB and state.detail == _NEEDS_PIPELINE
    # GitLab waits for the head's pipeline, which failed, and no job GitLab lists did or still runs.
    unlisted = needs and state.pipeline in _PIPELINE_FAILED and not failed and not runs_again(checks)
    if not state.checks and needs and not unlisted:
        how = "Re-run CI on its card starts one." if rerun else f"start one on {forge}."
        return f"{refused}no pipeline ran on {sha}, and {base} needs one to pass: {how}"
    if not state.checks and forge != GITLAB:
        how = "Re-run CI on its card starts them." if rerun else "push a commit to start them."
        return f"{refused}no checks ran on {sha}, and {base} waits for them (a base that changed starts none): {how}"
    if failed:
        return f"{refused}checks failed on {sha}: {_names(failed)}."
    pending = [c for c in checks if c.state == "pending"]
    if pending and not unlisted:
        return f"{refused}checks still run on {sha}: {_names(pending)}. Merge once they pass."
    if state.status == "UNKNOWN":
        return f"{refused}{forge} is still working out whether {ref} can merge: try again in a minute."
    if unlisted:
        how = "Re-run CI on its card starts a new one." if rerun else f"see {ref} on {forge}."
        return (f"{refused}the pipeline of {sha} failed or was canceled, though no job {forge} lists did"
                f" (a trigger job, which it does not list, may have): {how}")
    return f"{refused}a rule of {base} blocks it, though no check on {sha} runs or failed: see {ref} on {forge}."


def no_checks(state: MergeState, head: str) -> bool:
    """Re-run CI applies: GitHub blocks the merge, no check ran on `head` (still the PR's head), no review blocks it
    (an empty commit starts nothing a review needs) and its branch is in the PR's own repo (Cleave cannot push to a
    fork's). A merge nothing blocks (a PR into a branch no workflow runs for) and one GitHub still computes (UNKNOWN)
    do not."""
    return (state.status == "BLOCKED" and not state.checks and state.head_sha == head and not state.cross_repo
            and state.review not in REVIEW_BLOCKS)


def runs_again(checks: Iterable[Check]) -> bool:
    """Whether a listed job of a GitLab pipeline waits or runs: the pipeline runs (again), whatever its status still
    says. A manual job waits for a person, also in a pipeline that failed."""
    return any(c.state == "pending" and c.word != "manual" for c in checks)


def pipeline_to_rerun(state: MergeState, head: str) -> bool:
    """Re-run CI applies on GitLab: the MR's head (still `head`) has a pipeline with a failed job (GitLab retries
    it), one that failed or was canceled though no job GitLab lists did (one it does not list, such as a
    trigger job, did), or none (or one with no job) while GitLab merges it only once one passed, as the readiness's
    fix_checks reads it; and its branch is in the MR's own project. Not while a listed job waits or runs."""
    if runs_again(state.checks or ()):
        return False
    failed = (any(c.state == "failed" for c in state.checks or ())
              or state.pipeline in _PIPELINE_FAILED
              or (not state.checks and state.detail == _NEEDS_PIPELINE))
    return failed and state.head_sha == head and not state.cross_repo


def rerun_message(ticket_key: str, head: str) -> str:
    """The empty commit's message: the ticket key first, as the PR's other commits have it."""
    words = f"re-run CI (no checks ran on {head[:9]})"
    return f"{ticket_key}: {words}" if ticket_key else words[0].upper() + words[1:]
