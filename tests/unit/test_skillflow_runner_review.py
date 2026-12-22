# tests/unit/test_skillflow_runner_review.py — the runner holds a plan stop and has it read
from __future__ import annotations

import asyncio
import copy
import json
import logging
from pathlib import Path

import pytest

from integrations.llm.claude_code_adapter import QuotaExhaustedError
from integrations.llm.llm_interface import LLMResponse
from orchestrator.skillflow.checkout import CheckoutError
from orchestrator.skillflow.messages import WROTE_CODE
from orchestrator.skillflow.planreview import PLAN_FILES, plan_hash
from orchestrator.skillflow.prompts import CONTINUE, CUT_PREFIX, review_answer_prompt
from orchestrator.skillflow.replies import SkillReplies
from orchestrator.skillflow.runner import LOGIN_BACKOFF
from tests.unit.skillflow_rig import CHAT_ID, NOW, Rig
from tests.unit.test_skillflow_planreview import FINDINGS
from tests.unit.test_skillflow_runner import IN_TWO_HOURS, LOGIN, TIMEOUT

STOP = 'Problem\nthe cause\n\nWaiting for "ok"'
PASS = "Status: PASS"


def readers(rig):
    """The reader's calls, in order."""
    return [call for call in rig.llm.calls if "--restricted" in call["extra_args"]]


def reply(rig, run, text="the login screen"):
    """The operator's text reply, moved as replies._move moves it."""
    rig.store.claim(run.id, ("waiting",), NOW, "queued", pending=text, approved=False, phase="work", deferrals=0)


def stored_before(rig, **fields):
    """The rig's run as a version before the plan review stored it: its session started, and no review and no
    session costs in its row."""
    [run] = rig.store.in_states(("queued",))
    run.session_id, run.session_started = "sid-1", True
    for name, value in fields.items():
        setattr(run, name, value)
    rig.store.save(run, NOW)
    [data] = rig.store._conn.execute("SELECT data FROM skill_runs WHERE id = ?", (run.id,)).fetchone()
    data = {k: v for k, v in json.loads(data).items() if k not in ("review", "session_cost_usd", "reader_cost_usd")}
    rig.store._conn.execute("UPDATE skill_runs SET data = ? WHERE id = ?", (json.dumps(data), run.id))
    return run


async def test_a_plan_stop_is_read_before_the_operator_gets_it(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, "Status: PASS"])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    author, reader = rig.llm.calls
    assert "--restricted" in reader["extra_args"] and "--restricted" not in author["extra_args"]
    assert reader["prompt"].startswith("Run Cleave's skill `cleave:review-plan` with the Skill tool. "
                                       "Arguments: `ACME-1 fix-this`")
    assert "Plan files there: `PLAN.md`" in reader["prompt"] and STOP in reader["prompt"]
    assert reader["extra_args"][reader["extra_args"].index("--plugin-dir") + 1] == str(rig.plugin_source)
    assert (run.state, run.phase) == ("waiting", "work")
    assert run.review["held"] == "" and run.review["stop_sent"] is True
    assert run.review["reviewed"] == plan_hash(rig.notes, "cleave:fix-this")
    sent = rig.notifier.sent[-1]
    assert sent.buttons and len(rig.notifier.sent) == 1          # nothing went out before the review
    assert sent.text.index("Plan review: no findings.") < sent.text.index("Problem")
    assert (rig.notes / "PLAN_REVIEW.md").read_text() == "Status: PASS"


async def test_the_reader_gets_the_runs_environment_file(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, PASS])
    run = await rig.go()
    [reader] = readers(rig)
    skill_dir = rig.runs_dir / run.id / "plugin" / "skills" / "fix-this"
    assert reader["add_dirs"] == [str(skill_dir)]
    assert f"- The repo's environment facts: `{skill_dir / 'environment.md'}`" in reader["prompt"]


async def test_the_reader_does_not_hold_the_build_slot(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, PASS])
    rig.llm.on_call = lambda: rig.seen.append(rig.slot.locked())
    await rig.go()
    assert rig.seen == [True, False] and not rig.slot.locked()


def _plan_review_off(rig):
    rig.repo.cfg.skill_flow.plan_review = False


@pytest.mark.parametrize("cleave, mode, setup, text", [
    (True, "auto", None, STOP),
    (False, "manual", None, STOP),
    (True, "manual", _plan_review_off, STOP),
    (True, "manual", None, f"ACME-1 | stopped: low-confidence | needs user: yes\n{STOP}"),
], ids=["unattended", "repos-own-skill", "plan-review-off", "status-line"])
async def test_no_review_for_a_run_or_a_turn_it_does_not_cover(tmp_path, cleave, mode, setup, text):     # guard
    rig = Rig(tmp_path, mode=mode, cleave=cleave, texts=[text])
    rig.plan("PLAN.md", "the fix")
    if setup:
        setup(rig)
    await rig.go()
    assert len(rig.llm.calls) == 1 and rig.notifier.sent
    assert all("Plan review" not in m.text for m in rig.notifier.sent)


async def test_a_wait_that_is_no_plan_stop_says_so(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=["Which screen?"])
    run = await rig.go()
    assert len(rig.llm.calls) == 1 and (run.state, run.phase) == ("waiting", "work")
    assert "Plan review: none — this message is not the skill's stop before code." in rig.notifier.sent[-1].text


async def test_the_none_line_ends_with_the_first_stop_sent(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, PASS, "Which module?"])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    reply(rig, run)
    run = await rig.go()
    text = rig.notifier.sent[-1].text
    assert run.state == "waiting" and "Which module?" in text and "Plan review" not in text


async def test_an_unchanged_plan_is_not_read_twice(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, PASS, STOP])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    reply(rig, run)
    run = await rig.go()
    assert len(rig.llm.calls) == 3 and len(readers(rig)) == 1
    assert (run.state, run.phase) == ("waiting", "work")
    assert "Plan review: this plan was already reviewed." in rig.notifier.sent[-1].text


async def test_a_plan_changed_after_the_operators_reply_is_read_again(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, PASS, STOP, PASS])
    rig.plan("PLAN.md", "the fix")
    rig.llm.after_call[2] = lambda: rig.plan("PLAN.md", "the fix, on the login screen")
    run = await rig.go()
    reply(rig, run)
    run = await rig.go()
    first, second = readers(rig)
    assert (first["raw_stream_path"].name, second["raw_stream_path"].name) == ("stream-1.jsonl", "stream-2.jsonl")
    assert "Plan review: no findings." in rig.notifier.sent[-1].text
    assert run.review["reviewed"] == plan_hash(rig.notes, "cleave:fix-this")


async def test_a_stop_without_any_plan_file_is_read_once(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, PASS, STOP])
    run = await rig.go()
    [reader] = readers(rig)
    assert "Plan files there: none" in reader["prompt"]
    reply(rig, run)
    await rig.go()
    assert len(rig.llm.calls) == 3 and len(readers(rig)) == 1
    assert "Plan review: this plan was already reviewed." in rig.notifier.sent[-1].text


async def test_an_earlier_runs_plan_and_worktree_change_nothing(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=["Which screen?"])
    rig.plan("PLAN.md", "an earlier run's fix")
    assert rig.worktree.is_dir()
    run = await rig.go()
    assert readers(rig) == [] and (run.state, run.phase) == ("waiting", "work")
    assert "Plan review: none" in rig.notifier.sent[-1].text


async def test_a_reader_that_fails_once_is_run_again(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, RuntimeError("boom"), PASS])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    assert len(rig.llm.calls) == 3 and len(readers(rig)) == 2 and run.review["readers"] == 2
    assert run.state == "waiting" and "Plan review: no findings." in rig.notifier.sent[-1].text


async def test_a_reader_that_fails_twice_leaves_the_plan_unreviewed(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True,
              texts=[STOP, RuntimeError("boom"), RuntimeError("boom"), STOP, PASS])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    sent = rig.notifier.sent[-1]
    assert ("Plan review: not made — the reader's session failed. This plan was not checked by a reader."
            in sent.text)
    assert (run.state, run.phase) == ("waiting", "work") and sent.buttons and len(rig.notifier.sent) == 1
    assert "reviewed" not in run.review and run.review["held"] == ""
    reply(rig, run)
    run = await rig.go()                        # the same plan's next stop is read again
    assert len(readers(rig)) == 3 and "Plan review: no findings." in rig.notifier.sent[-1].text


async def test_an_answer_that_cannot_be_read_twice_says_so(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, "I think it is fine.", "Looks good."])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    assert len(readers(rig)) == 2 and run.state == "waiting"
    report = rig.notes / "PLAN_REVIEW.md"
    assert (f"Plan review: not made — the reader's answer could not be read (the answer: {report}). This plan was"
            " not checked by a reader." in rig.notifier.sent[-1].text)
    assert report.read_text() == "Looks good."             # the second answer, kept where the operator looks


async def test_an_unreadable_answer_that_cannot_be_kept_is_not_named(tmp_path, caplog):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, "I think it is fine.", "Looks good."])
    (rig.notes / "PLAN_REVIEW.md").mkdir(parents=True)
    with caplog.at_level(logging.WARNING, logger="orchestrator.skillflow.review"):
        run = await rig.go()
    assert run.state == "waiting"
    assert ("Plan review: not made — the reader's answer could not be read. This plan was not checked by a reader."
            in rig.notifier.sent[-1].text)
    assert "PLAN_REVIEW.md" in caplog.records[-1].getMessage()


async def test_a_review_file_that_cannot_be_written_counts_as_a_failed_reader(tmp_path, caplog):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, PASS, PASS])
    (rig.notes / "PLAN_REVIEW.md").mkdir(parents=True)
    with caplog.at_level(logging.WARNING, logger="orchestrator.skillflow.review"):
        run = await rig.go()
    assert len(readers(rig)) == 2 and (run.state, run.phase) == ("waiting", "work")
    assert "Plan review: not made — the reader's answer could not be saved." in rig.notifier.sent[-1].text
    assert len(caplog.records) == 2 and all(f"reader {n}'s answer not written to PLAN_REVIEW.md" in r.getMessage()
                                            for n, r in enumerate(caplog.records, 1))


async def test_a_failed_reader_leaves_its_error_in_the_log(tmp_path, caplog):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, RuntimeError("boom"), PASS])
    rig.plan("PLAN.md", "the fix")
    with caplog.at_level(logging.WARNING, logger="orchestrator.skillflow.review"):
        run = await rig.go()
    [record] = caplog.records
    assert record.levelno == logging.WARNING
    assert all(part in record.getMessage() for part in (run.id, run.scope, "ACME-1", "reader 1", "boom"))


async def test_an_unreadable_answer_leaves_its_start_in_the_log(tmp_path, caplog):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, "I think\nit is fine." + "x" * 400, PASS])
    rig.plan("PLAN.md", "the fix")
    with caplog.at_level(logging.WARNING, logger="orchestrator.skillflow.review"):
        await rig.go()
    [record] = caplog.records
    message = record.getMessage()
    assert "reader 1" in message and "I think it is fine." in message and "\n" not in message
    assert "x" * 281 in message and "x" * 282 not in message           # the first 300 characters of it


async def test_an_environment_file_that_cannot_be_checked_leaves_the_reader_without_it(tmp_path, monkeypatch, caplog):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, PASS])
    rig.plan("PLAN.md", "the fix")
    is_file = Path.is_file

    def denied(path):
        if path.name == "environment.md" and rig.runs_dir in path.parents:
            raise PermissionError(13, "Permission denied")
        return is_file(path)

    monkeypatch.setattr(Path, "is_file", denied)
    with caplog.at_level(logging.WARNING, logger="orchestrator.skillflow.review"):
        run = await rig.go()
    [reader] = readers(rig)
    assert reader["add_dirs"] == [] and "environment facts" not in reader["prompt"]
    assert (run.state, run.phase) == ("waiting", "work") and "Plan review: no findings." in rig.notifier.sent[-1].text
    assert "PermissionError" in caplog.text


async def test_a_usage_limit_during_the_reader_defers_the_run_in_its_review_step(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True,
              texts=[STOP, QuotaExhaustedError("limit", retry_at=IN_TWO_HOURS), PASS])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    assert (run.state, run.phase, run.review["held"]) == ("deferred", "review", STOP)
    assert rig.notifier.sent and all(m.buttons is None for m in rig.notifier.sent)
    rig.clock.advance(hours=3)
    run = await rig.go()
    assert "--restricted" in rig.llm.calls[2]["extra_args"] and len(rig.llm.calls) == 3
    assert (run.state, run.phase) == ("waiting", "work") and "Plan review: no findings." in rig.notifier.sent[-1].text


async def test_a_failing_login_during_the_reader_defers_it_too(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, LOGIN, PASS])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    assert (run.state, run.phase, run.reason) == ("deferred", "review", "claude login failing")
    rig.clock.t += LOGIN_BACKOFF
    run = await rig.go()
    assert "--restricted" in rig.llm.calls[2]["extra_args"] and len(rig.llm.calls) == 3
    assert (run.state, run.phase) == ("waiting", "work")


async def test_a_third_limit_in_a_row_stops_the_run_in_its_review_step(tmp_path):
    limit = QuotaExhaustedError("limit", retry_at=None)
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, limit, limit, limit, PASS])
    rig.plan("PLAN.md", "the fix")
    for _ in range(3):
        run = await rig.go()
        rig.clock.advance(hours=2)
    assert (run.state, run.phase, run.review["held"]) == ("stopped", "review", STOP)
    assert "deferred 3 times" in run.reason and rig.notifier.sent[-1].buttons
    assert "Approve or a reply continues the plan review" in rig.notifier.sent[-1].text
    rig.store.claim(run.id, ("stopped",), rig.clock.now().isoformat(), "queued", deferrals=0)
    run = await rig.go()
    assert "--restricted" in rig.llm.calls[-1]["extra_args"] and len(readers(rig)) == 4
    assert (run.state, run.phase) == ("waiting", "work") and "Plan review: no findings." in rig.notifier.sent[-1].text


async def test_a_restart_during_the_reader_starts_the_reader_again(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, asyncio.CancelledError(), PASS])
    rig.plan("PLAN.md", "the fix")
    run = rig.runner.next_run()
    with pytest.raises(asyncio.CancelledError):          # the daemon stops while the reader reads
        await rig.runner.run_job(run)
    left = rig.store.run(run.id)
    assert (left.state, left.phase, left.review["held"]) == ("running", "review", STOP) and rig.notifier.sent == []
    await rig.runner.start()
    await rig.runner.flush_outbox()
    assert rig.store.run(run.id).state == "interrupted"
    assert "interrupted by a restart at the review step" in rig.notifier.sent[-1].text
    rig.store.claim(run.id, ("interrupted",), NOW, "queued", deferrals=0)
    run = await rig.go()
    assert ["--restricted" in call["extra_args"] for call in rig.llm.calls] == [False, True, True]
    assert (run.state, run.phase) == ("waiting", "work") and "Plan review: no findings." in rig.notifier.sent[-1].text


async def test_the_readers_cost_is_added_to_the_runs(tmp_path):
    later = LLMResponse("Which module?", input_tokens=1000, output_tokens=200, cost_usd=0.8, num_turns=3)
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, PASS, later])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    assert (run.cost_usd, run.session_cost_usd, run.reader_cost_usd) == (1.0, 0.5, 0.5)
    assert (run.tokens_in, run.tokens_out, run.turns) == (2000, 400, 6)
    reply(rig, run)
    run = await rig.go()                        # the author's session reports its cumulative cost, grown to 0.8
    assert (run.cost_usd, run.tokens_in) == (1.3, 3000)


async def test_a_stored_runs_cost_is_kept(tmp_path):        # guard
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[TIMEOUT])
    stored_before(rig, cost_usd=4.0)
    run = await rig.go()
    assert (run.state, run.cost_usd) == ("stopped", 4.0)


async def test_a_run_stored_before_this_change_is_reviewed(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, PASS])
    rig.plan("PLAN.md", "the fix")
    stored_before(rig)
    run = await rig.go()
    author, reader = rig.llm.calls
    assert author["resume"] is True and "--restricted" in reader["extra_args"]
    assert (run.state, run.phase) == ("waiting", "work") and "Plan review: no findings." in rig.notifier.sent[-1].text
    assert run.review["reviewed"] == plan_hash(rig.notes, "cleave:fix-this")


# --- the author's answer to the reader's findings ---

def answered(end):
    """The author's answer turn: its answer lines, the separator, then `end`, the session's message."""
    return f"1: fixed — the key holds the user id\n2: rejected — B.kt:3 imports another class\n---\n{end}"


ANSWER = answered('Problem v2\n\nWaiting for "ok"')
FIXED_ANSWER = answered("ACME-1 | fixed | needs user: no\nthe report")


def answer_prompts(rig):
    """The two prompts an answer turn may carry: its own, and the same after a turn that was cut."""
    prompt = review_answer_prompt(FINDINGS, "ai_instructions/ACME-1", PLAN_FILES["cleave:fix-this"])
    return prompt, CUT_PREFIX + prompt


@pytest.mark.parametrize("after", [[PASS], [RuntimeError("boom"), RuntimeError("boom")], [FINDINGS, ANSWER]],
                         ids=["no-findings", "not-made", "findings"])
async def test_a_finished_review_counts_the_deferrals_in_a_row_again(tmp_path, after):
    rig = Rig(tmp_path, mode="manual", cleave=True,
              texts=[STOP, QuotaExhaustedError("limit", retry_at=IN_TWO_HOURS), *after])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    assert (run.state, run.deferrals) == ("deferred", 1)
    rig.clock.advance(hours=3)
    run = await rig.go()
    assert (run.state, run.deferrals) == ("waiting", 0)


async def test_findings_go_to_the_author_and_come_back_with_its_answers(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, FINDINGS, ANSWER])
    rig.plan("PLAN.md", "the fix")
    rig.llm.after_call[2] = lambda: rig.plan("PLAN.md", "the fix, with the user id in the key")
    run = await rig.go()
    author, reader, answer = rig.llm.calls
    assert answer["resume"] is True and answer["session_id"] == author["session_id"]
    assert answer["prompt"] == answer_prompts(rig)[0]
    text = rig.notifier.sent[-1].text
    assert len(rig.notifier.sent) == 1 and rig.notifier.sent[-1].buttons
    assert "Plan review: 2 findings" in text
    assert "1. The cache key drops the user → fixed: the key holds the user id" in text
    assert "2. The deleted file is still imported → rejected: B.kt:3 imports another class" in text
    assert "Problem v2" in text and "1: fixed" not in text.split("Problem v2")[1]
    assert (run.state, run.phase, run.review["held"], run.review["answer"]) == ("waiting", "work", "", "")
    assert run.review["reviewed"] == plan_hash(rig.notes, "cleave:fix-this")      # the plan as the author left it
    assert (rig.notes / "PLAN_REVIEW.md").read_text() == FINDINGS


@pytest.mark.parametrize("answer, changed, left", [
    (ANSWER, False, "work"),
    (answered("ACME-1 | stopped: low-confidence | needs user: yes"), False, "work"),
    (answered("ACME-1 | no app fix | needs user: no"), False, "work"),
    (FIXED_ANSWER, True, "commit"),
], ids=["waiting", "skills-stop", "no-change", "wrote-code"])
async def test_the_review_leaves_its_phase_in_the_one_save_of_the_operators_message(tmp_path, answer, changed,
                                                                                    left):     # guard
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, FINDINGS, answer])
    rig.plan("PLAN.md", "the fix")
    rig.checkout.changed = changed
    saves, save = [], rig.store.save

    def spy(run, *args, **kwargs):
        saves.append(copy.deepcopy((run.phase, run.review, run.outbox)))
        return save(run, *args, **kwargs)

    rig.store.save = spy
    await rig.go()
    span = saves[next(i for i, (phase, _, _) in enumerate(saves) if phase == "review"):]    # from the hold on
    told = [one for one in span if any("Plan review: 2 findings" in entry["text"] for entry in one[2])]
    assert len(told) == 1 and span[-1] is told[0]
    assert all((phase == "review" and review["held"]) or (phase, review, outbox) in told
               for phase, review, outbox in span)
    phase, review, _ = span[-1]
    assert (phase, review["held"], review["stop_sent"]) == (left, "", True)
    assert review["reviewed"] == plan_hash(rig.notes, "cleave:fix-this")


async def test_the_plan_the_author_changed_is_not_read_again(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, FINDINGS, ANSWER, STOP])
    rig.plan("PLAN.md", "the fix")
    rig.llm.after_call[2] = lambda: rig.plan("PLAN.md", "the fix, with the user id in the key")
    run = await rig.go()
    reply(rig, run)
    run = await rig.go()
    assert len(rig.llm.calls) == 4 and len(readers(rig)) == 1 and run.state == "waiting"
    assert "Plan review: this plan was already reviewed." in rig.notifier.sent[-1].text


async def test_a_finding_the_author_did_not_answer_says_so(tmp_path):
    answer = '1: fixed — the key holds the user id\n---\nProblem v2\n\nWaiting for "ok"'
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, FINDINGS, answer])
    rig.plan("PLAN.md", "the fix")
    await rig.go()
    lines = rig.notifier.sent[-1].text.splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("Plan review: 2 findings"))
    assert lines[first + 1] == "1. The cache key drops the user → fixed: the key holds the user id"
    assert lines[first + 2].endswith("→ no answer from the session")


HELD_NOTICE = ("The session's answer below does not end as its stop before code; the stop it sent before the review"
               " follows it.")


@pytest.mark.parametrize("answer, held", [
    (ANSWER.replace("---\n", ""), False),                         # it ends with the closing line: a stop
    (ANSWER.replace("---\n", "").replace('\n\nWaiting for "ok"', ""), True),
], ids=["a-stop", "no-stop"])
async def test_an_answer_without_a_separator_is_relayed_whole(tmp_path, answer, held):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, FINDINGS, answer])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    text = rig.notifier.sent[-1].text
    assert "1. The cache key drops the user → no answer from the session" in text
    assert "2. The deleted file is still imported → no answer from the session" in text
    assert answer in text and run.state == "waiting"
    assert (HELD_NOTICE in text, f"{answer}\n---\n{STOP}" in text) == (held, held)


async def test_an_answer_that_is_no_stop_is_followed_by_the_held_stop(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True,
              texts=[STOP, FINDINGS, "1: fixed — x\n2: rejected — y\n---\nI changed the plan."])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    sent = rig.notifier.sent[-1]
    assert sent.buttons and len(rig.notifier.sent) == 1
    lines = sent.text.splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("Plan review: 2 findings"))
    assert lines[first + 2].endswith("→ rejected: y") and lines[first + 3] == HELD_NOTICE     # the block's last line
    assert f"{HELD_NOTICE}\n\nI changed the plan.\n---\n{STOP}\n\nNotes: " in sent.text
    assert (run.state, run.phase, run.review["held"]) == ("waiting", "work", "")


@pytest.mark.parametrize("end", [
    'Problem v2\n\nWaiting for "ok"',
    "ACME-1 | stopped: low-confidence | needs user: yes\nwhy",
    "ACME-1 | no app fix | needs user: no",
], ids=["the-stop", "skills-stop", "no-change"])
async def test_an_answer_that_ends_as_a_stop_or_a_result_carries_no_held_stop(tmp_path, end):     # guard
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, FINDINGS, answered(end)])
    rig.plan("PLAN.md", "the fix")
    await rig.go()
    text = rig.notifier.sent[-1].text
    assert "Plan review: 2 findings" in text and HELD_NOTICE not in text and "the cause" not in text


async def test_the_answer_turn_may_end_as_the_skills_stop(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True,
              texts=[STOP, FINDINGS, answered("ACME-1 | stopped: low-confidence | needs user: yes\nwhy")])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    assert (run.state, run.phase, run.outcome) == ("stopped", "work", "stopped: low-confidence")
    assert (run.review["held"], run.review["answer"]) == ("", "")
    text = rig.notifier.sent[-1].text
    assert len(rig.notifier.sent) == 1 and "Plan review: 2 findings" in text and "why" in text


async def test_the_answer_turns_stop_with_a_change_is_code_written_before_the_plan_was_approved(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True,
              texts=[STOP, FINDINGS, answered("ACME-1 | stopped: low-confidence | needs user: yes\nwhy")])
    rig.plan("PLAN.md", "the fix")
    rig.checkout.changed = True
    run = await rig.go()
    assert (run.state, run.phase, run.reason) == ("stopped", "commit", WROTE_CODE)
    text = rig.notifier.sent[-1].text
    assert run.review["held"] == "" and "Plan review: 2 findings" in text and "before the plan was approved" in text


async def test_the_answer_turn_may_end_without_a_change(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True,
              texts=[STOP, FINDINGS, answered("ACME-1 | no app fix | needs user: no")])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    assert (run.state, run.phase, run.review["held"]) == ("no_change", "work", "")
    text = rig.notifier.sent[-1].text
    assert len(rig.notifier.sent) == 1 and "Plan review: 2 findings" in text and "no app fix (no change)" in text


@pytest.mark.parametrize("needs_user", ["no", "yes"])
async def test_code_written_during_the_answer_turn_is_not_published(tmp_path, needs_user):
    rig = Rig(tmp_path, mode="manual", cleave=True,
              texts=[STOP, FINDINGS, answered(f"ACME-1 | fixed | needs user: {needs_user}\nthe report"),
                     "Committed."])
    rig.plan("PLAN.md", "the fix")
    rig.checkout.changed = True
    run = await rig.go()
    assert (run.state, run.phase, run.reason) == ("stopped", "commit", WROTE_CODE)
    assert (run.outcome, run.needs_user, run.review["held"]) == ("fixed", needs_user == "yes", "")
    assert len(rig.llm.calls) == 3 and rig.checkout.pushed_shas == [] and len(rig.notifier.sent) == 1
    sent = rig.notifier.sent[-1]
    assert sent.buttons and "Plan review: 2 findings" in sent.text and "the report" in sent.text
    assert sent.text.endswith("Approve publishes the change as it is; a reply goes to the session; Drop ends the run.")
    assert "Cleave publishes it now" not in sent.text
    rig.checkout.states = [("ACME-1-fix", "")]
    rig.write_description("d")
    rig.store.claim(run.id, ("stopped",), NOW, "queued", deferrals=0)        # as Approve moves it
    run = await rig.go()
    assert rig.llm.calls[3]["prompt"].startswith("Cleave will now publish") and run.state == "pr_open"


async def test_a_failed_answer_turn_stops_the_run_in_its_review_step(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, FINDINGS, RuntimeError("boom"), ANSWER])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    assert (run.state, run.phase) == ("stopped", "review")
    assert (run.review["step"], run.review["held"]) == ("answer", STOP)
    assert rig.notifier.sent[-1].text.endswith("Approve or a reply continues the plan review (a reply is not passed to"
                                               " the session); Drop ends the run.")
    rig.store.claim(run.id, ("stopped",), NOW, "queued", deferrals=0)
    run = await rig.go()
    assert rig.llm.calls[3]["prompt"] == answer_prompts(rig)[1] and len(readers(rig)) == 1
    assert run.state == "waiting" and "Plan review: 2 findings" in rig.notifier.sent[-1].text


async def test_a_usage_limit_during_the_answer_turn_defers_in_the_review_step(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True,
              texts=[STOP, FINDINGS, QuotaExhaustedError("limit", retry_at=IN_TWO_HOURS), ANSWER])
    rig.plan("PLAN.md", "the fix")
    run = await rig.go()
    assert (run.state, run.phase, run.review["step"]) == ("deferred", "review", "answer")
    rig.clock.advance(hours=3)
    run = await rig.go()
    assert rig.llm.calls[3]["prompt"] in answer_prompts(rig) and len(readers(rig)) == 1
    assert run.state == "waiting" and "Plan review: 2 findings" in rig.notifier.sent[-1].text


async def test_a_restart_during_the_answer_turn_continues_the_answer(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, FINDINGS, asyncio.CancelledError(), ANSWER])
    rig.plan("PLAN.md", "the fix")
    run = rig.runner.next_run()
    with pytest.raises(asyncio.CancelledError):          # the daemon stops while the author answers
        await rig.runner.run_job(run)
    await rig.runner.start()
    assert rig.store.run(run.id).state == "interrupted"
    rig.store.claim(run.id, ("interrupted",), NOW, "queued", deferrals=0)
    run = await rig.go()
    assert rig.llm.calls[3]["prompt"] == answer_prompts(rig)[1] and len(readers(rig)) == 1
    assert run.state == "waiting" and "Plan review: 2 findings" in rig.notifier.sent[-1].text


async def test_a_worktree_that_cannot_be_read_keeps_the_answer_for_the_next_try(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, FINDINGS, FIXED_ANSWER])
    rig.plan("PLAN.md", "the fix")
    rig.checkout.change_error = CheckoutError("git said no")
    run = await rig.go()
    assert (run.state, run.phase, run.review["step"]) == ("stopped", "review", "relay")
    assert (run.review["answer"], run.review["held"]) == (FIXED_ANSWER, STOP) and len(rig.llm.calls) == 3
    rig.checkout.change_error, rig.checkout.changed = None, True
    rig.store.claim(run.id, ("stopped",), NOW, "queued", deferrals=0)
    run = await rig.go()
    assert len(rig.llm.calls) == 3 and (run.state, run.phase, run.reason) == ("stopped", "commit", WROTE_CODE)
    assert "Plan review: 2 findings" in rig.notifier.sent[-1].text


async def test_a_restart_while_the_answer_is_relayed_calls_no_session_again(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, FINDINGS, FIXED_ANSWER])
    rig.plan("PLAN.md", "the fix")
    rig.checkout.change_error = asyncio.CancelledError()
    run = rig.runner.next_run()
    with pytest.raises(asyncio.CancelledError):          # the daemon stops while the answer is read
        await rig.runner.run_job(run)
    await rig.runner.start()
    left = rig.store.run(run.id)
    assert (left.state, left.phase, left.review["step"], left.review["answer"]) == (
        "interrupted", "review", "relay", FIXED_ANSWER)
    rig.checkout.change_error = None
    rig.store.claim(run.id, ("interrupted",), NOW, "queued", deferrals=0)
    run = await rig.go()
    assert len(rig.llm.calls) == 3 and run.state == "no_change"
    assert "Plan review: 2 findings" in rig.notifier.sent[-1].text


# --- a tap or a reply while the review step is cut: the safety property end to end ---

async def _restart(rig):
    """The daemon stops inside the step and starts again: the run is interrupted, its message out."""
    run = rig.runner.next_run()
    with pytest.raises(asyncio.CancelledError):
        await rig.runner.run_job(run)
    await rig.runner.start()
    await rig.runner.flush_outbox()
    return rig.store.run(run.id)


async def _failed(rig):
    """A failure inside the step stops the run there."""
    return await rig.go()


async def _three_limits(rig):
    """Three usage limits in a row inside the step stop the run there."""
    for _ in range(3):
        run = await rig.go()
        rig.clock.advance(hours=2)
    return run


LIMIT = QuotaExhaustedError("limit", retry_at=None)
# The point where the step is cut: the LLM's answers after the held stop up to the cut, the checkout's error, how it is
# cut, the run's state then, and the answers the rest of the step needs.
CUTS = [
    ("reader", [asyncio.CancelledError()], None, _restart, "interrupted", [FINDINGS, ANSWER]),
    ("reader", [LIMIT, LIMIT, LIMIT], None, _three_limits, "stopped", [FINDINGS, ANSWER]),
    ("answer", [FINDINGS, asyncio.CancelledError()], None, _restart, "interrupted", [ANSWER]),
    ("answer", [FINDINGS, RuntimeError("boom")], None, _failed, "stopped", [ANSWER]),
    ("answer", [FINDINGS, LIMIT, LIMIT, LIMIT], None, _three_limits, "stopped", [ANSWER]),
    ("relay", [FINDINGS, FIXED_ANSWER], asyncio.CancelledError(), _restart, "interrupted", []),
    ("relay", [FINDINGS, FIXED_ANSWER], CheckoutError("git said no"), _failed, "stopped", []),
]
GOES_ON = "ACME-1 · The plan review continues; the stop before code comes next."
NOT_PASSED = ("ACME-1 · The plan review continues; your reply was not passed to the session. Reply to the stop before"
              " code when it comes.")


async def _approve(replies, run, message_id):
    await replies.handle_callback("sk_ok", run.id, CHAT_ID, message_id)


async def _type(replies, run, message_id):
    await replies.handle_reply(CHAT_ID, message_id, "use the other screen")


@pytest.mark.parametrize("move, answer", [(_approve, GOES_ON), (_type, NOT_PASSED)], ids=["approve", "reply"])
@pytest.mark.parametrize("point, before, change_error, cut, parked, after", CUTS, ids=[
    "reader-restart", "reader-limits", "answer-restart", "answer-failed", "answer-limits", "relay-restart",
    "relay-failed"])
async def test_nothing_but_the_findings_reaches_the_author_before_the_operators_message(
        tmp_path, move, answer, point, before, change_error, cut, parked, after):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=[STOP, *before])
    rig.plan("PLAN.md", "the fix")
    rig.checkout.change_error = change_error
    out_at_call = []                                    # the messages gone out when each LLM call started
    rig.llm.on_call = lambda: out_at_call.append(len(rig.notifier.sent))
    run = await cut(rig)
    asked = rig.notifier.sent[-1]
    assert (run.state, run.phase) == (parked, "review") and asked.buttons
    calls = len(rig.llm.calls)
    replies = SkillReplies(rig.store, rig.chat, rig.runner.wake, now=rig.clock.now)
    await move(replies, run, asked.message_id)
    moved = rig.store.run(run.id)
    assert (moved.state, moved.phase, moved.approved, moved.pending) == ("queued", "review", False, "")
    assert rig.notifier.sent[-1].text == answer
    rig.llm.items.extend(after)
    rig.checkout.change_error, rig.checkout.changed = None, True    # a working checkout; the relayed result wrote code
    run = await rig.go()
    first, *later = rig.llm.calls
    assert "--restricted" not in first["extra_args"] and first["prompt"].startswith("Run Cleave's skill")
    assert all("--restricted" in call["extra_args"] or call["prompt"] in answer_prompts(rig) for call in later)
    leaks = ("use the other screen", "The operator approved your last message", "The operator replies", CONTINUE)
    assert not [leak for call in rig.llm.calls for leak in leaks if leak in call["prompt"]]
    assert (run.approved, run.pending) == (False, "")
    told = [i for i, sent in enumerate(rig.notifier.sent) if "Plan review:" in sent.text]
    assert len(told) == 1 and told[0] >= out_at_call[-1]
    if point == "relay":
        assert len(rig.llm.calls) == calls
