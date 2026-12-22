"""Poster part of kind `command`: the repo's own tool posts a review or thread replies, a dry run first."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Protocol

from config.schemas import POSTER_PLACEHOLDERS, REPLIES_PLACEHOLDERS, PosterPartConfig
from orchestrator.reviewer.commands import (
    TEMPLATE_ERRORS, CommandResult, expand, part_env, placeholder_values, redact, run_command, stderr_tail,
)
from orchestrator.reviewer.poster_output import (
    PosterOutputError, parse_replies_results, parse_replies_steps, parse_review_confirm, parse_review_dry_run,
)


class PosterError(Exception):
    pass


@dataclass(frozen=True)
class PosterRun:
    """One poster run, parsed. `failure` and `dry_failure` are the two texts for a run that did not end well
    ("" when it ended well); `parsed` is a ReviewDryRun, the confirm batches (n of m, url), the replies steps or
    results, or None; `unknown` says why the output was not understood ("" otherwise); `refused`: the items of a
    unit the forge refused for what it is, which a retry would not land either; `unanswered`: the run stopped on a
    write the forge did not answer, which may have landed (both from GitLab's poster alone: a command's run never
    says)."""

    timed_out: bool
    returncode: int
    failure: str
    dry_failure: str
    parsed: Any
    unknown: str
    refused: tuple[int, ...] = ()
    unanswered: bool = False


class Poster(Protocol):
    """What the posting flow needs of a poster: the repo it posts to and the two runs, each a PosterRun."""

    repo: str

    async def review(self, clone_dir: Path, values: dict[str, str], *, confirm: bool) -> PosterRun: ...

    async def replies(self, clone_dir: Path, values: dict[str, str], *, confirm: bool) -> PosterRun: ...


def parsed_run(result: CommandResult, parse: Callable[[str], Any], confirm: bool) -> PosterRun:
    """The PosterRun of a finished command (its output already redacted)."""
    ended_well = not result.timed_out and result.returncode == 0
    failure = dry_failure = ""
    if not ended_well:
        tail = stderr_tail(result.stderr)
        if result.timed_out:
            failure, dry_failure = "the tool timed out", f"timed out after {int(result.timeout)} s"
        else:
            failure = f"the tool exited {result.returncode}" + (f": {tail}" if tail else "")
            dry_failure = tail or f"exit {result.returncode}"
    parsed, unknown = None, ""
    # A dry run that failed is refused on the failure, never on its output; a confirm run's output is read
    # whatever the exit: the forge alone decides what landed.
    if confirm or ended_well:
        try:
            parsed = parse(result.stdout)
        except PosterOutputError as e:
            unknown = str(e)
    return PosterRun(result.timed_out, result.returncode, failure, dry_failure, parsed, unknown)


class CommandPoster:
    """Runs the configured poster commands from the review clone with the forge token. A dry run and its confirm
    run share one argv but the last argument: the dry-run flag, or the confirm flag."""

    def __init__(self, cfg: PosterPartConfig, *, repo: str, token: str, dry_timeout: float = 300.0,
                 confirm_timeout: float = 900.0):
        self.repo = repo
        self._cfg = cfg
        self._token = token
        self._dry_timeout = dry_timeout
        self._confirm_timeout = confirm_timeout

    def __repr__(self) -> str:
        return f"CommandPoster(repo={self.repo!r})"

    async def review(self, clone_dir: Path, values: dict[str, str], *, confirm: bool) -> PosterRun:
        values = placeholder_values(POSTER_PLACEHOLDERS, **values)
        parse = parse_review_confirm if confirm else parse_review_dry_run
        return await self._run(self._cfg.review_command, values, clone_dir, confirm, parse)

    async def replies(self, clone_dir: Path, values: dict[str, str], *, confirm: bool) -> PosterRun:
        values = placeholder_values(REPLIES_PLACEHOLDERS, **values)
        parse = parse_replies_results if confirm else parse_replies_steps
        return await self._run(self._cfg.replies_command, values, clone_dir, confirm, parse)

    async def _run(self, template: list[str], values: dict[str, str], clone_dir: Path,
                   confirm: bool, parse: Callable[[str], Any]) -> PosterRun:
        try:
            argv = expand(template, values)
        except TEMPLATE_ERRORS as e:
            raise PosterError(f"bad command template: {e}") from None
        argv.append(self._cfg.confirm_flag if confirm else self._cfg.dry_run_flag)
        timeout = self._confirm_timeout if confirm else self._dry_timeout
        result = await run_command(argv, cwd=clone_dir, env=part_env(self._token), timeout=timeout)
        result = replace(result, stdout=redact(result.stdout, [self._token]),
                         stderr=redact(result.stderr, [self._token]))
        return parsed_run(result, parse, confirm)
