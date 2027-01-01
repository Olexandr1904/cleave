"""The registry of what the daemon serves: the loaded projects, a tracker per project, a forge adapter per repo.

Knows no ticket flow. `rescan()` picks up a project added on disk; a flow hears of it through `on_added`.
"""
from __future__ import annotations

import logging
from collections.abc import Callable

import yaml

from config.config_loader import ConfigError, load_config
from config.schemas import LoadedProject, RepoConfig
from config.secret_text import Mask
from config.yaml_edit import error_place
from integrations.base.tracker import TrackerInterface
from integrations.base.vcs import VCSInterface

logger = logging.getLogger(__name__)


class Projects:
    def __init__(
        self,
        projects: dict[str, LoadedProject],
        *,
        trackers: dict[str, TrackerInterface] | None = None,
        config_dir: str | None = None,
        wake: Callable[[], None] | None = None,
    ) -> None:
        # Held, not copied: whoever built the dicts keeps seeing every project and tracker added here.
        self.projects = projects
        self.trackers: dict[str, TrackerInterface] = trackers if trackers is not None else {}
        self.repo_vcs: dict[str, tuple[VCSInterface, RepoConfig]] = {}
        self._config_dir = config_dir
        self._wake = wake
        self._on_added: list[Callable[[str, LoadedProject], None]] = []

    def register_tracker(self, project_id: str, tracker: TrackerInterface) -> None:
        self.trackers[project_id] = tracker

    def tracker_for(self, project_id: str) -> TrackerInterface | None:
        return self.trackers.get(project_id)

    def register_repo_vcs(self, repo_id: str, vcs: VCSInterface, repo_config: RepoConfig) -> None:
        self.repo_vcs[repo_id] = (vcs, repo_config)

    def on_added(self, fn: Callable[[str, LoadedProject], None]) -> None:
        self._on_added.append(fn)

    async def rescan(self) -> list[str]:
        """Re-read the config and add the projects not loaded yet; return their ids.

        A loaded project is never replaced (hot-reload of edits is out of scope). A config that does not load,
        e.g. YAML mid-edit, adds nothing and is logged.
        """
        if not self._config_dir:
            return []
        try:
            _, loaded = load_config(self._config_dir)
        except ConfigError as exc:
            logger.warning("Rescan: load_config failed: %s", Mask().text(str(exc)))   # it can quote a value
            return []
        except yaml.YAMLError as exc:
            logger.warning("Rescan: the config does not read as YAML%s", error_place(exc))
            return []
        except Exception:
            logger.exception("Rescan: unexpected error reading %s", self._config_dir)
            return []

        added: list[str] = []
        for pid, proj in loaded.items():
            if pid in self.projects:
                continue
            self.projects[pid] = proj
            added.append(pid)
            for fn in self._on_added:
                try:
                    fn(pid, proj)
                except Exception:
                    logger.exception("on_project_added hook failed for %s", pid)
        if added:
            logger.info("Rescan added projects: %s", added)
            if self._wake is not None:
                self._wake()
        return added
