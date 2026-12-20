# tests/unit/test_skillflow_messages.py
from __future__ import annotations
import hashlib
from dataclasses import replace
from pathlib import Path
import pytest
from orchestrator.quality_gates import GateResult
from orchestrator.skillflow.messages import (
    READER_FAILED, READER_NOT_KEPT, READER_UNREADABLE, WROTE_CODE, cleave_stop_message, deferred_line, failed_line, header, interrupted_message,
    no_change_message, repo_tag, run_buttons, pr_message, relay, result_note, review_already, review_findings,
    review_held_stop, review_none,
    review_not_made, review_passed, stop_message, stopped_with_change, waiting_message, worktree_left_line,
    wrote_code_message,
)
from orchestrator.skillflow.models import SkillRun
from orchestrator.skillflow.planreview import Answer
from orchestrator.skillflow.status import read_turn_end
from orchestrator.tg_i18n import fill, marked_texts, telegram_language, tr
from orchestrator.tg_uk import TEXTS

PARKED = ("approve", "drop")     # what a parked run with no moves offers
NOW = "2026-11-16T10:00:00+00:00"
RUN = SkillRun("r1", "acme/app", "ACME-1", "waiting", "", NOW, NOW, skill="fix-this", chat_id="-100",
               outcome="stopped: low-confidence", reason="push rejected: non-fast-forward", phase="push",
               pr_url="https://github.com/acme/app/pull/5", status_line="ACME-1 | fixed | needs user: no")
NOTES = Path("/data/skill/repos/acme/app/ai_instructions/ACME-1")
CUT = "… (cut: see the notes directory for the session's files)"

def test_header_and_buttons():
    assert header(RUN) == "ACME-1 · skill run (fix-this)"
    assert [(b.label, b.action) for b in run_buttons(RUN, PARKED, [])] == [("Approve", "sk_ok:r1"),
                                                                          ("Drop", "sk_drop:r1")]

def test_run_buttons_for_stopped_with_targets():
    run = replace(RUN, state="stopped")
    buttons = run_buttons(run, ("approve", "text", "drop", "unsort", "move"), ["parent"])
    assert [b.label for b in buttons] == ["Approve", "Drop", "Back to Unsorted", "Move → parent"]
    assert [b.action for b in buttons][2:] == ["sk_un:r1", f"sk_mv:r1:{repo_tag('parent')}"]

def test_run_buttons_for_no_change():
    run = replace(RUN, state="no_change")
    buttons = run_buttons(run, ("text", "close", "unsort", "move"), ["parent", "web"])
    assert [(b.label, b.action) for b in buttons] == [("Back to Unsorted", "sk_un:r1"),
                                                      ("Move → parent", f"sk_mv:r1:{repo_tag('parent')}"),
                                                      ("Move → web", f"sk_mv:r1:{repo_tag('web')}")]

def test_move_buttons_go_two_a_row_and_six_at_most():
    """Telegram squeezes a long row unreadably: two Move buttons a row, and the first six targets only."""
    targets = [f"repo{n}" for n in range(1, 8)]
    buttons = run_buttons(replace(RUN, state="stopped"), ("unsort", "move"), targets)
    moves = [b for b in buttons if b.action.startswith("sk_mv:")]
    assert [b.label for b in moves] == [f"Move → repo{n}" for n in range(1, 7)]
    assert [b.row for b in moves] == [2, 2, 3, 3, 4, 4]
    assert buttons[0].row == 1

def test_run_buttons_offer_no_move_without_move():
    assert [b.label for b in run_buttons(RUN, ("unsort",), ["parent"])] == ["Back to Unsorted"]

def test_a_move_buttons_data_fits_telegrams_64_bytes():
    run = replace(RUN, id="f" * 32)
    [button] = run_buttons(run, ("move",), ["a-repo-id-much-longer-than-anything-telegram-could-carry-" * 3])
    assert len(button.action.encode()) < 64 and button.action.startswith(f"sk_mv:{'f' * 32}:")

def test_move_buttons_leave_out_targets_whose_tags_collide():
    """A tap could not tell the two apart: neither is drawn."""
    assert repo_tag("repo-72979") == repo_tag("repo-96802")
    buttons = run_buttons(replace(RUN, state="stopped"), ("move",), ["repo-72979", "parent", "repo-96802"])
    assert [(b.label, b.row) for b in buttons] == [("Move → parent", 2)]

def test_repo_tag_is_eight_hex_characters_of_the_repos_sha1():
    assert repo_tag("parent") == hashlib.sha1(b"parent").hexdigest()[:8] != repo_tag("web")

def test_waiting_message_relays_the_text_unchanged():
    text = waiting_message(RUN, "План такий: …\nДай ок.", NOTES)
    assert text.startswith("ACME-1 · skill run (fix-this) — waiting for your answer: reply or tap below\n\n"
                           "План такий: …\nДай ок.\n")
    assert f"Notes: {NOTES}" in text and text.endswith("Reply to answer, or tap Approve to say ok; Drop ends the run.")

def test_stop_messages():
    assert stop_message(RUN, "t", NOTES).splitlines()[0] == (
        "ACME-1 · skill run (fix-this) — stopped, waiting for you: low-confidence")
    assert cleave_stop_message(RUN).splitlines()[0].endswith(
        "— stopped, waiting for you: push rejected: non-fast-forward")
    assert "Approve tries this step again" in cleave_stop_message(RUN)

def test_pr_message():
    run = replace(RUN, outcome="fixed")
    text = pr_message(run, [GateResult("test", "t", 0, True, ""), GateResult("lint", "l", 0, True, "")])
    assert "— PR opened, nothing to do now: https://github.com/acme/app/pull/5" in text
    assert "ACME-1 | fixed | needs user: no" in text and "Gates: test ok, lint ok" in text
    assert "Gates: none configured" in pr_message(run, [])

def test_relay_cuts_a_long_text():
    text = relay("x" * 20000, "ACME-1")
    assert len(text) < 9200 and text.endswith("… (cut: see the notes directory for the session's files)")
    assert relay("short", "ACME-1") == "short"

def test_interrupted_and_deferred():
    assert "interrupted by a restart at the push step" in interrupted_message(RUN)
    run = replace(RUN, retry_at="2026-11-16T15:30:00+00:00", reason="usage limit")
    assert deferred_line(run).splitlines()[0].endswith("— deferred until 15:30 UTC (usage limit); nothing to do now")

def test_a_deferral_to_another_day_names_the_day():
    run = replace(RUN, updated_at="2026-11-16T23:50:00+00:00", retry_at="2026-11-17T01:30:00+00:00",
                  reason="usage limit")
    assert "— deferred until 17 Nov 01:30 UTC (usage limit);" in deferred_line(run)

@pytest.mark.parametrize("outcome, first", [
    ("Stopped:  low-confidence ", "— stopped, waiting for you: low-confidence"),
    ("STOPPED: needs a device", "— stopped, waiting for you: needs a device"),
    ("stopped", "— stopped, waiting for you"),
    ("blocked by a flaky test", "— stopped, waiting for you: blocked by a flaky test"),
])
def test_the_stop_condition_is_the_outcome_without_its_stopped(outcome, first):
    assert stop_message(replace(RUN, outcome=outcome), "t", NOTES).splitlines()[0] == f"{header(RUN)} {first}"

def test_a_long_stop_condition_is_cut_in_the_reason_of_a_stop_with_a_change():
    # The reason shows on the card, in /status and on the message's first line.
    assert stopped_with_change("c" * 400) == f"the skill stopped with a change in the worktree: {'c' * 200}…"

# The first line says what happened and whether the operator must act now: a long message goes out in parts, and its
# closing line is on the last. The closing line offers only what the bot accepts in the run's state (waiting, stopped
# and interrupted take Approve, a reply and Drop; no_change a reply only), or, where nothing does, says what Cleave
# does next and which message comes next.
@pytest.mark.parametrize("text, first, closing", [
    (waiting_message(RUN, "t", NOTES), "ACME-1 · skill run (fix-this) — waiting for your answer: reply or tap below",
     "Reply to answer, or tap Approve to say ok; Drop ends the run."),
    (stop_message(RUN, "t", NOTES), "ACME-1 · skill run (fix-this) — stopped, waiting for you: low-confidence",
     "Reply to answer, or tap Approve to say ok; Drop ends the run."),
    (cleave_stop_message(RUN),
     "ACME-1 · skill run (fix-this) — stopped, waiting for you: push rejected: non-fast-forward",
     "Approve tries this step again; a reply goes to the session; Drop ends the run."),
    (result_note(replace(RUN, outcome="fixed"), "t", NOTES),
     "ACME-1 · skill run (fix-this) — fixed: Cleave publishes it now (commit, gates, PR); nothing to do now",
     "What the skill needs from a person is in its report (above, and REPORT.md in the notes). Next: the PR"
     " message."),
    (no_change_message(replace(RUN, outcome="no app fix"), "t", NOTES),
     "ACME-1 · skill run (fix-this) — no app fix (no change): nothing to publish, nothing to do now",
     "A reply resumes the session with what you add."),
    (interrupted_message(RUN),
     "ACME-1 · skill run (fix-this) — interrupted by a restart at the push step; waiting for you",
     "Approve continues it; Drop ends it."),
    (pr_message(replace(RUN, outcome="fixed"), []),
     "ACME-1 · skill run (fix-this) — PR opened, nothing to do now: https://github.com/acme/app/pull/5",
     "Cleave answers no review comments on this PR."),
    (deferred_line(replace(RUN, retry_at="2026-11-16T15:30:00+00:00", reason="usage limit reached")),
     "ACME-1 · skill run (fix-this) — deferred until 15:30 UTC (usage limit reached); nothing to do now",
     "Cleave starts it again then, by itself."),
    (failed_line(replace(RUN, reason="internal error: KeyError")),
     "ACME-1 · skill run (fix-this) — failed: internal error: KeyError; nothing to do now",
     "The run has ended; its PR stands: https://github.com/acme/app/pull/5. Send \"analyze ACME-1\" to run the"
     " ticket again: that opens another PR."),
    (worktree_left_line(RUN, Path("/data/wt/ACME-1"), "it has uncommitted changes"),
     "ACME-1 · skill run (fix-this) — worktree left at /data/wt/ACME-1 (nothing urgent): it has uncommitted changes",
     "Cleave does not try again: remove it by hand once you no longer need its changes."),
])
def test_first_and_closing_lines(text, first, closing):
    lines = text.splitlines()
    assert (lines[0], lines[-1]) == (first, closing)

def test_a_result_that_needs_a_person_does_not_say_needs_you():
    # "needs user: yes" is work the skill lists for a person, not a reply or tap the running run could take.
    text = result_note(replace(RUN, outcome="fixed", needs_user=True), "ACME-1 | fixed | needs user: yes", NOTES)
    assert "needs you" not in text

def test_relayed_messages_carry_the_notes_before_the_closing_line():
    for build in (waiting_message, stop_message, result_note, no_change_message):
        assert build(RUN, "t", NOTES).splitlines()[-2:-1] == [f"Notes: {NOTES}"]

def test_cleave_stop_detail_follows_a_blank_line():
    lines = cleave_stop_message(RUN, "test `./gradlew test` exit 1:\nLoginTest failed").splitlines()
    assert lines[1:4] == ["", "test `./gradlew test` exit 1:", "LoginTest failed"]

def test_a_no_change_without_a_worktree_says_so():
    run = replace(RUN, outcome="fixed")
    text = no_change_message(run, "t", NOTES, missing_worktree=Path("/data/wt/ACME-1"))
    assert text.splitlines()[:2] == ["ACME-1 · skill run (fix-this) — fixed (no change): nothing to publish, nothing"
                                     " to do now", "No worktree at /data/wt/ACME-1."]
    assert text.splitlines()[-2] == f"Notes: {NOTES}"
    assert "No worktree" not in no_change_message(run, "t", NOTES)

@pytest.mark.parametrize("offers, closing", [
    ((), "A reply resumes the session with what you add."),
    (("text", "close"), "A reply resumes the session with what you add."),
    (("text", "close", "unsort"), "A reply resumes the session with what you add; Back to Unsorted returns the"
                                  " ticket."),
    (("text", "close", "unsort", "move"), "A reply resumes the session with what you add; Back to Unsorted returns"
                                          " the ticket, Move sends it to another repo."),
], ids=["no-buttons", "no-moves", "unsort", "unsort-and-move"])
def test_a_no_change_closing_line_names_its_buttons(offers, closing):
    assert no_change_message(replace(RUN, outcome="fixed"), "t", NOTES, offers=offers).splitlines()[-1] == closing

@pytest.mark.parametrize("outcome, first", [
    ("_stopped_: low-confidence", "— stopped, waiting for you: low-confidence"),
    ("__stopped__: x", "— stopped, waiting for you: x"),
    ("**_stopped_**: x", "— stopped, waiting for you: x"),
    ("~~_stopped_~~: x", "— stopped, waiting for you: x"),
    ("[_stopped_] x", "— stopped, waiting for you: x"),
    ("**stopped:** x", "— stopped, waiting for you: x"),
])
def test_the_stop_condition_of_a_marked_up_stop_has_no_second_stopped(outcome, first):
    """The outcome as the status reader keeps it, its wrapping markup stripped."""
    status = read_turn_end(f"ACME-1 | {outcome} | needs user: yes", "ACME-1").status
    assert stop_message(replace(RUN, outcome=status.outcome), "t", NOTES).splitlines()[0] == f"{header(RUN)} {first}"

@pytest.mark.parametrize("text", ["", "x" * 30000, "**bold** `code` [link](http://x) _under_ <b>", "\n\n\n"])
def test_the_skills_text_cannot_break_a_builder(text):
    for build in (waiting_message, stop_message, result_note, no_change_message):
        message = build(RUN, text, NOTES)
        assert message.splitlines()[-2:] == [f"Notes: {NOTES}", build(RUN, "t", NOTES).splitlines()[-1]]
        assert (text[:100] in message) and (CUT in message) == (len(text) > 9000)


# --- the language ---

@pytest.fixture
def run():
    return replace(RUN)


@pytest.fixture
def catalogue_uk():
    # The real catalogue: the tests check that the skill flow's own lines are in it.
    return TEXTS


def test_in_ukrainian_the_skills_text_is_marked_for_translation(run, tmp_path, catalogue_uk):
    # The skill writes English; the Telegram setting asks for Ukrainian: its text goes out translated when sent.
    skill_text = "Which screen? Яке поле?"
    with telegram_language("uk"):
        built = [waiting_message(run, skill_text, tmp_path), stop_message(run, skill_text, tmp_path),
                 result_note(run, skill_text, tmp_path), no_change_message(run, skill_text, tmp_path)]
    for text in built:
        assert marked_texts(text) == [skill_text]
    assert "Reply to answer" not in built[0]


def test_in_ukrainian_the_cut_line_is_not_part_of_the_marked_text(catalogue_uk):
    with telegram_language("uk"):
        text = relay("x " * 10000, "ACME-1")
    assert marked_texts(text) == [("x " * 10000)[:9000]]
    assert fill(text, {}).endswith(TEXTS[CUT])


STATUS = "ACME-1 | done | gates: 9/11 | tested: partial | needs user: yes"
REPORT = "Done. Open: record the screenshot goldens on an emulator."


@pytest.mark.parametrize("build", [stop_message, result_note, no_change_message])
def test_in_ukrainian_the_status_line_goes_out_as_it_is(run, tmp_path, catalogue_uk, build):
    # docs/skill-flow.md, Language: the status line is never translated; the skill's report under it is.
    with telegram_language("uk"):
        text = build(run, f"{STATUS}\n\n{REPORT}", tmp_path)
    assert marked_texts(text) == [REPORT]
    assert f"\n\n{STATUS}\n\nЗвіт.\n\n" in fill(text, {REPORT: "Звіт."})


def test_a_status_line_in_markup_after_a_blank_line_goes_out_as_it_is(run, tmp_path, catalogue_uk):
    with telegram_language("uk"):
        text = result_note(run, f"\n**{STATUS}**\nThe rest.", tmp_path)
    assert marked_texts(text) == ["The rest."] and f"**{STATUS}**\n" in text


def test_another_tickets_status_line_is_translated_with_the_rest(run, tmp_path, catalogue_uk):
    text = f"{STATUS.replace('ACME-1', 'ACME-2')}\nThe rest."
    with telegram_language("uk"):
        assert marked_texts(waiting_message(run, text, tmp_path)) == [text]


def test_a_cut_text_keeps_its_status_line_unmarked(catalogue_uk):
    with telegram_language("uk"):
        text = relay(f"{STATUS}\n" + "x " * 10000, "ACME-1")
    assert text.startswith(f"{STATUS}\n") and marked_texts(text) == [("x " * 10000)[:9000 - len(STATUS) - 1]]


def test_in_ukrainian_every_first_and_closing_line_is_translated(run, tmp_path, catalogue_uk):
    def built():
        return [waiting_message(run, "t", tmp_path), stop_message(run, "t", tmp_path), cleave_stop_message(run),
                result_note(run, "t", tmp_path), no_change_message(run, "t", tmp_path), interrupted_message(run),
                pr_message(run, []), deferred_line(replace(run, retry_at=NOW)), failed_line(run),
                worktree_left_line(run, tmp_path, "why")]
    english = built()
    with telegram_language("uk"):
        ukrainian = built()
    for en, uk in zip(english, ukrainian):
        assert (en.splitlines()[0] != uk.splitlines()[0]) and (en.splitlines()[-1] != uk.splitlines()[-1])

def test_cleave_stop_keeps_its_reason(run, catalogue_uk):
    run.reason = "push failed: [rejected] fetch first"
    with telegram_language("uk"):
        assert "push failed: [rejected] fetch first" in cleave_stop_message(run)

def test_buttons_are_translated(catalogue_uk):
    with telegram_language("uk"):
        assert [b.label for b in run_buttons(RUN, PARKED, [])] != ["Approve", "Drop"]


# --- a standalone run: made with no staged side, so no comparison message comes ---

STANDALONE = replace(RUN, standalone=True, outcome="fixed")
GATES = [GateResult("test", "t", 0, True, ""), GateResult("lint", "l", 1, False, "")]
PROBLEMS = ["move to In Review failed: HTTPError", '"PR opened" comment failed: TimeoutError']
FIRST = "ACME-1 · skill run (fix-this) —"
PR = "https://github.com/acme/app/pull/5"
CUT_WRITES = "the writes were cut by a restart; check the ticket"


def test_a_run_stored_as_compared_gets_a_standalone_runs_messages():
    for build in (lambda r: result_note(replace(r, outcome="fixed"), "The report.", NOTES),
                  lambda r: no_change_message(replace(r, outcome="no app fix"), "The report.", NOTES),
                  lambda r: failed_line(replace(r, reason="internal error: KeyError")),
                  lambda r: pr_message(replace(r, outcome="fixed"), GATES, tracker=PROBLEMS, reviewed=True)):
        assert build(RUN) == build(STANDALONE)


def test_a_standalone_result_note_says_the_pr_message_comes_next():
    assert result_note(replace(STANDALONE, outcome="fixed"), "The report.", NOTES) == (
        f"{FIRST} fixed: Cleave publishes it now (commit, gates, PR); nothing to do now\n\nThe report.\n\n"
        f"Notes: {NOTES}\nWhat the skill needs from a person is in its report (above, and REPORT.md in the notes)."
        " Next: the PR message.")


def test_a_standalone_no_change_takes_a_reply_and_promises_no_comparison():
    assert no_change_message(replace(STANDALONE, outcome="no app fix"), "The report.", NOTES) == (
        f"{FIRST} no app fix (no change): nothing to publish, nothing to do now\n\nThe report.\n\n"
        f"Notes: {NOTES}\nA reply resumes the session with what you add.")


def test_a_standalone_failure_says_how_to_run_the_ticket_again():
    assert failed_line(replace(STANDALONE, reason="internal error: KeyError", pr_url="")) == (
        f"{FIRST} failed: internal error: KeyError; nothing to do now\n"
        'The run has ended. Send "analyze ACME-1" to run the ticket again.')


def test_a_standalone_failure_after_its_pr_was_opened_names_the_pr():
    """Another "analyze" makes another run, and its PR is another one: this one is not taken up again."""
    assert failed_line(replace(STANDALONE, reason="internal error: KeyError")) == (
        f"{FIRST} failed: internal error: KeyError; nothing to do now\n"
        f'The run has ended; its PR stands: {PR}. Send "analyze ACME-1" to run the ticket again: that opens another'
        " PR.")


@pytest.mark.parametrize("run, gates, tracker, reviewed, expected", [
    (STANDALONE, GATES, [], False,
     f"{FIRST} PR opened, nothing to do now: {PR}\nACME-1 | fixed | needs user: no\nGates: test ok, lint exit 1\n"
     'Tracker: the "PR opened" comment and the move to review are made.\n'
     "Cleave answers no review comments on this PR."),
    (STANDALONE, GATES, [], True,
     f"{FIRST} PR opened, nothing to do now: {PR}\nACME-1 | fixed | needs user: no\nGates: test ok, lint exit 1\n"
     'Tracker: the "PR opened" comment and the move to review are made.\n'
     "Next: reviewer mode takes the PR from here; its turns come to the reviewer chat."),
    (replace(STANDALONE, status_line=""), [], None, False,
     f"{FIRST} PR opened, nothing to do now: {PR}\nGates: none configured\nTracker: none configured.\n"
     "Cleave answers no review comments on this PR."),
    (STANDALONE, GATES, PROBLEMS, True,
     f"{FIRST} PR opened, tracker writes left to you: {PR}\nACME-1 | fixed | needs user: no\n"
     "Gates: test ok, lint exit 1\n"
     "Tracker: move to In Review failed: HTTPError\n"
     'Tracker: "PR opened" comment failed: TimeoutError\n'
     "Next: reviewer mode takes the PR from here; its turns come to the reviewer chat.\n"
     "Make the failed tracker writes by hand: Cleave does not try them again."),
    (STANDALONE, GATES, PROBLEMS[:1], False,
     f"{FIRST} PR opened, tracker writes left to you: {PR}\nACME-1 | fixed | needs user: no\n"
     "Gates: test ok, lint exit 1\n"
     "Tracker: move to In Review failed: HTTPError\n"
     "Cleave answers no review comments on this PR.\n"
     "Make the failed tracker writes by hand: Cleave does not try them again."),
], ids=["writes made", "writes made, reviewed", "no tracker, no status line, no gates", "both writes failed, reviewed",
        "one write failed"])
def test_a_standalone_pr_message(run, gates, tracker, reviewed, expected):
    assert pr_message(run, gates, tracker=tracker, reviewed=reviewed) == expected


def test_a_standalone_pr_message_after_writes_a_restart_cut():
    """The writes may have landed: the closing asks for the missing one only, not for the writes again."""
    assert pr_message(STANDALONE, GATES, tracker=[CUT_WRITES], cut=True) == (
        f"{FIRST} PR opened, tracker writes left to you: {PR}\nACME-1 | fixed | needs user: no\n"
        "Gates: test ok, lint exit 1\n"
        "Tracker: the writes were cut by a restart; check the ticket\n"
        "Cleave answers no review comments on this PR.\n"
        "Check the ticket and make only the write that is missing: Cleave does not try them again.")


# --- a run published from the skill's stop: the status is left, and the ticket's update is left to the operator ---

STOPPED = replace(STANDALONE, outcome="stopped: too-large", status_line="ACME-1 | stopped: too-large | needs user: yes")
UPDATE = 'Rename the ticket to "Measure …".'
UPDATE_LEFT = f"{FIRST} PR opened, ticket update left to you: {PR}"
WRITES_LEFT = f"{FIRST} PR opened, tracker writes left to you: {PR}"
ABOVE = f"{STOPPED.status_line}\nGates: test ok, lint exit 1"
LEFT = ('Tracker: the "PR opened" comment is made with what the PR does; the status is left as it is: the skill'
        " stopped (too-large).")
STATUS_LEFT = "Tracker: the status is left as it is: the skill stopped (too-large)."
SUGGESTED = f"Suggested ticket update (make it by hand):\n{UPDATE}"
UNREAD = "The suggested ticket update could not be read."
NO_REVIEW = "Cleave answers no review comments on this PR."
COMMENT_BY_HAND = ('Make the "PR opened" comment by hand, with ticket-comment.md from the notes, and leave the status:'
                   " the PR is not the whole ticket. Cleave does not try it again.")
COMMENT_IF_MISSING = ('Check the ticket and make the "PR opened" comment, with ticket-comment.md from the notes, only if'
                      " it is missing; leave the status: the PR is not the whole ticket.")
STOP_CASES = [
    ([], False, UPDATE, f"{UPDATE_LEFT}\n{ABOVE}\n{LEFT}\n{SUGGESTED}\n{NO_REVIEW}"),
    (None, False, UPDATE, f"{UPDATE_LEFT}\n{ABOVE}\nTracker: none configured.\n{SUGGESTED}\n{NO_REVIEW}"),
    (PROBLEMS[1:], False, UPDATE,
     f'{WRITES_LEFT}\n{ABOVE}\nTracker: "PR opened" comment failed: TimeoutError\n{STATUS_LEFT}\n{SUGGESTED}\n'
     f"{NO_REVIEW}\n{COMMENT_BY_HAND}"),
    ([CUT_WRITES], True, UPDATE,
     f"{WRITES_LEFT}\n{ABOVE}\nTracker: {CUT_WRITES}\n{STATUS_LEFT}\n{SUGGESTED}\n{NO_REVIEW}\n{COMMENT_IF_MISSING}"),
    ([], False, "", f"{UPDATE_LEFT}\n{ABOVE}\n{LEFT}\n{UNREAD}\n{NO_REVIEW}"),
]


@pytest.mark.parametrize("tracker, cut, update, expected", STOP_CASES,
                         ids=["comment made", "no tracker", "comment failed", "writes cut", "update unread"])
def test_a_published_stops_pr_message_leaves_the_status_and_the_tickets_update_to_you(tracker, cut, update, expected):
    assert pr_message(STOPPED, GATES, tracker=tracker, cut=cut, update=update) == expected


def test_a_published_stop_with_no_condition_names_none(catalogue_uk):
    # A bare "ACME-1 | stopped | …" status line: the skill named no condition.
    bare = replace(STOPPED, outcome="stopped", status_line="ACME-1 | stopped | needs user: yes")

    def built():
        return [pr_message(bare, GATES, tracker=[], update=UPDATE),
                pr_message(bare, GATES, tracker=PROBLEMS[1:], update=UPDATE)]
    made, failed = built()
    assert ('\nTracker: the "PR opened" comment is made with what the PR does; the status is left as it is: the skill'
            " stopped.\n") in made
    assert "\nTracker: the status is left as it is: the skill stopped.\n" in failed
    with telegram_language("uk"):
        ukrainian = built()
    for en, uk in zip([made, failed], ukrainian):
        assert "()" not in en and "()" not in uk
        assert {line for line, other in zip(en.splitlines(), uk.splitlines()) if line == other} <= {bare.status_line}


def test_in_ukrainian_a_published_stops_lines_are_translated_and_the_update_is_the_models(catalogue_uk):
    def built():
        return [pr_message(STOPPED, GATES, tracker=[tr(t) for t in tracker] if tracker else tracker, cut=cut,
                           update=update) for tracker, cut, update, _ in STOP_CASES]
    english = built()
    with telegram_language("uk"):
        ukrainian = built()
    assert marked_texts(ukrainian[0]) == [UPDATE]
    for en, uk in zip(english, ukrainian):
        assert len(en.splitlines()) == len(uk.splitlines())
        assert {line for line, other in zip(en.splitlines(), uk.splitlines()) if line == other} <= {
            STOPPED.status_line}


def test_in_ukrainian_a_standalone_runs_lines_are_translated(catalogue_uk):
    def built():
        return [result_note(STANDALONE, "t", NOTES), no_change_message(STANDALONE, "t", NOTES),
                failed_line(STANDALONE), failed_line(replace(STANDALONE, pr_url="")),
                pr_message(STANDALONE, GATES, tracker=PROBLEMS),
                pr_message(STANDALONE, GATES, tracker=[], reviewed=True), pr_message(STANDALONE, GATES),
                pr_message(STANDALONE, GATES, tracker=[tr(CUT_WRITES)], cut=True)]
    english = built()
    with telegram_language("uk"):
        ukrainian = built()
    for en, uk in zip(english, ukrainian):
        # Only the relayed text, the blank lines around it and the status line go out as they are.
        assert len(en.splitlines()) == len(uk.splitlines())
        same = [line for line, other in zip(en.splitlines(), uk.splitlines()) if line == other]
        assert set(same) <= {"t", "", STANDALONE.status_line}


# --- the plan review: its block in the operator's message ---

TITLES = ["The cache key drops the user", "The deleted file is still imported"]
ANSWERS = {1: Answer("fixed", "the key now holds the user id"), 2: Answer("rejected", "B.kt:3 imports another class")}

def test_the_findings_block_pairs_each_finding_with_its_answer():
    block = review_findings(TITLES, ANSWERS, Path("/c/notes/PLAN_REVIEW.md"))
    assert block.splitlines() == [
        "Plan review: 2 findings (full text: /c/notes/PLAN_REVIEW.md)",
        "1. The cache key drops the user → fixed: the key now holds the user id",
        "2. The deleted file is still imported → rejected: B.kt:3 imports another class",
    ]

def test_a_finding_without_an_answer_says_so():
    block = review_findings(TITLES, {1: Answer("fixed", "")}, Path("/n/PLAN_REVIEW.md"))
    assert block.splitlines()[0].startswith("Plan review: 2 findings")
    assert block.splitlines()[1:] == ["1. The cache key drops the user → fixed",
                                      "2. The deleted file is still imported → no answer from the session"]

def test_one_finding_is_singular():
    assert review_findings(TITLES[:1], {}, Path("/n/R.md")).startswith("Plan review: 1 finding (")

def test_a_long_title_and_a_long_answer_are_cut():
    block = review_findings(["t" * 2000], {1: Answer("rejected", "a" * 2000)}, Path("/n/R.md"))
    line = block.splitlines()[1]
    assert "t" * 200 + "…" in line and "t" * 201 not in line
    assert "a" * 300 + "…" in line and "a" * 301 not in line

def test_the_one_line_forms():
    assert review_passed() == "Plan review: no findings."
    assert review_not_made(READER_FAILED) == ("Plan review: not made — the reader's session failed. "
                                              "This plan was not checked by a reader.")
    assert review_already() == "Plan review: this plan was already reviewed."
    assert review_none() == "Plan review: none — this message is not the skill's stop before code."

def test_a_review_not_made_names_the_file_that_keeps_the_readers_answer(catalogue_uk):
    report = Path("/n/PLAN_REVIEW.md")
    assert review_not_made(READER_UNREADABLE, report) == (
        "Plan review: not made — the reader's answer could not be read (the answer: /n/PLAN_REVIEW.md). This plan was"
        " not checked by a reader.")
    with telegram_language("uk"):
        assert review_not_made(READER_UNREADABLE, report) == (
            "Рев'ю плану: не відбулося — відповідь читача не вдалося прочитати (відповідь: /n/PLAN_REVIEW.md). Цей"
            " план не перевіряв читач.")
        assert review_not_made(READER_NOT_KEPT) == ("Рев'ю плану: не відбулося — відповідь читача не вдалося"
                                                    " зберегти. Цей план не перевіряв читач.")
    assert review_not_made(READER_NOT_KEPT) == ("Plan review: not made — the reader's answer could not be saved. This"
                                                " plan was not checked by a reader.")

def test_the_notice_that_the_held_stop_follows(catalogue_uk):
    assert review_held_stop() == ("The session's answer below does not end as its stop before code; the stop it sent"
                                  " before the review follows it.")
    with telegram_language("uk"):
        assert review_held_stop() == ("Відповідь сесії нижче не закінчується зупинкою перед кодом; після неї наведено"
                                      " зупинку, яку сесія надіслала до рев'ю.")

def test_the_block_sits_between_the_first_line_and_the_skills_text(run):
    message = waiting_message(run, 'Problem\nWaiting for "ok"', Path("/n"), review_passed())
    first, block, relayed, closing = message.split("\n\n")
    assert first.endswith("waiting for your answer: reply or tap below")
    assert block == "Plan review: no findings." and relayed.startswith("Problem")
    assert closing.startswith("Notes: /n")

def test_without_a_block_the_messages_are_as_before(run):                # guard
    for message in (waiting_message(run, "Which screen?", Path("/n")),
                    waiting_message(run, "Which screen?", Path("/n"), "")):
        first, relayed, closing = message.split("\n\n")        # three paragraphs, as today: no empty one
        assert relayed == "Which screen?" and closing.startswith("Notes: /n") and "Plan review" not in message

def test_the_wrote_code_message_offers_to_publish(run):
    run.reason = WROTE_CODE
    message = wrote_code_message(run, "ACME-1 | fixed | needs user: no\nreport", Path("/n"), review_passed())
    assert message.splitlines()[0].endswith("stopped, waiting for you: the session wrote code before the plan"
                                            " was approved")
    assert "Plan review: no findings." in message
    assert message.endswith("Approve publishes the change as it is; a reply goes to the session; Drop ends the run.")

def test_cleaves_stop_in_the_review_step_offers_no_words_for_the_session(run):
    run.phase, run.reason = "review", "session failed: boom"
    assert cleave_stop_message(run).endswith("Approve or a reply continues the plan review (a reply is not passed"
                                             " to the session); Drop ends the run.")
    run.phase = "work"
    assert cleave_stop_message(run).endswith("a reply goes to the session; Drop ends the run.")     # guard

def test_in_ukrainian_the_findings_block_counts_in_ukrainian_and_marks_the_title(catalogue_uk):
    with telegram_language("uk"):
        block = review_findings(TITLES[:1], {}, Path("/n/R.md"))
    assert block.startswith("Рев'ю плану: 1 зауваження")
    assert marked_texts(block) == [TITLES[0]]
