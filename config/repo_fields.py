"""The catalogue of a repo YAML's keys: one FieldSpec per leaf of RepoConfig, and the checks of a value for one.

The leaves are generated from the schema dataclasses, so a key added there appears here without further work; the
tables below are the overlay the types cannot say (choices, flags, labels)."""
from __future__ import annotations

import dataclasses
import functools
import re
import typing
from dataclasses import dataclass, field
from typing import Any

import yaml

from config.obsolete import OBSOLETE
from config.schemas import RepoConfig
from config.yaml_edit import error_place, read_yaml

# The keys whose value is a credential: a `${NAME}` reference is the only value the settings accept for one.
SECRET_NAMES = frozenset({"token", "api_key", "bot_token", "password", "api_token", "apikey", "secret"})

# A `${NAME}` reference, as the loader substitutes one; matched whole (`fullmatch`), so nothing may follow it.
ENV_REF = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")

# Computed by the loader, not keys of the YAML (spec 5.2); init=False fields are skipped as well.
_EXCLUDED_TOP = frozenset({"env_refs", "skill_flow_set"})

_GENERAL = frozenset({"tracker_label", "jira_repo_label", "ticket_flow", "pr_description_template"})

# Closed sets of values, per path. Where the loader has the constant it is imported; else the line is cited.
_CHOICES: dict[str, tuple[str, ...]] = {
    "vcs.provider": ("github", "gitlab"),                       # config_loader.py:830, schemas.py VCSConfig.provider
    "reviewer.readiness.kind": ("command", "gitlab"),           # config_loader.py:842
    "reviewer.poster.kind": ("command", "gitlab"),              # config_loader.py:842
    "ci.provider": ("github_actions", "jenkins"),               # schemas.py CIConfig.provider (no loader check)
    "ticket_flow": ("staged", "both", "skill"),                 # config_loader.py:1042
    # schemas.py AgentBudget.effort comment (the loader only checks for a string, config_loader.py:1069); "" = the
    # CLI's default.
    "skill_flow.effort": ("", "low", "medium", "high", "xhigh", "max"),
}

# What the loader defaults by forge when the key is omitted (config_loader.py:814-816).
_FORGE_DEFAULTS: dict[str, dict[str, Any]] = {
    "reviewer.readiness.kind": {"gitlab": "gitlab"},
    "reviewer.poster.kind": {"gitlab": "gitlab"},
    "reviewer.process.address_protected": {"gitlab": [".gitlab-ci.yml", ".gitlab/**"]},
}

# What decides whether a push asks first, and what it may touch: the branches Cleave never pushes, the paths whose
# fix waits for "push anyway", the paths whose fix the lint gate runs on (on the host), the rules that name a run's base
# and the branch it pushes.
_PUSH_GUARDS = frozenset({
    "vcs.default_branch", "vcs.github.default_branch", "vcs.gitlab.default_branch", "reviewer.base_branch",
    "reviewer.process.address_protected", "reviewer.process.lint_paths", "skill_flow.base_rules",
})

# Anything that runs on the host or decides where code and credentials go (spec 5.8); helpers.* and every secret
# are added by the rule below.
_PRIVILEGED = _PUSH_GUARDS | {
    "reviewer.readiness.status_command", "reviewer.readiness.threads_command",
    "reviewer.poster.review_command", "reviewer.poster.replies_command",
    "reviewer.poster.dry_run_flag", "reviewer.poster.confirm_flag",
    "reviewer.process.prepare_steps", "reviewer.process.helper_scripts",
    "linting.run_command", "testing.run_command", "build.check_command",
    "skill_flow.gates", "skill_flow.build_env", "git.clone_url",
    "vcs.github.owner", "vcs.github.repo", "vcs.gitlab.url", "vcs.gitlab.project_id",
}

_ENV_REF_PATHS = frozenset({"git.clone_url"})
_FILE_REFS = frozenset({"reviewer.process.doc_file", "reviewer.process.address_doc_file",
                        "skill_flow.environment_file"})

# Loaded, but read by no runtime code in this version (grep over orchestrator/, integrations/, dashboard/ and
# main.py, 2026-12-18). The repo-level parallelism and defaults are the project's / global's to use.
_UNUSED_PREFIXES = ("helpers.", "ci.", "defaults.")
_UNUSED = frozenset({
    "architecture.protected_files", "git.depth", "parallelism.max_concurrent_tickets",
    "vcs.branch_prefix", "vcs.github.branch_prefix", "vcs.gitlab.branch_prefix",
})

_HELP: dict[str, str] = {
    "reviewer.enabled": "Review this repo's pull requests.",
    "reviewer.base_branch": "The branch reviews diff against; the vcs default branch when empty.",
    "reviewer.poll_interval_seconds": "Seconds between looks for PRs to review (at least 60).",
    "reviewer.quiet_minutes": "Minutes a PR must stay unchanged before it is reviewed.",
    "reviewer.max_files_auto": "A PR of more files than this waits for the operator.",
    "reviewer.process.doc_file": "The review process document, a file beside this YAML.",
    "reviewer.process.address_protected": "A fix to a thread that touches one of these paths is held: only \"push "
                                          "anyway\" pushes it.",
    "reviewer.process.lint_paths": "Paths whose fixes the lint gate checks, on the host, before Push is offered; empty "
                                   "checks none. List only source the lint reads, never code it compiles and loads.",
    "git.clone_url": "Where the repo is cloned from; may embed a ${VAR} reference.",
    "git.cleave_attribution": "Commit as Cleave with its Co-Authored-By line.",
    "skill_flow.gates": "Checks run before a push, by name (test, lint, build).",
    "skill_flow.build_env": "Environment variable names the session's builds may read.",
    "skill_flow.environment_file": "A file beside this YAML holding the session's environment.",
    "skill_flow.effort": "Claude Code reasoning effort; empty is the CLI's default.",
    "skill_flow.timeout_seconds": "Wall-clock limit of one skill run.",
    "ticket_flow": "Obsolete: every repo is served on the skill flow.",
}


@dataclass(frozen=True)
class FieldSpec:
    path: str
    section: str
    type: str                     # bool | int | str | enum | lines | argv | yaml
    default: Any
    choices: tuple[str, ...] = ()
    forge_defaults: dict[str, Any] = field(default_factory=dict)
    secret: bool = False
    env_ref: bool = False
    privileged: bool = False
    file_ref: bool = False
    obsolete: bool = False
    ignored: bool = False
    unused: bool = False
    label: str = ""
    help: str = ""

    def to_json(self) -> dict:
        data = dataclasses.asdict(self)
        data["choices"] = list(self.choices)
        return data


def _is_obsolete(path: str) -> bool:
    return any(path == key or path.startswith(key + ".") for key in OBSOLETE)


def _default_of(f: dataclasses.Field) -> Any:
    if f.default is not dataclasses.MISSING:
        return f.default
    if f.default_factory is not dataclasses.MISSING:
        return f.default_factory()
    return None


def _field_type(path: str, hint: Any) -> str:
    if path in _CHOICES:
        return "enum"
    if hint in (bool, int, str):
        return hint.__name__
    if hint == list[str]:
        return "argv" if path.rsplit(".", 1)[-1].endswith("_command") else "lines"
    return "yaml"


def _walk(cls: type, prefix: str = ""):
    hints = typing.get_type_hints(cls)
    for f in dataclasses.fields(cls):
        if not f.init or (not prefix and f.name in _EXCLUDED_TOP):
            continue
        hint = hints[f.name]
        if dataclasses.is_dataclass(hint):
            yield from _walk(hint, f"{prefix}{f.name}.")
        else:
            yield f"{prefix}{f.name}", hint, f


@functools.cache
def _hints() -> dict[str, Any]:
    return {path: hint for path, hint, _ in _walk(RepoConfig)}


@functools.cache
def repo_fields() -> tuple[FieldSpec, ...]:
    specs = []
    for path, hint, f in _walk(RepoConfig):
        name = path.rsplit(".", 1)[-1]
        secret = name in SECRET_NAMES
        specs.append(FieldSpec(
            path=path,
            section="general" if path in _GENERAL else path.split(".", 1)[0],
            type=_field_type(path, hint),
            default=_default_of(f),
            choices=_CHOICES.get(path, ()),
            forge_defaults=_FORGE_DEFAULTS.get(path, {}),
            secret=secret,
            env_ref=path in _ENV_REF_PATHS,
            privileged=secret or path in _PRIVILEGED or path.startswith("helpers."),
            file_ref=path in _FILE_REFS,
            obsolete=_is_obsolete(path),
            ignored=path.startswith(("tracker.", "telegram.")),
            unused=path in _UNUSED or path.startswith(_UNUSED_PREFIXES),
            label=name.replace("_", " ").capitalize(),
            help=_HELP.get(path, ""),
        ))
    return tuple(specs)


@functools.cache
def _by_path() -> dict[str, FieldSpec]:
    return {s.path: s for s in repo_fields()}


def field_by_path(path: str) -> FieldSpec | None:
    return _by_path().get(path)


def _fits(value: Any, hint: Any) -> bool:
    """Whether a parsed YAML value has the shape of a dataclass field's type hint."""
    origin, args = typing.get_origin(hint), typing.get_args(hint)
    if origin is list:
        return isinstance(value, list) and all(_fits(v, args[0]) for v in value)
    if origin is dict or hint is dict:
        if not isinstance(value, dict):
            return False
        return not args or all(_fits(k, args[0]) and _fits(v, args[1]) for k, v in value.items())
    if dataclasses.is_dataclass(hint):
        hints = typing.get_type_hints(hint)
        names = {f.name for f in dataclasses.fields(hint) if f.init}
        return (isinstance(value, dict) and set(value) <= names
                and all(_fits(v, hints[k]) for k, v in value.items()))
    if hint is bool:
        return isinstance(value, bool)
    if hint is int:
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, hint) if isinstance(hint, type) else True


def _substituted(text: str) -> bool:
    return "${" in text


def _holds_substitution(value: Any) -> bool:
    """Whether any string in a parsed YAML value (keys included) holds `${`."""
    if isinstance(value, str):
        return _substituted(value)
    if isinstance(value, list):
        return any(_holds_substitution(v) for v in value)
    if isinstance(value, dict):
        return any(_holds_substitution(k) or _holds_substitution(v) for k, v in value.items())
    return False


_MOST_VALUES = 20_000   # far more than a repo's YAML holds


def _alias_problem(text: str) -> str:
    """What is wrong with the aliases (`*name`) of a YAML text, "" for nothing: one of a value it is inside (`&a [*a]`),
    which nothing could walk to its end, or so many that the values, each alias's counted where it is used, are more
    than `_MOST_VALUES`: a few hundred bytes can hold millions, and building a merge key's (`<<`) or walking them would stop
    the daemon. Read from the text's nodes, each walked once, before any value is built."""
    sizes: dict[int, int | None] = {}   # by a node's id; None while it is walked

    def size(node: yaml.Node) -> int | None:
        if id(node) not in sizes:
            sizes[id(node)] = None
            inside = ([part for pair in node.value for part in pair] if isinstance(node, yaml.MappingNode)
                      else node.value if isinstance(node, yaml.SequenceNode) else [])
            total = 1
            for part in inside:
                if (n := size(part)) is None:
                    return None
                total += n
            sizes[id(node)] = total
        return sizes[id(node)]

    root = yaml.compose(text, Loader=yaml.SafeLoader)
    values = 0 if root is None else size(root)
    if values is None:
        return "an alias (*) of a value it is inside"
    return f"more than {_MOST_VALUES} values when its aliases (*) are written out" if values > _MOST_VALUES else ""


def check_value(spec: FieldSpec, value: Any) -> str | None:
    """A problem with `value` as a `set` of `spec`, or None when it is acceptable. The message never quotes the
    value, which may hold a secret."""
    substitutes = spec.privileged and spec.path not in _PUSH_GUARDS   # its value may read an environment variable
    if spec.ignored:
        return f"{spec.path} is ignored in a repo's YAML (the project's is used): it can only be removed"
    kind = spec.type
    if kind == "bool":
        return None if isinstance(value, bool) else f"{spec.path} must be true or false"
    if kind == "int":
        ok = isinstance(value, int) and not isinstance(value, bool)
        return None if ok else f"{spec.path} must be a whole number"
    if kind in ("str", "enum"):
        if not isinstance(value, str):
            return f"{spec.path} must be text"
        if spec.secret:
            if value == "" or ENV_REF.fullmatch(value):
                return None
            return f"{spec.path} takes only a ${{NAME}} reference to an environment variable (or empty)"
        if kind == "enum" and value not in spec.choices:
            return f"{spec.path} must be one of {', '.join(repr(c) for c in spec.choices)}"
        if _substituted(value) and not (spec.env_ref or substitutes):
            return f"{spec.path} may not contain '${{': it would be replaced by an environment variable at load"
        return None
    if kind in ("lines", "argv"):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            return f"{spec.path} must be a list of text items"
        if not substitutes and any(_substituted(v) for v in value):
            return f"{spec.path} may not contain '${{': it would be replaced by an environment variable at load"
        return None
    # yaml: the value arrives as text
    if not isinstance(value, str):
        return f"{spec.path} must be YAML text"
    try:
        if problem := _alias_problem(value):
            return f"{spec.path} holds {problem}"
        parsed = read_yaml(value)
    except yaml.YAMLError as e:
        return f"{spec.path} is not valid YAML{error_place(e)}"
    if not _fits(parsed, _hints()[spec.path]):
        return f"{spec.path} does not have the expected shape"
    if not substitutes and _holds_substitution(parsed):
        return f"{spec.path} may not contain '${{': it would be replaced by an environment variable at load"
    return None
