# tests/unit/test_skillflow_runner.py
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from integrations.base.notifier import Button
from integrations.llm.claude_code_adapter import CLIError, QuotaExhaustedError
from integrations.llm.llm_interface import LLMResponse
from orchestrator.skillflow import publish as publish_module
from orchestrator.skillflow import runner as runner_module
from orchestrator.skillflow.build_slot import SLOTTED_BASH_TIMEOUTS, hook_command
from orchestrator.skillflow.actions import SkillActions
from orchestrator.skillflow.checkout import CheckoutError
from orchestrator.skillflow.messages import repo_tag, run_buttons
from orchestrator.skillflow.prompts import CONTINUE, CUT_PREFIX
from orchestrator.skillflow.replies import SkillReplies
from orchestrator.skillflow.runner import LOGIN_BACKOFF
from tests.unit.test_skillflow_actions import FakeMoves
from tests.unit.skillflow_rig import CHAT_ID, NOW, PR_URL, T0, TOKEN, Rig

IN_TWO_HOURS = T0 + timedelta(hours=2)
PARKED = ("approve", "drop")     # what a parked run with no moves offers
RESULT = "ACME-1 | no app fix | needs user: no"
TOO_LARGE = "ACME-1 | stopped: too-large | tested: partial | review: - | needs user: yes\nThe approved part is ready."
TIMEOUT = RuntimeError("Claude Code CLI timed out after 14400s")
LOGIN = CLIError("x", result_error="Not logged in · Please run /login")


def boom(*args, **kwargs):
    raise RuntimeError("boom")


# --- the brief's tests ---

async def test_unattended_result_without_a_change_ends_as_no_change(tmp_path):
    rig = Rig(tmp_path, texts=["ACME-1 | no app fix | tested: none | review: -, 0 findings | needs user: no"])
    run = await rig.go()
    assert (run.state, run.outcome, run.session_started) == ("no_change", "no app fix", True)
    assert rig.checkout.calls[:3] == ["prepare", "missing_files", "write_ticket"]
    call = rig.llm.calls[0]
    assert "Arguments: `ACME-1 unattended`" in call["prompt"] and call["resume"] is False
    assert call["session_id"] == run.session_id != ""
    assert "no app fix (no change)" in rig.notifier.sent[-1].text

async def test_a_result_with_no_worktree_says_where_it_looked(tmp_path):
    # A worktree_dir that is not where the skill makes its worktree would end every run as no_change.
    rig = Rig(tmp_path, texts=["ACME-1 | fixed | needs user: no"])
    rig.worktree.rmdir()
    run = await rig.go()
    assert run.state == "no_change" and f"No worktree at {rig.worktree}." in rig.notifier.sent[-1].text

async def test_a_result_with_its_worktree_there_names_none_missing(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT])
    run = await rig.go()
    assert run.state == "no_change" and "No worktree" not in rig.notifier.sent[-1].text

async def test_manual_mode_waits_for_the_operator(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Here is the plan. Reply ok."])
    run = await rig.go()
    assert run.state == "waiting" and "Arguments: `ACME-1`\n" in rig.llm.calls[0]["prompt"]
    sent = rig.notifier.sent[-1]
    assert "Here is the plan. Reply ok." in sent.text and [b.action for b in sent.buttons] == [f"sk_ok:{run.id}", f"sk_drop:{run.id}"]
    assert rig.store.anchor("-100", sent.message_id) == run.id

async def test_approval_resumes_the_same_session(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Plan. Reply ok.", "ACME-1 | no app fix | needs user: no"])
    run = await rig.go()
    rig.store.claim(run.id, ("waiting",), NOW, "queued", approved=True)
    run = await rig.go()
    second = rig.llm.calls[1]
    assert second["resume"] is True and second["session_id"] == rig.llm.calls[0]["session_id"]
    assert second["prompt"].startswith("ok\n") and run.approved is False and rig.checkout.calls.count("prepare") == 1

async def test_a_reply_text_goes_to_the_session(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Which screen?", "Plan. Reply ok."])
    run = await rig.go()
    rig.store.claim(run.id, ("waiting",), NOW, "queued", pending="the login screen")
    run = await rig.go()
    assert rig.llm.calls[1]["prompt"].startswith("The operator replies:\n\nthe login screen")
    assert (run.state, run.pending) == ("waiting", "")

async def test_the_skills_stop_parks_the_run(tmp_path):
    rig = Rig(tmp_path, texts=["ACME-1 | stopped: low-confidence | tested: none | review: - | needs user: yes\nWhy…"])
    run = await rig.go()
    assert (run.state, run.outcome, run.needs_user) == ("stopped", "stopped: low-confidence", True)
    assert "— stopped, waiting for you: low-confidence" in rig.notifier.sent[-1].text and rig.notifier.sent[-1].buttons

async def test_a_skills_stop_with_a_change_waits_in_the_commit_step(tmp_path):
    rig = Rig(tmp_path, texts=[TOO_LARGE])
    rig.checkout.changed = True
    run = await rig.go()
    assert (run.state, run.phase, run.reason, run.outcome) == (
        "stopped", "commit", "the skill stopped with a change in the worktree: too-large", "stopped: too-large")
    assert len(rig.llm.calls) == 1 and "Approve publishes the change as it is" in rig.notifier.sent[-1].text

async def test_approve_publishes_a_skills_stop_with_a_change(tmp_path):
    rig = Rig(tmp_path, texts=[TOO_LARGE, "Committed."], gates={"test": "true"})
    rig.checkout.changed, rig.checkout.states = True, [("ACME-1-fix", "")]; rig.write_description("d")
    # The commit turn of a published stop also writes these beside the description.
    rig.llm.after_call[1] = lambda: ((rig.notes / "ticket-comment.md").write_text("c"),
                                     (rig.notes / "ticket-update.md").write_text("u"))
    replies = SkillReplies(rig.store, rig.chat, rig.runner.wake, now=rig.clock.now)
    run = await rig.go()
    await replies.handle_callback("sk_ok", run.id, run.chat_id, rig.notifier.sent[-1].message_id)
    run = await rig.go()
    assert rig.llm.calls[1]["prompt"].startswith("Cleave will now publish this change.") and run.state == "pr_open"

async def test_a_reply_to_a_skills_stop_with_a_change_goes_to_the_session(tmp_path):
    rig = Rig(tmp_path, texts=[TOO_LARGE])
    rig.checkout.changed = True
    replies = SkillReplies(rig.store, rig.chat, rig.runner.wake, now=rig.clock.now)
    run = await rig.go()
    await replies.handle_reply(run.chat_id, rig.notifier.sent[-1].message_id, "keep going")
    run = rig.store.run(run.id)
    assert (run.state, run.phase, run.pending) == ("queued", "work", "keep going")

@pytest.mark.parametrize("unchanged", [
    lambda r: setattr(r.checkout, "change_error", CheckoutError("boom")),
    lambda r: setattr(r.checkout, "change_error", PermissionError("denied")),
    lambda r: setattr(r.checkout, "changed", False),
], ids=["not-read", "no-access", "no-change"])
async def test_a_skills_stop_whose_worktree_is_not_read_stops_as_before(tmp_path, unchanged):
    rig = Rig(tmp_path, texts=[TOO_LARGE])
    unchanged(rig)
    run = await rig.go()
    assert (run.state, run.phase, run.reason) == ("stopped", "work", "")

@pytest.mark.parametrize("lose_base", [
    lambda r, mp: mp.setattr(runner_module, "refusal", lambda name: f"{name!r} is not a plain branch name"),
    lambda r, mp: r.checkout.forge_branches.discard("stage"),
], ids=["refused", "gone"])
async def test_a_skills_stop_whose_base_is_lost_during_the_turn_stops_as_before(tmp_path, monkeypatch, lose_base):
    # A change that cannot be read against its base counts as none: the skill's stop still reaches the operator.
    rig = Rig(tmp_path, texts=[TOO_LARGE])
    rig.checkout.changed = True
    [run] = rig.store.in_states(("queued",))
    rig.store.claim(run.id, ("queued",), NOW, "queued", facts={**run.facts, "base_branch": "stage"})
    rig.checkout.forge_branches.add("stage")
    rig.llm.after_call[0] = lambda: lose_base(rig, monkeypatch)
    run = await rig.go()
    assert (run.state, run.phase, run.reason) == ("stopped", "work", "")

async def test_a_bare_skills_stop_with_a_change_names_no_condition(tmp_path):
    rig = Rig(tmp_path, texts=["ACME-1 | stopped | tested: none | review: - | needs user: yes"])
    rig.checkout.changed = True
    run = await rig.go()
    assert (run.state, run.phase, run.reason) == ("stopped", "commit",
                                                  "the skill stopped with a change in the worktree")

@pytest.mark.parametrize("break_it, reason", [
    (lambda r: setattr(r.checkout, "prepare_error", CheckoutError("the skill checkout has local changes: x")), "local changes"),
    (lambda r: setattr(r.checkout, "missing", ["local.properties"]), "required file missing in the skill checkout: local.properties"),
    (lambda r: r.repo.cfg.skill_flow.build_env.append("ANDROID_HOME"), "build variable ANDROID_HOME is not set"),
    (lambda r: setattr(r.vcs, "error", RuntimeError("boom")), "host facts not read: RuntimeError"),
])
async def test_a_failed_prepare_stops_before_any_session(tmp_path, break_it, reason):
    rig = Rig(tmp_path); break_it(rig)
    run = await rig.go()
    assert run.state == "stopped" and reason in run.reason and rig.llm.calls == [] and run.session_id == ""

async def test_host_facts_leave_cleaves_own_branch_and_pr_out(tmp_path):
    rig = Rig(tmp_path, texts=["ACME-1 | no app fix | needs user: no"])
    rig.checkout.branches = ["feature/ACME-1-acme-1", "ACME-1-old-try"]
    rig.vcs.prs = [(4, "ACME-1: staged", "feature/ACME-1-acme-1"), (9, "ACME-1: by hand", "ACME-1-old-try")]
    await rig.go()
    prompt = rig.llm.calls[0]["prompt"]
    assert "#9 ACME-1: by hand (ACME-1-old-try)" in prompt and "#4" not in prompt

async def test_usage_limit_defers_and_then_continues_the_session(tmp_path):
    rig = Rig(tmp_path, texts=[QuotaExhaustedError("limit", retry_at=IN_TWO_HOURS), "ACME-1 | no app fix | needs user: no"])
    run = await rig.go()
    assert (run.state, run.retry_at, run.cut, run.deferrals) == ("deferred", IN_TWO_HOURS.isoformat(), True, 1)
    assert "deferred until" in rig.notifier.sent[-1].text and rig.runner.next_run() is None
    rig.clock.advance(hours=3)
    run = await rig.go()
    again = rig.llm.calls[1]
    assert again["resume"] is True and again["prompt"].startswith(CONTINUE) and run.state == "no_change" and run.deferrals == 0

async def test_a_cut_first_turn_without_a_session_starts_cold(tmp_path):
    rig = Rig(tmp_path, texts=[QuotaExhaustedError("limit", retry_at=None), CLIError("No conversation found"),
                               "ACME-1 | no app fix | needs user: no"])
    await rig.go(); rig.clock.advance(hours=2)
    run = await rig.go()
    cold = rig.llm.calls[2]
    assert cold["resume"] is False and cold["session_id"] != rig.llm.calls[0]["session_id"]
    assert "Run this repo's skill" in cold["prompt"] and run.state == "no_change"

async def test_three_deferrals_in_a_row_stop_the_run(tmp_path):
    rig = Rig(tmp_path, texts=[QuotaExhaustedError("l", retry_at=None)] * 3)
    for _ in range(3):
        run = await rig.go(); rig.clock.advance(hours=2)
    assert run.state == "stopped" and "deferred 3 times" in run.reason

async def test_a_failed_session_stops_and_approve_tries_again(tmp_path):
    rig = Rig(tmp_path, texts=["Plan. Reply ok.", RuntimeError("Claude Code CLI timed out after 14400s"),
                               "ACME-1 | no app fix | needs user: no"], mode="manual")
    run = await rig.go(); rig.store.claim(run.id, ("waiting",), NOW, "queued", approved=True)
    run = await rig.go()
    assert run.state == "stopped" and run.reason.startswith("session failed: ") and run.approved is True
    rig.store.claim(run.id, ("stopped",), NOW, "queued")
    assert (await rig.go()).state == "no_change" and rig.llm.calls[2]["prompt"].startswith(CUT_PREFIX + "ok\n")

async def test_the_slot_is_held_only_during_the_turn(tmp_path):
    rig = Rig(tmp_path, texts=["Plan. Reply ok."], mode="manual")
    rig.llm.on_call = lambda: rig.seen.append(rig.slot.locked())
    await rig.go()
    assert rig.seen == [True] and not rig.slot.locked()
    assert rig.checkout.slot_during_prepare is False

def test_next_run_gates(tmp_path):
    rig = Rig(tmp_path)
    assert rig.runner.next_run() is not None
    for gate in ("tickets_paused", "claude_login", "forge:acme/app"):
        rig.block(gate); assert rig.runner.next_run() is None; rig.unblock(gate)

async def test_restart_interrupts_and_approve_continues_the_same_session(tmp_path):
    rig = Rig(tmp_path, texts=["ACME-1 | no app fix | needs user: no"])
    run = rig.store.in_states(("queued",))[0]
    run.state, run.session_id, run.session_started, run.phase = "running", "sid-1", True, "work"; rig.store.save(run, NOW)
    await rig.runner.start(); await rig.runner.flush_outbox()
    assert rig.store.run(run.id).state == "interrupted"
    assert "interrupted by a restart at the work step" in rig.notifier.sent[-1].text and rig.notifier.sent[-1].buttons
    rig.store.claim(run.id, ("interrupted",), NOW, "queued")
    await rig.go()
    assert rig.llm.calls[0]["resume"] is True and rig.llm.calls[0]["session_id"] == "sid-1"
    assert rig.llm.calls[0]["prompt"].startswith(CONTINUE)

async def test_telegram_down_when_a_run_parks(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Plan. Reply ok."])
    rig.notifier.fail = True
    run = await rig.go()
    assert run.state == "waiting" and run.unsent == 1 and rig.notifier.sent == []
    rig.notifier.fail = False
    await rig.runner.flush_outbox()
    assert rig.store.run(run.id).unsent == 0 and "Plan. Reply ok." in rig.notifier.sent[-1].text

async def test_an_internal_error_fails_the_run(tmp_path, monkeypatch):
    rig = Rig(tmp_path, texts=["x"])
    monkeypatch.setattr(runner_module, "read_turn_end", boom)
    run = await rig.go()
    assert (run.state, run.reason) == ("failed", "internal error: RuntimeError")

async def test_state_changes_are_emitted(tmp_path):
    rig = Rig(tmp_path, texts=["ACME-1 | no app fix | needs user: no"])
    await rig.go()
    assert [e.data["state"] for e in rig.events if e.type == "skill_run_state"] == ["running", "no_change"]


# --- the addendum's tests ---

async def test_the_key_is_filled_in_without_format(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT])
    rig.repo.cfg.skill_flow.notes_dir = "notes/{key}/{not-a-field}"
    rig.repo.cfg.skill_flow.worktree_dir = "worktrees/{key}-{0}"
    run = await rig.go()
    assert run.state == "no_change" and rig.checkout.ticket == "notes/ACME-1/{not-a-field}"
    assert ("has_change", rig.checkout.path / "worktrees/ACME-1-{0}") in rig.checkout.calls
    assert f"Notes: {rig.checkout.path / 'notes/ACME-1/{not-a-field}'}" in rig.notifier.sent[-1].text

async def test_a_reply_while_the_parked_message_goes_out_is_kept(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Plan. Reply ok."])
    run_id = rig.store.in_states(("queued",))[0].id
    rig.notifier.during = lambda: rig.store.claim(run_id, ("waiting",), NOW, "queued", pending="the login screen")
    run = await rig.go()
    assert (run.state, run.pending, run.outbox, run.unsent) == ("queued", "the login screen", [], 0)
    assert "Plan. Reply ok." in rig.notifier.sent[-1].text and run.ask_message_ids == [rig.notifier.sent[-1].message_id]

async def test_the_ask_message_ids_are_every_part_of_the_newest_message_with_buttons(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Plan.\n" * 1500, RESULT])
    run = await rig.go()
    asked = [m.message_id for m in rig.notifier.sent]
    assert len(asked) >= 2 and rig.notifier.sent[-1].buttons and run.ask_message_ids == asked
    rig.store.claim(run.id, ("waiting",), NOW, "queued", approved=True)
    run = await rig.go()
    assert run.state == "no_change" and rig.notifier.sent[-1].message_id not in asked
    assert run.ask_message_ids == asked

async def test_a_message_with_buttons_that_sends_no_part_keeps_the_ask_message_ids(tmp_path):
    rig = Rig(tmp_path)
    [run] = rig.store.in_states(("queued",))
    run.state, run.ask_message_ids, run.outbox = "waiting", [7], [{"text": " \n ", "buttons": True}]
    rig.store.save(run, NOW)
    await rig.runner.flush_outbox()
    got = rig.store.run(run.id)
    assert (got.outbox, got.ask_message_ids) == ([], [7]) and rig.notifier.sent == []

def _internal_error(rig, monkeypatch):
    monkeypatch.setattr(runner_module, "read_turn_end", boom)

@pytest.mark.parametrize("texts, setup, buttons", [
    (["Which screen?"], None, True),                                             # waiting
    (["ACME-1 | stopped: low-confidence | needs user: no"], None, True),         # the skill's stop
    ([], lambda r, m: setattr(r.checkout, "missing", ["local.properties"]), True),   # Cleave's stop
    ([RESULT], None, False),                                                     # no change
    ([QuotaExhaustedError("limit", retry_at=None)], None, False),                # the deferred line
    (["x"], _internal_error, False),                                             # the failed line
])
async def test_only_a_parked_message_carries_the_buttons(tmp_path, monkeypatch, texts, setup, buttons):
    rig = Rig(tmp_path, texts=texts)
    if setup:
        setup(rig, monkeypatch)
    run = await rig.go()
    assert rig.notifier.sent[-1].buttons == (run_buttons(run, PARKED, []) if buttons else None)

async def test_a_result_note_goes_out_once_and_the_run_goes_on_to_publish(tmp_path, monkeypatch):
    rig = Rig(tmp_path, texts=["ACME-1 | fixed | needs user: yes\nCheck the copy on the login screen."])
    rig.checkout.changed, published = True, []

    async def publish(repo, run):            # the commit step (Task 12); the failure saves the run once more
        published.append(run.phase)
        raise RuntimeError("the commit step")

    monkeypatch.setattr(rig.runner, "_publish", publish)
    run = await rig.go()
    assert published == ["commit"] and (run.state, run.phase, run.unsent) == ("failed", "commit", 0)
    assert [m.buttons for m in rig.notifier.sent] == [None, None]
    note, failed = (m.text for m in rig.notifier.sent)             # the note went out once
    assert "Check the copy on the login screen." in note
    # Nothing the operator does moves a running run: the note says so first, and ends with what comes next.
    assert note.splitlines()[0].endswith(
        "— fixed: Cleave publishes it now (commit, gates, PR); nothing to do now")
    assert "Next: the PR message" in note.splitlines()[-1]
    assert failed.splitlines()[0].endswith("— failed: internal error: RuntimeError; nothing to do now")

async def test_a_result_notes_status_line_goes_out_untranslated(tmp_path, monkeypatch):
    status = "ACME-1 | done | gates: 9/11 | tested: partial | needs user: yes"
    rig = Rig(tmp_path, texts=[f"{status}\nOpen: record the screenshot goldens."], language_of=lambda scope: "uk",
              translator=EveryWord())
    rig.checkout.changed = True

    async def publish(repo, run):
        pass

    monkeypatch.setattr(rig.runner, "_publish", publish)
    await rig.go()
    note = rig.notifier.sent[0].text
    assert f"\n\n{status}\nUK Open: record the screenshot goldens.\n\n" in note and "UK ACME-1" not in note

async def test_tokens_and_turns_add_up_and_the_cost_is_the_sessions_last_count(tmp_path):
    # The CLI's total_cost_usd counts from the session's start, a --resume included; its tokens and turns are the
    # turn's own. Seen live: 3.09, then 19.35 for a turn that spent 16.26, then 20.15 for a commit turn of 78 s.
    rig = Rig(tmp_path, mode="manual", texts=[
        LLMResponse("Plan. Reply ok.", input_tokens=1000, output_tokens=200, cost_usd=3.09, num_turns=59),
        TIMEOUT,    # a failed turn reports no cost
        LLMResponse(RESULT, input_tokens=1500, output_tokens=300, cost_usd=19.35, num_turns=76)])
    run = await rig.go()
    rig.store.claim(run.id, ("waiting",), NOW, "queued", approved=True)
    run = await rig.go()
    assert (run.state, run.cost_usd) == ("stopped", 3.09)
    rig.store.claim(run.id, ("stopped",), NOW, "queued")
    run = await rig.go()
    assert (run.tokens_in, run.tokens_out, run.cost_usd, run.turns, run.turn_count) == (2500, 500, 19.35, 135, 3)


@pytest.mark.parametrize("mode, hooked", [("manual", True), ("auto", False)])
async def test_only_a_manual_runs_session_is_kept_from_calling_the_skill_unattended(tmp_path, mode, hooked):
    rig = Rig(tmp_path, mode=mode, texts=[RESULT])
    await rig.go()
    args = rig.llm.calls[0]["extra_args"]
    settings = json.loads(Path(args[args.index("--settings") + 1]).read_text())
    assert ("hooks" in settings) is hooked

async def test_a_build_variable_gone_before_a_later_turn_stops_the_run(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Plan. Reply ok."])
    run = await rig.go()
    env = rig.llm.calls[0]["env"]
    assert env["JAVA_HOME"] == "/jdk" and env["GIT_AUTHOR_NAME"] == "Cleave Bot" and "GITHUB_TOKEN" not in env
    del rig.environ["JAVA_HOME"]
    rig.store.claim(run.id, ("waiting",), NOW, "queued", approved=True)
    run = await rig.go()
    assert (run.state, run.reason) == ("stopped", "build variable JAVA_HOME is not set in the daemon's environment")
    assert len(rig.llm.calls) == 1 and run.approved is True and rig.notifier.sent[-1].buttons

# --- the controller's follow-up: a turn that started and did not end ok is cut ---

async def test_a_failed_first_turn_is_continued_and_then_started_cold(tmp_path):
    rig = Rig(tmp_path, texts=[RuntimeError("Claude Code CLI timed out after 14400s"),
                               CLIError("No conversation found"), RESULT])
    run = await rig.go()
    assert (run.state, run.cut, run.session_started) == ("stopped", True, False)
    rig.store.claim(run.id, ("stopped",), NOW, "queued")
    run = await rig.go()
    first, resumed, cold = rig.llm.calls
    assert (resumed["prompt"], resumed["resume"], resumed["session_id"]) == (CONTINUE, True, first["session_id"])
    assert cold["resume"] is False and cold["session_id"] != first["session_id"]
    assert "Run this repo's skill" in cold["prompt"] and (run.state, run.cut) == ("no_change", False)

async def test_a_restart_in_the_first_turn_is_continued_and_then_started_cold(tmp_path):
    rig = Rig(tmp_path, texts=[asyncio.CancelledError(), CLIError("No conversation found"), RESULT])
    run = rig.runner.next_run()
    with pytest.raises(asyncio.CancelledError):          # the daemon stops in the middle of the turn
        await rig.runner.run_job(run)
    left = rig.store.run(run.id)
    assert (left.state, left.cut, left.session_started) == ("running", True, False)
    await rig.runner.start()
    rig.store.claim(run.id, ("interrupted",), NOW, "queued")
    run = await rig.go()
    first, resumed, cold = rig.llm.calls
    assert (resumed["prompt"], resumed["resume"], resumed["session_id"]) == (CONTINUE, True, first["session_id"])
    assert cold["resume"] is False and cold["session_id"] != first["session_id"]
    assert "Run this repo's skill" in cold["prompt"] and run.state == "no_change"

async def test_a_worktree_that_cannot_be_read_stops_the_run_and_approve_tries_again(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT, RESULT])
    rig.checkout.change_error = CheckoutError("git status failed: fatal: not a git repository")
    run = await rig.go()
    assert (run.state, run.reason) == ("stopped", "worktree state not read: git status failed: fatal: not a git "
                                                  "repository")
    assert rig.notifier.sent[-1].buttons == run_buttons(run, PARKED, [])
    rig.checkout.change_error = None
    rig.store.claim(run.id, ("stopped",), NOW, "queued", approved=True)
    run = await rig.go()
    assert run.state == "no_change" and rig.llm.calls[1]["resume"] is True


async def test_a_damaged_row_does_not_stall_the_loop(tmp_path, caplog):
    rig = Rig(tmp_path, texts=[RESULT])
    healthy = rig.store.in_states(("queued",))[0]
    rig.store._conn.execute(
        "INSERT INTO skill_runs (id, scope, ticket_id, state, retry_at, unsent, created_at, updated_at, data) "
        "VALUES ('damaged1', 'acme/app', 'ACME-2', 'queued', '', 1, ?, ?, '{not json')",
        ((T0 - timedelta(hours=1)).isoformat(), NOW))
    with caplog.at_level(logging.WARNING):
        assert rig.runner.next_run().id == healthy.id
        stop = asyncio.Event()
        task = asyncio.create_task(rig.runner.loop(stop))
        for _ in range(500):
            if rig.store.run(healthy.id).state == "no_change":
                break
            await asyncio.sleep(0.01)
        stop.set()
        await asyncio.wait_for(task, 5)
    assert rig.store.run(healthy.id).state == "no_change"
    assert "damaged1" in caplog.text and "cycle failed" not in caplog.text


# --- review round 1 ---

@pytest.mark.parametrize("park", ["stopped", "interrupted"])
async def test_a_reply_to_a_cut_first_turn_reaches_the_session(tmp_path, park):
    rig = Rig(tmp_path, mode="manual", texts=[TIMEOUT if park == "stopped" else asyncio.CancelledError(),
                                              "Plan. Reply ok."])
    run = rig.runner.next_run()
    if park == "stopped":
        await rig.runner.run_job(run)
    else:
        with pytest.raises(asyncio.CancelledError):      # the daemon stops in the middle of the turn
            await rig.runner.run_job(run)
        await rig.runner.start()
    rig.store.claim(run.id, (park,), NOW, "queued", pending="skip the UI tests, they hang")
    run = await rig.go()
    resumed = rig.llm.calls[1]
    assert resumed["resume"] is True and resumed["session_id"] == rig.llm.calls[0]["session_id"]
    assert resumed["prompt"].startswith(CUT_PREFIX + "The operator replies:\n\nskip the UI tests, they hang")
    assert (run.state, run.pending) == ("waiting", "")

async def test_a_cut_first_turn_without_a_reply_is_continued_with_the_bare_continue(tmp_path):
    rig = Rig(tmp_path, texts=[TIMEOUT, RESULT])
    run = await rig.go()
    rig.store.claim(run.id, ("stopped",), NOW, "queued")
    await rig.go()
    assert rig.llm.calls[1]["prompt"] == CONTINUE

async def test_a_resumed_first_turn_that_times_out_stops_and_starts_no_second_session(tmp_path):
    rig = Rig(tmp_path, texts=[QuotaExhaustedError("limit", retry_at=None), TIMEOUT, RESULT])
    await rig.go(); rig.clock.advance(hours=2)
    run = await rig.go()
    assert (run.state, run.reason) == ("stopped", "session failed: Claude Code CLI timed out after 14400s")
    first, resumed = rig.llm.calls
    assert resumed["resume"] is True and resumed["session_id"] == first["session_id"] == run.session_id

async def test_the_cold_start_reads_the_clis_words_in_any_case(tmp_path):
    rig = Rig(tmp_path, texts=[TIMEOUT, CLIError("Claude Code returned error: NO CONVERSATION FOUND with session "
                                                 "ID: x"), RESULT])
    run = await rig.go()
    rig.store.claim(run.id, ("stopped",), NOW, "queued")
    run = await rig.go()
    assert run.state == "no_change" and rig.llm.calls[2]["resume"] is False

async def test_a_run_dropped_between_next_run_and_run_job_is_skipped(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT])
    run = rig.runner.next_run()
    rig.store.claim(run.id, ("queued",), NOW, "dropped")
    await rig.runner.run_job(run)
    assert rig.store.run(run.id).state == "dropped" and rig.llm.calls == [] and rig.checkout.calls == []
    assert rig.events == []

async def test_the_limit_wait_holds_every_run_and_ends(tmp_path):
    rig = Rig(tmp_path, texts=[QuotaExhaustedError("limit", retry_at=IN_TWO_HOURS)])
    other = rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    run = await rig.go()
    assert run.state == "deferred" and rig.runner.next_run() is None
    rig.clock.advance(hours=1, minutes=59)
    assert rig.runner.next_run() is None
    rig.clock.advance(minutes=1)
    assert rig.runner.next_run().id == run.id != other.id          # the oldest first, at the reset time exactly

async def test_a_past_reset_time_is_an_hour_from_now(tmp_path):
    rig = Rig(tmp_path, texts=[QuotaExhaustedError("limit", retry_at=T0 - timedelta(minutes=5))])
    run = await rig.go()
    assert (run.state, run.retry_at, run.reason) == ("deferred", (T0 + timedelta(hours=1)).isoformat(),
                                                     "usage limit reached")

async def test_a_login_failure_defers_fifteen_minutes_and_holds_every_run(tmp_path):
    rig = Rig(tmp_path, texts=[LOGIN])
    rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    run = await rig.go()
    assert (run.state, run.reason, run.retry_at, run.cut, run.deferrals) == (
        "deferred", "claude login failing", (T0 + LOGIN_BACKOFF).isoformat(), True, 1)
    sent = rig.notifier.sent[-1]
    assert sent.buttons is None and "deferred until 10:15 UTC (claude login failing);" in sent.text
    assert rig.runner.next_run() is None
    rig.clock.advance(minutes=15)
    assert rig.runner.next_run().id == run.id

async def test_one_line_per_wait_then_the_stop_with_buttons(tmp_path):
    rig = Rig(tmp_path, texts=[QuotaExhaustedError("l", retry_at=None)] * 3)
    rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    for _ in range(3):
        await rig.go(); rig.clock.advance(hours=2)
    texts = [m.text for m in rig.notifier.sent]
    assert len(texts) == 2 and "deferred until" in texts[0] and "waiting for you: deferred 3 times" in texts[1]
    assert rig.notifier.sent[0].buttons is None and rig.notifier.sent[1].buttons
    rig.clock.advance(hours=-2)
    assert rig.runner.next_run() is None          # the third limit holds the other run too
    assert [e.data["state"] for e in rig.events] == ["running", "deferred", "running", "deferred", "running",
                                                     "stopped"]

async def test_a_deferral_after_an_approve_says_so_again(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Plan. Reply ok.", QuotaExhaustedError("l", retry_at=None),
                                              TIMEOUT, QuotaExhaustedError("l", retry_at=None)])
    run = await rig.go()
    rig.store.claim(run.id, ("waiting",), NOW, "queued", approved=True)
    run = await rig.go(); rig.clock.advance(hours=2)
    assert run.state == "deferred" and len(rig.notifier.sent) == 2
    run = await rig.go()
    assert run.state == "stopped" and len(rig.notifier.sent) == 3
    rig.store.claim(run.id, ("stopped",), rig.clock.now().isoformat(), "queued")
    run = await rig.go()
    assert (run.state, run.deferrals) == ("deferred", 2)
    assert len(rig.notifier.sent) == 4 and "deferred until" in rig.notifier.sent[-1].text

async def test_an_error_while_the_parked_message_goes_out_keeps_the_reply(tmp_path, caplog):
    rig = Rig(tmp_path, mode="manual", texts=["Plan. Reply ok."])
    run_id = rig.store.in_states(("queued",))[0].id

    async def flush(run_id_=None):
        rig.store.claim(run_id, ("waiting",), NOW, "queued", pending="the login screen")
        raise RuntimeError("boom")

    rig.runner.flush_outbox = flush
    with caplog.at_level(logging.WARNING):
        run = await rig.go()
    assert (run.state, run.pending, run.unsent) == ("queued", "the login screen", 1)
    assert [e.data["state"] for e in rig.events] == ["running", "waiting"]

async def test_a_parking_save_that_fails_ends_the_run_as_failed(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Plan. Reply ok."])
    real, failed = rig.store.save, []

    def save(run, now):
        if run.state == "waiting" and not failed:
            failed.append(run.state)
            raise sqlite3.OperationalError("database is locked")
        real(run, now)

    rig.store.save = save
    run = await rig.go()
    assert failed and (run.state, run.reason) == ("failed", "internal error: OperationalError")
    [sent] = rig.notifier.sent                     # the waiting message never stood: only the failed line
    assert "— failed: internal error: OperationalError;" in sent.text and sent.buttons is None

async def test_recover_keeps_what_was_unsent_and_adds_one_message(tmp_path):
    rig = Rig(tmp_path)
    run = rig.store.in_states(("queued",))[0]
    run.state, run.phase, run.outbox = "gates", "gates", [{"text": "note", "buttons": False}]
    rig.store.save(run, NOW)
    await rig.runner.start(); await rig.runner.start()              # a second start adds nothing
    got = rig.store.run(run.id)
    assert got.state == "interrupted" and [e["buttons"] for e in got.outbox] == [False, True]
    assert "at the gates step" in got.outbox[1]["text"] and got.reason == "daemon restarted"
    assert [e.data["state"] for e in rig.events] == ["interrupted"]

async def _until(condition, tries=300):
    for _ in range(tries):
        if condition():
            return
        await asyncio.sleep(0.01)

async def test_the_loop_sends_what_an_outbox_still_holds(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Plan. Reply ok."])
    rig.notifier.fail = True
    run = await rig.go()
    assert run.unsent == 1
    rig.notifier.fail = False
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await _until(lambda: rig.notifier.sent)
    stop.set(); await asyncio.wait_for(task, 5)
    assert rig.store.run(run.id).unsent == 0 and "Plan. Reply ok." in rig.notifier.sent[-1].text

async def test_wake_cuts_the_idle_wait_short(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT], idle_seconds=3600)
    run_id = rig.store.in_states(("queued",))[0].id
    rig.block("tickets_paused")
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await asyncio.sleep(0.05)                       # a cycle found nothing to run: it waits an hour
    rig.unblock("tickets_paused"); rig.runner.wake()
    await _until(lambda: rig.store.run(run_id).state == "no_change")
    stop.set(); await asyncio.wait_for(task, 5)
    assert rig.store.run(run_id).state == "no_change"

@pytest.mark.parametrize("state, retry_at, unsent, data, error", [
    ("deferred", "", 0, "{}", "ValueError"),                    # next_run reads the retry time
    ("deferred", "soon", 0, "{}", "ValueError"),
    ("stopped", "", 1, '{"outbox": [1]}', "TypeError"),         # flush_outbox reads the entries
    ("stopped", "", 1, '{"outbox": null}', "TypeError"),
])
async def test_a_field_of_a_wrong_shape_holds_back_only_its_own_run(tmp_path, caplog, state, retry_at, unsent,
                                                                     data, error):
    rig = Rig(tmp_path, texts=[RESULT])
    healthy = rig.store.in_states(("queued",))[0]
    rig.store._conn.execute(
        "INSERT INTO skill_runs (id, scope, ticket_id, state, retry_at, unsent, created_at, updated_at, data) "
        "VALUES ('odd1', 'acme/app', 'ACME-2', ?, ?, ?, ?, ?, ?)",
        (state, retry_at, unsent, (T0 - timedelta(hours=1)).isoformat(), NOW, data))
    stop = asyncio.Event()
    with caplog.at_level(logging.WARNING):
        task = asyncio.create_task(rig.runner.loop(stop))
        await _until(lambda: rig.store.run(healthy.id).state == "no_change")
        stop.set()
        await asyncio.wait_for(task, 5)
    assert rig.store.run(healthy.id).state == "no_change" and "cycle failed" not in caplog.text
    assert any("odd1" in r.getMessage() and error in r.getMessage() for r in caplog.records)
    if state == "stopped":                          # the damaged outbox holds back none of the healthy run's
        assert rig.store.run(healthy.id).unsent == 0 and "no app fix (no change)" in rig.notifier.sent[-1].text

async def test_a_session_error_reaches_the_reason_redacted(tmp_path, caplog):
    rig = Rig(tmp_path, texts=[CLIError(f"Claude Code returned error: the remote is https://x:{TOKEN}@github.com")])
    with caplog.at_level(logging.DEBUG):
        run = await rig.go()
    assert run.reason == "session failed: Claude Code returned error: the remote is https://x:***@github.com"
    assert TOKEN not in caplog.text and all(TOKEN not in m.text for m in rig.notifier.sent)

async def test_approve_after_a_failed_prepare_prepares_again_and_starts_the_session(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT])
    rig.vcs.error = RuntimeError("boom")
    run = await rig.go()
    assert (run.state, run.session_id, rig.checkout.calls.count("write_ticket")) == ("stopped", "", 1)
    rig.vcs.error = None
    rig.store.claim(run.id, ("stopped",), NOW, "queued", approved=True)
    run = await rig.go()
    assert run.state == "no_change" and run.session_id != "" and rig.checkout.calls.count("prepare") == 2
    [call] = rig.llm.calls
    assert call["resume"] is False and "Run this repo's skill" in call["prompt"]


# --- Task 12's addendum: Task 11's leftovers ---

async def test_a_stop_whose_save_fails_ends_the_run_as_failed(tmp_path):
    rig = Rig(tmp_path)
    rig.checkout.missing = ["local.properties"]
    real, failed = rig.store.save, []

    def save(run, now):
        if run.state == "stopped" and not failed:
            failed.append(run.state)
            raise sqlite3.OperationalError("database is locked")
        real(run, now)

    rig.store.save = save
    run = await rig.go()
    assert failed and (run.state, run.reason) == ("failed", "internal error: OperationalError")

async def test_recover_skips_a_damaged_row_and_moves_the_others(tmp_path, caplog):
    rig = Rig(tmp_path)
    healthy = rig.store.in_states(("queued",))[0]
    healthy.state = "running"; rig.store.save(healthy, NOW)
    rig.store._conn.execute(
        "INSERT INTO skill_runs (id, scope, ticket_id, state, retry_at, unsent, created_at, updated_at, data) "
        "VALUES ('odd1', 'acme/app', 'ACME-2', 'running', '', 0, ?, ?, '{\"outbox\": null}')",
        ((T0 - timedelta(hours=1)).isoformat(), NOW))
    with caplog.at_level(logging.WARNING):
        rig.runner.recover()
    assert rig.store.run(healthy.id).state == "interrupted" and rig.store.run("odd1").state == "running"
    assert any("odd1" in r.getMessage() and "TypeError" in r.getMessage() for r in caplog.records)

async def test_the_cold_start_reads_the_whole_error_text(tmp_path):
    missing = CLIError("Claude Code returned error: " + "x" * 400 + " No conversation found with session ID: s")
    rig = Rig(tmp_path, texts=[TIMEOUT, missing, RESULT])
    run = await rig.go()
    rig.store.claim(run.id, ("stopped",), NOW, "queued")
    run = await rig.go()
    assert run.state == "no_change" and rig.llm.calls[2]["resume"] is False


# --- code-review fix wave: the runner ---

async def test_a_restart_while_a_run_waits_for_the_slot_cuts_no_turn(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT])
    run = rig.runner.next_run()
    await rig.slot.acquire()                            # a staged build holds the slot
    job = asyncio.create_task(rig.runner.run_job(run))
    await _until(lambda: rig.store.run(run.id).session_id)
    await asyncio.sleep(0.05)                           # prepared, now waiting for the slot
    job.cancel()                                        # the daemon stops
    with pytest.raises(asyncio.CancelledError):
        await job
    rig.slot.release()
    left = rig.store.run(run.id)
    assert (left.state, left.cut, left.turn_count, rig.llm.calls) == ("running", False, 0, [])
    await rig.runner.start()
    rig.store.claim(run.id, ("interrupted",), NOW, "queued")
    run = await rig.go()
    [first] = rig.llm.calls
    assert first["resume"] is False and "Run this repo's skill" in first["prompt"] and run.state == "no_change"

async def test_a_new_limit_after_an_ok_turn_in_a_job_taken_from_deferred_is_told(tmp_path):
    rig = Rig(tmp_path, texts=[QuotaExhaustedError("l", retry_at=None), "ACME-1 | fixed | needs user: no",
                               QuotaExhaustedError("l", retry_at=None)])
    rig.checkout.changed, rig.checkout.states = True, [("ACME-1-fix", "")]; rig.write_description("d")
    run = await rig.go()
    assert run.state == "deferred" and len(rig.notifier.sent) == 1
    rig.clock.advance(hours=2)
    run = await rig.go()                               # the work turn ends ok; the commit turn meets a new limit
    assert (run.state, run.phase) == ("deferred", "commit")
    assert [m.text for m in rig.notifier.sent if "deferred until" in m.text] and len(rig.notifier.sent) == 2

async def test_a_message_that_fails_on_a_later_part_goes_on_where_it_stopped(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Plan.\n" * 1400])     # a waiting message of three parts
    failures = []

    def part_two_fails_twice():
        rig.notifier.fail = len(rig.notifier.sent) == 1 and len(failures) < 2
        if rig.notifier.fail:
            failures.append(1)

    rig.notifier.during = part_two_fails_twice
    run = await rig.go()
    assert (run.state, len(rig.notifier.sent), run.unsent) == ("waiting", 1, 1)
    await rig.runner.flush_outbox()                    # part 2 fails again
    await rig.runner.flush_outbox()
    texts = [m.text for m in rig.notifier.sent]
    assert len(texts) == 3 and texts.count(texts[0]) == 1 and rig.notifier.sent[-1].buttons
    got = rig.store.run(run.id)
    assert (got.unsent, got.ask_message_ids) == (0, [500, 501, 502])


# --- the language ---

async def test_runner_messages_follow_the_language(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Which screen?"], language_of=lambda scope: "uk")
    await rig.go()
    sent = rig.notifier.sent[-1]
    assert "Which screen?" in sent.text and "Reply to answer, or tap Approve to say ok." not in sent.text
    assert [b.label for b in sent.buttons] != ["Approve", "Drop"]

class EveryWord:
    """Translates every text it is given, as "UK <text>"."""

    async def translations(self, texts, language):
        return {text: f"UK {text}" for text in texts}


class CountingTranslator:
    """Translates "Plan." into a Ukrainian line that names the call it came from."""

    def __init__(self):
        self.calls = 0

    async def translations(self, texts, language):
        self.calls += 1
        return {text: text.replace("Plan.", f"План {self.calls}.") for text in texts}


async def test_the_skills_text_goes_out_translated(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Plan."], language_of=lambda scope: "uk",
              translator=CountingTranslator())
    await rig.go()
    assert "План 1." in rig.notifier.sent[-1].text and "Plan." not in rig.notifier.sent[-1].text


async def test_a_translated_message_that_fails_on_a_later_part_goes_on_with_the_same_translation(tmp_path):
    # Translated once, before its first part goes out, and kept with the run: the parts a send again skips are the
    # parts of that same text.
    translator = CountingTranslator()
    rig = Rig(tmp_path, mode="manual", texts=["Plan.\n" * 1400], language_of=lambda scope: "uk",
              translator=translator)
    failures = []

    def part_two_fails_once():
        rig.notifier.fail = len(rig.notifier.sent) == 1 and not failures
        if rig.notifier.fail:
            failures.append(1)

    rig.notifier.during = part_two_fails_once
    run = await rig.go()
    assert (run.state, len(rig.notifier.sent), run.unsent) == ("waiting", 1, 1)
    await rig.runner.flush_outbox()
    texts = [m.text for m in rig.notifier.sent]
    assert translator.calls == 1 and all("План 1." in text for text in texts)
    assert len(texts) == len(set(texts)) and rig.notifier.sent[-1].buttons
    assert rig.store.run(run.id).unsent == 0


async def test_a_message_recover_queued_goes_out_in_the_runs_language(tmp_path):
    asked = []
    rig = Rig(tmp_path, language_of=lambda scope: asked.append(scope) or "uk")
    [run] = rig.store.runs_for_ticket("acme/app", "ACME-1")
    rig.store.claim(run.id, ("queued",), NOW, "running")
    rig.runner.recover()
    await rig.runner.flush_outbox()     # the loop's flush, outside any job
    sent = rig.notifier.sent[-1]
    assert "interrupted by a restart" not in sent.text and [b.label for b in sent.buttons] != ["Approve", "Drop"]
    assert set(asked) == {"acme/app"}


# --- a run of a Cleave skill: its own copy of the plugin ---

async def test_a_cleave_skill_run_gets_its_own_plugin_before_the_session(tmp_path):
    rig = Rig(tmp_path, cleave=True, texts=["ACME-1 | no app fix | needs user: no"])
    seen = []

    def at_the_call():
        [run_dir] = rig.runs_dir.iterdir()      # the one run's: its id is known only once rig.go() took it
        seen.append((run_dir / "plugin" / "skills" / "fix-this" / "environment.md").exists())

    rig.llm.on_call = at_the_call
    run = await rig.go()
    plugin = rig.runs_dir / run.id / "plugin"
    assert (plugin / "skills" / "fix-this" / "environment.md").read_text() == rig.environment.read_text()
    assert (plugin / "skills" / "implement-this" / "SKILL.md").is_file()
    assert seen == [True] and run.state == "no_change"    # the plugin was whole when the session started


async def test_a_run_of_the_repos_own_skill_gets_no_plugin(tmp_path):            # guard
    rig = Rig(tmp_path, texts=["ACME-1 | no app fix | needs user: no"])
    run = await rig.go()
    assert not (rig.runs_dir / run.id / "plugin").exists()


async def test_a_bare_name_run_gets_no_plugin_on_a_repo_that_now_names_cleaves_skills(tmp_path):   # guard
    rig = Rig(tmp_path, texts=["ACME-1 | no app fix | needs user: no"])
    rig.repo.cfg.skill_flow.bug_skill = "cleave:fix-this"          # the config changed after the run was stored
    run = await rig.go()
    # Not stopped: an implementation that went by the config would stop here for want of an environment file.
    assert (run.skill, run.state) == ("fix-this", "no_change") and len(rig.llm.calls) == 1
    assert not (rig.runs_dir / run.id / "plugin").exists()


async def test_every_turn_of_a_cleave_skill_run_loads_its_plugin(tmp_path):
    rig = Rig(tmp_path, mode="manual", cleave=True, texts=["Which screen?", "Plan. Reply ok."])
    run = await rig.go()
    rig.store.claim(run.id, ("waiting",), NOW, "queued", pending="the login screen")
    run = await rig.go()
    assert [call["extra_args"][-2:] for call in rig.llm.calls] == [["--plugin-dir", str(rig.runs_dir / run.id / "plugin")]] * 2
    assert rig.llm.calls[0]["prompt"].startswith("Run Cleave's skill `cleave:fix-this`") and rig.llm.calls[1]["resume"] is True


async def test_a_bare_name_run_loads_no_plugin_whatever_the_config_names_now(tmp_path):     # guard
    rig = Rig(tmp_path, texts=["ACME-1 | no app fix | needs user: no"])
    rig.repo.cfg.skill_flow.bug_skill = "cleave:fix-this"
    await rig.go()
    assert all("--plugin-dir" not in call["extra_args"] for call in rig.llm.calls)
    assert rig.llm.calls[0]["prompt"].startswith("Run this repo's skill `fix-this`")


@pytest.mark.parametrize("break_it, reason", [
    (lambda r: r.environment.unlink(), "environment file not found: app.environment.md"),
    (lambda r: setattr(r.repo.cfg.skill_flow, "environment_path", ""),
     "no environment_file in the repo's config for the skill cleave:fix-this"),
    (lambda r: shutil.rmtree(r.plugin_source), "Cleave's skills not copied for the run: FileNotFoundError"),
])
async def test_a_cleave_skill_run_without_its_environment_file_stops_before_any_session(tmp_path, break_it, reason):
    rig = Rig(tmp_path, cleave=True); break_it(rig)
    run = await rig.go()
    assert run.state == "stopped" and run.reason == reason and rig.llm.calls == [] and run.session_id == ""
    assert not (rig.runs_dir / run.id / "plugin").exists()


async def test_an_environment_file_that_cannot_be_checked_stops_the_run(tmp_path, monkeypatch):
    rig = Rig(tmp_path, cleave=True)
    is_file = Path.is_file

    def refused(path):
        # As under a directory that cannot be searched; a file standing for a directory only reads as missing on macOS.
        if path == rig.environment:
            raise PermissionError(13, "Permission denied", str(path))
        return is_file(path)

    monkeypatch.setattr(Path, "is_file", refused)
    run = await rig.go()
    assert (run.state, run.reason) == ("stopped", "environment file not read: app.environment.md (PermissionError)")
    assert run.session_id == "" and rig.llm.calls == [] and not (rig.runs_dir / run.id / "plugin").exists()


async def test_approve_after_the_file_is_back_prepares_again(tmp_path):
    rig = Rig(tmp_path, cleave=True, texts=[RESULT])
    rig.environment.unlink()
    run = await rig.go()
    assert (run.state, run.reason, run.session_id) == ("stopped", "environment file not found: app.environment.md", "")
    rig.environment.write_text("base branch: main\n")
    rig.store.claim(run.id, ("stopped",), NOW, "queued", approved=True)
    run = await rig.go()
    assert run.state == "no_change" and run.session_id != "" and rig.checkout.calls.count("prepare") == 2
    [call] = rig.llm.calls
    assert call["resume"] is False
    plugin = rig.runs_dir / run.id / "plugin"
    assert (plugin / "skills" / "fix-this" / "environment.md").read_text() == "base branch: main\n"


# --- the live message ---

async def test_a_waiting_runs_message_is_adopted_with_its_buttons(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Which screen?"], live=True)
    run = await rig.go()
    [sent] = rig.notifier.sent
    row = rig.live.row(CHAT_ID, "acme/app:ACME-1")
    assert (row.owner, row.message_ids) == (f"run:{run.id}", [sent.message_id])
    assert row.parts == [sent.text]
    assert row.buttons == run_buttons(run, PARKED, [])

async def test_the_result_note_is_not_adopted_and_the_pr_message_is(tmp_path):
    result = "ACME-1 | fixed | needs user: yes\nCheck the copy on the login screen."
    rig = Rig(tmp_path, texts=[result, "Committed."], live=True)
    rig.checkout.changed, rig.checkout.states = True, [("ACME-1-fix", "")]
    rig.write_description("d")
    run = await rig.go()
    note, pr = rig.notifier.sent
    assert run.state == "pr_open" and "Check the copy on the login screen." in note.text
    # The note stays an ordinary message: the PR message that follows does not delete it unread.
    assert rig.live.row(CHAT_ID, "acme/app:ACME-1") is None and rig.notifier.deleted == []
    row = rig.live.row(CHAT_ID, "acme/app#5")
    assert (row.owner, row.message_ids) == (f"run:{run.id}", [pr.message_id])

async def test_a_worktree_left_line_after_the_pr_message_leaves_it_live(tmp_path):
    rig = Rig(tmp_path, live=True)
    [run] = rig.store.in_states(("queued",))
    run.state, run.pr_number, run.pr_url, run.released = "pr_open", 5, PR_URL, True
    run.outbox = [{"text": "ACME-1 · draft PR opened", "buttons": False}]
    rig.store.save(run, NOW)
    await rig.runner.flush_outbox()
    rig.checkout.remove_answer = "contains modified or untracked files"
    await rig.runner.sweep_dropped(); await rig.runner.flush_outbox()
    pr, line = rig.notifier.sent
    assert "worktree left at" in line.text and rig.notifier.deleted == []
    assert rig.live.row(CHAT_ID, "acme/app#5").message_ids == [pr.message_id]

async def test_a_message_in_three_parts_is_adopted_once_after_the_third(tmp_path, monkeypatch):
    rig = Rig(tmp_path, mode="manual", texts=["Plan.\n" * 1400], live=True)   # three parts
    adopted, real, failures = [], rig.live.adopt, []

    async def adopt(chat_id, subject, message_ids, parts, buttons, **kwargs):
        adopted.append(list(message_ids))
        return await real(chat_id, subject, message_ids, parts, buttons, **kwargs)

    def part_two_fails_once():
        rig.notifier.fail = len(rig.notifier.sent) == 1 and not failures
        if rig.notifier.fail:
            failures.append(1)

    monkeypatch.setattr(rig.live, "adopt", adopt)
    rig.notifier.during = part_two_fails_once
    run = await rig.go()
    assert len(rig.notifier.sent) == 1 and adopted == []
    assert rig.live.row(CHAT_ID, "acme/app:ACME-1") is None
    await rig.runner.flush_outbox()
    assert adopted == [[500, 501, 502]]
    row = rig.live.row(CHAT_ID, "acme/app:ACME-1")
    assert row.message_ids == [500, 501, 502] and row.parts == [m.text for m in rig.notifier.sent]
    assert row.buttons == run_buttons(run, PARKED, [])

async def test_a_deferred_line_leaves_the_approved_question_live_with_its_drop(tmp_path):
    limit = QuotaExhaustedError("limit", retry_at=None)
    rig = Rig(tmp_path, mode="manual", texts=["Which screen?", limit], live=True)
    run = await rig.go()
    [question] = rig.notifier.sent
    replies = SkillReplies(rig.store, rig.chat, rig.runner.wake, now=rig.clock.now)
    await replies.handle_callback("sk_ok", run.id, CHAT_ID, question.message_id)
    run = await rig.go()
    deferred = rig.notifier.sent[-1]
    assert run.state == "deferred" and "deferred until" in deferred.text
    assert len(rig.notifier.sent) == 2 and rig.notifier.deleted == []      # beside the question
    row = rig.live.row(CHAT_ID, "acme/app:ACME-1")
    assert row.message_ids == [question.message_id]
    assert row.buttons == [Button("Drop", f"sk_drop:{run.id}")]
    await replies.handle_callback("sk_drop", run.id, CHAT_ID, question.message_id)
    assert rig.store.run(run.id).state == "dropped"
    assert rig.live.row(CHAT_ID, "acme/app:ACME-1").buttons == []


# --- what the run showed, and when it entered its state ---

def _stored(rig):
    [run] = rig.store.runs_for_ticket("acme/app", "ACME-1")
    return run


def _at(minutes):
    return (T0 + timedelta(minutes=minutes)).isoformat()


async def test_the_question_as_sent_is_what_the_run_showed(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Which screen?"])
    rig.clock.advance(minutes=1)
    await rig.go()
    run = _stored(rig)
    assert run.state == "waiting" and "Which screen?" in rig.notifier.sent[-1].text
    assert run.shown == {"text": rig.notifier.sent[-1].text, "at": _at(1)}


async def test_the_translation_is_what_the_run_showed(tmp_path):
    rig = Rig(tmp_path, mode="manual", texts=["Plan."], language_of=lambda scope: "uk",
              translator=CountingTranslator())
    await rig.go()
    shown = _stored(rig).shown["text"]
    assert shown == rig.notifier.sent[-1].text and "План 1." in shown and "Plan." not in shown


async def test_shown_survives_the_runners_next_save(tmp_path):
    rig = Rig(tmp_path, mode="manual")
    run = rig.store.claim(_stored(rig).id, ("queued",), NOW, "running")
    await rig.runner._park(run, "waiting", "", lambda r: "Which screen?", buttons=True)
    rig.clock.advance(minutes=1)
    rig.runner._save(run)                    # the runner's own object, saved again after the question went out
    assert _stored(rig).shown == {"text": rig.notifier.sent[-1].text, "at": NOW}


async def test_a_line_sent_while_the_run_goes_on_is_not_shown(tmp_path):
    result = "ACME-1 | fixed | needs user: yes\nCheck the copy on the login screen."
    rig = Rig(tmp_path, texts=[result, "Committed."])
    rig.checkout.changed, rig.checkout.states = True, [("ACME-1-fix", "")]
    rig.write_description("d")
    at_commit = []
    rig.llm.after_call[1] = lambda: at_commit.append(_stored(rig).shown)     # the result note is out by then
    run = await rig.go()
    note, pr = rig.notifier.sent
    assert "Check the copy on the login screen." in note.text and at_commit == [{}]
    assert run.state == "pr_open" and run.shown["text"] == pr.text


async def test_a_deferred_line_is_not_shown(tmp_path):
    limit = QuotaExhaustedError("limit", retry_at=None)
    rig = Rig(tmp_path, mode="manual", texts=["Which screen?", limit])
    run = await rig.go()
    [question] = rig.notifier.sent
    rig.store.claim(run.id, ("waiting",), NOW, "queued", approved=True)
    rig.clock.advance(minutes=1)
    run = await rig.go()
    assert run.state == "deferred" and "deferred until" in rig.notifier.sent[-1].text
    assert run.shown == {"text": question.text, "at": NOW}


async def test_the_pr_message_that_leaves_tracker_writes_is_shown(tmp_path):
    rig = Rig(tmp_path, texts=["ACME-1 | fixed | needs user: no", "Committed."], standalone=True)
    rig.checkout.changed, rig.checkout.states = True, [("ACME-1-fix", "")]
    rig.write_description("d")
    rig.tracker.fail_transition = True       # the writes left to the operator: the PR message is sent not live
    run = await rig.go()
    [pr] = rig.notifier.sent
    assert "tracker writes left to you" in pr.text and run.shown["text"] == pr.text


async def test_the_recovery_message_is_shown_once_sent(tmp_path):
    rig = Rig(tmp_path)
    run = rig.store.claim(_stored(rig).id, ("queued",), NOW, "running")
    rig.runner.recover()
    assert _stored(rig).shown == {}
    rig.clock.advance(minutes=1)
    await rig.runner.flush_outbox()
    sent = rig.notifier.sent[-1]
    assert "interrupted by a restart" in sent.text
    assert rig.store.run(run.id).shown == {"text": sent.text, "at": _at(1)}


def _record_saves(rig):
    """Every save of a run object, as (state, state_at, updated_at) of the row it wrote."""
    real, saves = rig.store.save, []

    def save(run, now):
        real(run, now)
        stored = rig.store.run(run.id)
        saves.append((stored.state, stored.state_at, stored.updated_at))

    rig.store.save = save
    return saves


async def test_the_runner_moves_state_at_only_with_the_state(tmp_path, monkeypatch):
    # queued → running → waiting; a save in the same state (the turn's count, its cost) leaves state_at.
    (tmp_path / "a").mkdir()
    rig = Rig(tmp_path / "a", mode="manual", texts=["Which screen?"])
    saves = _record_saves(rig)
    rig.llm.on_call = lambda: rig.clock.advance(minutes=1)
    assert _stored(rig).state_at == NOW
    rig.clock.advance(minutes=1)
    await rig.go()
    assert ("running", _at(1), _at(1)) in saves and ("running", _at(1), _at(2)) in saves
    assert list(dict.fromkeys((state, at) for state, at, _ in saves)) == [("running", _at(1)), ("waiting", _at(2))]

    # running → gates (publish's own change), and a second gates step of a run already in its gates (the branch
    # moved while the gates ran) leaves state_at.
    (tmp_path / "b").mkdir()
    rig = Rig(tmp_path / "b", texts=["ACME-1 | fixed | needs user: no", "Committed."], gates={"test": "true"})
    rig.checkout.changed, rig.checkout.states = True, [("ACME-1-fix", "")]
    rig.write_description("d")
    saves = _record_saves(rig)
    rig.llm.on_call = lambda: rig.clock.advance(minutes=1)
    real, gate_runs = publish_module.run_gates, []

    async def run_gates(worktree, commands, env, **kwargs):
        gate_runs.append(1)
        rig.clock.advance(minutes=1)
        if len(gate_runs) == 1:
            rig.checkout.sha = "c" * 40      # a commit made while the gates ran
        return await real(worktree, commands, env, **kwargs)

    monkeypatch.setattr(publish_module, "run_gates", run_gates)
    rig.clock.advance(minutes=1)
    run = await rig.go()
    assert (run.state, run.gated_sha, len(gate_runs)) == ("pr_open", "c" * 40, 2)
    assert list(dict.fromkeys((state, at) for state, at, _ in saves)) == [
        ("running", _at(1)), ("gates", _at(3)), ("pr_open", _at(5))]
    assert {updated for state, _, updated in saves if state == "gates"} == {_at(3), _at(4), _at(5)}


async def test_the_worktree_line_of_the_sweep_is_not_shown(tmp_path):
    rig = Rig(tmp_path, texts=["ACME-1 | stopped: low-confidence | tested: none | review: - | needs user: yes\nWhy…"])
    run = await rig.go()
    stop = rig.notifier.sent[-1]
    assert run.state == "stopped" and run.shown == {"text": stop.text, "at": NOW}
    rig.store.claim(run.id, ("stopped",), NOW, "dropped")
    rig.checkout.remove_answer = "contains modified or untracked files"
    rig.clock.advance(minutes=1)
    await rig.runner.sweep_dropped(); await rig.runner.flush_outbox()
    assert "worktree left at" in rig.notifier.sent[-1].text
    assert rig.store.run(run.id).shown == {"text": stop.text, "at": NOW}

async def test_the_runner_takes_no_run_once_its_stop_is_set_during_the_outbox(tmp_path):
    """The restart sets the stop event while the outbox goes out: the queued run is not taken, to be cut."""
    rig = Rig(tmp_path, texts=[RESULT])
    run_id = rig.store.in_states(("queued",))[0].id
    stop = asyncio.Event()
    asked: list[str] = []

    async def flush():
        stop.set()

    def next_run():
        asked.append("next_run")
        return None

    rig.runner.flush_outbox = flush
    rig.runner.next_run = next_run
    await asyncio.wait_for(rig.runner.loop(stop), 5)
    assert asked == [] and rig.store.run(run_id).state == "queued"


# --- runs worked at once ---

async def test_the_loop_works_up_to_the_projects_limit_of_runs_at_once_the_oldest_first(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT, *(f"ACME-{n} | no app fix | needs user: no" for n in (2, 3))], limit=2, builds=2)
    second = rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    third = rig.add_run("ACME-3", (T0 + timedelta(minutes=2)).isoformat())
    rig.llm.holds = {0: asyncio.Event(), 1: asyncio.Event()}
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await _until(lambda: rig.llm.active == 2)
    await asyncio.sleep(0.05)                              # a few idle cycles: the third waits for room
    assert len(rig.llm.calls) == 2 and rig.store.run(third.id).state == "queued"
    rig.llm.holds[0].set()
    await _until(lambda: rig.store.run(third.id).state == "no_change")
    rig.llm.holds[1].set()
    await _until(lambda: rig.store.run(second.id).state == "no_change")
    stop.set(); await asyncio.wait_for(task, 5)
    assert rig.llm.peak == 2 and [run.state for run in rig.store.in_states(("no_change",))] == ["no_change"] * 3

async def test_the_projects_limit_is_read_for_each_run(tmp_path):
    limits = {"acme": 1}
    rig = Rig(tmp_path, texts=[RESULT, "ACME-2 | no app fix | needs user: no"], builds=2)
    rig.runner._limit_of = lambda project_id: limits[project_id]
    second = rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    rig.llm.holds = {0: asyncio.Event()}
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await _until(lambda: rig.llm.active == 1)
    await asyncio.sleep(0.05)
    assert rig.store.run(second.id).state == "queued"
    limits["acme"] = 2; rig.runner.wake()                  # the limit, as asked again, is higher
    await _until(lambda: rig.store.run(second.id).state == "no_change")
    rig.llm.holds[0].set()
    stop.set(); await asyncio.wait_for(task, 5)

async def test_two_runs_of_one_ticket_never_work_at_once(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT, RESULT], limit=3, builds=3)
    again = rig.add_run("ACME-1", (T0 + timedelta(minutes=1)).isoformat())
    rig.llm.holds = {0: asyncio.Event()}
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await _until(lambda: rig.llm.active == 1)
    await asyncio.sleep(0.05)
    assert len(rig.llm.calls) == 1 and rig.store.run(again.id).state == "queued"
    rig.llm.holds[0].set()
    await _until(lambda: rig.store.run(again.id).state == "no_change")
    stop.set(); await asyncio.wait_for(task, 5)
    assert rig.llm.peak == 1

async def test_a_run_in_flight_is_never_taken_again(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT], limit=3, builds=3)
    rig.llm.holds = {0: asyncio.Event()}
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await _until(lambda: rig.llm.active == 1)
    await asyncio.sleep(0.05)
    assert len(rig.llm.calls) == 1 and rig.checkout.calls.count("prepare") == 1
    rig.llm.holds[0].set()
    stop.set(); await asyncio.wait_for(task, 5)

async def test_a_limit_one_run_meets_starts_no_new_run_and_lets_the_others_finish(tmp_path):
    rig = Rig(tmp_path, texts=[QuotaExhaustedError("limit", retry_at=IN_TWO_HOURS),
                               "ACME-2 | no app fix | needs user: no"], limit=2, builds=2)
    second = rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    third = rig.add_run("ACME-3", (T0 + timedelta(minutes=2)).isoformat())
    rig.llm.holds = {1: asyncio.Event()}                   # the second run's turn goes on past the limit
    [first] = rig.store.runs_for_ticket("acme/app", "ACME-1")
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await _until(lambda: rig.store.run(first.id).state == "deferred")
    await asyncio.sleep(0.05)                              # idle cycles with room for one more run
    assert rig.store.run(third.id).state == "queued"
    rig.llm.holds[1].set()
    await _until(lambda: rig.store.run(second.id).state == "no_change")
    await asyncio.sleep(0.05)
    stop.set(); await asyncio.wait_for(task, 5)
    assert rig.store.run(second.id).state == "no_change" and rig.store.run(third.id).state == "queued"

async def test_whether_a_run_was_taken_from_deferred_is_its_own(tmp_path):
    # The first run's wait was told; the second's is new and must be told, whichever job saw its limit last.
    rig = Rig(tmp_path, texts=[QuotaExhaustedError("l", retry_at=IN_TWO_HOURS)] * 2, limit=2, builds=2)
    [first] = rig.store.in_states(("queued",))
    first.state, first.retry_at = "deferred", (T0 - timedelta(minutes=1)).isoformat()
    first.session_id, first.session_started, first.deferrals = "sid-1", True, 1
    rig.store.save(first, NOW)
    second = rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    rig.llm.holds = {0: asyncio.Event()}                   # the first run's limit comes after the second job started
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await _until(lambda: rig.store.run(second.id).state == "deferred")
    rig.llm.holds[0].set()
    await _until(lambda: rig.store.run(first.id).state == "deferred" and rig.store.run(first.id).unsent == 0)
    stop.set(); await asyncio.wait_for(task, 5)
    told = [m.text for m in rig.notifier.sent if "deferred until" in m.text]
    assert len(told) == 1 and told[0].startswith("ACME-2")

async def test_a_job_never_sends_what_another_working_runs_outbox_holds(tmp_path):
    # The first run's note did not go out and its job goes on; the second run parks meanwhile, Telegram back.
    rig = Rig(tmp_path, mode="manual", texts=["ACME-1 | fixed | needs user: yes\nCheck the copy.", "Committed.",
                                              "Which screen?"], limit=2, builds=2)
    rig.checkout.changed, rig.checkout.states = True, [("ACME-1-fix", "")]; rig.write_description("d")
    second = rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    rig.llm.holds = {1: asyncio.Event(), 2: asyncio.Event()}    # the first run's commit turn, the second's turn
    rig.notifier.fail = True
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await _until(lambda: rig.llm.active == 2)
    rig.notifier.fail = False                              # before the second run parks
    rig.llm.holds[2].set()
    await _until(lambda: rig.store.run(second.id).state == "waiting")
    await asyncio.sleep(0.05)                              # the loop's own flushes skip the working run too
    rig.llm.holds[1].set()
    [first] = rig.store.runs_for_ticket("acme/app", "ACME-1")
    await _until(lambda: rig.store.run(first.id).state == "pr_open" and rig.store.run(first.id).unsent == 0)
    stop.set(); await asyncio.wait_for(task, 5)
    notes = [m.text for m in rig.notifier.sent if "Check the copy." in m.text and "needs" in m.text]
    assert len(notes) == 1 and rig.store.run(first.id).state == "pr_open"

async def test_a_restart_interrupts_every_run_that_was_working(tmp_path):
    rig = Rig(tmp_path)
    [first] = rig.store.in_states(("queued",))
    second = rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    rig.store.claim(first.id, ("queued",), NOW, "running")
    rig.store.claim(second.id, ("queued",), NOW, "gates", phase="gates")
    await rig.runner.start()
    assert [rig.store.run(r.id).state for r in (first, second)] == ["interrupted", "interrupted"]

async def test_the_loop_stopped_waits_for_the_runs_in_flight(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT, "ACME-2 | no app fix | needs user: no"], limit=2, builds=2)
    second = rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    rig.llm.holds = {0: asyncio.Event(), 1: asyncio.Event()}
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await _until(lambda: rig.llm.active == 2)
    stop.set()
    await asyncio.sleep(0.05)
    assert not task.done()
    for hold in rig.llm.holds.values():
        hold.set()
    await asyncio.wait_for(task, 5)
    assert rig.store.run(second.id).state == "no_change"

async def test_the_loop_cancelled_cancels_every_run_in_flight(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT, RESULT], limit=2, builds=2)
    rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    rig.llm.holds = {0: asyncio.Event(), 1: asyncio.Event()}
    task = asyncio.create_task(rig.runner.loop(asyncio.Event()))
    await _until(lambda: rig.llm.active == 2)
    task.cancel()                                          # the daemon's shutdown, past its grace
    with pytest.raises(asyncio.CancelledError):
        await task
    assert rig.llm.active == 0 and [run.state for run in rig.store.in_states(("running",))] == ["running"] * 2

async def test_a_shorter_wait_another_job_meets_later_never_cuts_the_limits_wait_short(tmp_path):
    rig = Rig(tmp_path, texts=[QuotaExhaustedError("limit", retry_at=IN_TWO_HOURS), LOGIN], limit=2, builds=2)
    second = rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    rig.llm.holds = {1: asyncio.Event()}                   # the second run's login fails after the first's limit
    [first] = rig.store.runs_for_ticket("acme/app", "ACME-1")
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await _until(lambda: rig.store.run(first.id).state == "deferred")
    rig.llm.holds[1].set()
    await _until(lambda: rig.store.run(second.id).state == "deferred")
    stop.set(); await asyncio.wait_for(task, 5)
    rig.clock.advance(minutes=15)                          # the login's backoff is over, the limit is not
    assert rig.runner.next_run() is None
    rig.clock.advance(hours=1, minutes=45)
    assert rig.runner.next_run() is not None

async def test_a_job_that_raises_before_it_takes_its_run_does_not_start_again_at_once(tmp_path, monkeypatch):
    rig = Rig(tmp_path, idle_seconds=60)
    [run] = rig.store.in_states(("queued",))
    claims = []

    def locked(*args, **kwargs):
        claims.append(args)
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(rig.store, "claim", locked)
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await asyncio.sleep(0.1)
    stop.set(); await asyncio.wait_for(task, 5)
    assert len(claims) == 1 and rig.runner.next_run() is None
    rig.clock.advance(seconds=60)                          # one idle wait on, it is tried again
    assert rig.runner.next_run().id == run.id


# --- the build slot: taken by the session's builds, not by its turns ---

SLOT_SOCKET = Path("/tmp/cleave-test/build-slot.sock")
GRADLE = {"test": "./gradlew test", "lint": "./gradlew detekt"}


def _hooks_of(call):
    settings = Path(call["extra_args"][call["extra_args"].index("--settings") + 1])
    hooks = json.loads(settings.read_text()).get("hooks", {}).get("PreToolUse", [])
    return [hook["command"] for group in hooks if group["matcher"] == "Bash" for hook in group["hooks"]]

async def test_with_the_slot_served_a_turn_holds_none_and_its_builds_take_it(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT], gates=GRADLE, slot_socket=SLOT_SOCKET)
    rig.llm.on_call = lambda: rig.seen.append(rig.slot.locked())
    run = await rig.go()
    assert run.state == "no_change" and rig.seen == [False]
    assert _hooks_of(rig.llm.calls[0]) == [hook_command(SLOT_SOCKET, ["gradlew"])]

@pytest.mark.parametrize("socket, serving, gates", [(None, False, GRADLE), (SLOT_SOCKET, False, GRADLE),
                                                    (SLOT_SOCKET, True, {})])
async def test_without_the_slot_served_or_a_build_tool_known_a_turn_holds_the_slot(tmp_path, socket, serving,
                                                                                     gates):
    rig = Rig(tmp_path, texts=[RESULT], gates=gates, slot_socket=socket)
    if socket is not None:
        rig.runner._build_slot.serving = serving              # its start failed, or it was closed
    rig.llm.on_call = lambda: rig.seen.append(rig.slot.locked())
    await rig.go()
    assert rig.seen == [True] and _hooks_of(rig.llm.calls[0]) == []

async def test_with_the_slot_served_turns_of_runs_go_on_at_once_in_one_slot(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT, "ACME-2 | no app fix | needs user: no"], gates=GRADLE,
              slot_socket=SLOT_SOCKET, limit=2, builds=1)
    second = rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    rig.llm.holds = {0: asyncio.Event(), 1: asyncio.Event()}
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await _until(lambda: rig.llm.active == 2)
    assert rig.llm.active == 2
    for hold in rig.llm.holds.values():
        hold.set()
    await _until(lambda: rig.store.run(second.id).state == "no_change")
    stop.set(); await asyncio.wait_for(task, 5)
    assert rig.llm.peak == 2 and not rig.slot.locked()

async def test_the_loops_flush_sends_a_run_as_stored_not_as_it_was_listed(tmp_path):
    # Y's job was at work when the loop listed the outboxes; while X's message went out, Y's job sent m1, queued m2
    # and ended. The loop sends m2 alone: m1 is not sent again, and m2 is not dropped unsent.
    rig = Rig(tmp_path)
    [x] = rig.store.in_states(("queued",))
    y = rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    x.outbox = [{"text": "x note", "buttons": False}]; rig.store.save(x, NOW)
    y.outbox = [{"text": "m1", "buttons": False}]; rig.store.save(y, NOW)
    rig.runner._jobs[y.id] = (None, y)

    def y_job_sends_and_ends():
        if y.id in rig.runner._jobs:
            del rig.runner._jobs[y.id]
            stored = rig.store.run(y.id)
            stored.outbox = [{"text": "m2", "buttons": False}]
            rig.store.save(stored, NOW)

    rig.notifier.during = y_job_sends_and_ends
    await rig.runner.flush_outbox()
    assert [m.text for m in rig.notifier.sent if m.text in ("m1", "m2")] == ["m2"]
    assert rig.store.run(y.id).unsent == 0

async def test_a_run_prepared_while_another_runs_session_works_leaves_the_checkout_where_it_is(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT, "ACME-2 | no app fix | needs user: no", "ACME-3 | no app fix | needs user: no"],
              limit=3, builds=3)
    second = rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    rig.llm.holds = {0: asyncio.Event()}
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await _until(lambda: rig.store.run(second.id).state == "no_change")
    third = rig.add_run("ACME-3", (T0 + timedelta(minutes=2)).isoformat()); rig.runner.wake()
    await _until(lambda: rig.store.run(third.id).state == "no_change")
    rig.llm.holds[0].set()
    stop.set(); await asyncio.wait_for(task, 5)
    # The first two start together: the first moves it and holds it from its prepare on; the third starts while
    # the first's session works.
    assert [c for c in rig.checkout.calls if isinstance(c, str) and c.startswith("prepare")] == [
        "prepare", "prepare without a move", "prepare without a move"]

async def test_a_run_taken_with_its_session_keeps_the_checkout_from_moving(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT, "ACME-2 | no app fix | needs user: no"], limit=2, builds=2)
    [first] = rig.store.in_states(("queued",))
    first.session_id, first.session_started = "sid-1", True     # approved after a stop: no prepare again
    rig.store.save(first, NOW)
    second = rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    rig.llm.holds = {0: asyncio.Event()}
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await _until(lambda: rig.store.run(second.id).state == "no_change")
    rig.llm.holds[0].set()
    stop.set(); await asyncio.wait_for(task, 5)
    assert [c for c in rig.checkout.calls if isinstance(c, str) and c.startswith("prepare")] == [
        "prepare without a move"]

async def test_a_turn_whose_builds_wait_for_the_slot_gets_longer_bash_timeouts(tmp_path):
    slotted = Rig(tmp_path / "a", texts=[RESULT], gates=GRADLE, slot_socket=SLOT_SOCKET)
    await slotted.go()
    assert {k: slotted.llm.calls[0]["env"][k] for k in SLOTTED_BASH_TIMEOUTS} == SLOTTED_BASH_TIMEOUTS
    holding = Rig(tmp_path / "b", texts=[RESULT], gates=GRADLE)
    await holding.go()
    assert holding.llm.calls[0]["env"]["BASH_DEFAULT_TIMEOUT_MS"] == "900000"


async def test_a_run_prepared_during_anothers_host_facts_leaves_the_checkout_where_it_is(tmp_path):
    # The first run's prepare is done and it reads the host facts (the forge's open PRs) when the second prepares:
    # the first's session starts right after, so the second must not move the checkout.
    rig = Rig(tmp_path, texts=[RESULT, "ACME-2 | no app fix | needs user: no"], limit=2, builds=2)
    facts = asyncio.Event()
    real = rig.vcs.open_prs_for_key

    async def slow_prs(key):
        if key == "ACME-1":
            await facts.wait()
        return await real(key)

    rig.vcs.open_prs_for_key = slow_prs
    second = rig.add_run("ACME-2", (T0 + timedelta(minutes=1)).isoformat())
    stop = asyncio.Event()
    task = asyncio.create_task(rig.runner.loop(stop))
    await _until(lambda: rig.store.run(second.id).state == "no_change")
    facts.set()
    stop.set(); await asyncio.wait_for(task, 5)
    assert [c for c in rig.checkout.calls if isinstance(c, str) and c.startswith("prepare")] == [
        "prepare", "prepare without a move"]


# --- git.cleave_attribution ---

AUTHOR_VARS = {"GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"}


def host_gitconfig(tmp_path, monkeypatch, text):
    """The host's global git config is `text`; no system config is read."""
    path = tmp_path / "host.gitconfig"
    path.write_text(text)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _settings(call) -> dict:
    args = call["extra_args"]
    return json.loads(Path(args[args.index("--settings") + 1]).read_text())


async def test_with_the_switch_off_the_session_commits_as_the_host(tmp_path, monkeypatch):
    host_gitconfig(tmp_path, monkeypatch, "[user]\n\tname = Host Person\n\temail = host@example.com\n")
    rig = Rig(tmp_path, texts=[RESULT])
    rig.repo.cfg.git.cleave_attribution = False
    run = await rig.go()
    env = rig.llm.calls[0]["env"]
    assert run.state == "no_change" and not AUTHOR_VARS & env.keys()
    config = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
    assert config == {f"{who}.{what}": value for who in ("user", "author", "committer")
                      for what, value in (("name", "Host Person"), ("email", "host@example.com"))}
    settings = _settings(rig.llm.calls[0])
    assert settings["attribution"] == {"commit": "", "pr": ""} and settings["includeCoAuthoredBy"] is False


async def test_with_the_switch_off_and_no_host_identity_no_session_starts(tmp_path, monkeypatch):
    host_gitconfig(tmp_path, monkeypatch, "[user]\n\tname = Host Person\n")
    rig = Rig(tmp_path, texts=[RESULT])
    rig.repo.cfg.git.cleave_attribution = False
    run = await rig.go()
    assert (run.state, run.reason) == ("stopped", ("git.cleave_attribution is off, and the host's git has no "
                                                   "user.email: run git config --global on the host"))
    assert rig.llm.calls == [] and run.session_id == ""


async def test_with_the_switch_on_the_host_identity_is_never_read(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_module, "host_git_identity", boom)
    rig = Rig(tmp_path, texts=[RESULT])
    run = await rig.go()
    env = rig.llm.calls[0]["env"]
    assert run.state == "no_change" and (env["GIT_AUTHOR_NAME"], env["GIT_COMMITTER_EMAIL"]) == (
        "Cleave Bot", "cleave@pipeline.local")
    assert not {"attribution", "includeCoAuthoredBy"} & _settings(rig.llm.calls[0]).keys()

# --- Back to Unsorted and Move ---

def _with_moves(rig):
    """The rig's runner with the actions main sets on it, over moves that offer the repo parent."""
    rig.runner.set_actions(SkillActions(rig.store, rig.chat, rig.runner.wake, moves=FakeMoves()))

async def test_no_change_message_has_buttons(tmp_path, monkeypatch):
    rig = Rig(tmp_path, texts=[RESULT])
    _with_moves(rig)
    queued = []
    real = rig.runner._flush

    async def flush(run):        # the park's entry as it is saved, before it goes out
        queued.extend(entry["buttons"] for entry in rig.store.run(run.id).outbox)
        await real(run)

    monkeypatch.setattr(rig.runner, "_flush", flush)
    run = await rig.go()
    sent = rig.notifier.sent[-1]
    assert run.state == "no_change" and queued == [True]
    assert [(b.label, b.action) for b in sent.buttons] == [("Back to Unsorted", f"sk_un:{run.id}"),
                                                           ("Move → parent", f"sk_mv:{run.id}:{repo_tag('parent')}")]
    assert run.ask_message_ids == [sent.message_id]
    assert sent.text.endswith("Back to Unsorted returns the ticket, Move sends it to another repo.")

async def test_a_stop_offers_approve_drop_unsort_and_move(tmp_path):
    rig = Rig(tmp_path, texts=["ACME-1 | stopped: low-confidence | needs user: no"])
    _with_moves(rig)
    await rig.go()
    assert [b.label for b in rig.notifier.sent[-1].buttons] == ["Approve", "Drop", "Back to Unsorted",
                                                                "Move → parent"]

async def test_without_actions_no_change_has_no_buttons(tmp_path):
    rig = Rig(tmp_path, texts=[RESULT])
    run = await rig.go()
    assert run.state == "no_change" and rig.notifier.sent[-1].buttons is None and run.ask_message_ids == []

@pytest.mark.parametrize("texts, buttons", [
    (["ACME-1 | stopped: low-confidence | needs user: no"], ["Approve", "Drop"]),
    ([RESULT], None),
], ids=["stopped", "no_change"])
async def test_actions_without_moves_offer_what_they_did_before(tmp_path, texts, buttons):
    """main's wiring until the moves are set: a layer without TicketMoves."""
    rig = Rig(tmp_path, texts=texts)
    rig.runner.set_actions(SkillActions(rig.store, rig.chat, rig.runner.wake, moves=None))
    run = await rig.go()
    sent = rig.notifier.sent[-1]
    assert (None if sent.buttons is None else [b.label for b in sent.buttons]) == buttons
    if buttons is None:
        assert run.ask_message_ids == [] and sent.text.endswith("A reply resumes the session with what you add.")
