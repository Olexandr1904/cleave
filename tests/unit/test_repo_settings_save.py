import asyncio
import logging
import os
from datetime import datetime, timezone

import pytest

import dashboard.repo_settings as rs
from config.config_loader import load_config
from dashboard.repo_settings import write_atomic
from tests.unit.repo_settings_fixture import make_config, repo_yaml
from tests.unit.test_repo_settings_preview import _client, _body, URL
from tests.unit.test_repo_settings_read import _svc

def test_save_writes_loads_and_backs_up(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}]))
    assert r.status_code == 200 and r.json()["restart_needed"] is True
    _, projects = load_config(str(config_dir))
    repo = next(r for p in projects.values() for r in p.repos.values() if r.repo.id == "example-repo")
    assert repo.reviewer.quiet_minutes == 45
    backups = list((config_dir / ".backups" / "repo-settings").rglob("example-repo.yaml"))
    assert len(backups) == 1 and b"quiet_minutes: 30" in backups[0].read_bytes()

def test_second_save_with_stale_version_is_refused(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    stale = _body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 50}])
    assert client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}])).status_code == 200
    assert client.put(URL, json=stale).status_code == 409
    assert b"quiet_minutes: 45" in repo_yaml(config_dir).read_bytes()

def test_privileged_change_needs_confirmation_and_logs_a_warning(tmp_path, monkeypatch, caplog):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    change = [{"path": "reviewer.poster.review_command", "op": "set", "value": ["python3", "x.py", "{pr}"]}]
    assert client.put(URL, json=_body(client, change)).status_code == 409
    with caplog.at_level(logging.INFO):
        assert client.put(URL, json=_body(client, change, confirm_privileged=True)).status_code == 200
    line = next(r for r in caplog.records if "repo settings saved" in r.getMessage())
    assert line.levelno == logging.WARNING and "reviewer.poster.review_command" in line.getMessage()
    assert "x.py" not in line.getMessage()                          # paths only, never values

def test_refused_save_writes_nothing(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    before = repo_yaml(config_dir).read_bytes()
    r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": "x"}]))
    assert r.status_code == 422 and repo_yaml(config_dir).read_bytes() == before
    assert not (config_dir / ".backups" / "repo-settings").exists()

def test_enable_reviewer_with_new_doc_in_one_save(tmp_path, monkeypatch):
    client, svc, config_dir = _client(tmp_path, monkeypatch)
    order = []
    import dashboard.repo_settings as rs
    real = rs.write_atomic
    monkeypatch.setattr(rs, "write_atomic", lambda p, t, m: (order.append(p.name), real(p, t, m)))
    doc = "# Review\n\n## Prepare\n\nsteps\n\n## Re-check\n\nsteps\n"
    changes = [{"path": "reviewer.enabled", "op": "set", "value": True},
               {"path": "reviewer.process.doc", "op": "unset"},
               {"path": "reviewer.process.doc_file", "op": "set", "value": "new.review.md"}]
    r = client.put(URL, json=_body(client, changes, files={"review": doc}, confirm_privileged=True))
    assert r.status_code == 200, r.json()
    assert order == ["new.review.md", "example-repo.yaml"]

def test_companion_only_save_is_live_without_restart(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    # the example names no doc_file; make it name one first, then edit only that file
    doc = "# Review\n\n## Prepare\n\nsteps\n\n## Re-check\n\nsteps\n"
    changes = [{"path": "reviewer.enabled", "op": "set", "value": True},
               {"path": "reviewer.process.doc", "op": "unset"},
               {"path": "reviewer.process.doc_file", "op": "set", "value": "new.review.md"}]
    first = client.put(URL, json=_body(client, changes, files={"review": doc}))
    assert first.status_code == 200, first.json()
    assert first.json()["restart_needed"] is True and first.json()["live_now"] == []
    second = client.put(URL, json=_body(client, [], files={"review": doc + "more\n"}))
    assert second.status_code == 200, second.json()
    assert second.json()["restart_needed"] is False
    assert second.json()["live_now"] == []                          # the running config does not name it yet
    assert second.json()["version"] != first.json()["version"]      # the page's version covers the companions
    # a daemon started after the first save runs a config that names it
    from dashboard.repo_settings_api import build_repo_settings_routes
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from tests.unit.test_repo_settings_read import _svc
    _, projects = load_config(str(config_dir))
    restarted = TestClient(Starlette(routes=build_repo_settings_routes(_svc(config_dir, projects))))
    third = restarted.put(URL, json=_body(restarted, [], files={"review": doc + "again\n"}))
    assert third.status_code == 200, third.json()
    assert third.json()["restart_needed"] is False and third.json()["live_now"] == ["review"]
    assert (repo_yaml(config_dir).parent / "new.review.md").read_text() == doc + "again\n"


# --- beyond the brief's list: the rulings of the task ---

REVIEW = "projects/example-project/repos/example-repo.review.md"
YAML = "projects/example-project/repos/example-repo.yaml"


def test_the_response_names_the_backup_folder_and_it_holds_each_file_as_it_was(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    old_yaml, old_review = (config_dir / YAML).read_bytes(), (config_dir / REVIEW).read_bytes()
    r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}],
                                   files={"review": "## Prepare\n\nnew\n"}))
    assert r.status_code == 200, r.json()
    backup = config_dir / r.json()["backup"]
    assert r.json()["backup"].startswith(".backups/repo-settings/") and backup.is_dir()
    assert (backup / YAML).read_bytes() == old_yaml and (backup / REVIEW).read_bytes() == old_review
    assert r.json()["version"] == client.get(URL).json()["version"]


def test_nothing_existing_to_change_means_no_backup(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    r = client.put(URL, json=_body(client, [], files={"environment": "# Environment\n"}))
    assert r.status_code == 200, r.json()
    assert r.json() == {"version": client.get(URL).json()["version"], "restart_needed": False, "live_now": [],
                        "backup": ""}
    assert (config_dir / YAML).with_name("example-repo.environment.md").read_text() == "# Environment\n"
    assert not (config_dir / ".backups").exists()


def test_two_saves_in_one_second_keep_both_backups(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 18, 12, 0, 0, tzinfo=timezone.utc)

    monkeypatch.setattr(rs, "datetime", Frozen)
    for minutes in (45, 50):
        r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": minutes}]))
        assert r.status_code == 200, r.json()
    first = config_dir / ".backups/repo-settings/20261218T120000Z" / YAML
    second = config_dir / ".backups/repo-settings/20261218T120000Z-2" / YAML
    assert b"quiet_minutes: 30" in first.read_bytes() and b"quiet_minutes: 45" in second.read_bytes()
    assert r.json()["backup"] == ".backups/repo-settings/20261218T120000Z-2"


def test_a_file_changed_during_the_check_is_a_409_and_nothing_is_written(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = config_dir / YAML

    async def edit_by_hand_meanwhile(staging, env_path, *, repo_root):
        path.write_text(path.read_text() + "# edited by hand\n")
        return {"success": True}

    body = _body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}])
    monkeypatch.setattr(rs, "check_config", edit_by_hand_meanwhile)
    r = client.put(URL, json=body)
    assert r.status_code == 409 and r.json() == {"error": "the file changed since this page loaded", "stale": True}
    assert path.read_text().endswith("# edited by hand\n") and b"quiet_minutes: 30" in path.read_bytes()
    assert not (config_dir / ".backups").exists()


def test_a_save_stopped_part_way_names_the_backup_and_logs_a_warning(tmp_path, monkeypatch, caplog):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    old_yaml = (config_dir / YAML).read_bytes()
    real = rs.write_atomic

    def fail_on_the_yaml(path, text, mode):
        if path.suffix == ".yaml":
            raise OSError(28, "No space left on device")
        real(path, text, mode)

    monkeypatch.setattr(rs, "write_atomic", fail_on_the_yaml)
    with caplog.at_level(logging.INFO, logger="dashboard.repo_settings"):
        r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}],
                                       files={"review": "## Prepare\n\nnew\n"}))
    assert r.status_code == 500 and r.json()["partial"] is True
    backup = r.json()["backup"]
    assert backup and backup in r.json()["error"] and "No space left on device" in r.json()["error"]
    [line] = [r for r in caplog.records if r.name == "dashboard.repo_settings"]
    assert line.levelno == logging.WARNING                                  # the changed paths, never a value
    assert line.getMessage() == ("repo settings save stopped part way: example-project/example-repo by testclient: "
                                 f"set reviewer.quiet_minutes; files review; written {REVIEW}; the files as they "
                                 f"were are in {backup}")
    assert (config_dir / YAML).read_bytes() == old_yaml                    # the old YAML, which still loads
    assert (config_dir / REVIEW).read_text() == "## Prepare\n\nnew\n"     # the companion went first
    assert (config_dir / backup / YAML).read_bytes() == old_yaml


def test_the_log_line_lists_the_change_set_at_info(tmp_path, monkeypatch, caplog):
    client, _, _ = _client(tmp_path, monkeypatch)
    changes = [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45},
               {"path": "reviewer.max_files_auto", "op": "set", "value": 50},
               {"path": "reviewer.poll_interval_seconds", "op": "unset"}]
    with caplog.at_level(logging.INFO, logger="dashboard.repo_settings"):
        r = client.put(URL, json=_body(client, changes, files={"review": "## Prepare\n\nnew\n"}))
    assert r.status_code == 200, r.json()
    [line] = [r for r in caplog.records if "repo settings saved" in r.getMessage()]
    assert line.name == "dashboard.repo_settings" and line.levelno == logging.INFO
    assert line.getMessage() == ("repo settings saved: example-project/example-repo by testclient: set "
                                 "reviewer.quiet_minutes, reviewer.max_files_auto; unset "
                                 "reviewer.poll_interval_seconds; files review")


def test_a_new_file_takes_the_yamls_mode_and_an_existing_one_keeps_its_own(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    os.chmod(config_dir / YAML, 0o640)
    os.chmod(config_dir / REVIEW, 0o600)
    r = client.put(URL, json=_body(client, [], files={"review": "## Prepare\n\nnew\n", "environment": "# Env\n"}))
    assert r.status_code == 200, r.json()
    assert (config_dir / REVIEW).stat().st_mode & 0o777 == 0o600
    assert (config_dir / YAML).with_name("example-repo.environment.md").stat().st_mode & 0o777 == 0o640


def test_write_atomic_creates_a_file_and_keeps_a_byte_order_mark(tmp_path):
    new = tmp_path / "new.md"
    write_atomic(new, "héllo\n", 0o640)
    assert new.read_bytes() == "héllo\n".encode("utf-8") and new.stat().st_mode & 0o777 == 0o640
    old = tmp_path / "old.md"
    old.write_bytes(b"\xef\xbb\xbfold\n")
    write_atomic(old, "new\n", 0o600)
    assert old.read_bytes() == b"\xef\xbb\xbfnew\n"
    write_atomic(old, "\ufeffagain\n", 0o600)
    assert old.read_bytes() == b"\xef\xbb\xbfagain\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["new.md", "old.md"]   # no temp file left


@pytest.mark.parametrize("body,status", [
    ({"changes": []}, 400),
    ({"version": "v", "changes": [], "confirm_privileged": "yes"}, 400),
])
def test_a_malformed_body_is_a_400(tmp_path, monkeypatch, body, status):
    client, _, _ = _client(tmp_path, monkeypatch)
    assert client.put(URL, json=body).status_code == status


def test_put_refuses_a_cross_site_request_and_an_unknown_repo(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    assert client.put(URL, content="{}", headers={"content-type": "text/plain"}).status_code == 403
    body = {"version": "v", "changes": []}
    assert client.put("/api/repo-settings/example-project/nope", json=body).status_code == 404


def test_an_unconfirmed_privileged_change_lists_it(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    before = (config_dir / YAML).read_bytes()
    change = [{"path": "reviewer.poster.review_command", "op": "set", "value": ["python3", "x.py", "{pr}"]}]
    r = client.put(URL, json=_body(client, change))
    assert r.status_code == 409 and r.json()["error"] == "confirm the privileged changes"
    assert [p["path"] for p in r.json()["privileged"]] == ["reviewer.poster.review_command"]
    assert (config_dir / YAML).read_bytes() == before


@pytest.mark.parametrize("old,new", [
    ("## Prepare\n\ntoken: abc\n", "## Prepare\n\ntoken: def\n"),    # inside a hidden value
    ("## Prepare\n\nsteps\n", "## Prepare\n\nsteps"),                 # only the final newline
])
def test_a_companion_change_the_diff_cannot_show_is_named(tmp_path, monkeypatch, old, new):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    (config_dir / REVIEW).write_text(old)
    r = client.post(URL + "/preview", json=_body(client, [], files={"review": new}))
    assert r.status_code == 200, r.json()
    assert r.json()["diff"] == f"{REVIEW}: changed (content hidden)\n"
    assert "abc" not in r.text and "def" not in r.text


# --- fix round 1 ---


def _saved_lines(caplog):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("repo settings saved")]


@pytest.mark.parametrize("method,url", [("put", URL), ("post", URL + "/preview")])
def test_a_control_character_in_a_path_is_a_400(tmp_path, monkeypatch, caplog, method, url):
    client, _, _ = _client(tmp_path, monkeypatch)
    forged = "x\nrepo settings saved: example-project/example-repo by 10.9.9.9: set git.clone_url"
    with caplog.at_level(logging.INFO, logger="dashboard.repo_settings"):
        r = getattr(client, method)(url, json=_body(client, [{"path": forged, "op": "unset"}]))
    assert r.status_code == 400 and _saved_lines(caplog) == []


def test_the_log_line_names_only_what_changed(tmp_path, monkeypatch, caplog):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    review = (config_dir / REVIEW).read_text()
    changes = [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45},
               {"path": "reviewer.base_branch", "op": "set", "value": "develop"},     # its value already
               {"path": "reviewer.max_files_auto", "op": "unset"}]
    with caplog.at_level(logging.INFO, logger="dashboard.repo_settings"):
        r = client.put(URL, json=_body(client, changes, files={"review": review, "address": "## Address\n"}))
    assert r.status_code == 200, r.json()
    assert _saved_lines(caplog) == ["repo settings saved: example-project/example-repo by testclient: set "
                                    "reviewer.quiet_minutes; unset reviewer.max_files_auto; files address"]


def test_a_key_the_log_cannot_print_is_escaped(tmp_path, monkeypatch, caplog):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = config_dir / YAML
    path.write_text(path.read_text() + '"a\\u200bb": 1\n')
    with caplog.at_level(logging.INFO, logger="dashboard.repo_settings"):
        r = client.put(URL, json=_body(client, [{"path": "a\u200bb", "op": "unset"}]))
    assert r.status_code == 200, r.json()
    assert _saved_lines(caplog) == ["repo settings saved: example-project/example-repo by testclient: unset "
                                    "a\\u200bb"]


def test_a_save_that_changes_nothing_says_so(tmp_path, monkeypatch, caplog):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    with caplog.at_level(logging.INFO, logger="dashboard.repo_settings"):
        r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 30}]))
    assert r.status_code == 200 and r.json()["backup"] == "" and r.json()["restart_needed"] is False
    assert _saved_lines(caplog) == ["repo settings saved: example-project/example-repo by testclient: "
                                    "no value changed"]


@pytest.mark.parametrize("first", ["enable", "gut"])
def test_a_save_waits_for_another_and_plans_on_its_result(tmp_path, monkeypatch, first):
    """`enable` turns the reviewer on with the example's review document, which has its sections; `gut` (the reviewer
    off, so no section check) writes that document without them. Whichever comes second plans on the first's result:
    the YAML or the document it loaded changed under it, so it is stale and refused, and the live config never names
    a document without its sections."""
    config_dir, projects = make_config(tmp_path, monkeypatch)
    svc = _svc(config_dir, projects)
    version = svc.read("example-project", "example-repo")["version"]
    bodies = {"enable": {"version": version, "changes": [
                  {"path": "reviewer.enabled", "op": "set", "value": True},
                  {"path": "reviewer.process.doc", "op": "unset"},
                  {"path": "reviewer.process.doc_file", "op": "set", "value": "example-repo.review.md"}]},
              "gut": {"version": version, "changes": [], "files": {"review": "# No sections\n"}}}
    second = "gut" if first == "enable" else "enable"
    real = rs.check_config

    async def run():
        entered, release = asyncio.Event(), asyncio.Event()

        async def held_check(staging, env_path, *, repo_root):
            if not entered.is_set():       # the first save's check waits until the second has started
                entered.set()
                await release.wait()
            return await real(staging, env_path, repo_root=repo_root)

        monkeypatch.setattr(rs, "check_config", held_check)
        one = asyncio.create_task(svc.save("example-project", "example-repo", bodies[first], "one"))
        await entered.wait()
        two = asyncio.create_task(svc.save("example-project", "example-repo", bodies[second], "two"))
        await asyncio.sleep(0.2)          # the second runs as far as it can meanwhile
        release.set()
        return await one, await two

    (status_one, _), (status_two, body_two) = asyncio.run(run())
    assert status_one == 200
    assert (status_two, body_two) == (409, {"error": "the file changed since this page loaded", "stale": True})
    if first == "enable":       # the YAML changed under the second
        assert "## Prepare" in (config_dir / REVIEW).read_text()
    else:                       # the document changed under the second
        assert b"enabled: false" in (config_dir / YAML).read_bytes()


# --- final fix wave ---

def test_a_companion_saved_from_another_tab_makes_this_tab_stale(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    loaded = client.get(URL).json()["version"]                     # both tabs load the same page
    tab_a = {"version": loaded, "changes": [], "files": {"review": "## Prepare\n\nfrom A\n"}}
    tab_b = {"version": loaded, "changes": [], "files": {"review": "## Prepare\n\nfrom B\n"}}
    first = client.put(URL, json=tab_a)
    assert first.status_code == 200 and first.json()["version"] != loaded
    assert first.json()["version"] == client.get(URL).json()["version"]
    for method, url in (("post", URL + "/preview"), ("put", URL)):
        r = getattr(client, method)(url, json=tab_b)
        assert (r.status_code, r.json()) == (409, {"error": "the file changed since this page loaded", "stale": True})
    assert (config_dir / REVIEW).read_text() == "## Prepare\n\nfrom A\n"


@pytest.mark.parametrize("companion", ["example-repo.review.md", "example-repo.environment.md"])
def test_a_companion_changed_during_the_check_is_a_409(tmp_path, monkeypatch, companion):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    file = (config_dir / YAML).with_name(companion)

    async def edit_by_hand_meanwhile(staging, env_path, *, repo_root):
        file.write_text("# edited by hand\n")                       # an edit, or a file that appears
        return {"success": True}

    body = _body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}])
    monkeypatch.setattr(rs, "check_config", edit_by_hand_meanwhile)
    r = client.put(URL, json=body)
    assert r.status_code == 409 and r.json() == {"error": "the file changed since this page loaded", "stale": True}
    assert b"quiet_minutes: 30" in (config_dir / YAML).read_bytes() and not (config_dir / ".backups").exists()


def test_a_crlf_companion_keeps_its_line_ends(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    review = config_dir / REVIEW
    review.write_bytes(b"# Review\r\n\r\n## Prepare\r\n\r\nsteps\r\n")
    shown = client.get(URL).json()["companions"]["review"]["text"]
    edited = shown.replace("steps", "new steps")
    preview = client.post(URL + "/preview", json=_body(client, [], files={"review": edited}))
    assert preview.status_code == 200, preview.json()
    changed = [line for line in preview.json()["diff"].splitlines() if line[:1] in "+-" and line[:3] not in "+++---"]
    assert changed == ["-steps", "+new steps"] and "\r" not in preview.json()["diff"]
    assert client.put(URL, json=_body(client, [], files={"review": edited})).status_code == 200
    assert review.read_bytes() == b"# Review\r\n\r\n## Prepare\r\n\r\nnew steps\r\n"


def test_a_companion_that_is_not_utf8_is_never_written(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    review = config_dir / REVIEW
    review.write_bytes(b"## Prepare\n\ncaf\xe9\n")
    r = client.put(URL, json=_body(client, [], files={"review": "## Prepare\n\ncafe\n"}))
    assert r.status_code == 422 and r.json()["problems"] == [
        {"path": "reviewer.process.doc_file", "message": "example-repo.review.md: not UTF-8 text"}]
    assert review.read_bytes() == b"## Prepare\n\ncaf\xe9\n"


# --- second review, fix round 3 ---

def test_a_url_whose_user_holds_an_at_sign_is_shown_hidden_and_never_saved_back(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = config_dir / YAML
    path.write_text(path.read_text().replace("https://${GITHUB_TOKEN}@",
                                             "https://me@corp.com:s3cretPw9@", 1))
    before = path.read_bytes()
    got = client.get(URL)
    shown = got.json()["values"]["git.clone_url"]
    assert shown == "https://me@corp.com:***@github.com/your-org/your-repo.git" and "s3cretPw9" not in got.text
    edited = shown.replace("your-repo.git", "other-repo.git")              # only the path edited
    r = client.put(URL, json=_body(client, [{"path": "git.clone_url", "op": "set", "value": edited}],
                                   confirm_privileged=True))
    assert r.status_code == 422 and r.json()["problems"] == [
        {"path": "git.clone_url", "message": "a hidden value cannot be saved; type the real value or a ${VAR} reference"}]
    assert path.read_bytes() == before


# --- CodeRabbit fix wave ---

@pytest.mark.parametrize("appears", ["a file", "a dangling link"])
def test_a_newly_named_companion_that_appears_during_the_check_is_never_replaced(tmp_path, monkeypatch, appears):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    new = (config_dir / YAML).with_name("new.review.md")
    before = (config_dir / YAML).read_bytes()

    async def create_by_hand_meanwhile(staging, env_path, *, repo_root):
        if appears == "a file":
            new.write_text("# by hand\n")
        else:
            new.symlink_to("nowhere.md")
        return {"success": True}

    changes = [{"path": "reviewer.process.doc_file", "op": "set", "value": "new.review.md"}]
    body = _body(client, changes, files={"review": "## Prepare\n\nfrom the page\n"})
    monkeypatch.setattr(rs, "check_config", create_by_hand_meanwhile)
    r = client.put(URL, json=body)
    assert r.status_code == 409 and r.json() == {"error": "the file changed since this page loaded", "stale": True}
    assert new.is_symlink() if appears != "a file" else new.read_text() == "# by hand\n"
    assert (config_dir / YAML).read_bytes() == before and not (config_dir / ".backups").exists()


def test_a_yaml_edited_at_its_unended_end_is_refused_when_another_value_would_change(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = config_dir / YAML
    path.write_text("repo:\n  id: example-repo\npr_description_template: |\n  A template")      # no final newline
    before = path.read_bytes()
    r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}]))
    assert r.status_code == 409 and r.json()["error"].startswith("edit this key in the file by hand: ")
    assert path.read_bytes() == before


# --- the second review ---

FAKE = "FAKEfake0123456789"
GHP = "gh" + "p_" + FAKE              # built from pieces: no secret scanner reads one in this file


def test_a_mask_is_never_written_to_disk(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace('helper_scripts: ["tools/review/*.py"]', f'helper_scripts: ["{GHP}", a.py]')
                    .replace('threads_command: ["python3"', f'threads_command: ["PRIVATE-TOKEN: {FAKE}", "python3"'))
    page = client.get(URL).json()["values"]
    before = path.read_bytes()
    for field, new in (("reviewer.process.helper_scripts", "b.py"), ("reviewer.readiness.threads_command", "more")):
        assert "«hidden»" in page[field][0]
        r = client.put(URL, json=_body(client, [{"path": field, "op": "set", "value": [*page[field], new]}],
                                       confirm_privileged=True))
        assert r.status_code == 422 and [p["path"] for p in r.json()["problems"]] == [field]
        assert path.read_bytes() == before
    r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}]))
    assert r.status_code == 200 and GHP in path.read_text() and f"PRIVATE-TOKEN: {FAKE}" in path.read_text()
    assert "«hidden»" not in path.read_text()


def test_the_log_never_names_a_key_that_is_a_token(tmp_path, monkeypatch, caplog):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text() + f"{GHP}: 1\n")
    with caplog.at_level(logging.INFO):
        r = client.put(URL, json=_body(client, [{"path": GHP, "op": "unset"}]))
    assert r.status_code == 200 and "unset «hidden»" in caplog.text and FAKE not in caplog.text + r.text


def _quiet(client, minutes):
    r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": minutes}]))
    assert r.status_code == 200, r.json()
    return r.json()["backup"]


def test_backup_directories_are_the_owners_only(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    repo_yaml(config_dir).chmod(0o640)
    old_mask = os.umask(0o022)
    try:
        folder = config_dir / _quiet(client, 45)
    finally:
        os.umask(old_mask)
    dirs = [config_dir / ".backups", config_dir / ".backups" / "repo-settings", folder,
            *(p for p in folder.rglob("*") if p.is_dir())]
    assert [oct(d.stat().st_mode & 0o777) for d in dirs] == [oct(0o700)] * len(dirs)
    [copy] = folder.rglob("example-repo.yaml")
    assert copy.stat().st_mode & 0o777 == 0o640


def test_an_earlier_backup_directory_becomes_the_owners_only(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    ours = config_dir / ".backups" / "repo-settings"
    ours.mkdir(parents=True)
    ours.chmod(0o755)
    _quiet(client, 45)
    assert ours.stat().st_mode & 0o777 == 0o700


def test_the_newest_50_backups_are_kept(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    ours = config_dir / ".backups" / "repo-settings"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x")
    stamps = [f"20240101T0000{n:02d}Z" for n in range(50)] + ["20240101T000003Z-2", "20240101T000003Z-10"]
    for name in (*stamps, "by-hand", "20240101", "20240101T000000Z.old"):
        (ours / name / "sub").mkdir(parents=True)
    (ours / "20230101T000000Z").symlink_to(outside)                 # a link with a stamp's name
    (ours / "20230101T000001Z").write_text("a file")
    made = os.path.basename(_quiet(client, 45))
    left = {p.name for p in ours.iterdir()}
    assert left == {made, *stamps[3:], "by-hand", "20240101", "20240101T000000Z.old", "20230101T000000Z",
                    "20230101T000001Z"}                                          # 50 of ours, and what is not
    assert (outside / "keep").exists()


def test_the_saves_of_one_second_are_pruned_in_their_order(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    ours = config_dir / ".backups" / "repo-settings"
    for name in ("20240101T000000Z", *(f"20240101T000000Z-{n}" for n in range(2, 53))):
        (ours / name).mkdir(parents=True)
    made = os.path.basename(_quiet(client, 45))
    assert {p.name for p in ours.iterdir()} == {made, *(f"20240101T000000Z-{n}" for n in range(4, 53))}


def test_nothing_is_pruned_through_a_linked_backup_directory(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    for n in range(60):
        (elsewhere / f"20240101T0000{n:02d}Z").mkdir(parents=True)
    (config_dir / ".backups").mkdir()
    (config_dir / ".backups" / "repo-settings").symlink_to(elsewhere)
    _quiet(client, 45)
    assert len(list(elsewhere.iterdir())) == 61


def test_a_failed_prune_is_logged_and_the_save_stands(tmp_path, monkeypatch, caplog):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    ours = config_dir / ".backups" / "repo-settings"
    for n in range(55):
        (ours / f"20240101T0000{n:02d}Z").mkdir(parents=True)
    real = rs.shutil.rmtree

    def refuse(path, *args, **kw):
        if "repo-settings" in str(path):
            raise OSError(13, "Permission denied")
        return real(path, *args, **kw)

    monkeypatch.setattr(rs.shutil, "rmtree", refuse)
    _quiet(client, 45)
    assert "old backups" in caplog.text and "quiet_minutes: 45" in repo_yaml(config_dir).read_text()


def test_a_refused_save_prunes_nothing(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    ours = config_dir / ".backups" / "repo-settings"
    for n in range(60):
        (ours / f"20240101T0000{n:02d}Z").mkdir(parents=True)
    r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": "x"}]))
    assert r.status_code == 422 and len(list(ours.iterdir())) == 60


def test_a_write_is_synced_before_and_after_the_replace(tmp_path, monkeypatch):
    import stat
    steps, fsync, replace = [], os.fsync, os.replace
    monkeypatch.setattr(rs.os, "fsync", lambda fd: (steps.append(
        "dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else f"file of {os.fstat(fd).st_size}"), fsync(fd)))
    monkeypatch.setattr(rs.os, "replace", lambda a, b: (steps.append("replace"), replace(a, b)))
    write_atomic(tmp_path / "x.yaml", "a: 1\n", 0o600)
    assert steps == ["file of 5", "replace", "dir"]


# --- the wave's review ---

@pytest.mark.parametrize("seam", ["_section_problems", "_diff"])
def test_a_companion_made_by_hand_while_the_plan_is_made_is_never_replaced(tmp_path, monkeypatch, seam):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    new = (config_dir / YAML).with_name("new.review.md")
    body = _body(client, [{"path": "reviewer.process.doc_file", "op": "set", "value": "new.review.md"}],
                 files={"review": "## Prepare\n\nfrom the page\n"})
    original = getattr(rs, seam)

    def create_by_hand_meanwhile(*args):
        new.write_text("# by hand\n")
        return original(*args)

    monkeypatch.setattr(rs, seam, create_by_hand_meanwhile)
    r = client.put(URL, json=body)
    assert r.status_code == 409 and r.json()["stale"] is True and new.read_text() == "# by hand\n"


def test_a_hidden_item_after_a_secret_option_is_never_written_to_disk(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace('threads_command: ["python3"', 'threads_command: ["--token", "abc", "python3"'))
    shown = client.get(URL).json()["values"]["reviewer.readiness.threads_command"]
    assert shown[:3] == ["--token", "«hidden»", "python3"]
    before = path.read_bytes()
    r = client.put(URL, json=_body(client, [{"path": "reviewer.readiness.threads_command", "op": "set",
                                             "value": [*shown, "more"]}], confirm_privileged=True))
    assert r.status_code == 422 and path.read_bytes() == before
    r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}]))
    assert r.status_code == 200 and '["--token", "abc", "python3"' in path.read_text()


def test_the_running_commands_secret_is_hidden_after_the_file_drops_it(tmp_path, monkeypatch):
    client, svc, _ = _client(tmp_path, monkeypatch)
    repo_cfg = svc.projects()["example-project"].repos["example-repo"]
    repo_cfg.skill_flow.gates = {"test": ["y.py", "--password", "def"]}
    page = client.get(URL).json()
    assert page["effective"]["skill_flow.gates"] == "test:\n- y.py\n- --password\n- «hidden»\n"
