"""A repo's Settings tab (docs/superpowers/specs/2026-12-18-repo-settings-design.md): the read side (5.3) — what the
repo's YAML sets, what the running daemon uses for each key it does not set, and the companion files beside the YAML
with templates to start them from — and the plan of a change set (5.4 steps 2-6), which the preview shows and the
save writes (steps 7-9).

No secret value leaves this module (spec 5.7). A secret key the file holds as a literal goes out as
{"masked": true}, every YAML text goes out redacted (`redact_yaml_text`), a URL's credentials are hidden in every
value, and a value the loader took from the environment goes out only as its variable's name (`env_refs`)."""
from __future__ import annotations

import asyncio
import codecs
import dataclasses
import difflib
import functools
import hashlib
import logging
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from config.environment_file import FILL_MARK
from config.repo_fields import ENV_REF, FieldSpec, check_value, field_by_path, repo_fields
from config.schemas import GitConfig, LoadedProject, ProjectConfig, RepoConfig, VCSConfig
from config.yaml_edit import Change, YamlEditError, apply_changes
from dashboard.repo_settings_redact import HIDDEN, _redact_urls, redact_yaml_text
from orchestrator.reviewer.prepare import section_text
from orchestrator.setup.write import SETTINGS_STAGING, STAGING, check_config

logger = logging.getLogger(__name__)

STALE = "the file changed since this page loaded"
_BACKUPS = Path(".backups") / "repo-settings"
# Never copied into the settings staging dir: the wizard's staging, the backups, a staging dir left behind.
_NOT_STAGED = (STAGING, ".backups", SETTINGS_STAGING)
_HIDDEN_VALUE = "a hidden value cannot be saved; type the real value or a ${VAR} reference"

# The companion files beside a repo's YAML: the key that names each, and the suffix of its conventional name (after
# the YAML's stem) when that key is unset.
COMPANIONS = {
    "review": ("reviewer.process.doc_file", ".review.md"),
    "address": ("reviewer.process.address_doc_file", ".address.md"),
    "environment": ("skill_flow.environment_file", ".environment.md"),
}
_TEMPLATES = Path("config/companion_templates")
_ENVIRONMENT_TEMPLATE = Path("plugins/cleave/skills/fix-this/environment.example.md")

# What _redact_urls leaves of a URL's credentials: `://***@` or `://user:***@`, the user holding an `@` too.
_HIDDEN_URL = re.compile(r"://(?:[^\s/?#]*:)?\*\*\*@")
_PATH = re.compile(r"[^.\x00-\x1f\x7f]+(?:\.[^.\x00-\x1f\x7f]+)*")   # dotted, no empty segment, no control character


class RepoFileError(Exception):
    """The repo's YAML cannot be read as the page needs it. The message names the file, never its text."""


def _yaml_text(value: Any) -> str:
    """`value` as the text of a YAML editor (block style, keys in their order), redacted; "" for nothing."""
    if value is None:
        return ""
    text = yaml.safe_dump(value, sort_keys=False, allow_unicode=True, default_flow_style=False, width=float("inf"))
    return redact_yaml_text(text.removesuffix("...\n"))   # a scalar's document end


def _plain(value: Any) -> Any:
    """A live config value as plain data: dataclasses as dicts, tuples as lists."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _sent(spec: FieldSpec, value: Any) -> Any:
    """A value of `spec` as the page gets it: a literal secret masked, a `yaml` value as its text, a `lines` or `argv`
    value as a list; URL credentials hidden throughout. A value not of its field's shape (a mapping, a list for a
    scalar, a nested list item) goes out as its redacted YAML text, never as it is."""
    if spec.secret and not (value in (None, "") or isinstance(value, str) and ENV_REF.fullmatch(value)):
        return {"masked": True}
    if spec.type == "yaml" or isinstance(value, dict) or isinstance(value, list) and (
            spec.type not in ("lines", "argv") or any(isinstance(item, (dict, list)) for item in value)):
        return _yaml_text(value)
    if spec.type in ("lines", "argv"):
        items = value if isinstance(value, list) else [] if value is None else [value]
        return [_redact_urls(item) if isinstance(item, str) else item for item in items]
    return _redact_urls(value) if isinstance(value, str) else value


def _field_json(spec: FieldSpec) -> dict:
    data = spec.to_json()
    if spec.type == "yaml":
        data["default"] = _yaml_text(spec.default)   # in the form its values go out in
    return data


@functools.cache
def _sections() -> frozenset[str]:
    """Every catalogue path that holds keys: `reviewer`, `reviewer.process`, …"""
    return frozenset(".".join(parts[:n]) for parts in (spec.path.split(".") for spec in repo_fields())
                     for n in range(1, len(parts)))


def _split(data: dict) -> tuple[dict[str, Any], list[dict]]:
    """The catalogue paths a parsed repo YAML sets, each with its value as written, and every other key it sets as
    {path, text}, the text that key's redacted YAML. A key that is not text, or that holds a `.` (`reviewer.enabled:
    true` written flat), is one the loader never reads as nested keys and no dotted path names: it is unknown with
    `by_hand: true`, to be edited in the file by hand."""
    values: dict[str, Any] = {}
    unknown: list[dict] = []

    def walk(mapping: dict, prefix: str) -> None:
        for key, value in mapping.items():
            path = f"{prefix}{key}"
            if not isinstance(key, str) or "." in key:
                unknown.append({"path": path, "text": _yaml_text({key: value}), "by_hand": True})
            elif field_by_path(path) is not None:
                values[path] = value
            elif path in _sections() and isinstance(value, dict):
                walk(value, f"{path}.")
            elif not (path in _sections() and value is None):   # an empty section sets nothing
                unknown.append({"path": path, "text": _yaml_text({key: value})})

    walk(data, "")
    return values, unknown


def _effective(repo_cfg: RepoConfig, values: dict[str, Any]) -> dict[str, Any]:
    """For each catalogue path the file does not set, the value the running daemon uses. Never a secret's, an ignored
    key's (the project's, which the page does not show), or one the loader took from the environment (`env_refs`
    names its variable)."""
    out = {}
    for spec in repo_fields():
        if spec.path in values or spec.secret or spec.ignored or any(
                ref == spec.path or ref.startswith(f"{spec.path}.") for ref in repo_cfg.env_refs):
            continue
        out[spec.path] = _sent(spec, _plain(functools.reduce(getattr, spec.path.split("."), repo_cfg)))
    return out


def _organization(project: ProjectConfig, repo_cfg: RepoConfig, paths: Iterable[str]) -> list[str]:
    """Each of `paths` (ones the repo's YAML does not set) whose running value is the one the organization's
    project.yaml sets: a key of its `vcs` or `ci` block, or its git.cleave_attribution. Not a value the loader derives
    from another key of the repo's YAML (`tracker_label` from `jira_repo_label`, `vcs.default_branch` from
    `vcs.github.default_branch`), nor a default or global.yaml's."""
    blocks = {"vcs": project.vcs_defaults, "ci": project.ci_defaults,
              "git": {} if project.cleave_attribution is None else {"cleave_attribution": project.cleave_attribution}}
    out = []
    for path in paths:
        section, _, rest = path.partition(".")
        block = blocks.get(section, {})
        if _held(block, rest) and functools.reduce(dict.get, rest.split("."), block) == _plain(
                functools.reduce(getattr, path.split("."), repo_cfg)):
            out.append(path)
    return out


def companion_refusal(name: str) -> str:
    """Why a companion file named `name` is never read or written, "" when it may be: only a Markdown file beside the
    YAML, never a repo YAML (its literal secrets) or a dot-file (`.env`)."""
    if name in (".", "..") or Path(name).name != name:
        return "not a file name beside the repo's YAML"
    if name.startswith("."):
        return "a hidden file"
    if not name.lower().endswith(".md"):
        return "not a .md file"
    return ""


def _file_refusal(file: Path) -> str:
    """Why an existing companion file is never read or written, "" when it may be: a link (it may point anywhere),
    anything but a regular file, and a file that is not UTF-8 text (the page could not show it, and a save would
    rewrite bytes the operator never saw)."""
    if file.is_symlink():
        return "a symbolic link"
    if file.exists() and not file.is_file():
        return "not a regular file"
    if file.is_file():
        try:
            file.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            return "not UTF-8 text"
    return ""


def _companion_names(yaml_path: Path, values: dict[str, Any]) -> dict[str, str]:
    """Each companion's file name: the one the YAML sets, else the conventional one."""
    out = {}
    for key, (path, suffix) in COMPANIONS.items():
        named = values.get(path)
        out[key] = named if isinstance(named, str) and named else f"{yaml_path.stem}{suffix}"
    return out


def _companions(yaml_path: Path, values: dict[str, Any]) -> dict[str, dict]:
    """Each companion's {name, exists, text}: the name the YAML sets, else the conventional one; the text with LF line
    ends, as a textarea holds it. A name
    `companion_refusal` refuses, or a file `_file_refusal` refuses, is never read: it gives {name, exists: false,
    text: "", refused: <why>} (the loader checks the names only while the reviewer is on)."""
    out = {}
    for key, name in _companion_names(yaml_path, values).items():
        file = yaml_path.parent / name
        if refused := companion_refusal(name) or _file_refusal(file):
            out[key] = {"name": name, "exists": False, "text": "", "refused": refused}
            continue
        exists = file.is_file()
        out[key] = {"name": name, "exists": exists,
                    "text": _companion_text(file).replace("\r\n", "\n") if exists else ""}
    return out


def _companion_text(file: Path) -> str:
    """A companion's text as it is on disk, its line ends kept. `_file_refusal` refused a file that is not UTF-8; one
    changed since is decoded with replacement characters, and the version's second check refuses its save."""
    return file.read_bytes().decode("utf-8", errors="replace")


def _in_style(text: str, old: str | None) -> str:
    """`text`, as the page sends it (LF line ends), in the line ends of the file it replaces, whose text is `old`: CRLF
    when that file has them, so a save changes only the lines edited; as sent otherwise (an LF file, or None: a new
    file)."""
    return text.replace("\r\n", "\n").replace("\n", "\r\n") if old is not None and "\r\n" in old else text


def _page_version(yaml_path: Path, raw: bytes, values: dict[str, Any]) -> str:
    """The page's version: a sha256 over the YAML's bytes `raw` (the YAML setting the catalogue `values`), then over
    each companion the page shows, in the order of COMPANIONS: its bytes, or a marker when there is none or the page
    may not read it (a refused name, a link, not a regular file). A preview or save whose version differs is stale, so
    neither the YAML nor a companion changed on disk since the page loaded is overwritten."""
    digest = hashlib.sha256()
    parts: list[bytes | None] = [raw]
    for name in _companion_names(yaml_path, values).values():
        file = yaml_path.parent / name
        readable = not companion_refusal(name) and not file.is_symlink() and file.is_file()
        parts.append(file.read_bytes() if readable else None)
    for part in parts:
        digest.update(b"\x00" if part is None else b"\x01" + len(part).to_bytes(8, "big") + part)
    return digest.hexdigest()


def _fill_ins(vcs: VCSConfig, git: GitConfig) -> dict[str, str]:
    """A review or address template's fill-ins for a repo: its forge, its path there, its host. One the config does
    not give is left as a FILL mark, which the document cannot be saved with."""
    if vcs.provider == "gitlab":
        project = str(vcs.gitlab.project_id or "")   # a YAML number reads as an int
        url = git.clone_url
        # A URL without a scheme is scp-like (`git@host:team/app.git`): the path follows the host's colon.
        path = project if project and not project.isdigit() else (
            url.split(":", 1)[1] if "://" not in url and ":" in url else urlsplit(url).path)
        return {"{forge}": "GitLab",
                "{repo}": path.strip("/").removesuffix(".git") or "<<FILL: the project's path on GitLab>>",
                "{host}": urlsplit(vcs.gitlab.url or "https://gitlab.com").hostname or "<<FILL: the GitLab host>>"}
    owner, name = vcs.github.owner, vcs.github.repo
    return {"{forge}": "GitHub", "{repo}": f"{owner}/{name}" if owner and name else "<<FILL: owner/repo>>",
            "{host}": "github.com"}


def _load(path: Path, name: str) -> tuple[bytes, dict]:
    """The YAML's bytes and its mapping. A failure names the file and a line, never the text: PyYAML's own message
    quotes the line, which may hold a secret. A YAML that is a link is refused, as a companion that is one is: a write
    would replace the link with a file and leave the file it points to unchanged."""
    if path.is_symlink():
        raise RepoFileError(f"{name} is a symbolic link: edit it by hand")
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise RepoFileError(f"{name} no longer exists") from None
    try:
        data = yaml.safe_load(raw.decode("utf-8"))   # not utf-8-sig: a save writes these bytes back
    except UnicodeDecodeError:
        raise RepoFileError(f"{name} is not UTF-8 text") from None
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" (line {mark.line + 1})" if mark is not None else ""
        raise RepoFileError(f"{name} is not valid YAML{where}: edit it by hand") from None
    if data is None:
        return raw, {}
    if not isinstance(data, dict):
        raise RepoFileError(f"{name} is not a YAML mapping")
    return raw, data


@dataclasses.dataclass
class Plan:
    """What a change set would do (spec 5.4 steps 2-6). `problems` are {path, message}, the path a catalogue path or
    None; `diff` and `privileged` ({path, old, new}) are redacted; `writes` holds the files to write, the companions
    first, then the YAML, only those whose text changes and only when there are no problems; `companions_live` the
    written companions whose name the running config already uses (they apply from the next job); `summary` what a
    save logs of it: the catalogue paths set to a new value, the paths unset that the file held and the companions
    written (`set a, b; unset c; files review`), each printable, "" for none."""
    problems: list[dict] = dataclasses.field(default_factory=list)
    diff: str = ""
    privileged: list[dict] = dataclasses.field(default_factory=list)
    writes: dict[Path, str] = dataclasses.field(default_factory=dict)
    yaml_changed: bool = False
    companions_live: list[str] = dataclasses.field(default_factory=list)
    version_ok: bool = True
    summary: str = ""


def parse_body(body: dict) -> tuple[str, list[Change], dict[str, str], bool] | str:
    """A preview or save body as (version, changes, files, confirm_privileged), else what is wrong with it. `files`
    and `confirm_privileged` may be left out."""
    version, changes = body.get("version"), body.get("changes")
    files, confirm = body.get("files", {}), body.get("confirm_privileged", False)
    if not isinstance(version, str) or not version:
        return "version must be a non-empty string"
    if not isinstance(changes, list):
        return "changes must be a list"
    parsed = []
    for change in changes:
        if not isinstance(change, dict) or not isinstance(change.get("path"), str) or not _PATH.fullmatch(
                change["path"]):
            return "each change needs a dotted path"
        if change.get("op") not in ("set", "unset"):
            return "a change's op must be set or unset"
        if change["op"] == "set" and "value" not in change:
            return f"the set of {change['path']} has no value"
        parsed.append(Change(change["path"], change["op"], change.get("value")))
    if not isinstance(files, dict) or not all(key in COMPANIONS and isinstance(text, str)
                                              for key, text in files.items()):
        return f"files must map {', '.join(COMPANIONS)} to text"
    if not isinstance(confirm, bool):
        return "confirm_privileged must be true or false"
    return version, parsed, files, confirm


def _holds_hidden(value: Any) -> bool:
    """Whether a value holds what the page was sent in place of a secret (`«hidden»`, a URL's `***`): saved, it
    would overwrite the real value."""
    if isinstance(value, str):
        return HIDDEN in value or _HIDDEN_URL.search(value) is not None
    return isinstance(value, list) and any(_holds_hidden(item) for item in value)


def _change_problem(change: Change, data: dict) -> dict | None:
    """A problem with one change to the parsed YAML `data`, at its path (spec 5.4 step 3): an unset must find its
    nested keys in the file (a flat `a.b` key is no `a.b` path), a path not in the catalogue may only be unset, and a
    value must be one `check_value` accepts and hold nothing the page was sent hidden."""
    if change.op == "unset":
        if _held(data, change.path):
            return None
        return {"path": change.path, "message": f"{change.path} is not in the file: there is nothing to remove"}
    spec = field_by_path(change.path)
    if spec is None:
        message = f"{change.path} is not a key of a repo's YAML: it can only be removed"
    elif _holds_hidden(change.value):
        message = _HIDDEN_VALUE
    else:
        message = check_value(spec, change.value)
    return {"path": change.path, "message": message} if message else None


def _edit(change: Change) -> Change:
    """The change as the YAML editor takes it: a `yaml` field's text parsed."""
    spec = field_by_path(change.path)
    if change.op == "set" and spec is not None and spec.type == "yaml":
        return Change(change.path, "set", yaml.safe_load(change.value))
    return change


def _companion_targets(directory: Path, names: dict[str, str], shown: dict[str, str], files: dict[str, str],
                       set_paths: set[str]) -> tuple[dict[str, Path], list[dict]]:
    """The file each text in `files` is written to, by companion key, and the problems of the companions a change set
    names or writes (spec 5.4 step 5; checked even while the reviewer is off): a name `companion_refusal` refuses, a
    file `_file_refusal` refuses (a write never goes through a link), a text sent for the companion the page showed
    as `shown[key]` that a new name in `names` would write over another existing file, a file two texts would write,
    and a review or address text that still holds a FILL mark."""
    targets: dict[str, Path] = {}
    problems = []
    for key, (ref, _) in COMPANIONS.items():
        if key not in files and ref not in set_paths:
            continue
        name, file = names[key], directory / names[key]
        if why := companion_refusal(name) or _file_refusal(file):
            problems.append({"path": ref, "message": f"{name}: {why}"})
        elif key in files and name != shown[key] and file.exists():
            problems.append({"path": ref, "message": f"{name} already exists: the text shown for {shown[key]} would "
                                                     "replace it. Save the new name first, then edit the file it "
                                                     "names"})
        elif key in files and file in targets.values():
            problems.append({"path": ref, "message": f"{name} is named for another companion file too"})
        elif key in files:
            targets[key] = file
            if key != "environment" and FILL_MARK in files[key]:
                problems.append({"path": ref, "message": f"{name} still holds a {FILL_MARK} …>> mark: replace it "
                                                         "with your own text"})
    return targets, problems


def _readable_text(directory: Path, name: str) -> str | None:
    """The text of the companion `name` beside the YAML, None when there is none or the page may not read it."""
    file = directory / name
    if companion_refusal(name) or _file_refusal(file) or not file.is_file():
        return None
    return _companion_text(file)


def _section_problems(data: dict, name: str, text: str | None) -> list[dict]:
    """The sections a review job reads (spec 5.4 step 5) that the candidate review document `text` (named `name`)
    lacks, found by Prepare's own lookup; only when the candidate config `data` has the reviewer enabled with a
    doc_file. None for `text`: no document to check (the loader names a missing one)."""
    reviewer = data.get("reviewer")
    process = reviewer.get("process") if isinstance(reviewer, dict) else None
    if text is None or not (isinstance(process, dict) and reviewer.get("enabled") is True and process.get("doc_file")):
        return []
    problems = []
    for key in ("prepare_section", "recheck_section", "sharded_section"):
        path = f"reviewer.process.{key}"
        heading = process.get(key, field_by_path(path).default)
        if isinstance(heading, str) and heading and section_text(text, heading) is None:
            problems.append({"path": path, "message": f'section "{heading}" not found in {name}'})
    return problems


def _catalogue_path(field_name: Any) -> str | None:
    """The catalogue path a loader error's field names: the longest catalogue path among its runs of components, so
    that leading components (a file's) and trailing ones (a list item's `.0` or `[0]`, a key inside a `yaml` field's
    value) fall away; None for none."""
    if not isinstance(field_name, str):
        return None
    parts = []
    for part in field_name.split("."):   # up to a list item: the catalogue names no path inside one
        name = part.split("[", 1)[0]
        if not name or name.isdigit():
            break
        parts.append(name)
        if name != part:
            break
    runs = (".".join(parts[i:j]) for i in range(len(parts)) for j in range(i + 1, len(parts) + 1))
    return max((run for run in runs if field_by_path(run)), key=lambda run: run.count("."), default=None)


_ABSENT = object()


def _held(data: dict, path: str) -> bool:
    """Whether the parsed YAML `data` holds the dotted `path`."""
    for key in path.split("."):
        if not isinstance(data, dict) or key not in data:
            return False
        data = data[key]
    return True


def _printable(text: str) -> str:
    """`text` for a log line: a character that does not print (a newline, a control character) escaped."""
    return "".join(ch if ch.isprintable() else ascii(ch)[1:-1] for ch in text)


def _privileged(old: dict[str, Any], new: dict[str, Any]) -> list[dict]:
    """Each privileged catalogue path (spec 5.8) whose value differs between the old and new values the file sets,
    as {path, old, new}: each as the page gets values, None when the file does not set it."""
    out = []
    for spec in repo_fields():
        before, after = old.get(spec.path, _ABSENT), new.get(spec.path, _ABSENT)
        if spec.privileged and before != after:
            out.append({"path": spec.path, "old": None if before is _ABSENT else _sent(spec, before),
                        "new": None if after is _ABSENT else _sent(spec, after)})
    return out


def _diff(name: str, old: str | None, new: str) -> str:
    """A unified diff of a file's old text (None: no file yet) to its new one. Both texts are redacted first: a diff
    line's marker would hide its key from `redact_yaml_text`. The lines compare with their line ends, and the diff's
    lines end in LF (a page draws a CR as a line break). A change the diff cannot show (inside a hidden value, or only
    the final newline) is the line `<name>: changed (content hidden)`."""

    def lines(text: str) -> list[str]:
        return [line if line.endswith("\n") else line + "\n"
                for line in redact_yaml_text(text).splitlines(keepends=True)]

    diff = "".join(line.replace("\r\n", "\n") for line in difflib.unified_diff(
        lines(old or ""), lines(new), "/dev/null" if old is None else f"a/{name}", f"b/{name}"))
    return diff if diff or old == new else f"{name}: changed (content hidden)\n"


async def _in_thread(fn: Callable[..., Any], *args: Any) -> Any:
    """`fn(*args)` in a worker thread, off the event loop. A cancellation waits for the thread to end before it goes
    on: the staging dir is the lock's, and no thread may still write it once the lock is released."""
    future = asyncio.ensure_future(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        await asyncio.wait([future])
        raise


def write_atomic(path: Path, text: str, mode: int) -> None:
    """Write `text` to `path`, a new file or one it replaces, through a temp file beside it and `os.replace` (spec 5.4
    step 7, as `telegram_language._write_atomic`), with `mode`. UTF-8, with a byte order mark when the file it
    replaces starts with one and `text` does not."""
    data = text.encode("utf-8")
    if not text.startswith("\ufeff") and path.is_file():
        with path.open("rb") as f:
            if f.read(len(codecs.BOM_UTF8)) == codecs.BOM_UTF8:
                data = codecs.BOM_UTF8 + data
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


class RepoSettings:
    """The Settings tab's service over the live projects and the config dir the daemon started with. `env_path` and
    `repo_root` are what a staged config check needs; `started_at` is the daemon's start (ISO 8601)."""

    def __init__(self, projects: Callable[[], dict[str, LoadedProject]], config_dir: Path, env_path: Path,
                 repo_root: Path, started_at: str) -> None:
        self.projects = projects
        self.config_dir = config_dir
        self.env_path = env_path
        self.repo_root = repo_root
        self.started_at = started_at
        self.lock = asyncio.Lock()

    def _repo(self, org: str, repo: str) -> RepoConfig | None:
        """The live config of the repo the tree names `repo` in `org` (its YAML's stem), else of the one whose
        `repo.id` is `repo`."""
        project = self.projects().get(org)
        if project is None:
            return None
        found = project.repos.get(repo)
        return found if found is not None else next((r for r in project.repos.values() if r.repo.id == repo), None)

    def _relative(self, path: Path) -> str:
        """`path` (under the config dir) relative to it, as the loader names it: no link is resolved, since the loader
        reads a linked project dir at the link's own path, and so do the staging copy and the backups."""
        return path.relative_to(self.config_dir).as_posix()

    def _disk_version(self, path: Path) -> str | None:
        """The page version of the YAML at `path` and its companions as they are on disk now; None when the YAML no
        longer reads."""
        try:
            raw, data = _load(path, self._relative(path))
        except RepoFileError:
            return None
        return _page_version(path, raw, _split(data)[0])

    def read(self, org: str, repo: str) -> dict | None:
        """The tab's payload (spec 5.3), or None for a repo the daemon has not loaded. RepoFileError when the YAML no
        longer reads."""
        repo_cfg = self._repo(org, repo)
        if repo_cfg is None:
            return None
        path = Path(repo_cfg.source_file)
        name = self._relative(path)
        raw, data = _load(path, name)
        values, unknown = _split(data)
        modified = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        effective = _effective(repo_cfg, values)
        project = self.projects().get(org)
        return {
            "file": name,
            "version": _page_version(path, raw, values),
            "fields": [_field_json(spec) for spec in repo_fields()],
            "values": {p: _sent(field_by_path(p), value) for p, value in values.items()},
            "effective": effective,
            "organization": _organization(project.config, repo_cfg, effective) if project else [],
            "env_refs": dict(repo_cfg.env_refs),
            "unknown": unknown,
            "companions": _companions(path, values),
            "templates": self._templates(repo_cfg),
            "changed_since_start": modified > datetime.fromisoformat(self.started_at),
        }

    async def plan(self, org: str, repo: str, version: str, changes: list[Change],
                   files: dict[str, str]) -> Plan | None:
        """What a change set (as `parse_body` gives it) would do (spec 5.4 steps 2-6), writing nothing live: the
        version, each change's checks, the edit of the YAML, the companion files' names and texts, a `check-config` of
        a staged copy, the diff and the privileged changes. None for a repo the daemon has not loaded. Raises
        RepoFileError when the YAML no longer reads, YamlEditError for a change the editor cannot make. The caller
        holds `self.lock`: the staging dir is one, and a save's writes must follow the plan that checked them."""
        repo_cfg = self._repo(org, repo)
        if repo_cfg is None:
            return None
        path = Path(repo_cfg.source_file)
        raw, old_data = _load(path, self._relative(path))
        old_values = _split(old_data)[0]
        if _page_version(path, raw, old_values) != version:
            return Plan(version_ok=False)
        if problems := [p for change in changes if (p := _change_problem(change, old_data))]:
            return Plan(problems=problems)
        old_text = raw.decode("utf-8")   # not utf-8-sig: a byte order mark stays
        new_text = apply_changes(old_text, [_edit(change) for change in changes])
        new_data = yaml.safe_load(new_text) or {}
        new_values = _split(new_data)[0]
        names = _companion_names(path, new_values)
        targets, problems = _companion_targets(path.parent, names, _companion_names(path, old_values), files,
                                               {change.path for change in changes if change.op == "set"})
        review_text = files["review"] if "review" in targets else _readable_text(path.parent, names["review"])
        problems += _section_problems(new_data, names["review"], review_text)

        old_texts = {key: _companion_text(file) if file.is_file() else None for key, file in targets.items()}
        new_texts = {key: _in_style(files[key], old_texts[key]) for key in targets}   # as written
        writes = {file: new_texts[key] for key, file in targets.items() if new_texts[key] != old_texts[key]}
        diff = "".join(_diff(self._relative(file), old_texts[key], new_texts[key])
                       for key, file in targets.items() if file in writes)
        running = {key: functools.reduce(getattr, ref.split("."), repo_cfg) for key, (ref, _) in COMPANIONS.items()}
        live = [key for key, file in targets.items() if file in writes   # the running config's name, beside the YAML
                and isinstance(running[key], str) and running[key] and path.parent / running[key] == file]
        if new_text != old_text:
            writes[path] = new_text
            diff += _diff(self._relative(path), old_text, new_text)
        privileged = _privileged(old_values, new_values)
        if problems:
            return Plan(problems=problems, diff=diff, privileged=privileged)
        if (problem := await self._staged_problem(writes, path)) is not None:
            return Plan(problems=[problem], diff=diff, privileged=privileged)
        summary = "; ".join(f"{word} {', '.join(map(_printable, names))}" for word, names in (
            ("set", [change.path for change in changes if change.op == "set"
                     and old_values.get(change.path, _ABSENT) != new_values.get(change.path, _ABSENT)]),
            ("unset", [change.path for change in changes if change.op == "unset"]),   # each held: _change_problem
            ("files", [key for key, file in targets.items() if file in writes])) if names)
        return Plan(diff=diff, privileged=privileged, writes=writes, yaml_changed=path in writes,
                    companions_live=live, summary=summary)

    async def _checked_plan(self, org: str, repo: str, body: dict) -> Plan | tuple[int, dict]:
        """`body`'s plan, or the answer that refuses it: 400 {error} for a malformed body, 404 for a repo the daemon has
        not loaded, 409 {error, stale: true} for a stale version, 409 {error} for a YAML that no longer reads or a
        change the editor cannot make, 422 {ok, problems, diff}. The caller holds `self.lock`."""
        parsed = parse_body(body)
        if isinstance(parsed, str):
            return 400, {"error": parsed}
        version, changes, files, _ = parsed
        try:
            plan = await self.plan(org, repo, version, changes, files)
        except (RepoFileError, YamlEditError) as e:
            return 409, {"error": str(e)}
        if plan is None:
            return 404, {"error": "unknown repo"}
        if not plan.version_ok:
            return 409, {"error": STALE, "stale": True}
        if plan.problems:
            return 422, {"ok": False, "problems": plan.problems, "diff": plan.diff}
        return plan

    async def preview(self, org: str, repo: str, body: dict) -> tuple[int, dict]:
        """`body`'s change set checked and staged, nothing written (spec 5.4 steps 2-6): 200 {ok, diff, privileged},
        else as `_checked_plan` refuses it."""
        async with self.lock:
            plan = await self._checked_plan(org, repo, body)
        if not isinstance(plan, Plan):
            return plan
        return 200, {"ok": True, "diff": plan.diff, "privileged": plan.privileged}

    async def save(self, org: str, repo: str, body: dict, client: str) -> tuple[int, dict]:
        """Write `body`'s change set (spec 5.4 steps 2-9) and log it as saved by `client` (the request's host): an
        HTTP status and its JSON body.
        - 200 {version, restart_needed, live_now, backup}: the page's new version (`_page_version`); whether the YAML
          changed (it applies after a restart); the companions written that the running config already reads (they
          apply from the next job); the folder, relative to the config dir, holding each changed file as it was (""
          when none existed).
        - As `_checked_plan` refuses it; 409 {error, privileged} for a privileged change without
          `confirm_privileged`.
        - 409 {error, stale: true} when the YAML or a companion it shows changed during the check (a hand edit).
        - 500 {error, backup} for a failed backup (nothing written); 500 {error, backup, partial: true} for a failed
          write (the files before it are written: the companions go first, so the old YAML, which still loads, stays
          when its own write fails), logged as a warning with the paths of the change set and of the files written.

        One hold of `self.lock` covers the plan, the version's second check, the backup and the writes, so what is
        written is what the plan checked, against the files another save left."""
        async with self.lock:
            plan = await self._checked_plan(org, repo, body)
            if not isinstance(plan, Plan):
                return plan
            if plan.privileged and body.get("confirm_privileged") is not True:   # parse_body checked it is a bool
                return 409, {"error": "confirm the privileged changes", "privileged": plan.privileged}
            path = Path(self._repo(org, repo).source_file)
            if self._disk_version(path) != body["version"]:
                return 409, {"error": STALE, "stale": True}
            try:
                backup = self._back_up(plan.writes)
            except OSError as e:
                return 500, {"error": f"nothing was written: the backup failed ({e.strerror or e})", "backup": ""}
            written: list[str] = []
            try:
                mode = path.stat().st_mode & 0o7777   # a new file's
                for file, text in plan.writes.items():
                    write_atomic(file, text, file.stat().st_mode & 0o7777 if file.exists() else mode)
                    written.append(_printable(self._relative(file)))
            except OSError as e:
                where = f"; the files as they were are in {backup}" if backup else ""
                logger.warning("repo settings save stopped part way: %s/%s by %s: %s; written %s%s", _printable(org),
                               _printable(repo), _printable(client), plan.summary or "no value changed",
                               ", ".join(written) or "nothing", where)
                return 500, {"error": f"the save stopped part way ({e.strerror or e}){where}", "backup": backup,
                             "partial": True}
            new_version = self._disk_version(path)
        logger.log(logging.WARNING if plan.privileged else logging.INFO, "repo settings saved: %s/%s by %s: %s",
                   _printable(org), _printable(repo), _printable(client), plan.summary or "no value changed")
        return 200, {"version": new_version, "restart_needed": plan.yaml_changed, "live_now": plan.companions_live,
                     "backup": backup}

    def _back_up(self, files: dict[Path, str]) -> str:
        """Copy each of `files` that exists to `.backups/repo-settings/<UTC %Y%m%dT%H%M%SZ>/` in the config dir, at
        its path relative to the config dir; `-2`, `-3`, … follow the stamp when an earlier save in the same second
        has that folder. The folder relative to the config dir, "" when none of the files exists."""
        existing = [file for file in files if file.exists()]
        if not existing:
            return ""
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        folder, n = self.config_dir / _BACKUPS / stamp, 1
        while folder.exists():
            n += 1
            folder = self.config_dir / _BACKUPS / f"{stamp}-{n}"
        for file in existing:
            copy = folder / self._relative(file)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, copy)
        return folder.relative_to(self.config_dir).as_posix()

    async def _staged_problem(self, writes: dict[Path, str], yaml_path: Path) -> dict | None:
        """`check-config` of a fresh copy of the config dir with `writes` in it (spec 5.4 step 6): its failure as a
        problem, at the catalogue path its field names only when the failing file is the copy of `yaml_path` (the
        repo's YAML; the loader names the same fields in project.yaml and in other repos' YAML), else at None. The
        message names files relative to the config dir. The copy holds no link (copytree copies what one points
        to), so no write into it reaches a live file; a copy that fails (a link loop, a file that cannot be read) is a
        problem at None. The copy and its removal run off the event loop; the copy is removed after."""
        staging = self.config_dir / SETTINGS_STAGING
        try:
            try:
                await _in_thread(self._stage, staging, writes)
            except OSError as e:   # shutil.Error too
                cause = f" ({e.strerror})" if e.strerror else ""
                return {"path": None, "message": f"the config dir could not be copied for the check{cause}: look "
                                                 "for a symbolic link that loops, or a file that cannot be read"}
            result = await check_config(staging, self.env_path, repo_root=self.repo_root)
        finally:
            await _in_thread(shutil.rmtree, staging, True)
        if result.get("success"):
            return None
        file = result.get("file")
        here = isinstance(file, str) and Path(file).resolve() == (staging / self._relative(yaml_path)).resolve()
        message = (str(result.get("error") or "the config check failed")
                   .replace(f"{staging}{os.sep}", "").replace(str(staging), str(self.config_dir)))
        return {"path": _catalogue_path(result.get("field")) if here else None, "message": message}

    def _stage(self, staging: Path, writes: dict[Path, str]) -> None:
        """A fresh copy of the config dir at `staging`, with `writes` in it. The dirs `_NOT_STAGED` names are left out
        wherever the copy meets the config dir, through a link back to it (`latest -> .`) too: the copy would
        otherwise copy itself."""
        shutil.rmtree(staging, ignore_errors=True)
        top = self.config_dir.resolve()
        shutil.copytree(self.config_dir, staging, ignore_dangling_symlinks=True,
                        ignore=lambda directory, names: [n for n in names if n in _NOT_STAGED]
                        if Path(directory).resolve() == top else [])
        for file, text in writes.items():
            (staging / self._relative(file)).write_bytes(text.encode("utf-8"))

    def _templates(self, repo_cfg: RepoConfig) -> dict[str, str]:
        """The companions' starting texts: the review and address templates with the repo's fill-ins, and the skill's
        environment template as it is."""
        fills = _fill_ins(repo_cfg.vcs, repo_cfg.git)

        def filled(name: str) -> str:
            text = (self.repo_root / _TEMPLATES / name).read_text(encoding="utf-8")
            for token, value in fills.items():
                text = text.replace(token, value)
            return text

        return {"review": filled("review.md"), "address": filled("address.md"),
                "environment": (self.repo_root / _ENVIRONMENT_TEMPLATE).read_text(encoding="utf-8")}
