"""Prepare: Cleave's own code, not the model, gets a PR ready for the review session — the clone at the
base, the PR head in a worktree, the run directory's artifacts, the repo's offline steps, the drift alarm."""
from __future__ import annotations

import hashlib
import json
import re
import shlex
import shutil
from dataclasses import dataclass
from pathlib import Path

from config.schemas import JOB_PATH_PLACEHOLDERS, PREPARE_STEP_PLACEHOLDERS, ProcessPartConfig
from orchestrator.reviewer.anchors import ANCHORS_PREPARED, anchor_map
from orchestrator.reviewer.board import FIX_KINDS, TICKET_KEY
from orchestrator.reviewer.clone import CloneError, ReviewClone
from orchestrator.reviewer.commands import (
    NO_HOST_GIT_ENV, TEMPLATE_ERRORS, base_env, expand, placeholder_values, run_command, stderr_tail,
)
from orchestrator.reviewer.forge import ForgeError
from orchestrator.reviewer.forge_words import GITLAB, forge_name, pr_ref
from orchestrator.reviewer.markdown import fenced
from orchestrator.reviewer.models import Job, PRComments, PRFull
from orchestrator.reviewer.readiness import ReadinessError
from orchestrator.reviewer.report import confirmed_findings
from orchestrator.reviewer.service import RepoContext
from orchestrator.reviewer.store import ReviewerStore
from orchestrator.tg_i18n import N_

_STEP_TIMEOUT = 300
_TOKEN_FAILING = frozenset({401, 403})  # the forge's statuses for a token it refuses
_FORGE_ERROR_LIMIT = 200
_HEADING = re.compile(r"(#{1,6})(?:[ \t]+(.*))?$")
_CLOSING = re.compile(r"(?:^|[ \t]+)#+$")


class PrepareError(Exception):
    """Why a job cannot start; outcome is "failed", "superseded", "cancelled", "requeue" or "unavailable"
    (GitHub is, so the job waits and tries again). drift: the preparation section changed in this run, so its
    line is due even though the job does not start."""

    def __init__(self, outcome: str, reason: str, drift: bool = False) -> None:
        super().__init__(reason)
        self.outcome = outcome
        self.reason = reason
        self.drift = drift


# What a process document file is called in the run directory (the session's only copy of it).
PROCESS_DOC_COPY = "process_doc.md"
ADDRESS_DOC_COPY = "address_doc.md"


@dataclass(frozen=True)
class JobPaths:
    run_dir: Path
    worktree: Path
    report: Path
    replies_plan: Path
    job_dir: Path


@dataclass(frozen=True)
class Prepared:
    pr: PRFull
    drift: bool
    clone: ReviewClone  # the job clone the session runs in
    files: int | None = None  # the changed files Prepare counted from the diff (GitLab); None: the forge's count


def job_paths(
    clone_dir: Path, cfg: ProcessPartConfig, number: int, head: str, jobs_dir: Path, job_id: str,
) -> JobPaths:
    """The job's paths, clone_dir being its job clone: the worktree must lie inside the job's own directory
    (clone_dir's parent), which the runner removes when the job ends."""
    root = clone_dir.resolve()
    values = placeholder_values(JOB_PATH_PLACEHOLDERS, pr=str(number), head9=head[:9])

    def resolved(name: str, template: str) -> Path:
        try:
            value = expand([template], values)[0]
        except TEMPLATE_ERRORS as e:
            raise PrepareError("failed", f"{name}: {e}") from None
        return (root / value).resolve()

    run_dir = resolved("run_dir", cfg.run_dir)
    replies_plan = resolved("replies_plan", cfg.replies_plan)
    worktree = resolved("worktree_dir", cfg.worktree_dir)
    _check_inside(root, run_dir, replies_plan)
    if root.parent not in worktree.parents:
        raise PrepareError("failed", "worktree_dir is outside the job's directory")
    return JobPaths(
        run_dir=run_dir,
        worktree=worktree,
        report=run_dir / f"report_{head[:9]}.md",
        replies_plan=replies_plan,
        job_dir=jobs_dir / job_id,
    )


def _check_inside(root: Path, run_dir: Path, replies_plan: Path) -> None:
    """Prepare empties run_dir and writes into the plan's directory: both strictly inside the clone
    (so run_dir is never the clone itself), with no symlink on the way."""
    for name, path, directory in (("run_dir", run_dir, run_dir),
                                  ("replies_plan", replies_plan, replies_plan.parent)):
        if root not in path.parents or directory.resolve() != directory:
            raise PrepareError("failed", f"{name} is outside the review clone")


def section_text(doc: str, heading: str) -> str | None:
    """The section whose heading line's text is `heading`, from that line through the line before the
    next heading of the same or a higher level; None when absent. A line in a fenced code block (a shell
    comment, say) is never a heading."""
    lines = doc.splitlines(keepends=True)
    in_fence = fenced([line.rstrip("\r\n") for line in lines])
    start, level = None, 0
    for i, line in enumerate(lines):
        if in_fence[i] or not (m := _HEADING.match(line.rstrip("\r\n"))):
            continue
        if start is not None and len(m.group(1)) <= level:
            return "".join(lines[start:i])
        if start is None and _CLOSING.sub("", (m.group(2) or "").strip()).strip() == heading:
            start, level = i, len(m.group(1))
    return None if start is None else "".join(lines[start:])


def section_hash(text: str) -> str:
    return hashlib.sha256("\n".join(line.rstrip() for line in text.splitlines()).encode()).hexdigest()


def meta_env(head: str, base: str, files: int, changed: int, merge_base: str, worktree: Path) -> str:
    # Quoted: the session's shell sources it, and BASE is a name GitHub gives.
    q = shlex.quote
    return (f"HEAD={q(head)}\nBASE={q(base)}\nFILES={files}\nCHANGED={changed}\nMB={q(merge_base)}\n"
            f"WT={q(str(worktree))}\n")


def _one_line(text: str) -> str:
    return " ".join(text.split())


def existing_comments_md(c: PRComments) -> str:
    lines = []
    for x in c.inline:
        where = x["path"] if x["line"] is None else f'{x["path"]}:{x["line"]}'
        lines.append(f'- {x["login"]} `{where}` [id {x["id"]}]: {_one_line(x["body"])}')
    lines += [f'- review by {r["login"]} [{r["state"]}]: {_one_line(r["body"])}' for r in c.reviews]
    lines += [f'- conversation, {x["login"]}: {_one_line(x["body"])}' for x in c.conversation]
    return "".join(f"{line}\n" for line in lines) or "(none)\n"


async def ticket_json(tracker, key: str) -> dict:
    """The ticket for ticket.json, or {"error": ...}: a failure is never fatal, and its text (not ours,
    it may hold a secret) is never written."""
    if not key:
        return {"error": "no ticket key in the PR title"}
    if tracker is None:
        return {"error": "no tracker for this project"}
    try:
        ticket = await tracker.get_ticket(key)
        comments = await tracker.get_comments(key)
    except Exception as e:
        return {"error": f"tracker read failed: {type(e).__name__}"}
    return {
        "summary": ticket.summary,
        "description": ticket.description,
        "comments": [{"author": c.author, "created": c.created, "body": c.body} for c in comments],
    }


def _github_failure(e: Exception) -> str:
    # A ForgeError's text is a status, never GitHub's own text; any other error is named by its class only.
    return str(e) if isinstance(e, ForgeError) else type(e).__name__


async def checks_json(forge, number: int) -> dict:
    """The head's CI checks for checks.json, with its pipeline's own status on GitLab (it can fail in a job the
    checks do not list), or {"error": ...}: the review runs without them."""
    try:
        state = await forge.merge_state(number)
    except Exception as e:
        return {"error": _github_failure(e)}
    checks = [{"name": c.name, "state": c.state, "word": c.word} for c in state.checks or ()]
    return {"checks": checks, **({"pipeline": state.pipeline} if state.pipeline else {})}


async def prior_comments_md(forge, number: int) -> str:
    """prior_comments.md: the review comments earlier PRs got on this PR's files that already existed, grouped by
    PR, newest first; "(none)", or "(unavailable: ...)" when GitHub failed, which never stops the review."""
    try:
        paths = [path for path, status in await forge.pr_files(number) if status != "added"]
        comments = await forge.prior_review_comments(number, paths)
    except Exception as e:
        return f"(unavailable: {_github_failure(e)})\n"
    blocks: dict[int, list[str]] = {}
    for c in comments:
        where = c["path"] if c["line"] is None else f'{c["path"]}:{c["line"]}'
        blocks.setdefault(c["pr"], [f'## PR {pr_ref(c["pr"])}: {_one_line(c["title"])}']).append(
            f'- {c["login"]} `{where}`: {_one_line(c["body"])}')
    return "\n\n".join("\n".join(lines) for lines in blocks.values()) + "\n" if blocks else "(none)\n"


def _numstat(text: str) -> tuple[int, int]:
    """(files, added + deleted lines) of a `git diff --numstat`; a binary file's `-` counts as 0."""
    files = changed = 0
    lines = text.split("\n")  # not splitlines(): a path's U+2028, U+2029 or U+0085 is not a break
    if lines and lines[-1] == "":
        lines.pop()
    for line in lines:
        added, deleted, _ = line.split("\t", 2)
        files += 1
        changed += sum(int(n) for n in (added, deleted) if n.isdigit())
    return files, changed


def _anchors_json(diff_text: str) -> str:
    amap = {path: {str(n): kind for n, kind in lines.items()} for path, lines in anchor_map(diff_text).items()}
    return json.dumps(amap, indent=2, ensure_ascii=False) + "\n"


def _write_json(path: Path, data: dict | list) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _findings_of(store: ReviewerStore, job: Job) -> list[dict]:
    """A findings job's findings.json: the confirmed findings of the self-review its request names, whose report must
    be of the job's head."""
    run = store.run(job.id)
    review_id = run.request.get("review") if run else None
    review = store.job(review_id) if isinstance(review_id, str) else None
    review_run = store.run(review.id) if review else None
    if (review is None or review.kind != "review" or review.head_sha != job.head_sha
            or review_run is None or not review_run.report):
        raise PrepareError("failed", N_("the self-review's report is gone"))
    findings = confirmed_findings(review_run.report)
    if not findings:
        raise PrepareError("failed", N_("no confirmed findings"))
    return findings


async def prepare(
    ctx: RepoContext, job: Job, paths: JobPaths, *, store: ReviewerStore, tracker, now: str, job_clone_dir: Path,
) -> Prepared:
    """Get the job's PR ready for the review session in a job clone of its own at job_clone_dir (paths are that
    clone's). It holds ctx.clone.lock only for the review clone's own git: refresh, the PR head, the drift check
    and the job clone. A job that cannot start raises PrepareError with its outcome."""
    try:
        return await _prepare(ctx, job, paths, store, tracker, now, job_clone_dir)
    except (ForgeError, CloneError, ReadinessError) as e:
        raise _prepare_error(e) from None


def _prepare_error(e: Exception, drift: bool = False) -> PrepareError:
    if isinstance(e, ForgeError):
        if e.status in _TOKEN_FAILING:
            return PrepareError("requeue", "forge token failing", drift)
        if e.unavailable:
            return PrepareError("unavailable", f"{forge_name()} unavailable", drift)
        return PrepareError("failed", str(e)[:_FORGE_ERROR_LIMIT], drift)
    return PrepareError("failed", str(e), drift)  # a CloneError's or ReadinessError's text is already redacted


def _read_doc_file(path: str) -> str:
    """A process document file beside the YAML; it can be deleted after the config was loaded."""
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        raise PrepareError("failed", f"the process document file is missing: {Path(path).name}") from None
    except UnicodeDecodeError:
        raise PrepareError("failed", f"the process document file is unreadable: {Path(path).name}") from None


def _drift(ctx: RepoContext, store: ReviewerStore, now: str, doc_text: str | None = None) -> bool:
    """Whether the preparation section changed since the last job's (its new hash stored); read from the review
    clone under its lock (or from `doc_text`, the doc_file's text), so parallel Prepares of one repo report a
    change once."""
    process = ctx.cfg.process
    heading = process.prepare_section
    if doc_text is None:
        doc_text = (ctx.clone.path / process.doc).read_text(encoding="utf-8")
    section = section_text(doc_text, heading)
    if section is None:
        raise PrepareError("failed", f'section "{heading}" not found in {process.doc or Path(process.doc_path).name}')
    new, old = section_hash(section), store.prepare_hash(ctx.scope)
    if new != old:
        store.set_prepare_hash(ctx.scope, new, now)
    return bool(old) and new != old


async def _prepare(
    ctx: RepoContext, job: Job, paths: JobPaths, store: ReviewerStore, tracker, now: str, job_clone_dir: Path,
) -> Prepared:
    process = ctx.cfg.process
    doc, base, n, head = process.doc, ctx.cfg.base_branch, job.number, job.head_sha

    pr = await ctx.forge.pr_full(n)
    if pr.state != "open":
        raise PrepareError("cancelled", "PR closed")
    if pr.head_sha != head:
        raise PrepareError("superseded", "head moved")
    findings = _findings_of(store, job) if job.kind == "findings" else None
    # A document file is read once: the drift hash and the session's copy are of the same text.
    copies: dict[str, str] = {}
    if process.doc_path:
        copies[PROCESS_DOC_COPY] = _read_doc_file(process.doc_path)
    if job.kind in FIX_KINDS and process.address_doc_path:
        copies[ADDRESS_DOC_COPY] = _read_doc_file(process.address_doc_path)
    async with ctx.clone.lock:
        base_sha = await ctx.clone.refresh()
        if doc and not ctx.clone.has_file(doc):
            raise PrepareError("failed", f"{doc} not on {base}")
        if job.kind in FIX_KINDS and process.address_doc and not ctx.clone.has_file(process.address_doc):
            raise PrepareError("failed", f"{process.address_doc} not on {base}")
        if await ctx.clone.fetch_pr_head(n) != head:
            raise PrepareError("superseded", "head moved")
        # The drift check comes before everything that may fail: a changed section is reported even then.
        drift = _drift(ctx, store, now, copies.get(PROCESS_DOC_COPY))
        try:
            # The readiness command needs the forge token: it runs from the review clone, never a job clone.
            threads = await ctx.readiness.threads(ctx.clone.path, n)
            if threads["head_sha"] != head:
                raise PrepareError("superseded", "head moved", drift)
            if pr.base != base:  # stacked on another PR's branch: the job clone needs it for the merge base
                try:
                    await ctx.clone.fetch_branch(pr.base)
                    clone = await ctx.clone.make_job_clone(job_clone_dir, n)
                finally:  # the job clone has its own copy now, or there is none
                    await ctx.clone.forget_branch(pr.base)
            else:
                clone = await ctx.clone.make_job_clone(job_clone_dir, n)
            # The steps run from the job clone's base checkout: it must be the commit just fetched, whatever ref a
            # stacked base's name could have aliased.
            if await clone.base_sha() != base_sha:
                raise PrepareError("failed", f"the job clone's {base} is not the one just fetched", drift)
        except (ForgeError, CloneError, ReadinessError) as e:
            raise _prepare_error(e, drift) from None
    try:
        return await _prepare_job_clone(ctx, clone, pr, paths, tracker, drift, threads, findings=findings,
                                        review=job.kind == "review", copies=copies)
    except (ForgeError, CloneError, ReadinessError) as e:
        raise _prepare_error(e, drift) from None


async def _prepare_job_clone(
    ctx: RepoContext, clone: ReviewClone, pr: PRFull, paths: JobPaths, tracker, drift: bool, threads: dict,
    *, findings: list[dict] | None = None, review: bool = False, copies: dict[str, str] | None = None,
) -> Prepared:
    """The rest of Prepare, in the job clone, the review clone's lock not held. `findings`: a findings job's
    findings.json. `review`: a review job, the only one that reads the head's checks and earlier PRs' comments.
    `copies`: the document files' texts by the name they get in the run directory."""
    process, n, head = ctx.cfg.process, pr.number, pr.head_sha
    await clone.detach_at_base()
    # Again on the job clone's checkout: the base branch may since have put a symlink on the way.
    _check_inside(clone.path.resolve(), paths.run_dir, paths.replies_plan)
    # Against the PR's own base, as GitHub diffs it (another PR's branch for a stacked PR): only that branch's objects
    # are read; the steps below still run from the configured base's checkout.
    merge_base = await clone.merge_base(head, pr.base)

    # Emptied: a run directory the base branch tracks would otherwise be archived with this job
    # (the job keeps its own copies in job_dir).
    if paths.run_dir.exists():
        shutil.rmtree(paths.run_dir)
    paths.run_dir.mkdir(parents=True)
    paths.replies_plan.parent.mkdir(parents=True, exist_ok=True)
    paths.replies_plan.unlink(missing_ok=True)
    await clone.add_worktree(paths.worktree, head)

    run = paths.run_dir
    for name, text in (copies or {}).items():  # the session reads no file outside its directory
        (run / name).write_text(text, encoding="utf-8")
    files, changed = pr.changed_files, pr.additions + pr.deletions
    counted: int | None = None
    if ctx.forge.name == GITLAB:
        # The MR API has no additions or deletions: count them from the diff. Its file count is null until GitLab
        # has computed the diff: the runner takes this one.
        files, changed = _numstat(await clone.diff(merge_base, head, "--numstat"))
        counted = files
        # GitLab's poster anchors by Cleave's map (GitHub's tools by the repo's own). The session reads the run's
        # copy; the poster, after the job, the job copy's (a name it reserves). A repo's prepare step that writes the
        # same name in the run directory (below) overrides only the first.
        anchors = _anchors_json(await clone.diff(merge_base, head, "-U3"))
        paths.job_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        (run / "anchors.json").write_text(anchors, encoding="utf-8")
        (paths.job_dir / ANCHORS_PREPARED).write_text(anchors, encoding="utf-8")
    (run / "meta.env").write_text(
        meta_env(head, pr.base, files, changed, merge_base, paths.worktree), encoding="utf-8")
    (run / "pr_body.md").write_text(f"{pr.title}\n\n{pr.body}\n", encoding="utf-8")
    (run / "existing_comments.md").write_text(existing_comments_md(await ctx.forge.comments(n)), encoding="utf-8")
    if review:
        _write_json(run / "checks.json", await checks_json(ctx.forge, n))
        (run / "prior_comments.md").write_text(await prior_comments_md(ctx.forge, n), encoding="utf-8")
    _write_json(run / "threads.json", threads)
    if findings is not None:
        _write_json(run / "findings.json", findings)
    key = m.group(0) if (m := TICKET_KEY.search(pr.title)) else ""
    _write_json(run / "ticket.json", await ticket_json(tracker, key))

    values = placeholder_values(PREPARE_STEP_PLACEHOLDERS, pr=str(n), worktree=str(paths.worktree),
                                merge_base=merge_base, head9=head[:9], repo=ctx.readiness.repo)
    for i, step in enumerate(process.prepare_steps, 1):
        try:
            argv = expand(step, values)
        except TEMPLATE_ERRORS as e:
            raise PrepareError("failed", f"prepare step {i}: {e}", drift) from None
        # No token. The steps are offline and run from the job clone's base checkout; a step's own git reads
        # no host config.
        env = {**base_env(), **NO_HOST_GIT_ENV}
        result = await run_command(argv, cwd=clone.path, env=env, timeout=_STEP_TIMEOUT)
        if result.timed_out:
            raise PrepareError("failed", f"prepare step {i} failed: timed out after {_STEP_TIMEOUT} s", drift)
        if result.returncode != 0:
            tail = stderr_tail(ctx.clone.redact(result.stderr))  # the review clone's redact knows the token
            raise PrepareError("failed", f"prepare step {i} failed: {tail}", drift)
    return Prepared(pr, drift, clone, counted)
