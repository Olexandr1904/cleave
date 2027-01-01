"""The redaction of a repo's YAML text for its Settings tab (docs/superpowers/specs/2026-12-18-repo-settings-design.md
5.7): `redact_yaml_text` hides the value of every key that reads as a secret, and what the mask of all the page is sent
(`config.secret_text.Mask`) hides, keeping the text's line count, so that no YAML text the page is sent shows a
secret. `secret_literals` gives that mask the literals of a file."""
from __future__ import annotations

import bisect
import functools
import re
from collections.abc import Iterator

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from config.repo_fields import ENV_REF, SECRET_NAMES
from config.secret_text import (CREDENTIALS, HIDDEN, Mask, hidden_lines, option_secret, redact_urls, secret_entry,
                                secret_key, url_credentials)

# A node's anchor (`&x`) and tag (`!!map`, `!t`, `!<…>`), each followed by a blank or the end of the line.
_PROPERTIES = r"(?:(?:&[^\s\[\]{},]+|!(?:<[^>]*>|[^\s\[\]{},]*))(?:[ \t]+|$))*"
# A mapping key's line: the indent (with the "- " of a list item), the key's node (its anchor or tag, then the key),
# its colon, the rest. The key is quoted text, or any text up to the first colon followed by a blank (`x.token`,
# `x:token`, `api key`) that does not start as an anchor or a tag does.
_KEY_LINE = re.compile(
    rf"(?P<head>[ \t]*(?:-[ \t]+)*(?P<node>{_PROPERTIES}(?P<k>\"(?P<dq>[^\"]*)\"|'(?P<sq>[^']*)'"
    r"|(?P<plain>(?:[^\s\"'#:\[{&!-]|-(?=\S))(?:(?:[^:]|:(?=\S))*[^\s:])?)))[ \t]*:)(?P<rest>(?:[ \t].*)?)")
# A line that is a flow collection (`{…}`, `[…]`), alone or as a block list's item, after an anchor or a tag.
_FLOW_ITEM = re.compile(rf"(?P<head>(?P<indent>[ \t]*)(?:-[ \t]+)*){_PROPERTIES}(?P<flow>[\[{{].*)")
# A key inside a flow collection: after its `{`, `[` or `,`, quoted or plain, then its colon.
_FLOW_KEY = re.compile(
    r"[\[{,]\s*(?:\"(?P<dq>[^\"]*)\"|'(?P<sq>[^']*)'|(?P<plain>[^\s\"'\[\]{},:#][^\"'\[\]{},:#]*?))\s*:")
# A comment line's lead, after a block list's dashes too: its `#`s (`#`, `##`, `# #`) and the blanks between them.
_COMMENT = re.compile(r"[ \t]*(?:-[ \t]+)*#(?:[ \t]*#)*")
# `_FLOW_KEY` at every position, so that no key it reads hides another inside it (a quoted key over lines).
_ANY_FLOW_KEY = re.compile(rf"(?=(?:{_FLOW_KEY.pattern}))")
_FLOW_NUMBER = re.compile(r"\s*([0-9][0-9_]*)\s*[,}\]]")   # a flow key's value that is a plain number
_INDENT = re.compile(r"[ \t]*")
# The words of the secrets' names (`api_key`: `api`, `key`, `apikey`), which a key read across a line break can join.
_NAME_WORDS = frozenset(word for name in {*SECRET_NAMES, *CREDENTIALS}
                        for word in (*name.split("_"), name.replace("_", "")))
_REF_VALUE = re.compile(rf"([\"']?){ENV_REF.pattern}\1(?:[ \t]+#.*)?")
# An explicit key's line (`? token`, YAML's long form), whose value is on the `:` line after it (`_EXPLICIT_VALUE`).
_EXPLICIT_KEY = re.compile(r"[ \t]*(?:-[ \t]+)*\?[ \t]+(?P<k>\"(?P<dq>[^\"]*)\"|'(?P<sq>[^']*)'"
                           r"|(?P<plain>[^\s#](?:.*?\S)?))(?:[ \t]+#.*)?[ \t]*")
_EXPLICIT_VALUE = re.compile(r"(?P<head>[ \t]*(?P<node>):)(?P<rest>(?:[ \t].*)?)")
_EMPTY_VALUE = re.compile(r"(?:\"\"|''|)(?:[ \t]*#.*)?")
_AFTER_VALUE = re.compile(r"[ \t]+#.*")   # a plain value's comment
_ITEM = re.compile(r"-(?:[ \t]|$)")   # a block list item's dash


def redact_yaml_text(text: str, mask: Mask = Mask()) -> str:
    """`text` (YAML) as the page may show it, failing closed. A key that reads as a secret (`token`, `password`,
    `api_key`, `access_token`, `x.token`, …) and holds anything but a `${NAME}` reference or nothing shows as
    `<key>: «hidden»`, and each further line of its value (more indented than the key, a block list's items at the
    key's own column, or the lines up to the closing quote or bracket of a quoted value or a flow collection wrapped
    over lines) shows as its indent (and, in a commented-out value, its `#`) and `«hidden»`, so the text keeps its
    line count. A
    credential name in camelCase (`accessToken`) or ending in `passwd`, `pat`, `credential(s)` or `private_key`-like
    compounds counts too, and so does an explicit key (`? token`), whose `:` line shows `: «hidden»`. A flow
    collection (`{…}`, `[…]`) holding such a key is hidden whole, as a key's value or a list item. A comment line
    that reads as one of these lines (commented-out YAML) is redacted the same way, keeping its `#`. A URL's
    password, and the bare user of an http(s) URL (where GitHub reads a token), show as `***` unless they are a
    `${NAME}` reference. A value that is one of `mask`'s literals is hidden whole (`_hide_values`), and what else
    `mask` hides (a literal or a token inside a longer text, a comment's too) last.

    A backstop then checks the scanners' text against where `text` writes each value under a secret key (`_leaks`):
    when a line such a value touches shows more than `«hidden»` after the text before it, through a form the scanners
    miss, every line shows as its indent and `«hidden»`.

    Line by line: redact each of two texts before a diff of them, not the diff (a diff line's marker hides its
    key)."""
    text = _hide_values(text, mask)
    scanned = _scan(text)
    if _leaks(text, scanned):
        return "".join(_hidden_line(line, _INDENT) for line in text.splitlines(keepends=True))
    return mask.text(scanned)


def _hide_values(text: str, mask: Mask) -> str:
    """`text` with `«hidden»` for each value that no secret key holds (the scanners hide the others) and that is one
    of `mask`'s literals, or that `mask` hides a part of which `text` does not show as it is: written with an escape,
    a doubled quote or over lines. A mapping's key is no literal's use. `text` as it is when it does not compose as
    YAML."""
    try:
        documents = list(yaml.compose_all(text, Loader=yaml.SafeLoader))
    except Exception:   # `_leaks` tells no YAML from what must fail closed
        return text
    spans = []
    for node, secret, key in _scalars(documents):
        start, end = node.start_mark.index, node.end_mark.index
        if secret or not node.value:
            continue
        written = text[start:end]
        unread = node.style != "|" and node.value not in written   # by a line-by-line mask
        if not key and mask.is_literal(node.value) or (
                unread and not url_credentials(node.value)   # `_leaks` judges a URL's credentials
                and mask.text(node.value) != node.value):
            spans.append((start + re.match(_PROPERTIES, written).end(), end))
    out, last = [], 0
    for start, end in sorted(set(spans)):   # a node that is a key and, through an alias, a value has one span twice
        out += [text[last:start], hidden_lines(text[start:end])]
        last = end
    return "".join([*out, text[last:]])


def secret_literals(text: str) -> set[str]:
    """Each value the YAML `text` holds under a key that reads as a secret, or in a list after a secret's option
    (`[--token, abc]`), as it is written and as PyYAML builds it; not a `${NAME}` reference, a true, a false or a null.
    Empty for a text that does not compose."""
    try:
        documents = list(yaml.compose_all(text, Loader=yaml.SafeLoader))
    except Exception:
        return set()
    found = set()
    for node, secret, key in _scalars(documents, options=True):
        if not secret or key or node.tag in ("tag:yaml.org,2002:bool", "tag:yaml.org,2002:null") or (
                ENV_REF.fullmatch(node.value)):
            continue
        found.add(node.value)
        if node.tag in ("tag:yaml.org,2002:int", "tag:yaml.org,2002:float"):
            try:
                found.add(str(yaml.safe_load(node.value)))   # `0x1F` reads as 31
            except (ValueError, yaml.YAMLError):
                pass
    return found


def _scan(text: str) -> str:
    """`redact_yaml_text`'s line scanners, without its backstop."""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    explicit = False   # the last line that was not blank is a secret's explicit key (`? token`)
    clean: dict[int, tuple[int, int, int, int, bool]] = {}   # `_secret_flow_end`'s memo
    # A flow the memo could not vouch for is hidden up to `soft_end`, and each of its lines is still read, so that a
    # line hides whatever the line scan without the memo would hide (`_secret_flow_end`).
    soft_end, soft_lead = 0, _INDENT
    i = 0
    while i < len(lines):
        line = lines[i]
        body = line.rstrip("\r\n")
        i += 1
        comment = _COMMENT.match(body)
        prefix = comment.group() if comment else ""
        content = body[len(prefix):]
        hidden = _hidden_value(content, lines, i, comment=prefix.count("#"), explicit=explicit, clean=clean)
        if body.strip():
            key = _EXPLICIT_KEY.fullmatch(content)
            explicit = key is not None and secret_key(key["dq"] or key["sq"] or key["plain"] or "")
        if hidden is None:
            # a kept value or comment may quote a URL
            out.append(_hidden_line(line, soft_lead) if i - 1 < soft_end else redact_urls(line))
            continue
        head, end, soft = hidden
        out.append(f"{redact_urls(prefix + head)}{HIDDEN}{line[len(body):]}")   # the head may quote a URL
        if soft:
            soft_end, soft_lead = max(soft_end, end), _hidden_lead(prefix.count("#"))
            continue
        # One line each, so that a diff's line numbers are the file's. A `#` is kept only in a commented-out value:
        # elsewhere it is the value's own character.
        out += [_hidden_line(further, _hidden_lead(prefix.count("#"))) for further in lines[i:end]]
        i = end
    return "".join(out)


@functools.cache
def _comment_lead(hashes: int) -> re.Pattern:
    """A further line's lead in a value commented out with `hashes` `#`s (`#`, `##`, `# #`): its indent, a block
    list's dashes, and from one up to that many `#`s with the blanks between them (a `## key:` line's value may be
    written `#   value`). A `#` after them is the value's own."""
    return re.compile(rf"[ \t]*(?:-[ \t]+)*#(?:[ \t]*#){{0,{hashes - 1}}}")


@functools.cache
def _hidden_lead(hashes: int) -> re.Pattern:
    """What a hidden further line shows before `«hidden»`: its indent, and in a value commented out with `hashes`
    `#`s, its lead's `#`s (one up to that many, as `_comment_lead` reads them) and the blanks after them, never a `#`
    of the value."""
    return re.compile(rf"[ \t]*(?:#(?:[ \t]*#){{0,{hashes - 1}}}[ \t]*)?") if hashes else _INDENT


def _hidden_line(line: str, lead: re.Pattern) -> str:
    """`line` as `lead` matches its start (its indent, say), then `«hidden»`, then its line end; a blank line as it
    is."""
    body = line.rstrip("\r\n")
    return f"{lead.match(body).group()}{HIDDEN}{line[len(body):]}" if body.strip() else line


def _leaks(text: str, scanned: str) -> bool:
    """Whether `scanned` (`text` after the scanners) may show a piece of a secret, read where `text` writes each
    scalar (`_scalars`): a line count other than `text`'s; a secret's text on a line of `scanned` that is not
    `«hidden»` after a head that ends at or before where the secret starts, on its first line, and after only the
    indent, on each further line (a blank line shows nothing); a scalar holding a URL's credentials
    (`url_credentials`) written double-quoted with a `\\` (an escape or a line break, which the line scanners cannot
    read); or such a credential still a URL's credential on a line of `scanned` the scalar is written on. An escape, a
    quote, a number or a tag so shows nothing either; time is linear in the text. False for a text that does not
    compose as YAML (a Markdown companion): it gives no nodes to check; True for any other error, so that the text
    fails closed."""
    try:
        documents = list(yaml.compose_all(text, Loader=yaml.SafeLoader))
    except yaml.YAMLError:   # no YAML: no nodes to check
        return False
    except Exception:        # nesting too deep to compose, say
        return True
    shown = scanned.splitlines()
    starts = [0]   # where each line of `text` starts
    for line in text.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    if len(shown) != len(starts) - 1:
        return True
    for node, secret, _ in _scalars(documents):
        start, end = node.start_mark.index, node.end_mark.index
        while end > start and text[end - 1].isspace():   # a block scalar's span takes the line breaks after it
            end -= 1
        first, last = bisect.bisect_right(starts, start) - 1, bisect.bisect_right(starts, end - 1) - 1
        if secret and node.value and not ENV_REF.fullmatch(node.value):   # a `${NAME}` reference shows on purpose
            for i in range(first, last + 1):
                line = shown[i]
                if not line.strip():
                    continue
                head = line.removesuffix(HIDDEN)
                if head == line or (len(head) > start - starts[i] if i == first else head.strip(" \t")):
                    return True
        if credentials := url_credentials(node.value):
            if node.style == '"' and "\\" in text[start:end]:   # an escape or a `\\` line break the line regex misreads
                return True
            if any(set(credentials) & set(url_credentials(shown[i])) for i in range(first, last + 1)):
                return True
    return False


def _scalars(documents: list[Node], *, options: bool = False) -> Iterator[tuple[ScalarNode, bool, bool]]:
    """Each scalar node of composed YAML `documents`, with whether a key reading as a secret (`_secret_pair`) holds it,
    at any depth (a key under such a key too), or, with `options`, whether it is a list's item after a secret's option
    (`option_secret`), and whether it is a mapping's key. An alias is its anchor's node, so a
    node it shares is walked once (once under a secret key, once not)."""
    seen: set[tuple[int, bool, bool]] = set()
    todo: list[tuple[Node, bool, bool]] = [(document, False, False) for document in documents]
    while todo:
        node, under, is_key = todo.pop()
        if (id(node), under, is_key) in seen:
            continue
        seen.add((id(node), under, is_key))
        if isinstance(node, MappingNode):
            for key, value in node.value:
                todo += [(key, under, True), (value, under or _secret_pair(key, value), False)]
        elif isinstance(node, SequenceNode):
            todo += [(item, under or options and isinstance(before, ScalarNode) and isinstance(item, ScalarNode)
                      and option_secret(before.value, item.value), False)
                     for before, item in zip([None, *node.value], node.value)]
        else:
            yield node, under, is_key


def _secret_pair(key: Node, value: Node) -> bool:
    """Whether a mapping's `key` reads as a secret's, for its `value` (`secret_entry`)."""
    return isinstance(key, ScalarNode) and secret_entry(
        key.value, value.value if isinstance(value, ScalarNode) and value.style is None else "")


def _secret_flow(text: str) -> bool:
    """Whether a flow collection's text holds a key that reads as a secret."""
    return any(secret_entry(m["dq"] or m["sq"] or m["plain"] or "",
                            number[1] if (number := _FLOW_NUMBER.match(text, m.end())) else "")
               for m in _FLOW_KEY.finditer(text))


def _hidden_value(content: str, lines: list[str], start: int, *, comment: int, explicit: bool = False,
                  clean: dict[int, tuple[int, int, int, int, bool]] | None = None) -> tuple[str, int, bool] | None:
    """For a line's `content` (after a comment line's lead, whose `#`s number `comment`, 0 for no comment) whose
    value must be hidden: the text before the value, and the index of the first line after the value (the lines from
    `start` on continue it), and whether those lines are still read one by one (`_secret_flow_end`'s soft hide); None
    to keep the line. With `explicit`, the line before is a secret's explicit key, so a
    `: value` line holds its value. `clean` is `_secret_flow_end`'s memo for the text."""
    m = _KEY_LINE.fullmatch(content)
    secret = m is not None and secret_key(m["dq"] or m["sq"] or m["plain"] or "")
    if m is None and explicit:
        m = _EXPLICIT_VALUE.fullmatch(content)
        secret = m is not None
    if m is not None:
        rest = m["rest"].strip()
        value = rest[re.match(_PROPERTIES, rest).end():]   # after an anchor or a tag
        # Nothing (or a comment) after the colon: the value may be a block list written at the key's column.
        empty = not value or value.startswith("#")
        end = _value_end(lines, start, m.start("node"), indentless=empty, comment=comment,
                         block=secret and value.startswith(("|", ">")), empty=secret and empty)
        if secret:
            count = not explicit and not secret_entry(m["dq"] or m["sq"] or m["plain"] or "",
                                                      _AFTER_VALUE.sub("", rest))
            if _REF_VALUE.fullmatch(rest) or (count or _EMPTY_VALUE.fullmatch(rest)) and end == start:
                return None
            return f"{m['head']} ", max(end, _quote_end(value, lines, start, comment=comment),
                                        _flow_scan(value, lines, start, comment=comment)[0]), False
        if value.startswith(("{", "[")) and (
                hidden := _secret_flow_end(value, lines, start, end, comment=comment, clean=clean)) is not None:
            return f"{m['head']} ", *hidden
        return None
    m = _FLOW_ITEM.fullmatch(content)
    if m is not None:
        end = _value_end(lines, start, m.end("indent"), indentless=False, comment=comment)
        if (hidden := _secret_flow_end(m["flow"], lines, start, end, comment=comment, clean=clean)) is not None:
            return m["head"], *hidden
    return None


def _secret_flow_end(flow: str, lines: list[str], start: int, end: int, *, comment: int,
                     clean: dict[int, tuple[int, int, int, int, bool]] | None) -> tuple[int, bool] | None:
    """For a flow collection `flow` (`{…}`, `[…]`) that no secret key holds, on the line before `start`, with the
    lines up to `end` that continue its key's value: the index after its last line when it holds a key that reads as
    a secret (`_secret_flow`), with False, else None.

    `clean` (one per text, by `comment`) remembers a flow that never closed and held no such key, so that a file of
    many unclosed flows is read once: a flow opened on a later line of the same run reads only text that one read. It
    may read it otherwise in two ways: a quoted key over lines can hide a later key from `_secret_flow`, and the later
    text leaves out its own line's break, which can join two words into a secret's name. So the memo also keeps the
    last line where a key reading as a secret starts, read at every position (`_ANY_FLOW_KEY`). A later flow on or
    before that line, or whose left-out line break can join a secret's word (`_joins_a_word`), is hidden as far as
    its own scan reaches, with True: a soft hide, after which `_scan` still reads each line, so that the text hides
    all that the line scan without the memo hides, and maybe more. Once one soft flow's scan never closes, the later
    ones of the run are hidden to the run's end without a scan: no flow of the run reads past it. Any other flow is
    kept without a scan."""
    line = start - 1
    if clean is not None and comment in clean:
        first, run_end, region_end, last_secret, unclosed = clean[comment]
        if first < line < run_end and end <= region_end:
            if line > last_secret and not _joins_a_word(flow, lines[start] if start < len(lines) else ""):
                return None
            if unclosed:   # an earlier soft flow of the run never closed
                return max(end, run_end), True
            flow_end, closed = _flow_scan(flow, lines, start, comment=comment)
            if not closed:
                clean[comment] = (first, run_end, region_end, last_secret, True)
            return max(end, flow_end), True
    flow_end, closed = _flow_scan(flow, lines, start, comment=comment)
    end = max(end, flow_end)
    if _secret_flow(flow + "".join(lines[start:end])):
        return end, False
    if not closed and clean is not None:
        clean[comment] = (line, flow_end, end, _last_secret_line(lines, start, end), False)
    return None


def _last_secret_line(lines: list[str], start: int, end: int) -> int:
    """The index of the last of `lines[start:end]` where a key that reads as a secret starts, read at every position
    (`_ANY_FLOW_KEY`); -1 for none."""
    text = "".join(lines[start:end])
    last = None
    for m in _ANY_FLOW_KEY.finditer(text):
        if secret_key(m["dq"] or m["sq"] or m["plain"] or ""):
            last = m.start()
    if last is None:
        return -1
    offset, at = 0, start
    for at in range(start, end):
        offset += len(lines[at])
        if offset > last:
            break
    return at


def _joins_a_word(before: str, after: str) -> bool:
    """Whether a word of a secret's name (`_NAME_WORDS`) can run from the letters and digits that end `before` into
    those that start `after`: the two texts joined with no line break between them, as a key read across them."""
    i = len(before)
    while i and before[i - 1].isascii() and before[i - 1].isalnum():
        i -= 1
    j = 0
    while j < len(after) and after[j].isascii() and after[j].isalnum():
        j += 1
    tail, head = before[i:].lower(), after[:j].lower()
    return bool(tail and head) and any(tail.endswith(word[:k]) and head.startswith(word[k:])
                                       for word in _NAME_WORDS for k in range(1, len(word)))


def _value_end(lines: list[str], start: int, column: int, *, indentless: bool, comment: int = 0, block: bool = False,
               empty: bool = False) -> int:
    """The index after the last line from `start` on that continues the value of a key at `column`: the lines more
    indented than the key, with the blank lines between them; with `indentless`, also the items of a block list
    written at the key's own column (`- x`), as PyYAML dumps one. With `comment`, the key is in a comment line: only
    comment lines continue it, measured after as many `#`s as its lead has (`_comment_lead`).

    A comment line with more `#`s than the key's (`# token:`, then `##   abc`) continues a secret's value that is a
    block scalar (`block`) or not on the key's line (`empty`): one more indented than the key, measured after all its
    `#`s, or, from the line right after the key on, the lines at the first one's indent or more. In the second case a
    line that reads as a key ends an `empty` value."""
    own: int | None = None   # the indent of a value of more `#`s that starts right after the key

    def more_hashes(line: str, first: bool) -> bool:
        nonlocal own
        mark = _COMMENT.match(line)
        if mark is None or mark.group().count("#") <= comment:
            return False
        content = line[mark.end():].rstrip("\r\n")
        indent = len(content) - len(content.lstrip(" \t"))
        if not content.strip() or indent > column:
            return True
        if empty and _KEY_LINE.fullmatch(content):
            return False
        if first:
            own = indent
        return own is not None and indent >= own

    def continues(line: str) -> bool:
        if comment:
            mark = _comment_lead(comment).match(line)
            if mark is None:
                return not line.strip()
            line = line[mark.end():]
        content = line.lstrip(" \t")
        indent = len(line) - len(content)
        return (not content.strip() or indent > column
                or indentless and indent == column and _ITEM.match(content) is not None)

    end = j = start
    while j < len(lines) and (continues(lines[j])
                              or comment and (block or empty) and more_hashes(lines[j], j == start)):
        j += 1
        if lines[j - 1].strip():
            end = j
    return end


# The text of a quoted scalar up to its closing quote: a `"` not escaped by a `\` (which may escape the line break), a
# `'` not doubled.
_CLOSING = {'"': re.compile(r'(?:[^"\\]|\\.)*"', re.S), "'": re.compile(r"(?:[^']|'')*'(?!')")}


def _quote_end(value: str, lines: list[str], start: int, *, comment: int) -> int:
    """For a key's `value` (after its anchor or tag) that opens a quote it does not close on its own line: the index
    after the line from `start` on that closes it, whatever that line's indent (PyYAML reads a quoted scalar so), or
    after the last line when none does. With `comment`, only the comment lines that follow continue it, read after
    the key's number of `#`s. `start` for a value that opens no quote or closes it on its line."""
    if not value.startswith(('"', "'")):
        return start
    closing, text, j = _CLOSING[value[0]], value[1:], start
    while not closing.match(text) and j < len(lines):
        line = lines[j]
        if comment:
            if (mark := _comment_lead(comment).match(line)) is None:
                break
            line = line[mark.end():]
        text, j = line, j + 1
    return j


def _flow_scan(value: str, lines: list[str], start: int, *, comment: int) -> tuple[int, bool]:
    """For a `value` (after its anchor or tag) that opens a flow collection (`{`, `[`): the index after the line from
    `start` on where its brackets close, outside its quoted scalars (`_CLOSING`; one may run over lines at any indent),
    or after the last line it may run to when they never do; and whether they close. With `comment`, only the comment
    lines that follow continue it, read after the key's number of `#`s. (`start`, True) for a value that opens no flow
    collection. Two scans, the later end taken: a quote opens a scalar after `[`, `{`, `,` or `:`, and in the second
    also where a node starts after a `?` or after the blank that ends a property (a tag, `!…`, or an anchor, `&…`),
    failing closed where the first would read a quoted bracket as the end. An apostrophe inside a plain scalar (`rock 'n
    roll`) opens nothing in either."""
    if not value.startswith(("{", "[")):
        return start, True

    def follow() -> Iterator[str]:
        """`value`'s line, then each line from `start` on that the collection may run to, each ending in `\\n`."""
        yield value + "\n"
        for line in lines[start:]:
            if comment:
                if (mark := _comment_lead(comment).match(line)) is None:
                    return
                line = line[mark.end():]
            yield line if line.endswith("\n") else line + "\n"

    def closed(loose: bool) -> int | None:
        """The index of the line (of `follow`) holding the bracket that closes the collection; None when none does. It
        reads line by line and stops there, so a file of many flows that close is read once."""
        depth, before, prop, quote = 0, "", False, None   # prop: the last token is a property; quote: an open one's end
        for n, text in enumerate(follow()):
            i = 0
            if quote is not None:   # a quoted scalar from an earlier line (no escape spans a line break)
                if (quoted := quote.match(text)) is None:
                    continue
                i, quote = quoted.end(), None
            while i < len(text):
                ch, prev = text[i], text[i - 1] if i else "\n"
                opens = before in ("", "[", "{", ",", ":") or loose and (
                    before == "?" or prop and prev.isspace())
                if ch in "\"'" and opens:
                    before, prop = ch, False
                    if (quoted := _CLOSING[ch].match(text, i + 1)) is None:
                        quote = _CLOSING[ch]
                        break
                    i = quoted.end()
                    continue
                if ch == "#" and prev in " \t\n":                 # a comment, to the end of its line
                    i = text.find("\n", i)
                    continue
                if ch in "[{":
                    depth += 1
                elif ch in "]}":
                    depth -= 1
                    if depth == 0:
                        return n
                if not ch.isspace():
                    if prev.isspace() or prev in "[{,":   # a token starts
                        prop = ch in "!&"
                    before = ch
                i += 1
        return None

    ends = [closed(loose) for loose in (False, True)]
    if None in ends:   # never closed: to the last line it may run to
        return start + sum(1 for _ in follow()) - 1, False
    return start + max(ends), True
