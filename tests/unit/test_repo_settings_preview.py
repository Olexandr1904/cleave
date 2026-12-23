import asyncio
import threading

import yaml

import pytest
from tests.unit.repo_settings_fixture import make_config, repo_yaml
from tests.unit.test_repo_settings_read import _link_project, _svc
from starlette.applications import Starlette
from starlette.testclient import TestClient
from config.config_loader import load_config
from dashboard.repo_settings import _catalogue_path, parse_body
from dashboard.repo_settings_api import build_repo_settings_routes

URL = "/api/repo-settings/example-project/example-repo"

def _client(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    svc = _svc(config_dir, projects)
    return TestClient(Starlette(routes=build_repo_settings_routes(svc))), svc, config_dir

def _body(client, changes, files=None, **kw):
    version = client.get(URL).json()["version"]
    return {"version": version, "changes": changes, "files": files or {}, "confirm_privileged": False, **kw}

def test_preview_diff_and_nothing_written(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    before = repo_yaml(config_dir).read_bytes()
    r = client.post(URL + "/preview", json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}]))
    assert r.status_code == 200 and "+  quiet_minutes: 45" in r.json()["diff"]
    assert repo_yaml(config_dir).read_bytes() == before
    assert not (config_dir / ".settings-staging").exists()

def test_bad_value_is_a_problem_at_its_path(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    r = client.post(URL + "/preview", json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": "x"}]))
    assert r.status_code == 422 and r.json()["problems"][0]["path"] == "reviewer.quiet_minutes"

def test_loader_refusal_comes_back_as_a_problem(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    changes = [{"path": "reviewer.enabled", "op": "set", "value": True},
               {"path": "reviewer.readiness.status_command", "op": "set", "value": []},
               {"path": "reviewer.readiness.kind", "op": "set", "value": "command"}]
    r = client.post(URL + "/preview", json=_body(client, changes))
    assert r.status_code == 422 and r.json()["problems"]

def test_review_doc_without_its_prepare_section_is_refused(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    # enable the reviewer with a doc_file whose text has no "Prepare" section
    changes = [{"path": "reviewer.enabled", "op": "set", "value": True},
               {"path": "reviewer.process.doc", "op": "unset"},
               {"path": "reviewer.process.doc_file", "op": "set", "value": "example-repo.review.md"}]
    r = client.post(URL + "/preview", json=_body(client, changes, files={"review": "# Other\n"}))
    assert r.status_code == 422 and any("Prepare" in p["message"] for p in r.json()["problems"])

def test_review_doc_with_a_fill_mark_is_refused(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    r = client.post(URL + "/preview", json=_body(client, [], files={"review": "## Prepare\n\n<<FILL: x>>\n"}))
    assert r.status_code == 422 and any("<<FILL:" in p["message"] for p in r.json()["problems"])

def test_companion_name_must_be_beside_the_yaml(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    r = client.post(URL + "/preview", json=_body(client, [{"path": "reviewer.process.doc_file", "op": "set", "value": "../x.md"}]))
    assert r.status_code == 422

def test_privileged_changes_are_listed(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    r = client.post(URL + "/preview", json=_body(client, [{"path": "reviewer.poster.review_command", "op": "set",
                                                            "value": ["python3", "x.py", "{pr}"]}]))
    assert [p["path"] for p in r.json()["privileged"]] == ["reviewer.poster.review_command"]

def test_stale_version_409_and_cross_site_403(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    r = client.post(URL + "/preview", json={"version": "0", "changes": [], "files": {}})
    assert (r.status_code, r.json()) == (409, {"error": "the file changed since this page loaded", "stale": True})
    assert client.post(URL + "/preview", content="{}", headers={"content-type": "text/plain"}).status_code == 403

def test_unknown_path_may_only_be_unset(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    r = client.post(URL + "/preview", json=_body(client, [{"path": "no.such", "op": "set", "value": 1}]))
    assert r.status_code == 422

def test_settings_staging_is_its_own_dir():
    from orchestrator.setup.write import _NOT_COPIED
    assert ".settings-staging" in _NOT_COPIED and ".setup-staging" in _NOT_COPIED


# --- beyond the brief's list: the rulings of the task ---

def _plan(svc, changes, files=None):
    version = svc.read("example-project", "example-repo")["version"]
    version, changes, files, _ = parse_body({"version": version, "changes": changes, "files": files or {}})
    return asyncio.run(svc.plan("example-project", "example-repo", version, changes, files))


def test_a_loader_problem_is_mapped_to_its_path_and_names_the_live_file(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    changes = [{"path": "reviewer.enabled", "op": "set", "value": True},
               {"path": "reviewer.readiness.status_command", "op": "set", "value": []}]
    r = client.post(URL + "/preview", json=_body(client, changes))
    problem = r.json()["problems"][0]
    assert r.status_code == 422 and problem["path"] == "reviewer.readiness.status_command"
    assert "is required" in problem["message"] and ".settings-staging" not in r.text
    assert "(file: projects/example-project/repos/example-repo.yaml)" in problem["message"]
    assert str(config_dir) not in problem["message"]
    assert "+  enabled: true" in r.json()["diff"]


@pytest.mark.parametrize("broken", ["project", "sibling"])
def test_a_problem_in_another_file_is_not_mapped_to_this_repos_field(tmp_path, monkeypatch, broken):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    repos = repo_yaml(config_dir).parent
    if broken == "project":     # git.cleave_attribution is a field of the repo's catalogue too
        project = repos.parent / "project.yaml"
        project.write_text(project.read_text() + 'git:\n  cleave_attribution: "yes"\n')
        other = "projects/example-project/project.yaml"
    else:                       # the field the repo's own refusal names, raised for another repo's YAML
        text = repo_yaml(config_dir).read_text()
        text = (text.replace('  id: "example-repo"', '  id: "other-repo"', 1)
                .replace("reviewer:\n  enabled: false", "reviewer:\n  enabled: true", 1)
                .replace('status_command: ["python3", "tools/threads/threads.py", "--repo", "{repo}", "status"]',
                         "status_command: []", 1))
        (repos / "other-repo.yaml").write_text(text)
        other = "projects/example-project/repos/other-repo.yaml"
    r = client.post(URL + "/preview", json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set",
                                                           "value": 45}]))
    assert r.status_code == 422, r.json()
    [problem] = r.json()["problems"]
    assert problem["path"] is None and f"(file: {other})" in problem["message"]
    assert str(config_dir) not in problem["message"]


@pytest.mark.parametrize("path,value", [
    ("git.clone_url", "https://***@github.com/your-org/your-repo.git"),
    ("git.clone_url", "https://u:***@github.com/your-org/your-repo.git"),
    ("skill_flow.build_env", ["JAVA_HOME", "«hidden»"]),
    ("skill_flow.base_rules", "- token: «hidden»\n"),
])
def test_a_value_shown_hidden_cannot_be_sent_back(tmp_path, monkeypatch, path, value):
    client, _, _ = _client(tmp_path, monkeypatch)
    r = client.post(URL + "/preview", json=_body(client, [{"path": path, "op": "set", "value": value}]))
    assert r.status_code == 422
    assert r.json()["problems"] == [{"path": path, "message": "a hidden value cannot be saved; type the real "
                                                              "value or a ${VAR} reference"}]


def test_the_diff_and_the_privileged_list_hide_literal_secrets(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace("https://${GITHUB_TOKEN}@", "https://u:secretpw@", 1)
                    + 'jira:\n  token: abc123\n  x.token: def456\n  "api key": ghi789\n')
    changes = [{"path": "git.clone_url", "op": "set",
                "value": "https://${GITHUB_TOKEN}@github.com/your-org/your-repo.git"},
               {"path": "jira", "op": "unset"}]
    r = client.post(URL + "/preview", json=_body(client, changes, confirm_privileged=True))
    assert r.status_code == 200, r.json()
    assert not any(secret in r.text for secret in ("secretpw", "abc123", "def456", "ghi789"))
    diff = r.json()["diff"]
    assert '-  clone_url: "https://u:***@github.com/your-org/your-repo.git"' in diff
    assert "-  token: «hidden»" in diff and "-  x.token: «hidden»" in diff and '-  "api key": «hidden»' in diff
    assert r.json()["privileged"] == [{"path": "git.clone_url",
                                       "old": "https://u:***@github.com/your-org/your-repo.git",
                                       "new": "https://${GITHUB_TOKEN}@github.com/your-org/your-repo.git"}]


def test_a_secret_on_a_context_line_of_the_diff_is_hidden(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text()
                    .replace('    token: "${GITHUB_TOKEN}"\n',
                             '    token: "${GITHUB_TOKEN}"\n    #  token: ghp_commented\n', 1)
                    .replace('jira_repo_label: "example-repo"\n',
                             'jira_repo_label: "example-repo"\njira: {token: abc123}\n"x:token": def456\n'
                             "other: {github: {owner: o, token: ghp_x1}}\n", 1))
    changes = [{"path": "vcs.github.default_branch", "op": "set", "value": "develop"},
               {"path": "jira_repo_label", "op": "set", "value": "x"}]
    r = client.post(URL + "/preview", json=_body(client, changes))
    assert not any(secret in r.text for secret in ("ghp_commented", "abc123", "def456", "ghp_x1"))
    diff = r.json()["diff"]
    for context in ("     #  token: «hidden»\n", " jira: «hidden»\n", ' "x:token": «hidden»\n', " other: «hidden»\n"):
        assert context in diff


def test_a_change_the_editor_cannot_make_is_a_409(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text() + 'jira_repo_label: "again"\n')
    r = client.post(URL + "/preview", json=_body(client, [{"path": "jira_repo_label", "op": "set", "value": "x"}]))
    assert r.status_code == 409 and r.json()["error"].startswith("edit this key in the file by hand: ")


@pytest.mark.parametrize("body", [
    {"changes": []},
    {"version": "v", "changes": {}},
    {"version": "v", "changes": [{"path": "reviewer.enabled", "op": "delete"}]},
    {"version": "v", "changes": [{"path": "reviewer.enabled", "op": "set"}]},
    {"version": "v", "changes": [{"path": "reviewer..enabled", "op": "unset"}]},
    {"version": "v", "changes": [], "files": {"other": "x"}},
    {"version": "v", "changes": [], "files": {"review": 1}},
    {"version": "v", "changes": [], "confirm_privileged": "yes"},
])
def test_a_malformed_body_is_a_400(tmp_path, monkeypatch, body):
    client, _, _ = _client(tmp_path, monkeypatch)
    assert client.post(URL + "/preview", json=body).status_code == 400


def test_an_unknown_repo_is_a_404(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    body = {"version": "v", "changes": []}
    assert client.post("/api/repo-settings/example-project/nope/preview", json=body).status_code == 404


def test_plan_writes_companions_first_and_only_what_changes(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    svc = _svc(config_dir, projects)
    repos = repo_yaml(config_dir).parent
    before = repo_yaml(config_dir).read_bytes()
    address = (repos / "example-repo.address.md").read_text()
    plan = _plan(svc, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}],
                 files={"review": "## Prepare\n\nnew\n", "address": address})
    assert plan.problems == [] and plan.version_ok and plan.yaml_changed
    assert list(plan.writes) == [repos / "example-repo.review.md", repo_yaml(config_dir)]   # the address is unchanged
    assert plan.writes[repos / "example-repo.review.md"] == "## Prepare\n\nnew\n"
    assert plan.companions_live == []                    # the running config names no doc_file
    assert "+new" in plan.diff and repo_yaml(config_dir).read_bytes() == before


def test_a_companion_the_running_config_names_is_live(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace("  process:\n", "  process:\n    doc_file: example-repo.review.md\n", 1))
    _, projects = load_config(str(config_dir))
    plan = _plan(_svc(config_dir, projects), [], files={"review": "## Prepare\n\nnew\n"})
    assert plan.problems == [] and not plan.yaml_changed
    assert list(plan.writes) == [path.parent / "example-repo.review.md"] and plan.companions_live == ["review"]


def test_staging_is_fresh_holds_the_candidate_and_leaves_out_the_other_dirs(tmp_path, monkeypatch):
    import dashboard.repo_settings as rs
    config_dir, projects = make_config(tmp_path, monkeypatch)
    for name in (".backups", ".setup-staging", ".settings-staging"):
        (config_dir / name).mkdir()
        (config_dir / name / "leftover").write_text("x")
    seen = {}

    async def fake_check(staging, env_path, *, repo_root):
        relative = repo_yaml(config_dir).relative_to(config_dir)
        seen["yaml"] = (staging / relative).read_text()
        seen["review"] = (staging / relative).with_name("example-repo.review.md").read_text()
        seen["dirs"] = sorted(p.name for p in staging.iterdir())
        seen["env"] = env_path
        return {"success": True}

    monkeypatch.setattr(rs, "check_config", fake_check)
    plan = _plan(_svc(config_dir, projects), [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}],
                 files={"review": "## Prepare\n"})
    assert plan.problems == []
    assert "  quiet_minutes: 45\n" in seen["yaml"] and seen["review"] == "## Prepare\n"
    assert seen["dirs"] == ["global.yaml", "projects"] and seen["env"] == config_dir.parent / ".env"
    assert not (config_dir / ".settings-staging").exists()


def test_a_companion_behind_a_link_is_neither_read_nor_written(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    review = repo_yaml(config_dir).with_name("example-repo.review.md")
    outside = tmp_path / "outside.md"
    outside.write_text("## Prepare\n\nsecret notes\n")
    review.unlink()
    review.symlink_to(outside)
    svc = _svc(config_dir, projects)
    shown = svc.read("example-project", "example-repo")["companions"]["review"]
    assert shown["exists"] is False and shown["text"] == "" and shown["refused"]
    plan = _plan(svc, [], files={"review": "## Prepare\n\nnew\n"})
    assert [p["path"] for p in plan.problems] == ["reviewer.process.doc_file"] and plan.writes == {}
    assert outside.read_text() == "## Prepare\n\nsecret notes\n"


def test_a_name_the_loader_accepts_but_the_page_refuses_is_never_written(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    plan = _plan(_svc(config_dir, projects), [{"path": "reviewer.process.doc_file", "op": "set", "value": "sub/x.md"}],
                 files={"review": "## Prepare\n"})
    assert [p["path"] for p in plan.problems] == ["reviewer.process.doc_file"] and plan.writes == {}
    assert not (repo_yaml(config_dir).parent / "sub").exists()


def test_a_byte_order_mark_survives(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    plan = _plan(_svc(config_dir, projects), [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}])
    assert plan.problems == [] and plan.writes[path].startswith("\ufeff# Example repo configuration")


# --- final fix wave ---

_REVIEWS_REFUSAL = [{"path": "reviewer.enabled", "op": "set", "value": True},
                    {"path": "reviewer.readiness.kind", "op": "set", "value": "command"},
                    {"path": "reviewer.readiness.status_command", "op": "set", "value": []}]


@pytest.mark.parametrize("inside", [True, False])
def test_a_linked_project_dir_is_checked_as_the_loader_reads_it(tmp_path, monkeypatch, inside):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    target = (config_dir / "orgs" if inside else tmp_path / "elsewhere") / "example-project"
    projects = _link_project(config_dir, target)
    client = TestClient(Starlette(routes=build_repo_settings_routes(_svc(config_dir, projects))))
    live = target / "repos" / "example-repo.yaml"
    before = live.read_bytes()
    for method, url in (("post", URL + "/preview"), ("put", URL)):
        r = getattr(client, method)(url, json=_body(client, _REVIEWS_REFUSAL, confirm_privileged=True))
        assert r.status_code == 422, (method, r.json())
        assert [p["path"] for p in r.json()["problems"]] == ["reviewer.readiness.status_command"]
    assert live.read_bytes() == before
    r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}]))
    assert r.status_code == 200, r.json()
    assert b"quiet_minutes: 45" in live.read_bytes() and (config_dir / "projects" / "example-project").is_symlink()


def test_a_repo_yaml_that_is_a_link_is_neither_previewed_nor_written(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    client = TestClient(Starlette(routes=build_repo_settings_routes(_svc(config_dir, projects))))
    body = _body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}])
    path = repo_yaml(config_dir)
    target = config_dir / "shared" / "example-repo.yaml"
    target.parent.mkdir()
    path.rename(target)
    path.symlink_to(target)
    before = target.read_bytes()
    for method, url in (("post", URL + "/preview"), ("put", URL)):
        r = getattr(client, method)(url, json=body)
        assert r.status_code == 409 and "is a symbolic link: edit it by hand" in r.json()["error"], r.json()
    assert path.is_symlink() and target.read_bytes() == before


def test_an_unset_of_a_key_the_file_lacks_is_a_problem(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace("  quiet_minutes: 30\n", "", 1) + "reviewer.quiet_minutes: 5\n")
    before = path.read_bytes()
    for missing in ("reviewer.quiet_minutes", "no.such.key", "True"):
        r = client.put(URL, json=_body(client, [{"path": missing, "op": "unset"}]))
        assert r.status_code == 422 and r.json()["problems"] == [
            {"path": missing, "message": f"{missing} is not in the file: there is nothing to remove"}]
    assert path.read_bytes() == before


def test_a_renamed_companion_never_replaces_an_existing_file(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    repos = repo_yaml(config_dir).parent
    (repos / "example-repo.review.md").unlink()                  # the page offers Create from template
    shared = repos / "shared.review.md"
    shared.write_text("## Prepare\n\nshared steps\n")
    changes = [{"path": "reviewer.process.doc_file", "op": "set", "value": "shared.review.md"}]
    r = client.put(URL, json=_body(client, changes, files={"review": "## Prepare\n\nnew\n"}))
    assert r.status_code == 422 and r.json()["problems"] == [
        {"path": "reviewer.process.doc_file",
         "message": "shared.review.md already exists: the text shown for example-repo.review.md would replace it. "
                    "Save the new name first, then edit the file it names"}]
    assert shared.read_text() == "## Prepare\n\nshared steps\n"
    # the name alone, or the text alone, is no rename over a file
    assert client.post(URL + "/preview", json=_body(client, changes)).status_code == 200
    assert client.post(URL + "/preview", json=_body(client, [], files={"review": "## Prepare\n"})).status_code == 200


@pytest.mark.parametrize("field,path", [
    ("reviewer.process.prepare_steps.0", "reviewer.process.prepare_steps"),
    ("skill_flow.base_rules[0]", "skill_flow.base_rules"),
    ("skill_flow.gates.test", "skill_flow.gates"),
    ("reviewer.readiness.status_command", "reviewer.readiness.status_command"),
    ("repos.example-repo.reviewer.enabled", "reviewer.enabled"),
    ("nothing.here", None),
    (None, None),
])
def test_a_loader_field_maps_to_the_longest_catalogue_path_in_it(field, path):
    assert _catalogue_path(field) == path


def test_a_loader_problem_at_a_list_item_is_mapped_to_its_row(tmp_path, monkeypatch):
    client, _, _ = _client(tmp_path, monkeypatch)
    changes = [{"path": "reviewer.enabled", "op": "set", "value": True},
               {"path": "reviewer.process.prepare_steps", "op": "set", "value": "- [python3, x.py, '{bogus}']\n"}]
    r = client.post(URL + "/preview", json=_body(client, changes))
    assert r.status_code == 422, r.json()
    [problem] = r.json()["problems"]
    assert problem["path"] == "reviewer.process.prepare_steps" and "{bogus}" in problem["message"]


def test_a_config_dir_the_check_cannot_copy_is_a_problem(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    (config_dir / "latest").symlink_to(".")                     # a link loop: the copy follows links
    before = repo_yaml(config_dir).read_bytes()
    r = client.put(URL, json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}]))
    assert r.status_code == 422, r.json()
    [problem] = r.json()["problems"]
    assert problem["path"] is None and problem["message"].startswith("the config dir could not be copied for the check")
    assert str(config_dir) not in problem["message"]
    assert repo_yaml(config_dir).read_bytes() == before and not (config_dir / ".settings-staging").exists()


def test_the_staging_copy_runs_off_the_event_loop(tmp_path, monkeypatch):
    import shutil
    import dashboard.repo_settings as rs
    config_dir, projects = make_config(tmp_path, monkeypatch)
    threads = []
    real = shutil.copytree
    monkeypatch.setattr(rs.shutil, "copytree", lambda *a, **kw: (threads.append(threading.current_thread()),
                                                                 real(*a, **kw))[1])
    plan = _plan(_svc(config_dir, projects), [{"path": "reviewer.quiet_minutes", "op": "set", "value": 45}])
    assert plan.problems == [] and threads and threads[0] is not threading.main_thread()


def test_a_cancelled_staging_step_waits_for_its_thread():
    """The lock is released only once no thread writes the staging dir any more."""
    import time
    from dashboard.repo_settings import _in_thread
    done = []

    async def run():
        task = asyncio.create_task(_in_thread(lambda: (time.sleep(0.2), done.append(True))))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return list(done)

    assert asyncio.run(run()) == [True]


# --- final fix wave, follow-up ---

def test_the_diffs_line_numbers_are_the_files_below_a_wrapped_secret(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace('jira_repo_label: "example-repo"\n',
                                             'jira_repo_label: "example-repo"\n'
                                             'jira:\n  token: "ghp_abc\\\n  def\\\n  ghi"\n', 1))
    on_disk = path.read_text().splitlines().index("  quiet_minutes: 30") + 1
    r = client.post(URL + "/preview", json=_body(client, [{"path": "reviewer.quiet_minutes", "op": "set",
                                                           "value": 45}]))
    assert r.status_code == 200, r.json()
    diff = r.json()["diff"]
    assert "def" not in diff and "ghi" not in diff
    [hunk] = [line for line in diff.splitlines() if line.startswith("@@")]
    number = int(hunk.split()[1].split(",")[0].lstrip("-"))
    for line in diff.split(hunk, 1)[1].splitlines():
        if line == "-  quiet_minutes: 30":
            break
        number += line[:1] in (" ", "-")
    assert number == on_disk


# --- second review fix wave ---

TOKEN = "ghp_ZqXj7Vk9WmRtQ2"
REF_URL = "https://${GITHUB_TOKEN}@github.com/your-org/your-repo.git"


def _shows_part(secret, text):
    """Whether `text` shows 4 characters of `secret` in a row."""
    return any(secret[i:i + 4] in text for i in range(len(secret) - 3))


@pytest.mark.parametrize("written", [
    '"https://x-access-token:' + TOKEN + '\\x40github.com/your-org/your-repo.git"',      # `@` as `\x40`
    '"https://x-access-token:' + TOKEN + '\\u0040github.com/your-org/your-repo.git"',    # `@` as `\u0040`
    '"https://x-access-token:ghp_ZqXj\\\n    7Vk9WmRtQ2@github.com/your-org/your-repo.git"',   # a `\` line break
])
def test_a_url_password_written_with_an_escape_or_a_wrap_never_shows(tmp_path, monkeypatch, written):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace(f'"{REF_URL}"', written, 1))
    assert f"{TOKEN}@github.com" in yaml.safe_load(path.read_text())["git"]["clone_url"]   # a working credential URL
    got = client.get(URL)
    assert got.status_code == 200 and not _shows_part(TOKEN, got.text)
    for changes in ([{"path": "git.clone_url", "op": "set", "value": REF_URL}],      # the fix the page asks for
                    [{"path": "git.depth", "op": "set", "value": 5}]):              # a change near it: context
        r = client.post(URL + "/preview", json=_body(client, changes, confirm_privileged=True))
        assert r.status_code == 200, r.json()
        assert not _shows_part(TOKEN, r.text)


def test_a_plain_url_password_is_hidden_and_the_rest_of_the_diff_shows(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace(REF_URL, f"https://x-access-token:{TOKEN}@github.com/your-org/your-repo.git", 1))
    r = client.post(URL + "/preview", json=_body(client, [{"path": "git.depth", "op": "set", "value": 5}]))
    assert r.status_code == 200, r.json()
    assert '   clone_url: "https://x-access-token:***@github.com/your-org/your-repo.git"\n' in r.json()["diff"]
    assert "+  depth: 5\n" in r.json()["diff"] and not _shows_part(TOKEN, r.text)


def test_a_clone_url_with_a_bare_user_keeps_the_diff_readable(tmp_path, monkeypatch):
    client, _, config_dir = _client(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace(REF_URL, "https://alice@github.com/alice/repo.git", 1))
    r = client.post(URL + "/preview", json=_body(client, [{"path": "git.depth", "op": "set", "value": 5}]))
    assert r.status_code == 200, r.json()
    assert '   clone_url: "https://***@github.com/alice/repo.git"\n' in r.json()["diff"]
    assert "+  depth: 5\n" in r.json()["diff"]
