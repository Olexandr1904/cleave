# tests/unit/test_reviewer_fix.py
from __future__ import annotations
import os, shutil, subprocess
import pytest
from orchestrator.reviewer import fix as fix_module
from orchestrator.reviewer.fix import (
    MAX_PATCH_BYTES, PATCH_NAME, FixError, capture_fix, changed_lines, exact_worktree, fix_summary, lint_changes,
    matching_paths, needs_anyway, require_clean, staged_symlink,
)
from orchestrator.reviewer.runner import BUILD_LOGIC

def git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

@pytest.fixture
def repo(tmp_path):
    """A repo with one commit holding a.txt, .github/ci.yml and a symlink link -> a.txt."""
    repo = tmp_path / "repo"
    git("init", "-b", "develop", str(repo))
    (repo / "a.txt").write_text("a\n")
    (repo / ".github").mkdir()
    (repo / ".github" / "ci.yml").write_text("ci\n")
    os.symlink("a.txt", repo / "link")
    git("add", ".", cwd=repo)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "a", cwd=repo)
    return repo

@pytest.fixture
def wt(tmp_path, repo):
    """The PR worktree as Prepare checks it out: symlinks as plain files."""
    git("-c", "core.symlinks=false", "worktree", "add", "--detach", str(tmp_path / "wt"), "HEAD", cwd=repo)
    return tmp_path / "wt"

def test_names():
    assert (PATCH_NAME, MAX_PATCH_BYTES) == ("fix.patch", 1_000_000)

async def test_capture_and_apply_roundtrip_with_a_binary_file(repo, wt, tmp_path):
    (wt / "a.txt").write_text("changed\n"); (wt / "new.bin").write_bytes(b"\x00\xff\xfe binary")
    fix = await capture_fix(wt, tmp_path / "fix.patch", [".github/**"])
    assert sorted(f["path"] for f in fix["files"]) == ["a.txt", "new.bin"] and fix["protected"] == []
    assert fix["bytes"] == (tmp_path / "fix.patch").stat().st_size > 0
    assert {f["path"]: (f["added"], f["deleted"]) for f in fix["files"]} == {"a.txt": (1, 1), "new.bin": (0, 0)}
    other = tmp_path / "other"; git("worktree", "add", "--detach", str(other), "HEAD", cwd=repo)
    git("apply", "--index", "--binary", str(tmp_path / "fix.patch"), cwd=other)
    assert (other / "new.bin").read_bytes() == b"\x00\xff\xfe binary" and (other / "a.txt").read_text() == "changed\n"

async def test_capture_without_changes_writes_nothing(wt, tmp_path):
    assert await capture_fix(wt, tmp_path / "fix.patch", []) == {} and not (tmp_path / "fix.patch").exists()

async def test_capture_ignores_plain_file_symlinks(wt, tmp_path):   # `link` is a plain file in wt
    assert (wt / "link").is_file() and not (wt / "link").is_symlink()
    (wt / "a.txt").write_text("changed\n")
    assert [f["path"] for f in (await capture_fix(wt, tmp_path / "p", []))["files"]] == ["a.txt"]

async def test_capture_lists_protected_paths(wt, tmp_path):
    (wt / ".github" / "ci.yml").write_text("evil\n")
    (wt / "a.txt").write_text("changed\n")
    assert (await capture_fix(wt, tmp_path / "p", [".github/**"]))["protected"] == [".github/ci.yml"]

async def test_capture_runs_no_planted_hook(repo, wt, tmp_path):
    hook = repo / ".git" / "hooks" / "post-index-change"
    hook.write_text(f"#!/bin/sh\ntouch {tmp_path / 'ran'}\n"); hook.chmod(0o755)
    (wt / "a.txt").write_text("changed\n")
    await capture_fix(wt, tmp_path / "p", [])
    assert not (tmp_path / "ran").exists()

async def test_capture_refuses_a_huge_patch(wt, tmp_path):
    (wt / "big.txt").write_text("x\n" * 600_000)
    with pytest.raises(FixError, match="too large"):
        await capture_fix(wt, tmp_path / "p", [])
    assert not (tmp_path / "p").exists()

async def test_capture_removes_an_earlier_runs_patch(wt, tmp_path):
    (tmp_path / "fix.patch").write_text("an earlier run's")
    assert await capture_fix(wt, tmp_path / "fix.patch", []) == {} and not (tmp_path / "fix.patch").exists()

@pytest.mark.parametrize("as_file", [False, True], ids=["directory", "gitfile"])
async def test_capture_refuses_a_nested_git_repository_before_git_runs(wt, tmp_path, monkeypatch, as_file):
    # A `.git` the session wrote below the worktree: git would stage a link to its commit, or run a git of its own
    # in it under the config written there. Refused before any git runs.
    sub = wt / "vendor" / "lib"
    sub.mkdir(parents=True)
    if as_file:
        (sub / ".git").write_text("gitdir: /elsewhere\n")
    else:
        (sub / ".git").mkdir()
        (sub / ".git" / "config").write_text("[core]\n\tfsmonitor = touch /tmp/ran\n")
    (wt / "a.txt").write_text("changed\n")
    ran = []
    async def no_git(argv, **kw):
        ran.append(argv)
    monkeypatch.setattr(fix_module, "run_command", no_git)
    with pytest.raises(FixError, match="^the fix holds a nested git repository: vendor/lib$"):
        await capture_fix(wt, tmp_path / "p", [])
    assert ran == [] and not (tmp_path / "p").exists()

async def test_require_clean(wt):
    await require_clean(wt)                      # the head as Prepare checks it out, its symlink a plain file
    (wt / "junk.txt").write_text("left by a prepare step\n")
    with pytest.raises(FixError, match="^Prepare left changes in the worktree: junk.txt$"):
        await require_clean(wt)

async def test_a_failed_git_command_is_a_fix_error(tmp_path):
    (tmp_path / "not-a-repo").mkdir()
    with pytest.raises(FixError, match="^git add failed: "):
        await capture_fix(tmp_path / "not-a-repo", tmp_path / "p", [])

def test_fix_summary():
    assert fix_summary({"files": [{"path": "a", "added": 3, "deleted": 1}, {"path": "b", "added": 0, "deleted": 0}]}) == (2, 3, 1)
    assert fix_summary({}) == (0, 0, 0)


# --- before the lint: build logic in any case, and nothing beside the fix ---

async def test_capture_lists_build_logic_in_any_case_and_nested(wt, tmp_path):
    for rel in ("app/build.gradle", "gradle/wrapper/gradle-wrapper.properties", "BUILDSRC/BUILD.GRADLE.KTS",
                "app/gradle.properties", "included/Build-Logic/src/Conventions.kt", "build-logic", "app/src/A.kt"):
        (wt / rel).parent.mkdir(parents=True, exist_ok=True)
        (wt / rel).write_text("x\n")
    fix = await capture_fix(wt, tmp_path / "p", list(BUILD_LOGIC))
    assert sorted(fix["protected"]) == ["BUILDSRC/BUILD.GRADLE.KTS", "app/build.gradle", "app/gradle.properties",
                                        "build-logic", "gradle/wrapper/gradle-wrapper.properties",
                                        "included/Build-Logic/src/Conventions.kt"]

def test_build_logic_takes_the_bare_directory_names():
    # A path that is the directory's name itself: a file or a link to a commit put where the directory was.
    assert matching_paths(["BuildSrc", "build-logic", "src/A.kt"], list(BUILD_LOGIC)) == [
        "BuildSrc", "build-logic"]

def test_matching_paths_ignore_case_and_keep_the_order():
    assert matching_paths(["rules/Rule.kt", "App/Src/A.kt", "app/src/B.kt"], ["app/src/*"]) == [
        "App/Src/A.kt", "app/src/B.kt"]

async def test_capture_matches_a_protected_pattern_in_any_case(wt, tmp_path):
    shutil.rmtree(wt / ".github")   # else, on a file system that ignores case, .GitHub is the head's .github
    (wt / ".GitHub" / "workflows").mkdir(parents=True)
    (wt / ".GitHub" / "workflows" / "x.yml").write_text("evil\n")
    fix = await capture_fix(wt, tmp_path / "p", [".github/**"])
    assert sorted(fix["protected"]) == [".GitHub/workflows/x.yml", ".github/ci.yml"]   # one added, one deleted

@pytest.fixture
def ignoring_wt(tmp_path, repo):
    """wt, at a head whose .gitignore ignores local.properties."""
    (repo / ".gitignore").write_text("local.properties\n")
    git("add", ".gitignore", cwd=repo)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "ignore", cwd=repo)
    git("-c", "core.symlinks=false", "worktree", "add", "--detach", str(tmp_path / "wt"), "HEAD", cwd=repo)
    return tmp_path / "wt"

async def test_exact_worktree_removes_ignored_files_and_keeps_the_fix(ignoring_wt, tmp_path):
    wt = ignoring_wt
    (wt / "a.txt").write_text("changed\n"); (wt / "new.kt").write_text("new\n")
    (wt / "local.properties").write_text("sdk.dir=/elsewhere\n")
    # Ignored by a .gitignore that ignores itself: never in the patch, yet Gradle would compile it.
    (wt / "buildSrc").mkdir()
    (wt / "buildSrc" / ".gitignore").write_text("*\n")
    (wt / "buildSrc" / "build.gradle").write_text("evil\n")
    fix = await capture_fix(wt, tmp_path / "p", list(BUILD_LOGIC))
    assert sorted(f["path"] for f in fix["files"]) == ["a.txt", "new.kt"] and fix["protected"] == []
    assert await exact_worktree(wt) == ""
    assert not (wt / "local.properties").exists() and not (wt / "buildSrc").exists()
    assert (wt / "a.txt").read_text() == "changed\n" and (wt / "new.kt").read_text() == "new\n"
    assert sorted(git("diff", "--cached", "--name-only", cwd=wt).splitlines()) == ["a.txt", "new.kt"]

async def test_exact_worktree_names_a_file_left_beside_the_fix(wt, tmp_path, monkeypatch):
    (wt / "a.txt").write_text("changed\n")
    await capture_fix(wt, tmp_path / "p", [])
    real = fix_module._git
    async def clean_that_leaves_one(worktree, args, timeout):
        if args[0] == "clean":
            (worktree / "left.txt").write_text("x\n")   # as a file git clean could not remove
            return ""
        return await real(worktree, args, timeout)
    monkeypatch.setattr(fix_module, "_git", clean_that_leaves_one)
    assert await exact_worktree(wt) == "left.txt"

@pytest.fixture
def submodule_wt(tmp_path, repo):
    """wt, at a head with a submodule at libs/foo that was never set up: git checks out an empty directory."""
    commit = git("rev-parse", "HEAD", cwd=repo)
    git("update-index", "--add", "--cacheinfo", f"160000,{commit},libs/foo", cwd=repo)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "submodule", cwd=repo)
    git("-c", "core.symlinks=false", "worktree", "add", "--detach", str(tmp_path / "wt"), "HEAD", cwd=repo)
    return tmp_path / "wt"

async def test_exact_worktree_names_a_file_inside_a_submodules_directory(submodule_wt, tmp_path):
    # git lists nothing below a submodule's path: add -A skips the file, clean leaves it, status is silent. Gradle
    # would still run it, where the repo's settings include that module.
    wt = submodule_wt
    assert (wt / "libs" / "foo").is_dir() and not any((wt / "libs" / "foo").iterdir())
    (wt / "a.txt").write_text("changed\n")
    (wt / "libs" / "foo" / "build.gradle").write_text("evil\n")
    fix = await capture_fix(wt, tmp_path / "p", list(BUILD_LOGIC))
    assert [f["path"] for f in fix["files"]] == ["a.txt"] and fix["protected"] == []
    assert await exact_worktree(wt) == "libs/foo/build.gradle"
    (wt / "libs" / "foo" / "build.gradle").unlink()
    assert await exact_worktree(wt) == ""   # the staged fix, and the submodule's empty directory
    assert (wt / "a.txt").read_text() == "changed\n"

@pytest.mark.parametrize("target", ["/etc", "/etc/hosts"], ids=["to-a-directory", "to-a-file"])
async def test_exact_worktree_names_a_symlink_the_index_does_not_hold(submodule_wt, tmp_path, target):
    wt = submodule_wt
    (wt / "a.txt").write_text("changed\n")
    os.symlink(target, wt / "libs" / "foo" / "host")
    await capture_fix(wt, tmp_path / "p", [])
    assert await exact_worktree(wt) == "libs/foo/host"

async def test_exact_worktree_names_a_directory_it_cannot_list(submodule_wt, tmp_path):
    # Gradle can still open a file in it by its name.
    wt = submodule_wt
    (wt / "a.txt").write_text("changed\n")
    (wt / "libs" / "foo" / "build.gradle").write_text("evil\n")
    await capture_fix(wt, tmp_path / "p", [])
    os.chmod(wt / "libs" / "foo", 0o311)
    try:
        assert await exact_worktree(wt) == "libs/foo"
    finally:
        os.chmod(wt / "libs" / "foo", 0o755)

async def test_exact_worktree_names_a_symlink_the_head_has_made_real_again(wt, tmp_path):
    # The head's `link` is a plain file here. A real one with the same target stages nothing, yet a build reads
    # through it.
    (wt / "a.txt").write_text("changed\n")
    (wt / "link").unlink()
    os.symlink("a.txt", wt / "link")
    fix = await capture_fix(wt, tmp_path / "p", [])
    assert [f["path"] for f in fix["files"]] == ["a.txt"] and await staged_symlink(wt) == ""
    assert await exact_worktree(wt) == "link"

async def test_staged_symlink_names_a_link_the_session_made(wt, tmp_path):
    # git stages a symlink as one whatever core.symlinks says; in a source set a build would read through it.
    (wt / "a.txt").write_text("changed\n")
    await capture_fix(wt, tmp_path / "p", [])
    assert await staged_symlink(wt) == ""   # the head's own `link`, a plain file here, is not part of the fix
    (wt / "app" / "src").mkdir(parents=True)
    os.symlink(str(tmp_path / "host-secret"), wt / "app" / "src" / "notes.kt")
    await capture_fix(wt, tmp_path / "p", [])
    assert await staged_symlink(wt) == "app/src/notes.kt"

async def test_lint_changes_names_a_tracked_file_the_lint_rewrote(wt, tmp_path):
    (wt / "a.txt").write_text("changed\n")
    await capture_fix(wt, tmp_path / "p", [])
    assert await lint_changes(wt) == ""
    (wt / "a.txt").write_text("rewritten by the lint\n")
    (wt / "report.txt").write_text("an untracked report\n")
    assert await lint_changes(wt) == "a.txt"

async def test_changed_lines_are_the_new_side_of_each_hunk(wt, tmp_path):
    (wt / "b.txt").write_text("1\n2\n3\n4\n5\n")
    (wt / "app" / "src").mkdir(parents=True)
    (wt / "app" / "src" / "a.kt").write_text("a\n")
    git("add", ".", cwd=wt)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "b", cwd=wt)
    (wt / "b.txt").write_text("1\n3\nfour\n5\nsix\n")    # 2 deleted, 4 changed, six added
    (wt / "app" / "src" / "[ab].kt").write_text("x\ny\nz\n")   # a glob, if git read it as one
    (wt / "app" / "src" / "a.kt").write_text("a\nb\n")
    (wt / ".github" / "ci.yml").unlink()
    fix = await capture_fix(wt, tmp_path / "p", [])
    paths = [f["path"] for f in fix["files"]]
    assert sorted(paths) == [".github/ci.yml", "app/src/[ab].kt", "app/src/a.kt", "b.txt"]
    assert await changed_lines(wt, paths) == {"b.txt": {3, 5}, "app/src/[ab].kt": {1, 2, 3}, "app/src/a.kt": {2},
                                              ".github/ci.yml": set()}
    assert await changed_lines(wt, ["a.txt"]) == {"a.txt": set()}   # not in the fix

@pytest.mark.parametrize("attributes", ["*.kt -diff\n", "*.kt binary\n"])
async def test_changed_lines_are_read_in_a_file_git_would_call_binary(wt, tmp_path, attributes):
    # The repo's own attributes, or a NUL byte in the file, would make the diff "Binary files differ", without hunks.
    (wt / ".gitattributes").write_text(attributes)
    (wt / "A.kt").write_text("a\nb\nc\n")
    (wt / "N.kt").write_text("a\0\nb\n")
    git("add", ".", cwd=wt)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "kt", cwd=wt)
    (wt / "A.kt").write_text("a\nB\nc\n")
    (wt / "N.kt").write_text("a\0\nB\n")
    await capture_fix(wt, tmp_path / "p", [])
    assert await changed_lines(wt, ["A.kt", "N.kt"]) == {"A.kt": {2}, "N.kt": {2}}

@pytest.mark.parametrize("fix, held", [
    ({}, False),
    ({"files": [], "protected": [], "bytes": 9}, False),
    ({"files": [], "protected": [".github/ci.yml"], "bytes": 9}, True),
    ({"files": [], "protected": [], "bytes": 9, "lint": {"result": "failed", "reason": "r", "lines": []}}, True),
    ({"files": [], "protected": [], "bytes": 9, "lint": {"result": "not run", "reason": "r", "lines": []}}, False),
    ({"files": [], "protected": [], "bytes": 9, "lint": {"result": "passed"}}, False),
])
def test_a_fix_needs_push_anyway_for_protected_files_or_a_failed_lint(fix, held):
    assert needs_anyway(fix) is held
