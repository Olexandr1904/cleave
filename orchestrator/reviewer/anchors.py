# orchestrator/reviewer/anchors.py
"""Where a finding can post on a diff: the new-side lines of a `git diff -U3`'s hunks, and the rule that places a
finding on one of them. Pure text in, text out."""
from __future__ import annotations

import re
from collections.abc import Iterator

MOVE_LIMIT = 5  # a finding this near an anchor line moves there; further away it goes to the body
# Prepare's anchor map in the job copy, for the poster: a name the job copy reserves, so the session's run directory
# never replaces it. Not under posting/: posting makes that directory, with its base report.
ANCHORS_PREPARED = "anchors.prepared.json"

_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
# The escapes of a path Git quotes: a byte in octal, or one of these characters.
_ESCAPE = re.compile(r'\\([0-3][0-7]{2}|[abtnvfr"\\])')
_ESCAPED = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def _unquoted(name: str) -> str:
    """A path as Git quotes it, between '"' (one holding a control character, a '"' or a '\\'): its C-style
    escapes decoded, the bytes read as UTF-8."""
    body, path, at = name[1:-1], bytearray(), 0
    for m in _ESCAPE.finditer(body):
        path += body[at:m.start()].encode("utf-8")
        path.append(int(m[1], 8) if len(m[1]) == 3 else _ESCAPED[m[1]])
        at = m.end()
    path += body[at:].encode("utf-8")
    return path.decode("utf-8", errors="replace")


def _walk(diff_text: str) -> Iterator[tuple[str, int, int, str]]:
    """(new path, new line, old line, "added" | "context") for each line a hunk shows on the new side. An added
    line's old line is 0 (it has none)."""
    path: str | None = None
    old = new = 0
    in_hunk = False
    lines = diff_text.split("\n")  # not splitlines(): FF, U+2028 and a lone CR inside a changed line are not breaks
    if lines and lines[-1] == "":
        lines.pop()
    for line in lines:
        if line.startswith("diff --git "):
            path, in_hunk = None, False
        elif not in_hunk and line.startswith("+++ "):
            name = line[4:].split("\t")[0]
            if name.startswith('"') and name.endswith('"'):
                name = _unquoted(name)
            path = None if name == "/dev/null" else name[2:] if name[:2] == "b/" else name
        elif (m := _HUNK.match(line)) and path is not None:
            old, new, in_hunk = int(m[1]), int(m[2]), True
        elif in_hunk and path is not None:
            if line.startswith("+"):
                yield path, new, 0, "added"
                new += 1
            elif line.startswith("-"):
                old += 1
            elif line.startswith(" ") or line == "":
                yield path, new, old, "context"
                old, new = old + 1, new + 1


def anchor_map(diff_text: str) -> dict[str, dict[int, str]]:
    """Per new path, each new-side hunk line mapped to "added" or "context". A rename is keyed by its new path;
    a deleted file has no new side, so it is absent."""
    result: dict[str, dict[int, str]] = {}
    for path, new, _, kind in _walk(diff_text):
        result.setdefault(path, {})[new] = kind
    return result


def place(path: str, line: int | None, amap: dict) -> tuple[str, int | None]:
    """("inline", line) when the line is in the map, ("moved", L) for the nearest mapped line within MOVE_LIMIT
    (a tie goes to the lower), else ("body", None)."""
    lines = amap.get(path) or {}
    if line is None or not lines:
        return "body", None
    if line in lines:
        return "inline", line
    near = min(lines, key=lambda n: (abs(n - line), n))
    return ("moved", near) if abs(near - line) <= MOVE_LIMIT else ("body", None)


def old_line(diff_text: str, path: str, new_line: int) -> int | None:
    """The old-side line of a context line; None for an added line or a line the diff does not show."""
    for p, new, old, kind in _walk(diff_text):
        if p == path and new == new_line:
            return old if kind == "context" else None
    return None
