"""The skill flow's Telegram messages: Cleave's lines in the current Telegram language around the skill's own text,
which is marked as a model's text and so goes out translated into that language (orchestrator/tg_i18n.py). The
status line, the outcome, the reason and the paths are relayed unchanged.

The first line says what happened and whether the operator must act now: a long message goes out in parts, and only
the last carries the closing line and the buttons. The closing line offers only what a reply or tap can do in the
run's state, or, where nothing can, says what Cleave does next and which message comes next."""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from integrations.base.notifier import Button
from orchestrator.quality_gates import GateResult
from orchestrator.skillflow.models import SkillRun
from orchestrator.skillflow.planreview import Answer
from orchestrator.skillflow.status import is_stop_outcome, split_status_line
from orchestrator.tg_i18n import N_, count, model_text, tr

# Characters of the skill's text a message relays: a long report would otherwise take many Telegram parts, and the
# session's own files are in the notes directory.
RELAY_LIMIT = 9000
_CUT = N_("… (cut: see the notes directory for the session's files)")
# The review block is one line a finding: the reader's whole answer is in the report file the block names.
TITLE_LIMIT = 200       # characters of a finding's title in a message
ANSWER_LIMIT = 300      # characters of the author's answer line in a message
WROTE_CODE = "the session wrote code before the plan was approved"     # a stop reason: plain English
_WITH_CHANGE = "the skill stopped with a change in the worktree"     # a stop reason, before its condition
_CONDITION_LIMIT = 200  # characters of the skill's stop condition in that reason: the card and /status show it
READER_FAILED = N_("the reader's session failed")
READER_UNREADABLE = N_("the reader's answer could not be read")
READER_NOT_KEPT = N_("the reader's answer could not be saved")
# The leading "stopped" as the status reader finds it, with the markup and the colon around it.
_STOPPED = re.compile(r"^[\W_]*stopped(?![^\W_])[\s`*_~\])]*:?[\s`*_~]*", re.IGNORECASE)


def header(run: SkillRun) -> str:
    return tr("{ticket} · skill run ({skill})", ticket=run.ticket_id, skill=run.skill)


def relay(text: str, key: str) -> str:
    """The skill's text, cut to RELAY_LIMIT, marked to be translated where the message is sent. Its leading status
    line for `key` is not marked: it goes out as the skill wrote it."""
    status, rest = split_status_line(text[:RELAY_LIMIT], key)
    # The line breaks after the status line stay outside the mark: a translation may come back without them.
    body = rest.lstrip()
    relayed = f"{status}{rest[:len(rest) - len(body)]}{model_text(body)}"
    return relayed if len(text) <= RELAY_LIMIT else f"{relayed}\n{tr(_CUT)}"


def repo_tag(repo_id: str) -> str:
    """A Move button's name for its repo: Telegram's 64 bytes of data hold no repo id safely, and an index into the
    targets would name another repo once the targets change."""
    return hashlib.sha1(repo_id.encode()).hexdigest()[:8]


# Move buttons: two a row (Telegram squeezes a long row's labels unreadably), and the first targets' only.
MOVES_PER_ROW, MOVES_LIMIT = 2, 6


def run_buttons(run: SkillRun, offers: Sequence[str], targets: Sequence[str]) -> list[Button]:
    """The buttons of the run's message for what it `offers` (SkillActions.offers): Approve and Drop, Back to
    Unsorted on a row of its own, and a Move a repo of the first MOVES_LIMIT `targets` (named by repo_tag), two a row,
    on the rows after. Targets whose tags collide get no button: a tap could not tell them apart."""
    buttons = []
    if "approve" in offers:
        buttons.append(Button(tr("Approve"), f"sk_ok:{run.id}"))
    if "drop" in offers:
        buttons.append(Button(tr("Drop"), f"sk_drop:{run.id}"))
    if "unsort" in offers:
        buttons.append(Button(tr("Back to Unsorted"), f"sk_un:{run.id}", row=1))
    if "move" in offers:
        tags = Counter(repo_tag(repo) for repo in targets)
        targets = [repo for repo in targets if tags[repo_tag(repo)] == 1]
        buttons.extend(Button(tr("Move → {repo}", repo=repo), f"sk_mv:{run.id}:{repo_tag(repo)}",
                              row=2 + n // MOVES_PER_ROW)
                       for n, repo in enumerate(targets[:MOVES_LIMIT]))
    return buttons


def review_findings(titles: list[str], answers: dict[int, Answer], report: Path) -> str:
    """The reader's findings, each with the author's answer to it (`answers` by finding number); `report` holds the
    reader's whole answer."""
    lines = [tr("Plan review: {findings} (full text: {path})", findings=count(len(titles), "finding"), path=report)]
    for n, title in enumerate(titles, 1):
        title = model_text(_cut(title, TITLE_LIMIT))
        answer = answers.get(n)
        if answer is None:
            lines.append(tr("{n}. {title} → no answer from the session", n=n, title=title))
            continue
        words = model_text(_cut(answer.text, ANSWER_LIMIT))
        if answer.verdict == "fixed":
            lines.append(tr("{n}. {title} → fixed: {answer}", n=n, title=title, answer=words) if words
                         else tr("{n}. {title} → fixed", n=n, title=title))
        else:
            lines.append(tr("{n}. {title} → rejected: {answer}", n=n, title=title, answer=words) if words
                         else tr("{n}. {title} → rejected", n=n, title=title))
    return "\n".join(lines)


def review_held_stop() -> str:
    """The findings block's last line when the session's answer does not end as its stop before code: the stop it
    sent before the review follows the answer."""
    return tr("The session's answer below does not end as its stop before code; the stop it sent before the review"
              " follows it.")


def review_passed() -> str:
    return tr("Plan review: no findings.")


def review_not_made(reason: str, report: Path | None = None) -> str:
    """`reason`: READER_FAILED, READER_UNREADABLE or READER_NOT_KEPT. `report`: the file that keeps the reader's
    answer that could not be read."""
    if report is not None:
        return tr("Plan review: not made — {reason} (the answer: {path}). This plan was not checked by a reader.",
                  reason=tr(reason), path=report)
    return tr("Plan review: not made — {reason}. This plan was not checked by a reader.", reason=tr(reason))


def review_already() -> str:
    return tr("Plan review: this plan was already reviewed.")


def review_none() -> str:
    return tr("Plan review: none — this message is not the skill's stop before code.")


def waiting_message(run: SkillRun, text: str, notes: Path, review: str = "") -> str:
    """`review`: a block from one of the review_* functions; empty, the message has none."""
    return _relaying(run, tr("{header} — waiting for your answer: reply or tap below", header=header(run)), text,
                     notes, tr("Reply to answer, or tap Approve to say ok; Drop ends the run."), review)


def stop_condition(outcome: str) -> str:
    """The condition of the skill's stop: its outcome, "stopped: <condition>", without the leading "stopped"."""
    return _STOPPED.sub("", outcome, count=1).strip()


def stopped_with_change(condition: str) -> str:
    """The stop reason of the skill's stop with a change in the worktree: plain English, with its condition."""
    return f"{_WITH_CHANGE}: {_cut(condition, _CONDITION_LIMIT)}" if condition else _WITH_CHANGE


def stop_message(run: SkillRun, text: str, notes: Path, review: str = "") -> str:
    """The skill's own stop: its outcome, "stopped: <condition>", gives the condition. Approve says ok to it, as to a
    question (prompts.resume_prompt)."""
    return _relaying(run, _stopped(run, stop_condition(run.outcome)), text, notes,
                     tr("Reply to answer, or tap Approve to say ok; Drop ends the run."), review)


def wrote_code_message(run: SkillRun, text: str, notes: Path, review: str) -> str:
    """A stop that holds a change in the worktree, which run.reason names: the session wrote code at its stop before
    code (WROTE_CODE), or the skill stopped with a change (stopped_with_change). Approve publishes the change."""
    return _relaying(run, _stopped(run, run.reason), text, notes,
                     tr("Approve publishes the change as it is; a reply goes to the session; Drop ends the run."),
                     review)


def cleave_stop_message(run: SkillRun, detail: str = "") -> str:
    """Cleave stopped the run; run.reason says why and `detail` (a gate's output, say) shows it."""
    first = _stopped(run, run.reason)
    if run.phase == "review":
        # Until the operator's message for the held stop, the author's session gets nothing but the reader's findings.
        closing = tr("Approve or a reply continues the plan review (a reply is not passed to the session); Drop ends"
                     " the run.")
    else:
        closing = tr("Approve tries this step again; a reply goes to the session; Drop ends the run.")
    return f"{first}\n\n{detail}\n\n{closing}" if detail else f"{first}\n{closing}"


def result_note(run: SkillRun, text: str, notes: Path) -> str:
    """A result with "needs user: yes", sent while the run goes on to publish it: no reply or tap moves a running
    run. The skill's "needs user" is work for a person that its report lists, not an answer the run waits for."""
    first = tr("{header} — {outcome}: Cleave publishes it now (commit, gates, PR); nothing to do now",
               header=header(run), outcome=run.outcome)
    return _relaying(run, first, text, notes,
                     tr("What the skill needs from a person is in its report (above, and REPORT.md in the notes)."
                        " Next: the PR message."))


def no_change_message(run: SkillRun, text: str, notes: Path, missing_worktree: Path | None = None,
                      review: str = "", offers: Sequence[str] = ()) -> str:
    """`missing_worktree`: the worktree path Cleave looked in and found nothing at, which is why it saw no change.
    `offers`: what the message's buttons offer (run_buttons), which its closing line names."""
    first = tr("{header} — {outcome} (no change): nothing to publish, nothing to do now", header=header(run),
               outcome=run.outcome)
    if missing_worktree is not None:
        first = f"{first}\n{tr('No worktree at {path}.', path=missing_worktree)}"
    if "unsort" in offers and "move" in offers:
        closing = tr("A reply resumes the session with what you add; Back to Unsorted returns the ticket, Move sends"
                     " it to another repo.")
    elif "unsort" in offers:
        closing = tr("A reply resumes the session with what you add; Back to Unsorted returns the ticket.")
    else:
        closing = tr("A reply resumes the session with what you add.")
    return _relaying(run, first, text, notes, closing, review)


def pr_message(run: SkillRun, gates: list[GateResult], *, tracker: list[str] | None = None, cut: bool = False,
               reviewed: bool = False, update: str = "") -> str:
    """The run is final. `tracker`: None with no tracker, [] when every
    write was made, else one line per write that was not, which is never tried again and so the operator's to make.
    `cut`: a restart cut the writes (`tracker` says so), so any of them may have landed. `reviewed`: reviewer mode is
    on for the repo. A run published from the skill's stop (its outcome is the skill's stop) moved no status, and its
    ticket's update is the operator's: `update` is the one the session suggests, masked and cut; "" when it could not
    be read."""
    results = ", ".join(f"{g.name} {'ok' if g.passed else f'exit {g.exit_code}'}" for g in gates)
    gates_line = tr("Gates: {results}", results=results or tr("none configured"))
    stop, condition = is_stop_outcome(run.outcome), stop_condition(run.outcome)
    # A bare "stopped" outcome names no condition: empty brackets would read as one lost.
    stopped = tr("the skill stopped ({condition})", condition=condition) if condition else tr("the skill stopped")
    if tracker:
        first = tr("{header} — PR opened, tracker writes left to you: {url}", header=header(run), url=run.pr_url)
        writes = [tr("Tracker: {problem}", problem=problem) for problem in tracker]
        if stop:
            writes.append(tr("Tracker: the status is left as it is: {stopped}.", stopped=stopped))
    elif stop:
        first = tr("{header} — PR opened, ticket update left to you: {url}", header=header(run), url=run.pr_url)
        writes = [tr("Tracker: none configured.") if tracker is None
                  else tr('Tracker: the "PR opened" comment is made with what the PR does; the status is left as it'
                          " is: {stopped}.", stopped=stopped)]
    else:
        first = tr("{header} — PR opened, nothing to do now: {url}", header=header(run), url=run.pr_url)
        writes = [tr("Tracker: none configured.") if tracker is None
                  else tr('Tracker: the "PR opened" comment and the move to review are made.')]
    if stop:
        writes += ([tr("Suggested ticket update (make it by hand):"), model_text(update)] if update
                   else [tr("The suggested ticket update could not be read.")])
    after = (tr("Next: reviewer mode takes the PR from here; its turns come to the reviewer chat.") if reviewed
             else tr("Cleave answers no review comments on this PR."))
    # A published stop's only write is the comment: a status move asked for here would tell the ticket's readers
    # that the PR is the whole ticket.
    if cut:     # making them all again would duplicate the ones that landed
        last = (tr('Check the ticket and make the "PR opened" comment, with ticket-comment.md from the notes, only if'
                   " it is missing; leave the status: the PR is not the whole ticket.") if stop
                else tr("Check the ticket and make only the write that is missing: Cleave does not try them again."))
    elif tracker:
        last = (tr('Make the "PR opened" comment by hand, with ticket-comment.md from the notes, and leave the'
                   " status: the PR is not the whole ticket. Cleave does not try it again.") if stop
                else tr("Make the failed tracker writes by hand: Cleave does not try them again."))
    else:
        last = ""
    lines = [first, run.status_line, gates_line, *writes, after, last]
    return "\n".join(line for line in lines if line)


def base_line(run: SkillRun) -> str:
    """The base the repo's base rules chose for the run, and why; the run goes on."""
    return tr("{header} — base branch {base} ({reason}); nothing to do now", header=header(run),
              base=run.facts["base_branch"], reason=run.facts["base_reason"])


def deferred_line(run: SkillRun) -> str:
    """The retry time in UTC, with its day when that is not the day the run was deferred on. No buttons: the runner
    takes the run up again by itself."""
    at = _utc(run.retry_at)
    when = f"{at:%H:%M}" if at.date() == _utc(run.updated_at).date() else f"{at.day} {at:%b %H:%M}"
    first = tr("{header} — deferred until {when} UTC ({reason}); nothing to do now", header=header(run), when=when,
               reason=run.reason)
    return f"{first}\n{tr('Cleave starts it again then, by itself.')}"


def interrupted_message(run: SkillRun) -> str:
    first = tr("{header} — interrupted by a restart at the {phase} step; waiting for you", header=header(run),
               phase=run.phase)
    return f"{first}\n{tr('Approve continues it; Drop ends it.')}"


def failed_line(run: SkillRun) -> str:
    first = tr("{header} — failed: {reason}; nothing to do now", header=header(run), reason=run.reason)
    if run.pr_url:      # the PR stays open: a run made again opens its own
        again = tr('The run has ended; its PR stands: {url}. Send "analyze {ticket}" to run the ticket again: that'
                   " opens another PR.", url=run.pr_url, ticket=run.ticket_id)
    else:
        again = tr('The run has ended. Send "analyze {ticket}" to run the ticket again.', ticket=run.ticket_id)
    return f"{first}\n{again}"


def worktree_left_line(run: SkillRun, worktree: Path, why: str) -> str:
    """The run is dropped or released, and its worktree marked cleaned: Cleave does not try to remove it again."""
    first = tr("{header} — worktree left at {path} (nothing urgent): {why}", header=header(run), path=worktree,
               why=why)
    return f"{first}\n{tr('Cleave does not try again: remove it by hand once you no longer need its changes.')}"


def _stopped(run: SkillRun, why: str) -> str:
    # Before the reason, which can be long: the run waits for a reply or a tap.
    if not why:
        return tr("{header} — stopped, waiting for you", header=header(run))
    return tr("{header} — stopped, waiting for you: {why}", header=header(run), why=why)


def _relaying(run: SkillRun, first: str, text: str, notes: Path, closing: str, review: str = "") -> str:
    # An empty text (a turn that ended saying nothing) or review leaves out its block rather than a run of blank lines.
    return "\n\n".join(block for block in (first, review, relay(text, run.ticket_id),
                                           f"{tr('Notes: {path}', path=notes)}\n{closing}") if block)


def _cut(text: str, limit: int) -> str:
    # The "…" keeps a cut text from reading as whole.
    return text if len(text) <= limit else text[:limit] + "…"


def _utc(iso: str) -> datetime:
    return datetime.fromisoformat(iso).astimezone(timezone.utc)
