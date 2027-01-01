"""Round-trip edits of a repo YAML file (spec §5.5): a text splice on the line and column of PyYAML's nodes.

apply_changes sets and unsets dotted keys by replacing, inserting or deleting only the lines of the entries it
changes; every other line stays byte-identical. Two guards prove each result before it is returned: the content
guard (the new text reads as the old one with exactly the changes applied) and the layout guard (a line diff touches
only the changed entries' spans and insertion points). What the editor cannot do exactly, or cannot prove, it refuses
with YamlEditError, whose message is for the operator."""
from __future__ import annotations

import json
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

_BY_HAND = "edit this key in the file by hand: "
_MERGE = "tag:yaml.org,2002:merge"


@dataclass(frozen=True)
class Change:
    path: str  # dotted, e.g. "reviewer.process.doc_file"
    op: str  # "set" | "unset"
    value: Any = None

    def __post_init__(self) -> None:
        if self.op not in ("set", "unset"):
            raise ValueError(f"op must be 'set' or 'unset' (got {self.op!r})")


class YamlEditError(ValueError):
    """A change the editor cannot make exactly; nothing is written. The message is for the operator."""


def _refused(reason: str) -> YamlEditError:
    return YamlEditError(_BY_HAND + reason)


def read_yaml(text: str) -> Any:
    """`yaml.safe_load`, with a value its tag cannot build (the date `2024-13-45`, `!!int x`) a YAMLError too: PyYAML
    lets the ValueError, KeyError, … of its constructors through."""
    try:
        return yaml.safe_load(text)
    except (ValueError, TypeError, LookupError, AttributeError) as e:
        raise yaml.YAMLError(type(e).__name__) from None


def error_place(error: yaml.YAMLError) -> str:
    """Where PyYAML stopped, as ` (line 2, column 5)`, "" when it does not say. The one thing of its message a text
    for the page or the log may give: the message itself quotes the YAML, which may hold a secret."""
    mark = getattr(error, "problem_mark", None)
    return f" (line {mark.line + 1}, column {mark.column + 1})" if mark is not None else ""


def _unreadable(reason: str, error: yaml.YAMLError) -> YamlEditError:
    """A refusal for text PyYAML cannot read, naming only the line: PyYAML's own message quotes the file's text,
    which may be a secret."""
    mark = getattr(error, "problem_mark", None)
    return _refused(f"{reason} (line {mark.line + 1})" if mark else reason)


class _Alias(ScalarNode):
    """Where the file writes an alias (`*name`), composed as a node of its own so that the walk can refuse it."""
    anchor = None


class _Composer(yaml.SafeLoader):
    """yaml.compose's loader, except that each alias is an _Alias and each node keeps its anchor (`&name`)."""

    def compose_node(self, parent: Node | None, index: Any) -> Node:
        if self.check_event(yaml.AliasEvent):
            event = self.get_event()
            return _Alias("", "", event.start_mark, event.end_mark)
        anchor = self.peek_event().anchor
        node = super().compose_node(parent, index)
        node.anchor = anchor
        return node


def apply_changes(text: str, changes: list[Change]) -> str:
    """`text` with each change applied in order. A set writes the dotted key, adding it and any missing parents; an
    unset deletes the key and every parent mapping it leaves empty, and changes nothing for a missing key. Raises
    YamlEditError for what it cannot edit exactly (spec §5.5) and when either guard fails."""
    newline = "\r\n" if "\r\n" in text else "\n"
    unended = bool(text) and not text.endswith(("\n", "\r"))
    old = text + newline if unended else text
    lines = old.splitlines(keepends=True)
    count = len(lines)
    origin: list[int | None] = list(range(count))  # the old line each current line is, None for a new one
    allowed: set[int] = set()  # old lines an edit may replace or delete
    inserts: set[int] = set()  # old line numbers new lines may be inserted before
    for change in changes:
        edit = _edit(lines, change, newline)
        if edit is None:
            continue
        start, end, new = edit
        touched = [o for o in origin[start:end] if o is not None]
        allowed.update(touched)
        inserts.update(touched)
        inserts.update(o + 1 for o in touched)
        inserts.add(next((o for o in origin[start:] if o is not None), count))
        lines[start:end] = new
        origin[start:end] = [None] * len(new)
    result = "".join(lines)
    final = result.removesuffix(newline) if unended else result
    _check_content(text, final, changes)   # the two files: a final line break can be a block scalar's
    _check_layout(old, result, allowed, inserts)
    return final


def _edit(lines: list[str], change: Change, newline: str) -> tuple[int, int, list[str]] | None:
    """The splice for one change: replace lines[start:end] with the new lines. None when there is nothing to do."""
    keys = change.path.split(".")
    root = _root("".join(lines))
    if root is None:  # no document: an empty file, or only comments
        return None if change.op == "unset" else (len(lines), len(lines), _entry(0, keys, change.value, 2, newline))
    levels, entries = _walk(root, keys)
    mapping, parent_key = levels[-1]  # the mapping that holds, or would hold, the last key
    if change.op == "unset":
        if len(entries) < len(keys):
            return None
        level = len(keys) - 1
        while level > 0 and len(levels[level][0].value) == 1:  # the entry is its mapping's only one: prune
            level -= 1
        if levels[level][0].flow_style:
            raise _refused(f"{change.path} is inside a flow mapping ({{...}})")
        key, value = entries[level]
        _refuse_shared(".".join(keys[:level + 1]), key, value)
        return key.start_mark.line, _last_line(value, lines) + 1, []
    if len(entries) == len(keys):  # set an existing key
        key, value = entries[-1]
        _refuse_shared(change.path, key, value)
        line = key.start_mark.line
        if (isinstance(value, ScalarNode) and _inline(change.value)
                and value.start_mark.line == value.end_mark.line == line):  # only the value's characters change
            written = _scalar(change.value, flow=mapping.flow_style)
            if _empty(value):
                written = " " + written
            text = lines[line]
            return line, line + 1, [text[:value.start_mark.column] + written + text[value.end_mark.column:]]
        if mapping.flow_style:
            raise _refused(f"{change.path} is inside a flow mapping ({{...}})")
        name = lines[line][key.start_mark.column:key.end_mark.column] if key.end_mark.line == line else keys[-1]
        return line, _last_line(value, lines) + 1, _entry(
            key.start_mark.column, [name], change.value, _step(mapping, parent_key), newline)
    if mapping.flow_style:
        where = ".".join(keys[:len(levels) - 1]) or "the top level"
        raise _refused(f"{where} is a flow mapping ({{...}}) that would have to grow")
    step = _step(mapping, parent_key)
    if len(levels) == len(entries):  # the path ends at an empty value (`key:`), which becomes the mapping
        key, value = entries[-1]
        _refuse_shared(".".join(keys[:len(entries)]), key, value)
        at = key.start_mark.line + 1
        return at, at, _entry(key.start_mark.column + step, keys[len(entries):], change.value, step, newline)
    at = len(lines) if parent_key is None else _last_line(mapping, lines) + 1  # a top-level key goes at the end
    return at, at, _entry(mapping.value[0][0].start_mark.column, keys[len(entries):], change.value, step, newline)


def _root(text: str) -> MappingNode | None:
    """The file's root mapping, composed with `_Composer`; None for a file with no document (empty, or only
    comments). Refuses a file that does not read as YAML, holds more than one document or is not a mapping."""
    try:
        documents = list(yaml.compose_all(text, Loader=_Composer))
    except yaml.YAMLError as e:
        raise _unreadable("the file does not read as YAML", e) from None
    if len(documents) > 1:
        raise _refused("the file holds more than one YAML document")
    root = documents[0] if documents else None
    if root is not None and not isinstance(root, MappingNode):
        raise _refused("the file is not a YAML mapping")
    return root


def _walk(root: MappingNode, keys: list[str]) -> tuple[list[tuple[MappingNode, Node | None]], list[tuple[Node, Node]]]:
    """Follow `keys` down from the root. Returns each mapping searched, with the key whose value it is (None for the
    root), and the (key, value) entry found for each key, as far as the path exists."""
    levels: list[tuple[MappingNode, Node | None]] = []
    entries: list[tuple[Node, Node]] = []
    mapping, parent_key = root, None
    for depth, name in enumerate(keys):
        where, path = ".".join(keys[:depth]) or "the top level", ".".join(keys[:depth + 1])
        levels.append((mapping, parent_key))
        if mapping.anchor:
            raise _refused(f"{where} has a YAML anchor (&)")
        if any(key.tag == _MERGE for key, _ in mapping.value):
            raise _refused(f"{where} has a merge key (<<)")
        found = [(key, value) for key, value in mapping.value if isinstance(key, ScalarNode) and key.value == name]
        if len(found) > 1:
            raise _refused(f"{path} appears more than once")
        if not found:
            break
        entries.append(found[0])
        key, value = found[0]
        if depth + 1 < len(keys):
            if isinstance(value, _Alias):
                raise _refused(f"{path} is a YAML alias (*)")
            if _empty(value):  # `key:` reads as an empty section (the loader's _mapping)
                break
            if not isinstance(value, MappingNode):
                raise _refused(f"{path} is not a mapping")
            mapping, parent_key = value, key
    return levels, entries


def _empty(node: Node) -> bool:
    """Whether the node is a value written as nothing at all, as in `key:`."""
    return isinstance(node, ScalarNode) and node.start_mark.index == node.end_mark.index


def _refuse_shared(path: str, *nodes: Node) -> None:
    """Refuse an edit of an entry that holds an anchor or an alias: the change would reach, or lose, its copies."""
    if any(_shared(node) for node in nodes):
        raise _refused(f"{path} holds a YAML anchor (&) or alias (*)")


def _shared(node: Node) -> bool:
    """Whether the node, or any node inside it, is an alias or holds an anchor."""
    if isinstance(node, _Alias) or node.anchor:
        return True
    if isinstance(node, MappingNode):
        return any(_shared(child) for entry in node.value for child in entry)
    if isinstance(node, SequenceNode):
        return any(_shared(child) for child in node.value)
    return False


def _last_line(node: Node, lines: list[str]) -> int:
    """The last line of the node's own content: where its last scalar or flow node ends. A block collection's end
    mark is not used, since it runs past the comments and blank lines that follow."""
    if isinstance(node, MappingNode) and not node.flow_style:
        return max(_last_line(child, lines) for entry in node.value for child in entry)
    if isinstance(node, SequenceNode) and not node.flow_style:
        return max(_last_line(child, lines) for child in node.value)
    line, column = node.end_mark.line, node.end_mark.column
    while line >= len(lines) or not lines[line][:column].strip():  # a block scalar ends on a later line
        line, column = line - 1, None
    return line


def _step(mapping: MappingNode, parent_key: Node | None) -> int:
    """The indent step of a new child: the mapping's child indent minus its key's indent, else 2."""
    return 2 if parent_key is None else mapping.value[0][0].start_mark.column - parent_key.start_mark.column


def _entry(column: int, names: list[str], value: Any, step: int, newline: str) -> list[str]:
    """The lines of `names[0]: …: names[-1]: value`, the first key at `column`, each nested one `step` deeper."""
    *parents, name = names
    lines = []
    for parent in parents:
        lines.append(f"{' ' * column}{parent}:{newline}")
        column += step
    indent = " " * column
    if _inline(value):
        return lines + [f"{indent}{name}: {_scalar(value)}{newline}"]
    dumped = yaml.safe_dump(value, default_flow_style=False, sort_keys=False, allow_unicode=True, width=float("inf"))
    inner = indent if isinstance(value, list) else " " * (column + step)  # a list's dashes sit at the key's column
    return lines + [f"{indent}{name}:{newline}"] + [f"{inner}{line}{newline}" if line else newline
                                                     for line in dumped.splitlines()]


def _inline(value: Any) -> bool:
    """Whether the value is written on its key's line: anything but a non-empty list or mapping."""
    return not isinstance(value, (list, dict)) or not value


def _scalar(value: Any, flow: bool = False) -> str:
    """A value as one line of YAML: a bool or an int as YAML writes it, a string plain when it reads back as itself
    (inside a flow collection when `flow`) and double-quoted when not, anything else as JSON."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and value and _reads_back(value, flow):
        return value
    return json.dumps(value, ensure_ascii=False)


def _reads_back(plain: str, flow: bool) -> bool:
    """Whether `plain`, written unquoted, reads as the same string (inside a flow collection when `flow`)."""
    try:
        return read_yaml(f"[{plain}]" if flow else plain) == ([plain] if flow else plain)
    except yaml.YAMLError:
        return False


def _check_content(old: str, new: str, changes: list[Change]) -> None:
    """Guard 1: `new` reads as `old` with exactly `changes` applied, types included (1 is not true)."""
    try:
        expected = read_yaml(old)
    except yaml.YAMLError as e:
        raise _unreadable("the file does not read as YAML", e) from None
    try:
        after = read_yaml(new)
    except yaml.YAMLError as e:
        raise _unreadable("the file would not read as YAML after the edit", e) from None
    expected = {} if expected is None else expected
    for change in changes:
        _apply(expected, change)
    if not _same({} if after is None else after, expected):
        raise _refused("the edit would change more than the keys it names")


def _apply(data: dict, change: Change) -> None:
    """Apply one change to loaded YAML, as apply_changes does to the text."""
    *parents, last = change.path.split(".")
    chain = [data]
    for depth, name in enumerate(parents):
        if chain[-1].get(name) is None:  # missing, or empty (`key:`)
            if change.op == "unset":
                return
            chain[-1][name] = {}
        if not isinstance(chain[-1][name], dict):
            raise _refused(f"{'.'.join(parents[:depth + 1])} is not a mapping")
        chain.append(chain[-1][name])
    if change.op == "set":
        chain[-1][last] = change.value
        return
    if last not in chain[-1]:
        return
    del chain[-1][last]
    for depth in range(len(parents), 0, -1):  # chain[depth] is the mapping under parents[depth - 1]
        if chain[depth]:
            break
        del chain[depth - 1][parents[depth - 1]]


def _same(a: Any, b: Any) -> bool:
    """Equal, with the same types all the way down."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(a[key], b[key]) for key in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


def _check_layout(old: str, new: str, allowed: set[int], inserts: set[int]) -> None:
    """Guard 2: the line diff old → new replaces or deletes only `allowed` old lines and inserts only before an old
    line numbered in `inserts` (the line count for the end of the file); every other line stays byte-identical."""
    matcher = SequenceMatcher(None, old.splitlines(keepends=True), new.splitlines(keepends=True), autojunk=False)
    for tag, i1, i2, _, _ in matcher.get_opcodes():
        if (tag == "insert" and i1 not in inserts) or (tag in ("replace", "delete")
                                                       and not set(range(i1, i2)) <= allowed):
            raise _refused(f"the edit would change the file at line {i1 + 1}, outside the keys it names")
