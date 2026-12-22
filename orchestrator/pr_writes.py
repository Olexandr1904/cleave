"""The tracker writes once a ticket's PR stands, and the PR's title."""

from __future__ import annotations

import logging

from config.schemas import RepoConfig
from integrations.base.tracker import TrackerInterface

logger = logging.getLogger(__name__)

TITLE_LIMIT = 255                     # characters of the PR title: GitLab takes 255, GitHub 256


# How each comment Cleave posts on a ticket once the ticket's PR stands begins: tracker_writes_for_pr's, below, and
# the staged flow's at finalize (orchestrator/pipeline/actions/finalize.py). The label scan leaves a ticket that has
# one (orchestrator/skillflow/intake.py).
PR_COMMENTS = ("PR opened: ", "Pipeline complete. PR ready for merge: ")


async def tracker_writes_for_pr(
    tracker: TrackerInterface,
    repo_config: RepoConfig,
    ticket_id: str,
    pr_url: str,
    *,
    note: str | None = None,
) -> list[str]:
    """Move the ticket to In Review, then comment "PR opened: <url>" (provider-aware). With `note`, the ticket is
    not moved and the comment goes on with a blank line and the note.

    Returns one English line per write that failed, [] when all landed. A line names the
    exception class only: the exception text may carry the tracker's response.
    """
    failed: list[str] = []
    # A note comes with a PR that may not do what the ticket asks (a published skill stop): its status is the
    # operator's to set.
    if note is None:
        provider = repo_config.tracker.provider
        if provider == "jira":
            in_review_status = repo_config.tracker.jira.statuses.in_review
        else:  # trello and any future provider keyed on schema names
            in_review_status = "in_review"
        try:
            await tracker.transition_ticket(ticket_id, in_review_status)
        except Exception as e:
            logger.warning("Failed to transition %s to in_review: %s", ticket_id, e)
            failed.append(f"move to {in_review_status} failed: {type(e).__name__}")

    try:
        await tracker.add_comment(
            ticket_id,
            f"PR opened: {pr_url}\n\n{note}" if note else f"PR opened: {pr_url}",
        )
    except Exception as e:
        logger.warning("Failed to add PR comment to %s: %s", ticket_id, e)
        failed.append(f"\"PR opened\" comment failed: {type(e).__name__}")
    return failed


def pr_title(ticket_id: str, summary: str) -> str:
    """`<ticket>: <summary>`, the summary cut so the title fits both forges' limits."""
    title = f"{ticket_id}: {summary}"
    if len(title) > TITLE_LIMIT:
        room = TITLE_LIMIT - len(f"{ticket_id}: …")
        title = f"{ticket_id}: {summary[:room]}…"
    return title
