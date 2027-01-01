"""What reads as a secret in a text, and its masking: one step (`Mask`) for every text that leaves for the dashboard's
page or the log. It knows the names of credentials (`secret_key`), the credentials of a URL, the shapes of known
tokens, a secret's name with its value (`GITHUB_TOKEN=…`), and the literals a config file holds under a secret key. No
guess by entropy: a commit SHA, a UUID and a path stay. Every pass is linear in the text."""
from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from config.repo_fields import ENV_REF, SECRET_NAMES

HIDDEN = "«hidden»"

# A key that reads as a credential, its separators (`.`, `-`, `:`, spaces) and its camelCase words read as `_`
# (`accessToken`, `APIToken`): one of SECRET_NAMES or of the further credential names below, alone or at the end of a
# longer name (`access_token`, `x.token`, `github_pat`). Not a bare `key`, which names no credential (`project_key`).
CREDENTIALS = ("passwd", "pat", "credential", "credentials", "private_key", "secret_key", "ssh_key", "api_key",
               "access_key", "tokens", "secrets", "passwords", "api_keys", "passphrase", "authorization")
_SECRET_KEY = re.compile(rf"(?:\w*_)?(?:{'|'.join(sorted({*SECRET_NAMES, *CREDENTIALS}))})", re.IGNORECASE)
_TOKEN_COUNT = re.compile(r"(?:^|_)(?:max|min|num|total|input|output|used|budget|limit)_(?:\w*_)?tokens$",
                          re.IGNORECASE)
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_SEPARATORS = re.compile(r"[^0-9A-Za-z]+")
# A URL's user info: up to the last `@` of its authority (before its `/`, `?` or `#`), as git and curl read a password
# holding a raw `@`. The match starts where a run of a scheme's characters starts (`lead` holds what comes before its
# letter), so a long run that no `://` follows is read once, not again from each of its letters.
_URL_USERINFO = re.compile(
    r"(?<![A-Za-z0-9+.-])(?P<lead>[0-9+.-]*)(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)(?P<user>[^\s/?#:]*)"
    r"(?::(?P<password>[^\s/?#]*))?@")

# A private key in PEM, up to its END line, or to the end of the text when it has none.
_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----.*?"
                  r"(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----|\Z)", re.DOTALL)
# The tokens a prefix or a shape names, each long enough not to be a mention of the prefix (`ghp_…`).
_TOKEN = re.compile("(?<![A-Za-z0-9])(?:" + "|".join((
    r"gh[pousr]_[A-Za-z0-9_]{8,}", r"github_pat_[A-Za-z0-9_]{8,}",                       # GitHub
    r"gl(?:pat|oas|dt|rt|rtr|cbt|ptt|ft|imt|agent|soat|ffct)-[A-Za-z0-9_.-]{8,}",        # GitLab
    r"xox[a-z]-[A-Za-z0-9-]{8,}", r"xapp-[A-Za-z0-9-]{8,}",                              # Slack
    r"hooks\.slack\.com/services/[A-Za-z0-9_/-]{8,}",
    # Telegram: the bot's id, a colon, its key (not a SHA or a UUID after a number)
    r"(?<!\d)[0-9]{6,12}:(?![0-9a-f-]{30,}(?![A-Za-z0-9_-]))[A-Za-z0-9_-]{30,}",
    r"AT(?:ATT|CTT|BB)[A-Za-z0-9_=-]{16,}",                                              # Atlassian
    r"(?:AKIA|ASIA|ABIA)[A-Z0-9]{16,}",                                                  # AWS
    r"sk-(?:ant|proj|svcacct|admin|or)-[A-Za-z0-9_-]{8,}", r"sk-[A-Za-z0-9]{20,}",       # Anthropic, OpenAI
    r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}(?:\.[A-Za-z0-9_-]+)?",   # a JWT
)) + ")")

# A name with `=` or `:` after it (`token=`, `"token": `, `PRIVATE-TOKEN: `, `?private_token=`), Markdown's backticks
# and `*` after it or after its colon (`**GitHub token:** `); a label's two words when the last alone names no credential
# (`API key: `); or an option's name with its value after a blank, a continued line's break, or as the next item of a
# quoted list (`--token abc`, `"--token", "abc"`).
_ASSIGNED = re.compile(
    r"(?<![\w.-])(?P<name>(?i:api|access|private|secret|ssh)[ \t]key(?![\w.-])|(?P<option>--)?[\w.-]+)"
    r"(?:(?:\\*[\"']|[`*]{1,4})?[ \t]*(?P<sep>=>|[=:]=*)(?:(?<=:)\*{1,3}(?=[ \t]))?(?P<blank>[ \t]*)"
    r"|(?(option)(?:(?:[ \t]|\\\r?\n)+|\\*[\"'][ \t]*,[ \t]*(?=\\*[\"']))|(?!)))")
# What a value may start with: a quote, itself escaped inside a longer quoted text, or a backtick that opens a code span
# (not one that ends the name's); and an Authorization header's scheme.
_OPEN_QUOTE = re.compile(r"\\*([\"']|`(?=[^\s`.,;:)]))")
_QUOTED = {q: re.compile(rf"(?:\\.|[^{q}\\\n])*") for q in "\"'`"}
_WORD = re.compile(r"<[^<>\n]*>|[^\s\"'`&]*")   # `<your token>` whole
_SCHEME = re.compile(r"(?:bearer|basic|digest|token|oauth|key|apikey)[ \t]+", re.IGNORECASE)
_PHRASE_END = re.compile(r"[ \t]*(?:$|[\r\n&]|\\*[\"'`](?!\w))")
# A value that is no secret: a reference to a variable, an argument or a command, a placeholder, what a mask left.
_NO_SECRET = re.compile(
    r"(?:\$\{[A-Za-z_]\w*\}|\$\{\{.*|\$[A-Z_][A-Z0-9_]*|\$[a-z_]+|\$\d+|\$\(.*|<[^>]*>|\{\w+\}|\*+|\.+|…|[xX]{3,}"
    rf"|{HIDDEN}|(?i:true|false|null|none|yes|no|changeme))[.,;:)\]}}]*")
_NUMBER = re.compile(r"[0-9][0-9_]*")

# What code gives a secret's name in a document: a call, an index, a name passed on (`token=token,`), or a dotted name
# without a digit (`prefs.token`).
_CODE = re.compile(r"[A-Za-z_][\w.]*(?:[(\[].*|[,)]+)|[A-Za-z_]+(?:\.[A-Za-z_]+)+[.,;)]*")

_SHORTEST = 8   # a literal is hidden inside a longer text from this length up
_JUDGED = 512   # a value is judged by its first characters, so that one that is kept is not read to its end each time


def secret_key(key: str) -> bool:
    """Whether a key's name reads as a credential's (`_SECRET_KEY`); a count of tokens (`max_total_tokens`) is none."""
    name = _SEPARATORS.sub("_", _CAMEL.sub("_", key))
    return _SECRET_KEY.fullmatch(name) is not None and not (name[-6:].lower() == "tokens" and _TOKEN_COUNT.search(name))


def secret_entry(key: str, value: str) -> bool:
    """Whether `key` with the unquoted `value` gives a secret: a key that reads as a credential's (`secret_key`), but no
    plain number after a name ending in `tokens` (`context_tokens: 200000`), a count."""
    return secret_key(key) and not (_NUMBER.fullmatch(value) and key.rstrip("_").lower().endswith("tokens"))


def option_secret(option: str, value: str) -> bool:
    """Whether `value`, the item after `option` in a command (`--token`, `abc`), is a secret: after `--<secret name>`,
    and neither an option, a `key=value` (`--secret id=npm`; a base64 text's last `=` are its own) nor a reference."""
    return (option.startswith("--") and secret_entry(option, value) and value != "" and not value.startswith("-")
            and "=" not in value.rstrip("=") and not _NO_SECRET.fullmatch(value))


def url_credentials(value: str) -> list[str]:
    """The credentials of each URL in `value` that `redact_urls` hides: a password, or the bare user of an http(s)
    URL; never a `${NAME}` reference."""
    found = []
    for m in _URL_USERINFO.finditer(value):
        user, password = m["user"], m["password"]
        if password is not None:
            if password and not ENV_REF.fullmatch(password):
                found.append(password)
        elif user and not ENV_REF.fullmatch(user) and m["scheme"].lower().endswith(("http://", "https://")):
            found.append(user)
    return found


def redact_urls(text: str) -> str:
    def hide(m: re.Match) -> str:
        user, password = m["user"], m["password"]
        if password is not None:
            return m[0] if ENV_REF.fullmatch(password) else f"{m['lead']}{m['scheme']}{user}:***@"
        if user and not ENV_REF.fullmatch(user) and m["scheme"].lower().endswith(("http://", "https://")):
            return f"{m['lead']}{m['scheme']}***@"
        return m[0]

    return _URL_USERINFO.sub(hide, text)


def hidden_lines(text: str) -> str:
    """`text`, from inside a line on, as `«hidden»`: its first line, and each further line after its indent, so the
    line count stays."""
    first, *further = text.splitlines(keepends=True) or [""]
    out = [HIDDEN + first[len(first.rstrip("\r\n")):]]
    for line in further:
        body = line.rstrip("\r\n")
        indent = body[:len(body) - len(body.lstrip(" \t"))]
        out.append(f"{indent}{HIDDEN}{line[len(body):]}" if body.strip() else line)
    return "".join(out)


def _hide_assigned(text: str, *, prose: bool) -> str:
    """`text` with the value of each `<secret name>=<value>`, `<secret name>: <value>` and `--<secret name> <value>`
    (`option_secret`) hidden, `_NO_SECRET` ones and a count of tokens kept. A colon is also how a sentence goes on, so
    after one the value is hidden when it is quoted, holds a digit or ends the line or the quote it is in; one right
    after the colon, unquoted, is how a task or an image is named too (`:design-tokens:test`), so it must have 8
    characters or more with a digit. With `prose` (a Markdown document) that is so after any colon and any option, and
    no value that reads as code (`_CODE`) is hidden. A value is judged by its first `_JUDGED` characters, and read to
    its end only when it is hidden."""
    out, last, pos = [], 0, 0
    while m := _ASSIGNED.search(text, pos):
        pos = m.end()
        # `https://token:…@host`: a URL's user, which redact_urls reads
        if not secret_key(m["name"]) or text[max(m.start("name") - 3, 0):m.start("name")] == "://":
            continue
        start, colon = pos, (m["sep"] or "").startswith(":")
        quote = _OPEN_QUOTE.match(text, start)
        if quote and quote[1] == "`" and not (colon or m["blank"]):   # TOKEN=`cmd`, --token `cmd`: a shell's command
            quote = None
        if quote:
            start = quote.end()
        if scheme := _SCHEME.match(text, start):
            start = scheme.end()
        whole = _QUOTED[quote[1]] if quote else _WORD
        value = whole.match(text, start, start + _JUDGED)[0]
        option = m["sep"] is None
        code = prose and (not quote or quote[1] == "`") and _CODE.fullmatch(value)
        count = not quote and not secret_entry(m["name"], value.rstrip(".,;:)]}"))
        if not value or _NO_SECRET.fullmatch(value) or code or count or colon and value.startswith(":"):
            continue
        if option and not option_secret(m["name"], value):
            continue
        digit = any(ch.isdigit() for ch in value)
        if prose and (colon or option) or colon and not quote and not m["blank"]:
            if not digit or len(value) < _SHORTEST:
                continue
        elif colon and not (digit or quote or len(value) == _JUDGED or _PHRASE_END.match(text, start + len(value))):
            continue
        out += [text[last:start], HIDDEN]
        last = pos = whole.match(text, start).end()
    return "".join([*out, text[last:]])


class Mask:
    """The masking of what is sent, for one config file: `literals` are the values it holds under secret keys. A value
    that is one of them is hidden whole, whatever its length; inside a longer text only one of 8 characters or more
    is, so that a short one hides no ordinary word."""

    def __init__(self, literals: Iterable[str] = ()) -> None:
        self.whole = frozenset(text for literal in literals if (text := literal.strip()))
        # Each line of a literal, and as repr() writes it in a loader's message; found by its first 8 characters.
        self._pieces = {form for literal in self.whole for line in literal.splitlines() if (piece := line.strip())
                        for form in (piece, repr(piece)[1:-1], repr(piece + '"')[1:-2]) if len(form) >= _SHORTEST}
        self._lengths: dict[str, list[int]] = {}
        for piece in sorted(self._pieces, key=len, reverse=True):
            lengths = self._lengths.setdefault(piece[:_SHORTEST], [])
            if len(piece) not in lengths:
                lengths.append(len(piece))

    def text(self, text: str) -> str:
        """`text` with every secret in it hidden, its line count kept."""
        text = self._hide_literals(redact_urls(text))
        text = _PEM.sub(lambda m: hidden_lines(m[0]), text)
        return _hide_assigned(_TOKEN.sub(HIDDEN, text), prose=False)

    def is_literal(self, text: str) -> bool:
        return text.strip() in self.whole

    def scalar(self, value: Any) -> Any:
        """A parsed YAML scalar: hidden whole when it is a literal, else a string as `text` gives it."""
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            return value
        if self.is_literal(str(value)):
            return HIDDEN
        return self.text(value) if isinstance(value, str) else value

    def in_document(self, text: str) -> bool:
        """Whether a Markdown document holds a secret; a mere mention (`token: the forge's`) is none."""
        return bool(any(not _NO_SECRET.fullmatch(found) for found in url_credentials(text))
                    or _PEM.search(text) or _TOKEN.search(text)
                    or self._hide_literals(text) != text or _hide_assigned(text, prose=True) != text)

    def _hide_literals(self, text: str) -> str:
        if not self._pieces:
            return text
        out, last, i = [], 0, 0
        while i <= len(text) - _SHORTEST:
            found = next((n for n in self._lengths.get(text[i:i + _SHORTEST], ()) if text[i:i + n] in self._pieces), 0)
            if found:
                out += [text[last:i], HIDDEN]
                last = i + found
            i += found or 1
        return "".join([*out, text[last:]])
