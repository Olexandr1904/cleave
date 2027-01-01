"""The registry of what the daemon serves: projects, trackers, forge adapters, and the rescan that adds a project."""
from __future__ import annotations

import logging
from unittest.mock import MagicMock

from config.config_loader import ConfigError
from orchestrator.projects import Projects


def loads(result):
    def fake(path, **kwargs):
        assert path == "cfg-dir"
        return (MagicMock(), result)
    return fake


def fails_with(exc):
    def fake(path, **kwargs):
        raise exc
    return fake


def test_the_dicts_given_are_the_dicts_held():
    projects, trackers = {}, {}
    served = Projects(projects, trackers=trackers)
    served.register_tracker("acme", t := MagicMock())
    assert trackers == {"acme": t} and served.trackers is trackers and served.projects is projects
    assert served.tracker_for("acme") is t and served.tracker_for("other") is None


def test_a_tracker_registered_again_replaces_the_first():
    served = Projects({}, trackers={"acme": MagicMock(name="old")})
    served.register_tracker("acme", new := MagicMock(name="new"))
    assert served.tracker_for("acme") is new and len(served.trackers) == 1


def test_a_forge_adapter_is_kept_with_its_repo_config():
    served = Projects({})
    vcs, cfg = MagicMock(), MagicMock()
    served.register_repo_vcs("app", vcs, cfg)
    assert served.repo_vcs["app"] == (vcs, cfg)


async def test_rescan_adds_a_new_project_tells_every_listener_and_wakes(monkeypatch, caplog):
    new = MagicMock(name="new")
    monkeypatch.setattr("orchestrator.projects.load_config", loads({"demo": new}))
    calls, wake = [], MagicMock()
    served = Projects({}, config_dir="cfg-dir", wake=wake)
    served.on_added(lambda pid, proj: calls.append(("first", pid, proj)))
    served.on_added(lambda pid, proj: calls.append(("second", pid, proj)))

    with caplog.at_level(logging.INFO, logger="orchestrator.projects"):
        assert await served.rescan() == ["demo"]
    assert served.projects["demo"] is new
    assert calls == [("first", "demo", new), ("second", "demo", new)]
    wake.assert_called_once_with()
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [(logging.INFO, "Rescan added projects: ['demo']")]


async def test_a_project_is_served_before_its_listeners_run_and_they_run_right_after_it_is_added(monkeypatch):
    monkeypatch.setattr("orchestrator.projects.load_config", loads({"demo": MagicMock(), "octo": MagicMock()}))
    served, seen = Projects({}, config_dir="cfg-dir"), []
    served.on_added(lambda pid, proj: seen.append((pid, sorted(served.projects))))

    assert await served.rescan() == ["demo", "octo"]
    assert seen == [("demo", ["demo"]), ("octo", ["demo", "octo"])]


async def test_rescan_wakes_once_however_many_projects_it_adds(monkeypatch):
    monkeypatch.setattr("orchestrator.projects.load_config", loads({"demo": MagicMock(), "octo": MagicMock()}))
    wake = MagicMock()
    served = Projects({}, config_dir="cfg-dir", wake=wake)

    assert await served.rescan() == ["demo", "octo"]
    wake.assert_called_once_with()


async def test_rescan_leaves_a_loaded_project_alone(monkeypatch):
    existing = MagicMock(name="existing")
    monkeypatch.setattr("orchestrator.projects.load_config", loads({"demo": MagicMock(name="other")}))
    listener, wake = MagicMock(), MagicMock()
    served = Projects({"demo": existing}, config_dir="cfg-dir", wake=wake)
    served.on_added(listener)

    assert await served.rescan() == []
    assert served.projects["demo"] is existing
    listener.assert_not_called()
    wake.assert_not_called()


async def test_a_listener_that_raises_is_logged_and_the_next_still_runs(monkeypatch, caplog):
    new = MagicMock(name="new")
    monkeypatch.setattr("orchestrator.projects.load_config", loads({"demo": new}))
    second, wake = MagicMock(), MagicMock()
    served = Projects({}, config_dir="cfg-dir", wake=wake)
    served.on_added(MagicMock(side_effect=RuntimeError("boom")))
    served.on_added(second)

    with caplog.at_level(logging.INFO, logger="orchestrator.projects"):
        assert await served.rescan() == ["demo"]
    assert "on_project_added hook failed for demo" in caplog.text
    second.assert_called_once_with("demo", new)
    assert served.projects["demo"] is new
    assert "Rescan added projects: ['demo']" in [r.getMessage() for r in caplog.records]
    wake.assert_called_once_with()


async def test_a_config_that_does_not_load_adds_nothing_and_warns(monkeypatch, caplog):
    monkeypatch.setattr("orchestrator.projects.load_config", fails_with(ConfigError("bad yaml")))
    wake = MagicMock()
    served = Projects({}, config_dir="cfg-dir", wake=wake)

    with caplog.at_level(logging.WARNING, logger="orchestrator.projects"):
        assert await served.rescan() == []
    assert served.projects == {}
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.WARNING, "Rescan: load_config failed: bad yaml")]
    wake.assert_not_called()


async def test_an_unexpected_error_adds_nothing_and_is_logged(monkeypatch, caplog):
    monkeypatch.setattr("orchestrator.projects.load_config", fails_with(PermissionError("denied")))
    wake = MagicMock()
    served = Projects({}, config_dir="cfg-dir", wake=wake)

    with caplog.at_level(logging.WARNING, logger="orchestrator.projects"):
        assert await served.rescan() == []
    assert served.projects == {}
    assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
        (logging.ERROR, "Rescan: unexpected error reading cfg-dir")]
    wake.assert_not_called()


async def test_without_a_config_dir_rescan_reads_nothing(monkeypatch):
    # A mock, not a raising fake: the rescan swallows every exception, so only the call record can fail this.
    load = MagicMock(return_value=(MagicMock(), {"demo": MagicMock()}))
    monkeypatch.setattr("orchestrator.projects.load_config", load)
    assert await Projects({}).rescan() == []
    load.assert_not_called()


async def test_the_warning_of_a_config_that_does_not_load_shows_no_password(monkeypatch, caplog):
    monkeypatch.setattr("orchestrator.projects.load_config",
                        fails_with(ConfigError("'https://u:s3cretPw9@gitlab.example.com' is wrong")))
    assert await Projects({}, config_dir="x").rescan() == []
    assert "'https://u:***@gitlab.example.com' is wrong" in caplog.text and "s3cretPw9" not in caplog.text


async def test_the_log_of_a_config_that_is_no_yaml_quotes_nothing_of_it(tmp_path, caplog):
    (tmp_path / "global.yaml").write_text("a: 1\nb: *s3cretPw9\n")
    assert await Projects({}, config_dir=str(tmp_path)).rescan() == []
    assert "Rescan: the config does not read as YAML (line 2, column 4)" in caplog.text
    assert "s3cretPw9" not in caplog.text
