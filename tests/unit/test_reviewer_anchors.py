# tests/unit/test_reviewer_anchors.py
from __future__ import annotations

import os
import subprocess

from orchestrator.reviewer.anchors import anchor_map, old_line, place

# A scratch repo's git: no host config, a fixed author.
_GIT_ENV = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}

DIFF = """diff --git a/app/A.kt b/app/A.kt
index 111..222 100644
--- a/app/A.kt
+++ b/app/A.kt
@@ -10,4 +10,5 @@ fun f() {
 ctx10
-gone
+new11
+new12
 ctx13
 ctx14
diff --git a/app/Gone.kt b/app/Gone.kt
deleted file mode 100644
index 333..000
--- a/app/Gone.kt
+++ /dev/null
@@ -1,2 +0,0 @@
-a
-b
"""

RENAME = """diff --git a/old/B.kt b/new/B.kt
similarity index 80%
rename from old/B.kt
rename to new/B.kt
index 111..222 100644
--- a/old/B.kt
+++ b/new/B.kt
@@ -3,3 +3,3 @@
 c3
-x
+y
 c5
"""


def test_anchor_map_added_and_context():
    assert anchor_map(DIFF) == {
        "app/A.kt": {10: "context", 11: "added", 12: "added", 13: "context", 14: "context"},
    }


def test_anchor_map_rename():
    assert anchor_map(RENAME) == {"new/B.kt": {3: "context", 4: "added", 5: "context"}}


def test_place_inline():
    amap = anchor_map(DIFF)
    assert place("app/A.kt", 11, amap) == ("inline", 11)


def test_place_moved_within_5():
    amap = {"f": {10: "added", 20: "added"}}
    assert place("f", 13, amap) == ("moved", 10)
    assert place("f", 15, amap) == ("moved", 10)   # a tie goes to the lower
    assert place("f", 16, amap) == ("moved", 20)


def test_place_body_far():
    amap = {"f": {10: "added"}}
    assert place("f", 16, amap) == ("body", None)
    assert place("f", None, amap) == ("body", None)
    assert place("other", 10, amap) == ("body", None)


def test_old_line_of_context():
    assert old_line(DIFF, "app/A.kt", 13) == 12
    assert old_line(DIFF, "app/A.kt", 10) == 10
    assert old_line(DIFF, "app/A.kt", 11) is None   # added: no old side
    assert old_line(RENAME, "new/B.kt", 5) == 5
    assert old_line(DIFF, "app/Nope.kt", 1) is None


def test_line_separators_inside_a_line_are_not_breaks():
    diff = "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1,2 +1,3 @@\n a\n+b\x0c c d\r e\n d\n"
    assert anchor_map(diff) == {"f": {1: "context", 2: "added", 3: "context"}}
    assert old_line(diff, "f", 3) == 2


def test_hunk_without_counts():
    diff = "diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-x\n+y\n"
    assert anchor_map(diff) == {"f": {1: "added"}}


def test_no_newline_marker_and_two_hunks():
    diff = ("diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1,2 +1,2 @@\n a\n-b\n+c\n\\ No newline at end of file\n"
            "@@ -10 +10,2 @@\n z\n+n\n")
    assert anchor_map(diff) == {"f": {1: "context", 2: "added", 10: "context", 11: "added"}}
    assert old_line(diff, "f", 10) == 10


def _changed(quoted: str) -> str:
    return f"diff --git {quoted.replace('b/', 'a/', 1)} {quoted}\n--- {quoted.replace('b/', 'a/', 1)}\n" \
           f"+++ {quoted}\n@@ -1 +1 @@\n-x\n+y\n"


def test_quoted_paths_are_decoded():
    # Git quotes a path that holds a control character, a '"' or a '\', with C-style escapes (octal for a byte).
    diff = "".join([
        _changed('"b/a\\tb.txt"'),
        _changed('"b/q\\"x.txt"'),
        _changed('"b/back\\\\slash.txt"'),
        _changed('"b/caf\\303\\251.txt"'),  # as core.quotepath=true writes it
        _changed('"b/new\\nline.txt"'),
        _changed("b/plain.txt"),
        "diff --git a/sp ace.txt b/sp ace.txt\n--- a/sp ace.txt\n+++ b/sp ace.txt\t\n@@ -1 +1 @@\n-x\n+y\n",
        'diff --git "a/gone\\t.txt" "b/gone\\t.txt"\ndeleted file mode 100644\n--- "a/gone\\t.txt"\n+++ /dev/null\n'
        "@@ -1 +0,0 @@\n-x\n",
    ])
    assert anchor_map(diff) == {name: {1: "added"} for name in (
        "a\tb.txt", 'q"x.txt', "back\\slash.txt", "café.txt", "new\nline.txt", "plain.txt", "sp ace.txt")}
    assert place('q"x.txt', 1, anchor_map(diff)) == ("inline", 1)


def test_quoted_paths_as_git_writes_them(tmp_path):
    def git(*args):
        return subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=tmp_path, check=True,
                              capture_output=True, text=True, env={**os.environ, **_GIT_ENV}).stdout
    git("init", "-q", "-b", "main")
    names = ("a\tb.txt", 'q"x.txt', "plain.txt", "sp ace.txt", "café.txt")
    for name in names:
        (tmp_path / name).write_text("x\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    for name in names:
        (tmp_path / name).write_text("y\n", encoding="utf-8")
    assert anchor_map(git("diff", "-U3")) == {name: {1: "added"} for name in names}


def test_binary_file_has_no_lines():
    diff = "diff --git a/i.png b/i.png\nindex 1..2 100644\nBinary files a/i.png and b/i.png differ\n"
    assert anchor_map(diff) == {}
