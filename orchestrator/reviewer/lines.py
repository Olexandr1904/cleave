"""The reviewer's Telegram lines, in the current Telegram language. A reason or an error a line names is Cleave's own
text when the catalogue holds it, else it is translated like a model's (tg_i18n.detail). A line names the current
forge and writes a PR as it does (forge_words)."""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime

from orchestrator.reviewer.board import TurnChange
from orchestrator.reviewer.forge_words import GITLAB, forge_name, pr_ref
from orchestrator.reviewer.models import BoardRow
from orchestrator.tg_i18n import ENGLISH, N_, count, current_language, detail, tr
from orchestrator.tg_live import Linked, linked

# The job kinds and turn actions a line names, for tr(): an action the readiness tool names otherwise stays as is.
_NAMES = (N_("review"), N_("recheck"), N_("address"), N_("findings"), N_("edit"), N_("draft"))


def turn_line(scope: str, row: BoardRow, change: TurnChange) -> str:
    if change.action == "answer_threads":
        return tr(
            "[{scope}] {ref}: replies in {threads} thread(s) — handle them locally · {url}",
            scope=scope, ref=pr_ref(row.number), threads=len(change.threads), url=row.url,
        )
    return tr("[{scope}] {ref}: your turn — {action} · {url}", scope=scope, ref=pr_ref(row.number),
              action=tr(change.action), url=row.url)


def turn_state(change: TurnChange) -> str:
    """A turn in a few words, for the state line of the PR's message."""
    if change.action == "answer_threads":
        return tr("replies in {threads} thread(s) — handle them locally",
                  threads=len(change.threads))
    return tr("your turn — {action}", action=tr(change.action))


def large_line(scope: str, row: BoardRow) -> str:
    return tr("[{scope}] {ref} is large ({files} files) — no automatic review · {url}",
              scope=scope, ref=pr_ref(row.number), files=row.changed_files, url=row.url)


def readiness_failed_line(scope: str, reason: str, retry_minutes: int) -> str:
    return tr("[{scope}] readiness command failed: {reason}. Keeping the last board; next try in {minutes} min.",
              scope=scope, reason=detail(reason), minutes=retry_minutes)


def poll_failed_line(scope: str, reason: str, minutes: int) -> str:
    return tr("[{scope}] poll failed: {reason}. Keeping the last board; next try in {minutes} min.",
              scope=scope, reason=detail(reason), minutes=minutes)


def doc_missing_line(scope: str, doc: str, base: str) -> str:
    return tr("[{scope}] reviews are off: {doc} is not on {base}.", scope=scope, doc=doc, base=base)


def job_failed_line(scope: str, number: int, kind: str, reason: str) -> str:
    return tr("[{scope}] {ref}: {kind} failed — {reason}", scope=scope, ref=pr_ref(number), kind=tr(kind),
              reason=detail(reason))


def job_deferred_line(scope: str, number: int, kind: str, retry_at: datetime) -> str:
    return tr("[{scope}] {ref}: {kind} deferred — usage limit reached; next try at {at} UTC",
              scope=scope, ref=pr_ref(number), kind=tr(kind), at=f"{retry_at:%H:%M}")


def login_line() -> str:
    return tr(
        "[reviewer] claude is not logged in on the host. Log in from a GUI Terminal"
        " (run claude, then /login); reviews wait until then."
    )


def drift_line(scope: str, doc: str, section: str) -> str:
    return tr(
        '[{scope}] The "{section}" section of {doc} changed on the base branch:'
        " check that Cleave's Prepare still matches it.",
        scope=scope, section=section, doc=doc,
    )


def outdated_line(state: str, reason: str) -> str:
    if state == "superseded":
        if reason == "new head":
            return tr("Outdated: there is a review of a newer head. Nothing was done.")
        return tr("Outdated: there is a newer review. Nothing was done.")
    if state == "stale":
        return tr("Outdated: this report no longer matches the PR ({reason}). Nothing was done.",
                  reason=detail(reason))
    return tr('This job ended {state}: only "review again" and "skip" work here. Nothing was done.', state=state)


def pr_closed_line(number: int) -> str:
    return tr("PR {ref} is closed: nothing posted.", ref=pr_ref(number))


def head_moved_line(old: str, new: str) -> str:
    return tr('Head moved ({old} → {new}): nothing posted. Reply "review again" for a review of the new head.',
              old=old[:9], new=new[:9])


def already_reviewed_line(when: str) -> str:
    return tr('You already submitted a review on this PR after the report ({when}): nothing posted.'
              ' Add "anyway" to your reply to post regardless.', when=when)


def body_problem_line(number: int, problem: str) -> str:
    return tr('#{number}: its text {problem}: nothing posted. Fix it with "edit {number}: …".', number=number,
              problem=detail(problem))


def recheck_body_problem_line(number: int, problem: str) -> str:
    """A re-check message takes no "edit"."""
    return tr("#{number}: its text {problem}: nothing posted. A re-check reply cannot be edited here:"
              " answer that thread on {forge} yourself.", number=number, problem=detail(problem), forge=forge_name())


def address_body_problem_line(number: int, problem: str) -> str:
    """An address message takes no "edit": a new run rewrites the reply."""
    return tr('#{number}: its text {problem}: nothing posted. Reply "again: …" to have it rewritten.', number=number,
              problem=detail(problem))


def not_posted_line(number: int, why: str) -> str:
    return tr("Not posted on {ref}: {why}.", ref=pr_ref(number), why=detail(why))


def not_pushed_line(number: int, why: str) -> str:
    return tr("Not pushed to {ref}: {why}.", ref=pr_ref(number), why=detail(why))


def pushed_line(number: int, sha: str, url: str, fixed: Sequence[int]) -> str:
    """`fixed`: the numbers of the replies that report the fix and are not posted yet."""
    text = tr("Pushed {sha} to {ref}: {url}", sha=sha[:9], ref=pr_ref(number), url=url)
    if fixed:
        text += "\n" + tr('Reply "post replies {numbers}" to answer the fixed threads.', numbers=_spaced(fixed))
    return text


def pushed_brief(sha: str, url: str) -> Linked:
    """A push in a few words, for the log of the PR's message: the hash links the commit."""
    return linked(tr("pushed {sha}", sha=sha[:9]), [(sha[:9], url)])


def nothing_left_line(number: int, head: str) -> str:
    return tr("Nothing left to post on {ref} at {head}: what you named is already posted.", ref=pr_ref(number),
              head=head[:9])


def summary_landed_line(number: int, head: str) -> str:
    return tr('The Summary already landed at {ref} at {head}: add "no summary". Nothing was done.',
              ref=pr_ref(number), head=head[:9])


def posted_line(number: int, head: str, event: str, urls: Sequence[str], inline: Sequence[int],
                moved: Sequence[int], in_body: Sequence[int], skipped: Sequence[int]) -> str:
    # GitLab lands a review as notes: the findings without an anchor go into the body note.
    gitlab = forge_name() == GITLAB
    body = tr("in the body note") if gitlab else tr("in the review body")
    parts = [f"{label}: {_spaced(numbers)}" for label, numbers in (
        (tr("inline"), inline), (tr("moved anchor"), moved), (body, in_body),
        (tr("already posted, skipped"), skipped)) if numbers]
    reviews = count(len(urls), "note") if gitlab else count(len(urls), "review")
    return (tr("Posted on {ref} at {head} — {event}, {reviews}: {urls}", ref=pr_ref(number), head=head[:9],
               event=event, reviews=reviews, urls=" ".join(urls)) + "\n"
            + (" · ".join(parts) or tr("Summary only")))


def replies_posted_line(number: int, results: Sequence[str]) -> str:
    """`results`: one line per named reply, in order."""
    return tr("Posted replies on {ref}:", ref=pr_ref(number)) + "\n" + "\n".join(results)


def replies_posted_brief(urls: dict[int, str], numbers: Sequence[int]) -> Linked:
    """A post of replies in a few words, for the log of the PR's message: each number in `urls`
    links its reply. Every number is searched in turn, so one without a URL is passed over, and
    none is linked inside another."""
    found = linked(tr("replies {numbers} posted", numbers=_spaced(numbers)),
                   [(str(n), urls.get(n, "")) for n in numbers])
    return Linked(found.text, tuple(link for link in found.links if link[2]))


def replies_partial_line(number: int, why: str, results: Sequence[str], by_hand: Sequence[str], retry: str,
                         url: str = "") -> str:
    """Some of the named replies landed. `why`: what did not; `results`: a line per reply that landed (or was
    posted before); `by_hand`: what only the operator can finish; `retry`: the reply that posts the rest, ""
    when none can; `url`: set when a step may have landed unseen."""
    text = tr("Partly posted replies on {ref} — {why}.", ref=pr_ref(number), why=detail(why)) + "\n"
    text += "\n".join(results)
    text += "".join(f"\n{line}" for line in by_hand)
    if url:
        text += "\n" + tr("Check the PR on {forge} before posting again: {url}", forge=forge_name(), url=url)
    return text + ("\n" + tr('Reply "{retry}" to post the rest.', retry=retry) if retry else "")


def resolved_left_out_line(numbers: Sequence[int]) -> str:
    """The replies left out of a post: GitHub resolved their threads after Prepare read them."""
    return tr("Left out {numbers}: their threads were resolved on {forge} after the replies were drafted.",
              numbers=_spaced(numbers), forge=forge_name())


def all_resolved_line(number: int, numbers: Sequence[int]) -> str:
    return tr("Nothing posted on {ref}: the threads of {numbers} were resolved on {forge} after the replies were"
              " drafted.", ref=pr_ref(number), numbers=_spaced(numbers), forge=forge_name())


def left_out_line(number: int, why: str, url: str) -> str:
    """The replies tool plans nothing, but GitHub does not show what it leaves out as posted. On GitLab Cleave's
    own poster plans."""
    if forge_name() == GITLAB:
        return tr("Nothing posted on {ref}: Cleave finds nothing to post, but {forge} does not show everything"
                  " posted ({why}). Check the PR on {forge}: {url}", ref=pr_ref(number), forge=forge_name(),
                  why=detail(why), url=url)
    return tr("Nothing posted on {ref}: the replies tool has nothing to post, but {forge} does not show"
              " everything posted ({why}). Check the PR on {forge}: {url}", ref=pr_ref(number), forge=forge_name(),
              why=detail(why), url=url)


def partial_line(number: int, head: str, landed_batches: Sequence[tuple[int, str]], total: int,
                 landed: Sequence[int], missing: Sequence[int], why: str, retry: str,
                 unconfirmed: Sequence[int] = (), refused: Sequence[int] = (), unanswered: Sequence[int] = (),
                 check_url: str = "") -> str:
    """`retry` is the reply that posts the rest, "" when nothing is left to post; `unconfirmed` the batches the
    tool reports posted that GitHub does not show; `refused` the numbers whose note GitLab refused for what it is,
    and `unanswered` those whose note GitLab did not answer (it may still land), which `retry` leaves out;
    `check_url` the PR's, set when GitLab did not answer the approval, which may still land. On GitLab a batch is a
    note."""
    batches = ", ".join(str(i) for i, _ in landed_batches)
    urls = " ".join(url for _, url in landed_batches)
    none = tr("none")
    values = dict(ref=pr_ref(number), head=head[:9], batches=batches, total=total, urls=urls,
                  landed=_spaced(landed) or none, missing=_spaced(missing) or none, why=detail(why))
    others = ", ".join(map(str, unconfirmed))
    if forge_name() == GITLAB:  # GitLab lands a review note by note, not in batches of reviews
        text = tr("Partly posted on {ref} at {head}: note {batches} of {total} landed ({urls});"
                  " landed {landed}; not landed {missing} — {why}.", **values)
        if unconfirmed:
            text += " " + tr("Cleave also posted note {batches}, which {forge} does not show: check the PR on"
                             " {forge}.", batches=others, forge=forge_name())
        if refused:
            text += " " + _refused_note(refused)
        if unanswered:
            text += " " + tr("{forge} did not answer the note of {numbers}, which may still land, so Cleave does not"
                             " try it again: check the PR on {forge} before you post it yourself.",
                             numbers=_spaced(unanswered), forge=forge_name())
    else:
        text = tr("Partly posted on {ref} at {head}: batch {batches} of {total} landed ({urls});"
                  " landed {landed}; not landed {missing} — {why}.", **values)
        if unconfirmed:
            text += " " + tr("The tool also reports batch {batches} posted, which {forge} does not show: check the"
                             " PR on {forge}.", batches=others, forge=forge_name())
    if check_url:
        text += "\n" + tr("Check the PR on {forge} before posting again: {url}", forge=forge_name(), url=check_url)
    return text + ("\n" + tr('Reply "{retry}" to post the rest.', retry=retry) if retry else "")


def not_posted_refused_line(number: int, why: str, refused: Sequence[int], retry: str) -> str:
    """Nothing landed: GitLab refused the run's first note for what it is (`refused`, its numbers). `retry` is the
    reply that posts the rest past it, "" when nothing is left."""
    text = not_posted_line(number, why) + " " + _refused_note(refused)
    return text + ("\n" + tr('Reply "{retry}" to post the rest.', retry=retry) if retry else "")


def _refused_note(refused: Sequence[int]) -> str:
    """The notes of `refused` GitLab refused for what it is: no retry Cleave offers names them."""
    return tr("{forge} refused the note of {numbers}, so Cleave does not try it again: post it on {forge} yourself.",
              numbers=_spaced(refused), forge=forge_name())


def not_shown_line(number: int, why: str, url: str) -> str:
    """A post that may have landed (the tool reports it, or GitHub shows something else new) but that GitHub
    does not show as planned."""
    return tr("Posting on {ref} ran, but {forge} does not show it as planned ({why})."
              " Check the PR on {forge} before posting again: {url}", ref=pr_ref(number), forge=forge_name(),
              why=detail(why), url=url)


def already_approved_line(number: int, head: str) -> str:
    return tr("Already approved {ref} at {head}. Nothing was done.", ref=pr_ref(number), head=head[:9])


def approve_unknown_line(number: int, head: str) -> str:
    return tr('An approve of {ref} at {head} may have landed: check the PR, then add "anyway" to your reply'
              " to approve again. Nothing was done.", ref=pr_ref(number), head=head[:9])


def not_understood_line(kind: str) -> str:
    """`kind`: the anchored job's (review, recheck, address or findings)."""
    if kind == "findings":
        return tr('Not understood; nothing was done. Reply like "push", "diff" or "again: …".')
    if kind == "address":
        return tr('Not understood; nothing was done. Reply like "push", "post all", "text 2", "diff" or "again: …".')
    if kind == "recheck":
        return tr('Not understood; nothing was done. Reply like "post replies 1 3", "text 1" or "review again".')
    return tr('Not understood; nothing was done. Reply like "post 1 2 4 approve", "text 2", "edit 2: …",'
              ' "draft 7" or "review again".')


def interrupted_line(scope: str, number: int, kind: str = "review", numbers: Sequence[int] = ()) -> str:
    """`kind`: the Post's (review, approve, replies or push); `numbers`: the ones it named. A re-check's replies take
    no "anyway": only those GitHub does not show are named again."""
    if kind == "push":
        return tr('[{scope}] {ref}: a push was interrupted by a restart. Check the PR\'s commits, then reply'
                  ' "push" again if the fix is not there.', scope=scope, ref=pr_ref(number))
    if kind == "replies":
        named = f" {_spaced(numbers)}" if numbers else ""
        return tr('[{scope}] {ref}: a post of replies{named} was interrupted by a restart. Check the PR, then'
                  ' reply "post replies …" with the ones {forge} does not show.', scope=scope, ref=pr_ref(number),
                  named=named, forge=forge_name())
    return tr('[{scope}] {ref}: a post was interrupted by a restart. Check the PR, then reply "post …" again'
              ' with "anyway": what landed is skipped.', scope=scope, ref=pr_ref(number))


def unverified_line(number: int, error: str, url: str) -> str:
    return tr("Posting on {ref} ran, but {forge} could not be read to check it ({error})."
              " Check the PR before posting again: {url}", ref=pr_ref(number), forge=forge_name(),
              error=detail(error), url=url)


def approved_line(number: int, head: str, url: str) -> str:
    return tr("Approved {ref} at {head} without a body: {url}", ref=pr_ref(number), head=head[:9], url=url)


def review_posted_brief(event: str, url: str) -> Linked:
    """A review post in a few words, for the log of the PR's message: the event links the review,
    when there is a URL."""
    return linked(tr("{event} posted", event=event), [(event, url)] if url else [])


def forge_unreadable_line(number: int, error: str) -> str:
    return tr("{forge} could not be read for {ref} ({error}): nothing posted.", forge=forge_name(), ref=pr_ref(number),
              error=detail(error))


def internal_error_line(number: int, name: str) -> str:
    """Posting stopped on an error of Cleave's once the confirm run (or the approve) had run: it may have landed."""
    return tr("Posting on {ref} ran, but stopped on an internal error ({name}): it may have landed. Check the PR"
              " before posting again.", ref=pr_ref(number), name=name)


def edited_line(scope: str, pr: int, n: int, item_text: str) -> str:
    return (tr("[{scope}] {ref}: new text (nothing posted)", scope=scope, ref=pr_ref(pr)) + f"\n\n{item_text}\n\n"
            + tr('Reply "post {n}" to post it, or "edit {n}: …" again.', n=n) + forge_note())


def drafted_line(scope: str, pr: int, n: int, item_text: str) -> str:
    return (tr("[{scope}] {ref}: drafted as a question (nothing posted)", scope=scope, ref=pr_ref(pr))
            + f"\n\n{item_text}\n\n" + tr('Reply "post {n}" to post it.', n=n) + forge_note())


def small_failed_line(scope: str, pr: int, kind: str, n: int, reason: str) -> str:
    """`kind`: edit or draft."""
    return tr("[{scope}] {ref}: {kind} of {n} failed — {reason}", scope=scope, ref=pr_ref(pr), kind=tr(kind), n=n,
              reason=detail(reason))


def forge_note() -> str:
    """After a finding's or a reply's text shown in another language than English: what GitHub gets. "" in
    English."""
    if current_language() == ENGLISH:
        return ""
    return "\n\n" + tr("({forge} gets the English text.)", forge=forge_name())


def _spaced(numbers: Iterable[int]) -> str:
    return " ".join(map(str, numbers))
