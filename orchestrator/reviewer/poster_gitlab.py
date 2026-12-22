"""Poster part of kind `gitlab`: a review posted on a GitLab MR unit by unit, and a re-check's replies posted in
their discussions, each write through the GitLab reader (one request, never retried); a dry run first.

It gives posting.py what the command poster parses from its tool's output. A review's units are the body note (the
Summary and the findings without a diff anchor), when there is one, then one diff discussion per inline item; an
APPROVE's approval follows the last. Its dry run is a ReviewDryRun of one payload per unit, written as the reference
tool writes them (`**<title>**`, the item's text, a moved anchor's note, the findings under their heading); its
confirm run gives the units that landed as (i, M, url). The per-head ledger records each unit's items by path, line
and title once it landed, so a post run again skips the findings it holds. The replies' dry run gives the steps,
its confirm run the results.
"""
from __future__ import annotations

import itertools
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from orchestrator.reviewer.anchors import ANCHORS_PREPARED, old_line, place
from orchestrator.reviewer.forge import ForgeError
from orchestrator.reviewer.forge_gitlab import GitLabForgeReader, _login, _notes
from orchestrator.reviewer.markdown import fenced, split_lines
from orchestrator.reviewer.poster import PosterRun
from orchestrator.reviewer.poster_output import DryItem, ReviewDryRun
from orchestrator.reviewer.report import (
    _ITEM,
    Report,
    ReportError,
    ReportItem,
    _number,
    parse_report,
    posted_text,
)
from orchestrator.reviewer.report_edit import drop_summary, write_atomic

_FINDINGS = "### Findings without a diff anchor"  # the body note's heading over the findings posted in it
_REFS = ("base_sha", "start_sha", "head_sha")  # the MR's diff_refs a text position names


class _Refused(Exception):
    """The run posts nothing (more): why."""


@dataclass(frozen=True)
class _Unit:
    items: tuple[ReportItem, ...]  # the items it posts
    payload: dict  # as the dry run shows it: a body note's comments are empty, an inline unit's hold one
    summary: bool = False  # a body note that carries the Summary
    context: bool = False  # an inline unit on a context line: GitLab needs its old line too

    @property
    def numbers(self) -> tuple[int, ...]:
        return tuple(item.number for item in self.items)


@dataclass(frozen=True)
class _Plan:
    dry: ReviewDryRun
    units: tuple[_Unit, ...]
    ledger: list[dict]


class GitLabPoster:
    """Posts a review or a re-check's replies on a GitLab MR through the GitLab reader. Neither run reads the
    clone: `clone_dir` is the Poster seam's."""

    def __init__(self, reader: GitLabForgeReader) -> None:
        self.repo = reader.repo
        self._reader = reader

    def __repr__(self) -> str:
        return f"GitLabPoster(repo={self.repo!r})"

    async def review(self, clone_dir: Path, values: dict[str, str], *, confirm: bool) -> PosterRun:
        """The review of the report ticked at values["report"], at the MR's head as GitLab gives it now."""
        number = int(values["pr"])
        try:
            mr = await self._reader.mr(number)
            plan = _plan(values, mr)
        except (ForgeError, _Refused) as e:
            return _ended(str(e), [] if confirm else None)
        if not confirm:
            return _ended("", plan.dry)
        return await self._post(number, values, mr, plan)

    async def _post(self, number: int, values: dict[str, str], mr: dict, plan: _Plan) -> PosterRun:
        """The units in order, each written to the ledger once it landed, up to the first GitLab refuses or does
        not answer; then an APPROVE's approval. A unit that landed but whose answer is not understood, or whose
        ledger entry cannot be written, also ends the run: it counts as landed, and the core's post check reads
        GitLab for the rest."""
        head = plan.dry.head
        ledger_path, ledger = Path(values["ledger"]), list(plan.ledger)
        landed: list[tuple[int, int, str]] = []
        try:
            refs = _diff_refs(mr, head)
            files: dict = {}
            if any(unit.payload["comments"] for unit in plan.units):  # the diffs an inline position needs
                files = {f.get("new_path"): f for f in await self._reader.diffs(number) if isinstance(f, dict)}
        except (ForgeError, _Refused) as e:
            return _ended(str(e), landed)
        url = self._reader.pr_url(number)
        for i, unit in enumerate(plan.units, 1):
            try:
                if unit.payload["comments"]:
                    comment = unit.payload["comments"][0]
                    note_id = _first_note_id(await self._reader.add_discussion(
                        number, comment["body"], _position(comment, refs, files.get(comment["path"]), unit.context)))
                else:
                    note_id = (await self._reader.add_note(number, unit.payload["body"])).get("id")
            except ForgeError as e:
                # An inline note GitLab refuses for what it is would be refused again: posting's retry leaves its
                # item out.
                refused = unit.numbers if unit.payload["comments"] and _refuses_the_note(e) else ()
                return _ended(f"{e} on unit {i}", landed, refused, unanswered=e.unavailable)
            ledger += _ledgered(unit, note_id)
            landed.append((i, len(plan.units), _note_url(url, note_id)))
            if (why := _write_ledger(ledger_path, ledger)) is not None:
                return _ended(why, landed)
            if not isinstance(note_id, int):
                return _ended(f"GitLab's answer on unit {i} is not understood", landed)
        if values["event"] == "APPROVE":
            try:
                await self._reader.approve(number, head)
            except ForgeError as e:
                return _ended(f"{e} on the approval", landed, unanswered=e.unavailable)
            if (why := _write_ledger(ledger_path, [*ledger, {"approval": head}])) is not None:
                return _ended(why, landed)
        return _ended("", landed)

    async def replies(self, clone_dir: Path, values: dict[str, str], *, confirm: bool) -> PosterRun:
        """The replies plan at values["plan"]: a reply in each entry's discussion and, when the entry says so, its
        resolve. A reply the discussion already holds is left out, and so is a discussion resolved already that
        holds it; one resolved without it fails the dry run."""
        number = int(values["pr"])
        try:
            steps = await self._steps(number, Path(values["plan"]))
        except (ForgeError, _Refused) as e:
            return _ended(str(e), [] if confirm else None)
        if not confirm:
            return _ended("", [step for _, step in steps])
        url = self._reader.pr_url(number)
        results: list[dict] = []
        for discussion_id, step in steps:
            try:
                if step["step"] == "reply":
                    note = await self._reader.reply(number, discussion_id, step["body"])
                    results.append({"n": step["n"], "replied": _note_url(url, note.get("id"))})
                else:
                    await self._reader.resolve(number, discussion_id)
                    results.append({"n": step["n"], "resolved": True})
            except ForgeError as e:
                return _ended(f"{e} on the {step['step']} for #{step['n']}", results, unanswered=e.unavailable)
        return _ended("", results)

    async def _steps(self, number: int, plan_path: Path) -> list[tuple[str, dict]]:
        """(discussion id, step) of each step the plan's entries take, in order: a reply, then a resolve."""
        try:
            entries = json.loads(plan_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise _Refused("the replies plan is unreadable") from None
        if any("review_id" in entry for entry in entries):
            raise _Refused("GitLab has no review bodies")
        me = await self._reader.me()
        discussions = {d["id"]: d for d in await self._reader.discussions(number)}
        steps: list[tuple[str, dict]] = []
        for entry in entries:
            discussion = discussions.get(entry["thread_id"])
            if discussion is None:
                raise _Refused(f"thread {str(entry['thread_id'])[:60]} is not a discussion of !{number}")
            n, body = entry["n"], entry["body"]
            replied = _replied(_notes([discussion]), me, body)
            if _resolved(discussion):
                # Left out when it holds the reply (an earlier run of this post replied and resolved it, say).
                # Resolved without it (after it was drafted), the dry run fails: posting then names the entry as
                # resolved since, never takes it for posted.
                if replied:
                    continue
                raise _Refused(f"thread {str(entry['thread_id'])[:60]} is resolved without your reply")
            target = f"{discussion['id']} @{_login(discussion['notes'][0])}"
            if not replied:
                steps.append((discussion["id"], {"step": "reply", "n": n, "target": target, "body": body}))
            if entry.get("resolve") is True:
                steps.append((discussion["id"], {"step": "resolve", "n": n, "target": target, "body": body}))
        return steps


def _ended(why: str, parsed: Any, refused: tuple[int, ...] = (), *, unanswered: bool = False) -> PosterRun:
    """A run that ended well (`why` "") or stopped on `why`; `parsed`: what it plans, or what landed; `refused`: the
    items of the unit GitLab refused; `unanswered`: it stopped on a write GitLab did not answer (ForgeError's
    unavailable: no answer, a 5xx), which may have landed."""
    return PosterRun(timed_out=False, returncode=1 if why else 0, failure=why, dry_failure=why, parsed=parsed,
                     unknown="", refused=refused, unanswered=unanswered)


def _refuses_the_note(e: ForgeError) -> bool:
    """Whether GitLab refused a note for what it is (a 4xx: a position it cannot place, say), so it would refuse it
    again; not for its token's rights (401, 403) or a rate limit (429)."""
    return e.status is not None and 400 <= e.status < 500 and e.status not in (401, 403, 429)


def _plan(values: dict[str, str], mr: dict) -> _Plan:
    """The units the ticked report posts at the MR's head: the items the ledger holds skipped (by path, line and
    title: another review at this head numbers its own items), the rest placed by Prepare's anchor map (inline,
    moved within 5 lines, or in the body note)."""
    head, event = mr.get("sha") if isinstance(mr, dict) else None, values["event"]
    if not isinstance(head, str) or not head:
        raise _Refused("GitLab's answer for the MR names no head")
    if event == "REQUEST_CHANGES":
        raise _Refused("GitLab has no request-changes review")
    report, ticked = _ticked_report(Path(values["report"]), head)
    ledger = _read_ledger(Path(values["ledger"]))
    amap = _anchors(Path(values["job_dir"]) / ANCHORS_PREPARED)
    posted = {(entry.get("path"), entry.get("line"), entry.get("title")) for entry in ledger if "number" in entry}
    summary = bool(report.summary) and not any(entry.get("summary") for entry in ledger)
    items = [item for item in report.items if item.number in ticked]
    skipped = {item.number for item in items if (item.path, item.line, item.title) in posted}
    inline: list[_Unit] = []
    in_body: list[ReportItem] = []
    for item in items:
        if item.number in skipped:
            continue
        where, line = place(item.path, item.line, amap)
        if where == "body":
            in_body.append(item)
            continue
        comment = {"path": item.path, "line": line, "side": "RIGHT",
                   "body": _comment(item, line if where == "moved" else None)}
        inline.append(_Unit((item,), {"commit_id": head, "event": event, "comments": [comment]},
                            context=amap[item.path][line] == "context"))
    units = inline
    if summary or in_body:
        note = "\n\n".join([*([report.summary] if summary else []), *([_FINDINGS] if in_body else []),
                            *map(_finding, in_body)])
        units = [_Unit(tuple(in_body),
                       {"commit_id": head, "event": event, "comments": [], "body": note}, summary=summary), *inline]
    dry = ReviewDryRun(event=event, summary=summary,
                       items=tuple(DryItem(item.number, item.path, item.line, item.title) for item in items),
                       head=head, skipped=len(skipped), comments=len(inline),
                       reviews=len(units), payloads=tuple(unit.payload for unit in units))
    return _Plan(dry, tuple(units), ledger)


def _ticked_report(path: Path, head: str) -> tuple[Report, set[int]]:
    """The report as posting.py ticked it in the job copy, and its ticked numbers. Without its Summary ("no
    summary" leaves it out) it reads as one whose Summary is empty."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise _Refused(f"the report is unreadable ({type(e).__name__})") from None
    lines = split_lines(text)
    if drop_summary(text) == text:
        text += "\n## Summary\n"
    try:
        headings = [(m[1], _number(m[2])) for line, in_fence in zip(lines, fenced(lines))
                    if not in_fence and (m := _ITEM.match(line))]
        # A number that is both an item and a dropped line is a drafted one: posting checked the report with the
        # job's drafts.
        report = parse_report(text, head, frozenset(n for _, n in headings))
    except ReportError as e:
        raise _Refused(str(e)) from None
    return report, {n for mark, n in headings if mark in "xX"}


def _read_ledger(path: Path) -> list[dict]:
    """What earlier runs at this head landed; none before the first."""
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        raise _Refused("the ledger is unreadable") from None
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise _Refused("the ledger is unreadable")
    return entries


def _anchors(path: Path) -> dict[str, dict[int, str]]:
    """Prepare's anchor map in the job copy: per new path, each diff line's kind (its JSON keys the lines as
    strings)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {p: {int(n): kind for n, kind in lines.items()} for p, lines in raw.items()}
    except FileNotFoundError:
        raise _Refused(f"Prepare's {path.name} is not in the job's copy") from None
    except (OSError, ValueError, AttributeError):
        raise _Refused(f"Prepare's {path.name} is unreadable") from None


def _diff_refs(mr: dict, head: str) -> dict[str, str]:
    """The commits of the MR's diff a text position names, at `head`."""
    raw = mr.get("diff_refs")
    refs = {key: raw.get(key) for key in _REFS} if isinstance(raw, dict) else {}
    if not all(isinstance(refs.get(key), str) and refs[key] for key in _REFS):
        raise _Refused("GitLab's answer for the MR names no diff refs")
    # A position names the diff's commits: those of an older head would place the notes there.
    if refs["head_sha"] != head:
        raise _Refused("GitLab's diff of the MR is not at its head yet")
    return refs


def _write_ledger(path: Path, entries: list[dict]) -> str | None:
    """The ledger rewritten with `entries`: None once it is, else why not."""
    try:
        write_atomic(path, json.dumps(entries, indent=2) + "\n")
    except OSError as e:
        return f"the ledger could not be written ({type(e).__name__})"
    return None


def _comment(item: ReportItem, moved_to: int | None) -> str:
    """An inline item's text: its title, its own text, and a moved anchor's note."""
    text = posted_text(item)
    body = f"**{item.title}**" + (f"\n\n{text}" if text else "")
    return body + (f"\n\n_(anchor moves to line {moved_to})_" if moved_to is not None else "")


def _finding(item: ReportItem) -> str:
    """A finding in the body note: its title and place, then its own text."""
    where = f"{item.path}:{item.line}" if item.line is not None else item.path
    head = f"**{item.title}**" + (f" `{where}`" if where else "")
    text = posted_text(item)
    return f"{head}\n\n{text}" if text else head


def _position(comment: dict, refs: dict, diff: dict | None, context: bool) -> dict:
    """The text position of an inline comment on the MR's diff (`diff`: its file's, as GitLab gives it): a context
    line's old line too, when the diff shows it."""
    path, line = comment["path"], comment["line"]
    position = {"base_sha": refs["base_sha"], "start_sha": refs["start_sha"], "head_sha": refs["head_sha"],
                "position_type": "text", "old_path": (diff or {}).get("old_path") or path, "new_path": path,
                "new_line": line}
    # The diff is the file's own: read under a plain name, as a header with its own name may not read back.
    if context and (old := old_line(f"+++ b/f\n{(diff or {}).get('diff') or ''}", "f", line)) is not None:
        position["old_line"] = old
    return position


def _ledgered(unit: _Unit, note_id: object) -> list[dict]:
    """The ledger's entries for a unit that landed as the note `note_id`: each of its items by number and by what
    it is (path, line and title), and a body note."""
    entries = [{"number": item.number, "note_id": note_id, "path": item.path, "line": item.line, "title": item.title}
               for item in unit.items]
    if not unit.payload["comments"]:
        entries.insert(0, {"body": unit.payload["body"], "summary": unit.summary, "note_id": note_id})
    return entries


def _first_note_id(discussion: dict) -> object:
    """The id of a new discussion's note as GitLab's answer gives it; None when it gives none."""
    notes = discussion.get("notes")
    return notes[0].get("id") if isinstance(notes, list) and notes and isinstance(notes[0], dict) else None


def _note_url(url: str, note_id: object) -> str:
    return f"{url}#note_{note_id}" if isinstance(note_id, int) else url


def _resolved(discussion: dict) -> bool:
    resolvable = [n for n in discussion["notes"] if n.get("resolvable")]
    return bool(resolvable) and all(n["resolved"] for n in resolvable)


def _replied(notes: list[dict], me: str, body: str) -> bool:
    """Whether a note of mine with the reply's words comes after the last note someone else wrote: one from an
    earlier round, answered since, does not count (short replies repeat)."""
    mine = itertools.takewhile(lambda n: _login(n) == me, reversed(notes))
    return any(n["body"].split() == body.split() for n in mine)
