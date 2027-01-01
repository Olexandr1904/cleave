"""A config dir for the repo-settings tests: `config-live.example` copied under tmp_path, with a dummy value for every
`${NAME}` its YAML files read, both in the environment and in the env file beside the dir (`check-config` refuses a
variable the shell has but the env file lacks), and the global data paths under tmp_path."""
from __future__ import annotations

import shutil
from pathlib import Path

import yaml

from config.config_loader import env_var_names, load_config

EXAMPLE = Path(__file__).resolve().parents[2] / "config-live.example"


def make_config(tmp_path: Path, monkeypatch) -> tuple[Path, dict]:
    """(config dir, its projects as `load_config` reads them). The env file is `config_dir.parent / ".env"`."""
    config_dir = tmp_path / "config"
    shutil.copytree(EXAMPLE, config_dir)
    names = sorted({name for path in config_dir.rglob("*.yaml")
                    for name in env_var_names(yaml.safe_load(path.read_text(encoding="utf-8")))})
    (config_dir.parent / ".env").write_text("".join(f"{name}=dummy-{name}\n" for name in names), encoding="utf-8")
    for name in names:
        monkeypatch.setenv(name, f"dummy-{name}")
    global_yaml = config_dir / "global.yaml"
    data = yaml.safe_load(global_yaml.read_text(encoding="utf-8"))
    data["workspaces"]["base_dir"] = str(tmp_path / "workspaces")
    data.setdefault("reviewer", {})["db_path"] = str(tmp_path / "reviewer" / "reviewer.db")
    global_yaml.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    _, projects = load_config(str(config_dir))
    return config_dir, projects


def repo_yaml(config_dir: Path) -> Path:
    """The example repo's YAML."""
    return config_dir / "projects" / "example-project" / "repos" / "example-repo.yaml"
