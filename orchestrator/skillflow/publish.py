"""The skill runner's publish steps: the session commits the change and writes the PR description, the commit is
checked, Cleave's gates run on it (a failing one goes back to the session), and the commit they passed is pushed and
opened as a PR ready for review, with the tracker writes."""
from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from orchestrator.pr_writes import pr_title, tracker_writes_for_pr
from orchestrator.quality_gates import GateResult
from orchestrator.skillflow.checkout import CheckoutError
from orchestrator.skillflow.gates import _OUTPUT_TAIL, failing, gate_commands, run_gates
from orchestrator.skillflow.messages import pr_message, relay
from orchestrator.skillflow.models import PUBLISH_PHASES, SkillRun
from orchestrator.skillflow.prompts import (
    CUT_PREFIX,
    DESCRIPTION_FILE,
    TICKET_COMMENT_FILE,
    TICKET_UPDATE_FILE,
    commit_prompt,
    fix_prompt,
)
from orchestrator.skillflow.status import is_stop_outcome
from orchestrator.skillflow.steps import Stop, session_failed
from orchestrator.tg_i18n import tr

if TYPE_CHECKING:
    from orchestrator.skillflow.runner import SkillRepo

DESCRIPTION_LIMIT = 60000           # characters of the PR body (GitHub takes 65536)
TICKET_TEXT_LIMIT = 2000            # characters of a published stop's ticket comment, and of its update in a message
# How many times the push step gates a branch again that moved since its gates before it stops the run: a gate that
# commits on every run would otherwise gate for ever. Two: one move by hand and one by a gate are both gated.
MAX_REGATES = 2
_GATE_TAIL = 600                    # characters of a failing gate's output in the stop message
# A line of a failing gate's output that names a file and a line (a lint or compiler finding) goes in the stop message
# before the end of the output: that end is often only the tool's closing text.
_FINDING = re.compile(r"\S+\.\w+:\d+(?::\d+)?")
_FINDING_LINES = 20
_FINDING_CHARS = 300
_FORGE_REASON = 300
FORGE_ERRORS = (RuntimeError, httpx.HTTPError)    # what the GitHub adapter raises when a request fails


def _gate_detail(failures: list[GateResult], redact: Callable[[str], str]) -> str:
    """Each failing gate's command and exit code, the lines that name a file and a line in the end of its output
    before its last _GATE_TAIL characters, and those characters, for the stop message, masked by `redact`."""
    blocks = []
    for f in failures:
        # Redact before cutting, so a token straddling the cut cannot leak in part.
        output = redact(f.output_tail).rstrip()
        tail, before = output[-_GATE_TAIL:], output[:-_GATE_TAIL]       # a finding in the tail shows there already
        if not before.endswith("\n"):
            # The tail's cut split a line: its start would name a cut line number ("Foo.kt:1" of "Foo.kt:123").
            before = before.rpartition("\n")[0]
        if len(f.output_tail) >= _OUTPUT_TAIL:
            # The output was cut, most likely mid-line: its first line could name a wrong file.
            before = before.partition("\n")[2]
        findings = [line.strip()[:_FINDING_CHARS] for line in before.splitlines() if _FINDING.search(line)]
        blocks.append("\n".join([redact(f"{f.name}: `{f.command}` exited {f.exit_code}"), *findings[:_FINDING_LINES],
                                 tail]))
    return "\n\n".join(blocks)


def _published_text(path: Path) -> str:
    """The text of a notes file the session wrote for Cleave to publish; "" when there is none. A symlink is never
    read: it can lead to any file the daemon can read, and the text is published."""
    if path.is_symlink():
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


class PublishSteps:
    """The commit, gates and push steps of SkillRunner (a mixin): it uses the host's _turn, _save, _park, _emit,
    _env, _worktree, _notes_rel, _base, _base_gone, _check_base, _slot, _from_deferred, _tracker_for and
    _stamp."""

    async def _publish(self, repo: SkillRepo, run: SkillRun) -> None:
        """The commit, gates and push steps, from run.phase on. A step that passes moves the run to the next and
        saves it; one that does not stops the run (Stop, Deferred) in the step Approve continues it from. Any
        other phase, work among them (it is _work's), fails the run: nothing falls through to the push."""
        if run.phase not in PUBLISH_PHASES:
            raise ValueError(f"unknown phase {run.phase!r}")
        # Before any turn: a base gone from the forge, or one stored before Cleave checked base names (it goes into
        # the gate commands), stops the step.
        await self._check_base(repo, run)
        if run.phase == "commit":
            await self._commit(repo, run)
        elif run.phase == "gates":
            await self._gates_again(repo, run)
        passed = await self._gates(repo, run) if run.phase == "gates" else None
        await self._push(repo, run, passed)

    async def _commit(self, repo: SkillRepo, run: SkillRun) -> None:
        """The session commits the change and writes the PR description, and for a run published from the skill's
        stop the ticket comment and update files (any found before the turn are removed first); once that passes the
        commit check, the gates start with all their rounds."""
        ticket = None
        if is_stop_outcome(run.outcome):
            ticket = (self._ticket_path(repo, run, TICKET_COMMENT_FILE),
                      self._ticket_path(repo, run, TICKET_UPDATE_FILE))
            # An earlier run of the ticket may have left them: its text must not pass the check for this one. unlink
            # removes a symlink itself, never its target.
            for path in ticket:
                path.unlink(missing_ok=True)
        text = await self._publish_turn(repo, run, commit_prompt(self._description_path(repo, run), ticket))
        await self._check_commit(repo, run, text)
        run.phase, run.gate_round = "gates", 0

    async def _gates_again(self, repo: SkillRepo, run: SkillRun) -> None:
        """The gates step of a run taken up again. The tree is checked first: a fix turn that did not end ok, or a
        hand, may have changed it since. Approve gives gates that still failed their rounds again."""
        if run.id not in self._from_deferred:
            run.gate_round = 0
        await self._check_commit(repo, run, "")

    async def _gates(self, repo: SkillRepo, run: SkillRun) -> list[GateResult]:
        """Cleave's gates on the checked tree. A failing gate goes back to the session, at most gate_rounds times,
        and its fix is checked and gated again; gates that fail again on the commit they failed on (the fix turn
        committed nothing) stop the run at once. A stop shows the failing gates and the session's last answer. Then
        the run goes on to the push with the commit they passed: the head read before they ran, so a commit made
        while they ran is gated again by the push step."""
        if run.state != "gates":    # a re-gate of the push step finds the run in its gates already
            run.state_at = self._stamp()
        run.state = "gates"
        self._save(run)
        self._emit(run)
        failed_on: str | None = None    # the head the last failing gates judged
        answer = ""                     # the session's answer to the last fix turn
        while True:
            judged = await self._head(repo, run)
            results = await self._run_gates(repo, run)
            if not (failures := failing(results)):
                break
            names = ", ".join(f.name for f in failures)
            detail = _gate_detail(failures, repo.checkout.redact)
            if answer:
                detail += f"\n\n{relay(repo.checkout.redact(answer), run.ticket_id)}"
            # A fix turn that committed nothing (it declined a finding outside the change, say, or asked the operator)
            # leaves the same commit: more rounds would only run the same gates on it again. The one run after it is
            # kept for a gate that fails now and then.
            if judged == failed_on:
                raise Stop(f"gates still failing: {names}; the fix turn committed nothing", detail)
            if run.gate_round >= repo.cfg.skill_flow.gate_rounds:
                raise Stop(f"gates still failing after {run.gate_round} rounds: {names}", detail)
            failed_on = judged
            run.gate_round += 1
            answer = await self._publish_turn(
                repo, run, fix_prompt(failures, self._description_path(repo, run), repo.checkout.redact))
            await self._check_commit(repo, run, answer)
        run.gated_sha = judged
        run.phase = "push"
        self._save(run)
        return results

    async def _run_gates(self, repo: SkillRepo, run: SkillRun) -> list[GateResult]:
        """The gates once, in the slot, with the session's own environment: no token reaches a gate command."""
        env, worktree = await self._env(repo), self._worktree(repo, run)
        try:
            changed = await repo.checkout.changed_files(worktree, self._base(repo, run))
        except CheckoutError as e:
            raise Stop(f"changed files not read: {e}") from None
        async with self._slot:
            return await run_gates(worktree, gate_commands(repo.cfg, self._base(repo, run)), env,
                                   changed_files=changed)

    async def _push(self, repo: SkillRepo, run: SkillRun, passed: list[GateResult] | None) -> None:
        """Push the commit the gates passed, then take the branch's open PR or open one; the run ends as pr_open, a
        run released once its tracker writes are made. The commit is checked first, and a branch that
        moved since its gates (a hand, between a stop and Approve, or a gate that commits) is gated again before
        anything is pushed, at most MAX_REGATES times."""
        regated = 0
        while True:
            await self._check_commit(repo, run, "")
            if await self._head(repo, run) == run.gated_sha:
                break
            if regated == MAX_REGATES:
                raise Stop(f"the branch kept moving: it moved each of the {MAX_REGATES} times its gates ran again")
            regated += 1
            # Back in the gates step: a stop in them is a stop there, and Approve gives their rounds again.
            run.phase = "gates"
            self._save(run)
            passed = await self._gates(repo, run)
        # Saved before git runs: a push that raises, or is cut by a restart, may have landed, and the branch it
        # put on the forge is still this run's own.
        run.push_branch = run.branch
        self._save(run)
        try:
            await repo.checkout.push(run.branch, run.gated_sha, self._base(repo, run))
        except CheckoutError as e:
            raise Stop(f"push failed: {e}") from None
        # Saved at once: whatever ends the run from here (a PR not opened, an internal error that parks the stored
        # row), a Drop must not tell the operator nothing was pushed.
        run.pushed = True
        self._save(run)
        # After the push, never instead of it: a PR open for the branch since an earlier try shows this commit too.
        found = await repo.vcs.find_pr_by_branch(run.branch) or await self._open_pr(repo, run)
        run.pr_number, run.pr_url = found
        self._save(run)  # the PR stands: kept even when its message cannot be built
        # Only a run whose gates all passed reaches this step. On a retry their results are gone with the job that
        # ran them, and the gates that passed are the configured ones.
        commands = gate_commands(repo.cfg, self._base(repo, run))
        gates = passed if passed is not None else [GateResult(name, command, 0, True, "")
                                                    for name, command in commands.items()]
        tracker, cut = await self._tracker_writes(repo, run)
        stop = is_stop_outcome(run.outcome)
        update = self._ticket_note(repo, run, TICKET_UPDATE_FILE) if stop else ""
        # Nothing keeps the worktree once the PR stands: the sweep removes it.
        run.released = True
        # Writes left to the operator, or a published stop's ticket update, make it no live message: the reviewer's
        # first message for the PR would delete their only notice.
        await self._park(run, "pr_open", "", lambda r: pr_message(r, gates, tracker=tracker, cut=cut,
                                                                  reviewed=repo.reviewed, update=update),
                         live=not (tracker or cut or stop))

    async def _tracker_writes(self, repo: SkillRepo, run: SkillRun) -> tuple[list[str] | None, bool]:
        """A run's tracker writes for its PR, made once: pr_message's `tracker` lines and `cut`. They are
        marked tried, and saved, before they start: a push step that finds them tried (Approve after a restart cut the
        step once they had started) makes none, since whether they landed is not known. A project with no tracker
        has none to make, whatever was tried."""
        if (tracker := self._tracker_for(repo.project_id)) is None:
            return None, False
        if run.tracker_tried:
            return [tr("the writes were cut by a restart; check the ticket")], True
        run.tracker_tried = True
        self._save(run)
        note = self._ticket_note(repo, run, TICKET_COMMENT_FILE) if is_stop_outcome(run.outcome) else None
        return await tracker_writes_for_pr(tracker, repo.cfg, run.ticket_id, run.pr_url, note=note), False

    async def _open_pr(self, repo: SkillRepo, run: SkillRun) -> tuple[int, str]:
        title = pr_title(run.ticket_id, run.summary)
        base = self._base(repo, run)
        # First, so the cut never drops it; only a run of a repo with base rules has a reason to give.
        note = f"Base branch: `{base}` ({run.facts['base_reason']})\n\n" if run.facts.get("base_reason") else ""
        body = repo.checkout.redact(note + self._description(repo, run))[:DESCRIPTION_LIMIT]
        try:
            # Ready for review, and with no draft argument: GitLab's open_pr has none.
            return await repo.vcs.open_pr(title, body, run.branch, base)
        except FORGE_ERRORS as e:
            # The PR may stand all the same (an answer lost to a timeout, its retry told "already exists"), and
            # the first find_pr_by_branch answers None also when its own request failed.
            if (found := await repo.vcs.find_pr_by_branch(run.branch)) is not None:
                return found
            # Redacted before it is cut, so a token straddling the cut cannot leak in part.
            text = " ".join(repo.checkout.redact(str(e)).split())[:_FORGE_REASON]
            raise Stop(f"pull request not opened: {text}") from None

    async def _publish_turn(self, repo: SkillRepo, run: SkillRun, prompt: str) -> str:
        """A commit or fix turn of the session, which holds the change: its final text. After a turn that did not
        end ok the prompt says it may repeat one."""
        outcome = await self._turn(repo, run, CUT_PREFIX + prompt if run.cut else prompt, resume=True)
        if outcome.kind == "failed":
            raise session_failed(repo.checkout, outcome)
        return outcome.text

    async def _check_commit(self, repo: SkillRepo, run: SkillRun, text: str) -> None:
        """The commit check. A problem stops the run in the commit step with the session's answer, `text`: Approve
        asks for the commit again."""
        branch, problem = await self._commit_problem(repo, run)
        if problem:
            run.phase = "commit"
            raise Stop(f"commit check failed: {problem}", relay(repo.checkout.redact(text), run.ticket_id))
        run.branch = branch
        self._save(run)  # the gates and the push go by it

    async def _commit_problem(self, repo: SkillRepo, run: SkillRun) -> tuple[str, str]:
        """(branch, problem): the change on a branch Cleave may push (none already on the forge but the one this
        run's last push went to), everything committed and past the base, and the PR description written, with the
        ticket comment and update files for a run published from the skill's stop; the problem is "" when there is
        none."""
        base = self._base(repo, run)
        try:
            if gone := await self._base_gone(repo, run):
                return "", gone
            worktree = self._worktree(repo, run)
            branch, problem = await repo.checkout.commit_state(worktree, base)
            # A branch already on the forge is someone else's (a colleague's that carries the key, a release
            # branch): the push would fast-forward it under the operator's account. Only the branch this run's own
            # push may have put there is its own, landed or not as far as Cleave knows.
            own = branch == run.push_branch
            foreign = bool(branch) and not own and await repo.checkout.on_forge(branch)
            # A worktree made from the checkout, which stays on the default branch, is not built on the run's own
            # base (base_sha: origin/<base> at the prepare).
            sha = run.facts.get("base_sha")
            off_base = await repo.checkout.base_problem(worktree, base, sha) if sha else ""
        except CheckoutError as e:
            return "", str(e)
        # Neither a base (the default branch or the run's own) nor the staged flow's own branch: a push there would
        # land on someone else's work.
        if branch and branch in (repo.checkout.base_branch, base, run.facts.get("staged_branch")):
            return branch, f"the change is on {branch}, which Cleave never pushes"
        if foreign:
            return branch, f"the change is on {branch}, which is already on the forge and is not this run's"
        if problem:
            return branch, problem
        if off_base:
            return branch, off_base
        if self._description_path(repo, run).is_symlink():
            return branch, "the PR description file is a symlink"
        if not self._description(repo, run).strip():
            return branch, "the PR description file is missing"
        if is_stop_outcome(run.outcome):
            for name, what in ((TICKET_COMMENT_FILE, "ticket comment"), (TICKET_UPDATE_FILE, "ticket update")):
                if self._ticket_path(repo, run, name).is_symlink():
                    return branch, f"the {what} file is a symlink"
                if not self._ticket_text(repo, run, name).strip():
                    return branch, f"the {what} file is missing"
        return branch, ""

    def _description(self, repo: SkillRepo, run: SkillRun) -> str:
        """The PR description the session wrote in the main checkout; "" when there is none."""
        return _published_text(self._description_path(repo, run))

    def _description_path(self, repo: SkillRepo, run: SkillRun) -> Path:
        return repo.checkout.path / self._notes_rel(repo, run) / DESCRIPTION_FILE

    def _ticket_text(self, repo: SkillRepo, run: SkillRun, name: str) -> str:
        """The text of the notes file `name` (TICKET_COMMENT_FILE or TICKET_UPDATE_FILE) that the commit turn of a
        run published from the skill's stop wrote beside the PR description; "" when there is none."""
        return _published_text(self._ticket_path(repo, run, name))

    def _ticket_note(self, repo: SkillRepo, run: SkillRun, name: str) -> str:
        """The text of the notes file `name` as it is published (the tracker comment, the operator's message):
        masked, then cut to TICKET_TEXT_LIMIT characters with "…"."""
        # Redacted before it is cut, so a token straddling the cut cannot leak in part.
        text = repo.checkout.redact(self._ticket_text(repo, run, name)).strip()
        return text if len(text) <= TICKET_TEXT_LIMIT else text[:TICKET_TEXT_LIMIT] + "…"

    def _ticket_path(self, repo: SkillRepo, run: SkillRun, name: str) -> Path:
        return self._description_path(repo, run).with_name(name)

    async def _head(self, repo: SkillRepo, run: SkillRun) -> str:
        try:
            return await repo.checkout.head(self._worktree(repo, run))
        except CheckoutError as e:
            raise Stop(f"commit not read: {e}") from None
