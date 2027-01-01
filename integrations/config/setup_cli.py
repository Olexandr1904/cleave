"""One shell command per setup tool, for an operator's setup session: `python -m integrations.config.setup_cli
<command> ...` prints one JSON object and exits 0 when its "success" is true, 1 otherwise.

  list-repo-skills --provider github --owner acme --repo app --branch main --token-var GITHUB_TOKEN [--env-file .env]
  list-repo-skills --provider gitlab --project-id group/app [--url https://gitlab.example.com] --branch main
                   --token-var GITLAB_TOKEN [--env-file .env]
  write-environment-file --config config-live --project acme --repo app --content-file <path> [--overwrite]
  check-config --config config-live [--env-file .env]

The session that runs a command never sees the token: the command finds it itself, in the process environment
variable named by --token-var or, when that is unset or empty, under the same name in --env-file, and nothing it
prints holds the token or a line of the env file. check-config loads the config as the daemon does at its start:
with the env file's variables over the caller's, in its own process only, and with no variable the env file lacks but
the caller's shell has (beyond the few the launchd job sets itself). A value the config reads through ${NAME} is
printed as ${NAME}; one shorter than four characters is not hidden.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from config.config_loader import ConfigError, env_var_names, load_config
from integrations.config import config_tools

_VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# The variables the launchd job sets itself (deploy/com.cleave.daemon.plist); every other one comes from the env file.
_LAUNCHD_VARIABLES = {"HOME", "USER", "PATH", "LANG", "TMPDIR", "PYTHONUNBUFFERED", "CLEAVE_STDERR_LEVEL"}


class _Refusal(Exception):
    """A command that cannot run; its text is the JSON object's error."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise _Refusal(message)


def read_env_values(path: Path) -> dict[str, str]:
    """Every `NAME=value` of a .env file (`NAME=v` or `export NAME=v`, one pair of matching quotes dropped, `#`
    lines skipped); the last line that sets a name wins, as when the file is sourced. {} when the file is not
    there. Nothing is put in os.environ."""
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, rest = line.partition("=")
        if not sep:
            continue
        rest = rest.strip()
        if len(rest) >= 2 and rest[0] == rest[-1] and rest[0] in ("'", '"'):
            rest = rest[1:-1]
        values[key.strip()] = rest
    return values


def read_env_value(path: Path, name: str) -> str | None:
    """The value of `name` in a .env file, read as read_env_values reads it; None when the file or the name is not
    there. Nothing is put in os.environ."""
    return read_env_values(path).get(name)


def _parser() -> _Parser:
    parser = _Parser(prog="python -m integrations.config.setup_cli", add_help=False)
    commands = parser.add_subparsers(dest="command", required=True)

    skills = commands.add_parser("list-repo-skills", add_help=False)
    skills.add_argument("--provider", required=True, choices=["github", "gitlab"])
    skills.add_argument("--owner", default="")
    skills.add_argument("--repo", default="")
    skills.add_argument("--project-id", default="")
    skills.add_argument("--url", default="https://gitlab.com")
    skills.add_argument("--branch", required=True)
    skills.add_argument("--token-var", required=True)
    skills.add_argument("--env-file", default=".env")

    environment = commands.add_parser("write-environment-file", add_help=False)
    environment.add_argument("--config", required=True)
    environment.add_argument("--project", required=True)
    environment.add_argument("--repo", required=True)
    environment.add_argument("--content-file", required=True)
    environment.add_argument("--overwrite", action="store_true")

    check = commands.add_parser("check-config", add_help=False)
    check.add_argument("--config", required=True)
    check.add_argument("--env-file", default=".env")
    return parser


def _token(name: str, env_file: str) -> str:
    if not _VARIABLE_NAME.fullmatch(name):
        raise _Refusal("--token-var must be a variable name: letters, digits and underscores, not starting "
                       "with a digit")
    token = os.environ.get(name) or read_env_value(Path(env_file), name)
    if not token:
        raise _Refusal(f"{name} is set neither in the environment nor in {env_file}")
    return token


def _list_repo_skills(args: argparse.Namespace) -> dict[str, Any]:
    if args.provider == "github" and not (args.owner and args.repo):
        raise _Refusal("--provider github needs --owner and --repo")
    if args.provider == "gitlab" and not args.project_id:
        raise _Refusal("--provider gitlab needs --project-id")
    if args.provider == "gitlab":
        url = urlsplit(args.url)
        if url.scheme != "https" or url.username is not None or url.password is not None:
            raise _Refusal("--url must be an https URL without a user or a password")
    token = _token(args.token_var, args.env_file)
    if args.provider == "github":
        where = {"owner": args.owner, "repo": args.repo}
    else:
        where = {"project_id": args.project_id, "url": args.url}
    return asyncio.run(config_tools.list_repo_skills(args.provider, token, branch=args.branch, **where))


def _write_environment_file(args: argparse.Namespace) -> dict[str, Any]:
    try:
        content = Path(args.content_file).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise _Refusal(f"cannot read {args.content_file}: {type(e).__name__}") from None
    try:
        return config_tools.write_environment_file(
            args.config, args.project, args.repo, content, overwrite=args.overwrite,
        )
    except ValueError as e:
        raise _Refusal(str(e)) from None


def _check_config(args: argparse.Namespace) -> dict[str, Any]:
    """Load the config as the daemon does at its start, which sees the launchd job's few variables and the env file,
    exported whole. While it loads, the env file's variables are set over the caller's; on return the environment is
    as before. A variable the config reads that only the caller's shell has is a failure: the daemon lacks it."""
    from_file = {name: value for name, value in read_env_values(Path(args.env_file)).items()
                 if _VARIABLE_NAME.fullmatch(name)}
    referenced = _referenced(Path(args.config))
    shell_only = sorted(name for name in referenced
                        if name not in from_file and name in os.environ and name not in _LAUNCHD_VARIABLES)
    if shell_only:
        verb, them = ("is", "it") if len(shell_only) == 1 else ("are", "them")
        return {"success": False, "field": shell_only[0], "file": None,
                "error": f"{', '.join(shell_only)} {verb} set in this shell but not in {args.env_file}: the daemon "
                         f"will not see {them}"}
    saved = {name: os.environ.get(name) for name in from_file}
    try:
        os.environ.update(from_file)
        secrets = {name: os.environ[name] for name in referenced if name in os.environ}
        _, projects = load_config(args.config)
    except ConfigError as e:
        return {"success": False, "error": _without(str(e), secrets), "field": e.field or None,
                "file": e.file_path or None}
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
    return {"success": True, "projects": len(projects), "repos": sum(len(p.repos) for p in projects.values())}


def _referenced(config: Path) -> set[str]:
    """Every ${NAME} of the YAML files the loader reads (global, projects, repos), never a value."""
    paths = [config / "global.yaml", *config.glob("projects/*/project.yaml"), *config.glob("projects/*/repos/*.yaml")]
    return {name for path in paths if path.is_file()
            for name in env_var_names(yaml.safe_load(path.read_text(encoding="utf-8")))}


def _hosts(value: str) -> set[str]:
    """The host a message may name of a value that is a URL, or the part of one after its scheme: without its port,
    its user and its path."""
    hosts = set()
    for url in (value, f"//{value}"):
        try:
            host = urlsplit(url).hostname
        except ValueError:      # a bracket that does not close
            continue
        if host and len(host) >= 4 and ("://" in value or "." in host):
            hosts.add(host)
    return hosts


def _without(text: str, secrets: dict[str, str]) -> str:
    """The text with each value of 4 characters or more written as ${NAME}, in any case (urlsplit gives a host in lower
    case): as it is, as repr() quotes it inside a longer string (backslashes and control characters escaped, and a '
    escaped when the string also holds a "), and the host of a URL; the longest form first."""
    forms: dict[str, str] = {}
    written: set[str] = set()
    for name, value in secrets.items():
        if len(value) >= 4:
            for form in (value, repr(value)[1:-1], repr(value + '"')[1:-2], *_hosts(value)):
                forms.setdefault(form.lower(), name)
                written.add(form)
    if not forms:
        return text
    # Each form in its own case too: the lower case of a few letters (`İ`) is two characters, which it does not match.
    pattern = re.compile("|".join(map(re.escape, sorted(written | forms.keys(), key=len, reverse=True))), re.IGNORECASE)
    return pattern.sub(lambda m: f"${{{forms.get(m[0].lower(), '...')}}}", text)


def main(argv: list[str] | None = None) -> int:
    """Run one command; print one JSON object; 0 when its "success" is true, else 1."""
    try:
        args = _parser().parse_args(argv)
        if args.command == "list-repo-skills":
            result = _list_repo_skills(args)
        elif args.command == "check-config":
            result = _check_config(args)
        else:
            result = _write_environment_file(args)
    except _Refusal as e:
        result = {"success": False, "error": str(e)}
    except Exception as e:  # an exception's text may quote a request header: its class name alone
        result = {"success": False, "error": f"internal error ({type(e).__name__})"}
    print(json.dumps(result))
    return 0 if result.get("success") is True else 1


if __name__ == "__main__":
    sys.exit(main())
