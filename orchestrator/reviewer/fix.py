"""An address job's fix: Cleave's own git turns the session's changes in the PR's worktree into one patch."""
from __future__ import annotations

import asyncio
import fnmatch
import os
import re
from pathlib import Path

from orchestrator.reviewer.commands import NO_HOST_GIT_ENV, base_env, run_command, stderr_tail

PATCH_NAME = "fix.patch"  # in the job's copy
MAX_PATCH_BYTES = 1_000_000
# A hunk's header in a diff: the new side's first line and its count (1 when left out, 0 for a hunk that only deletes).
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)


class FixError(Exception):
    """Why the fix was not kept; its text is the job's failure reason."""


async def _git(worktree: Path, args: list[str], timeout: float) -> str:
    """git in the worktree after its session: no host config, no hook, no fsmonitor, the PR's symlinks plain files
    as Prepare checked them out, and no walking up past the worktree's directory. The caller has checked that the
    session left the job clone's guarded git files and the worktree's .git pointer as they were."""
    argv = ["git", "-C", str(worktree), "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
            "-c", "core.symlinks=false", *args]
    env = {**base_env(), **NO_HOST_GIT_ENV, "GIT_CEILING_DIRECTORIES": str(worktree.parent)}
    result = await run_command(argv, cwd=worktree.parent, env=env, timeout=timeout)
    if result.timed_out:
        raise FixError(f"git {args[0]} failed: timed out after {int(timeout)} s")
    if result.returncode != 0:
        raise FixError(f"git {args[0]} failed: {stderr_tail(result.stderr)}")
    return result.stdout


def _nested_repo(worktree: Path) -> str | None:
    """The first directory below the worktree with a `.git` of its own, None when there is none. Asked of the file
    system, as git asks it: on the host's APFS `.GIT` is one too."""
    for root, dirs, _ in os.walk(worktree):
        for name in dirs:
            path = os.path.join(root, name)
            if os.path.lexists(os.path.join(path, ".git")):
                return os.path.relpath(path, worktree)
    return None


async def require_clean(worktree: Path, *, timeout: float = 300.0) -> None:
    """Before the session: the worktree holds the head and nothing else. The fix is everything that differs from
    the head afterwards, so a file a Prepare step left there would be pushed with it; FixError names the first."""
    status = await _git(worktree, ["status", "--porcelain", "-z", "--untracked-files=all"], timeout)
    if changed := [entry[3:] for entry in status.split("\0") if entry]:
        raise FixError(f"Prepare left changes in the worktree: {changed[0]}")


async def capture_fix(worktree: Path, patch: Path, protected: list[str], *, timeout: float = 300.0) -> dict:
    """{} when the worktree is unchanged (no file written), else
    {"files": [{"path": str, "added": int, "deleted": int}], "protected": [str], "bytes": int}.

    Everything in the worktree is staged and written to `patch` as a binary-safe diff against the head (no
    external diff, no textconv); a binary file counts 0 added and 0 deleted lines. A patch over MAX_PATCH_BYTES
    is deleted and raises FixError, as does a failed git command, and a worktree that holds a nested git
    repository. `protected`: patterns (fnmatch, any case) whose paths are listed, since such a fix is pushed only
    on "push anyway"."""
    patch.unlink(missing_ok=True)  # an earlier run's: no patch must mean no file
    # Before any git runs here: the session can write a `.git` into a directory below the worktree. git would
    # stage that directory as a link to a commit, and where the head has a submodule at it, git starts a git of
    # its own inside it, under the config the session wrote there (its fsmonitor and hooks are commands).
    if (nested := await asyncio.to_thread(_nested_repo, worktree)) is not None:
        raise FixError(f"the fix holds a nested git repository: {nested}")
    await _git(worktree, ["add", "-A"], timeout)
    numstat = await _git(worktree, ["diff", "--cached", "--numstat", "-z", "--no-renames", "HEAD"], timeout)
    files = []
    for entry in filter(None, numstat.split("\0")):
        added, deleted, path = entry.split("\t", 2)
        files.append({"path": path, "added": int(added) if added != "-" else 0,
                      "deleted": int(deleted) if deleted != "-" else 0})
    if not files:
        return {}
    await _git(worktree, ["diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv", "--no-color",
                          "--no-renames", f"--output={patch}", "HEAD"], timeout)
    size = patch.stat().st_size
    if size > MAX_PATCH_BYTES:
        patch.unlink()
        raise FixError(f"the fix is too large: {size} bytes")
    return {"files": files, "protected": matching_paths([f["path"] for f in files], protected), "bytes": size}


def matching_paths(paths: list[str], patterns: list[str]) -> list[str]:
    """The paths a pattern (fnmatch) matches, in order. Without regard to case: on the host's APFS
    `BUILDSRC/Build.Gradle` is the file `buildSrc/build.gradle`."""
    folded = [p.casefold() for p in patterns]
    return [path for path in paths if any(fnmatch.fnmatchcase(path.casefold(), p) for p in folded)]


async def exact_worktree(worktree: Path, *, timeout: float = 300.0) -> str:
    """After capture_fix: remove every untracked and ignored file, so the worktree holds the head and the staged fix
    alone; "" then, else the first path still left: a file or symlink the index does not hold, or a directory that
    cannot be listed. An ignored file never reaches the patch, so the protected check never sees it, and a build
    would still read it (a `buildSrc/` that ignores itself)."""
    await _git(worktree, ["clean", "-ffdqx"], timeout)
    tracked = set(filter(None, (await _git(worktree, ["ls-files", "-z"], timeout)).split("\0")))
    return await asyncio.to_thread(_untracked_entry, worktree, tracked)


def _untracked_entry(worktree: Path, tracked: set[str]) -> str:
    """The first symlink below the worktree, file whose path is not in `tracked`, or directory that cannot be
    listed; "" when there is none. Asked of the file system, not of git: git lists nothing below a submodule's path,
    so a file there is neither staged, cleaned nor reported, and a build that includes the module would run it. The
    root's `.git` pointer is skipped; a symlink is never followed."""
    def unlisted(error: OSError) -> None:
        raise error
    try:
        for root, dirs, files in os.walk(worktree, onerror=unlisted):
            here = os.path.relpath(root, worktree)
            if here == ".":
                dirs[:] = [name for name in dirs if name != ".git"]
                files = [name for name in files if name != ".git"]
            dirs.sort()
            # os.walk lists a symlink to a directory with the directories, and does not go into it.
            links = [name for name in dirs if os.path.islink(os.path.join(root, name))]
            for name in sorted([*files, *links]):
                path = os.path.normpath(os.path.join(here, name))
                # Prepare checks the head's symlinks out as plain files: a symlink here is the session's, even at a
                # path the index holds, and a build would read through it.
                if path not in tracked or os.path.islink(os.path.join(root, name)):
                    return path
    except OSError as e:
        return os.path.relpath(e.filename, worktree)
    return ""


async def staged_symlink(worktree: Path, *, timeout: float = 300.0) -> str:
    """After capture_fix: the first path the fix stages as a symlink, "" when it stages none. git stages a symlink
    the session made as one, core.symlinks=false or not."""
    raw = await _git(worktree, ["diff", "--cached", "--raw", "-z", "--no-renames", "HEAD"], timeout)
    fields = raw.split("\0")
    # Each change: ":<old mode> <new mode> <old id> <new id> <status>", then its path.
    return next((path for meta, path in zip(fields[::2], fields[1::2]) if meta.split(" ")[1:2] == ["120000"]), "")


async def lint_changes(worktree: Path, *, timeout: float = 300.0) -> str:
    """The first tracked path whose content in the worktree differs from the staged fix, "" when none does."""
    changed = await _git(worktree, ["diff", "--name-only", "-z"], timeout)
    return next(filter(None, changed.split("\0")), "")


async def changed_lines(worktree: Path, paths: list[str], *, timeout: float = 300.0) -> dict[str, set[int]]:
    """After capture_fix: by path, the numbers of the lines the staged fix adds or changes in each of `paths`, from
    the new side of each hunk of its diff against the head without context (none for a path it only deletes from or
    does not change)."""
    lines = {}
    for path in paths:
        # One diff per path, named literally: a path in a patch's header comes back quoted, and a path with "[" in
        # it would be a glob. As text: the repo's attributes (-diff, binary) or a NUL byte would leave no hunk.
        diff = await _git(worktree, ["diff", "--cached", "-U0", "--text", "--no-color", "--no-ext-diff",
                                     "--no-textconv", "--no-renames", "HEAD", "--", f":(literal){path}"], timeout)
        lines[path] = {n for m in _HUNK.finditer(diff) for n in range(int(m[1]), int(m[1]) + int(m[2] or 1))}
    return lines


def fix_summary(fix: dict) -> tuple[int, int, int]:
    """The fix's files, added lines and deleted lines."""
    files = fix.get("files", [])
    return len(files), sum(f["added"] for f in files), sum(f["deleted"] for f in files)


def needs_anyway(fix: dict) -> bool:
    """Whether the fix is pushed only on "push anyway": it touches protected files, or it failed lint."""
    return bool(fix.get("protected")) or fix.get("lint", {}).get("result") == "failed"
