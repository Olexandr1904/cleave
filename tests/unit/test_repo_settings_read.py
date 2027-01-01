import json
from pathlib import Path

import pytest
import yaml

import dashboard.repo_settings_redact as redact
from config.config_loader import load_config
from config.schemas import GitConfig, GitLabConfig, VCSConfig
from dashboard.repo_settings import RepoFileError, RepoSettings, _fill_ins
from dashboard.repo_settings_redact import HIDDEN, redact_yaml_text
from tests.unit.repo_settings_fixture import make_config, repo_yaml


def _svc(config_dir, projects, started_at="2000-01-01T00:00:00+00:00"):
    return RepoSettings(lambda: projects, config_dir, config_dir.parent / ".env", Path.cwd(), started_at)


def test_read_splits_set_values_from_effective(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    assert out["values"]["reviewer.quiet_minutes"] == 30                      # set in the example file
    assert "reviewer.process.sharded_min_files" not in out["values"]          # not set there…
    assert out["effective"]["reviewer.process.sharded_min_files"] == 40       # …so shown as the running value
    assert out["version"] and out["file"].endswith("repos/example-repo.yaml")


def test_literal_secret_never_leaves_the_server(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text() + "jira:\n  token: abc123\n  url: x\n")
    path.write_text(path.read_text().replace('    token: "${GITHUB_TOKEN}"\n', "    token: ghp_literal\n", 1))
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    dumped = json.dumps(out)
    assert "ghp_literal" not in dumped and "abc123" not in dumped
    assert out["values"]["vcs.github.token"] == {"masked": True}
    assert not any(k.endswith("token") for k in out["effective"])
    assert out["unknown"] == [{"path": "jira", "text": "jira:\n  token: «hidden»\n  url: x\n"}]


def test_redaction():
    assert redact_yaml_text("  token: abc\n") == "  token: «hidden»\n"
    assert redact_yaml_text("  token: ${GITHUB_TOKEN}\n") == "  token: ${GITHUB_TOKEN}\n"
    assert redact_yaml_text("clone_url: https://u:pw@h/r.git\n") == "clone_url: https://u:***@h/r.git\n"


def test_a_secret_holding_a_list_is_hidden_in_the_texts_sent(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text() + "jira:\n  token: [LEAK]\nskill_flow:\n  base_rules:\n  - token: [LEAK]\n")
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    assert "LEAK" not in json.dumps(out)
    assert out["unknown"] == [{"path": "jira", "text": "jira:\n  token: «hidden»\n  «hidden»\n"}]
    assert out["values"]["skill_flow.base_rules"] == "- token: «hidden»\n  «hidden»\n"


def test_redaction_hides_a_value_on_more_lines_and_a_token_in_a_url_user():
    assert redact_yaml_text('- api_token: "${API}"  # ok\n') == '- api_token: "${API}"  # ok\n'
    assert redact_yaml_text("password: |\n  abc\n\n  def\n\nnext: 1\n") == \
        "password: «hidden»\n  «hidden»\n\n  «hidden»\n\nnext: 1\n"
    assert redact_yaml_text("x:\n  bot_token: ''\n") == "x:\n  bot_token: ''\n"
    assert redact_yaml_text("token: ''  # was https://u:pw@h\n") == "token: ''  # was https://u:***@h\n"
    # a block list at the key's own column (YAML's indentless sequence) is the key's value too
    assert redact_yaml_text("token:\n- LEAK\n") == "token: «hidden»\n«hidden»\n"
    assert redact_yaml_text("x:\n  token:  # c\n  - LEAK\n  - a: LEAK\n    b: LEAK\n  url: y\n") == \
        "x:\n  token: «hidden»\n  «hidden»\n  «hidden»\n    «hidden»\n  url: y\n"
    assert redact_yaml_text("- token:\n  - LEAK\n- url: x\n") == "- token: «hidden»\n  «hidden»\n- url: x\n"
    assert redact_yaml_text("u: https://ghp_x@github.com/o/r.git\n") == "u: https://***@github.com/o/r.git\n"
    kept = "u: https://${GITHUB_TOKEN}@github.com/o/r.git ssh://git@h/r.git https://u:${PW}@h\n"
    assert redact_yaml_text(kept) == kept


def test_redaction_reads_any_key_text_up_to_the_colon():
    assert redact_yaml_text("x.token: abc\n") == "x.token: «hidden»\n"
    assert redact_yaml_text('"api key": abc\n') == '"api key": «hidden»\n'
    assert redact_yaml_text("- my token: abc\n") == "- my token: «hidden»\n"
    assert redact_yaml_text("a.b: c d\n") == "a.b: c d\n"


def test_redaction_fails_closed_on_flows_comments_and_keys_with_a_colon():
    # a flow collection holding a secret-looking key is hidden whole, on as many lines as it takes
    assert redact_yaml_text("jira: {token: abc123}\n") == "jira: «hidden»\n"
    assert redact_yaml_text("vcs:\n  github: {owner: o, token: ghp_x1}\n") == "vcs:\n  github: «hidden»\n"
    assert redact_yaml_text("x: {a: 1,\n    token: LEAK}\ny: 1\n") == "x: «hidden»\n    «hidden»\ny: 1\n"
    assert redact_yaml_text("x: [{'api key': LEAK}]\n") == "x: «hidden»\n"
    assert redact_yaml_text("- {token: LEAK}\n- [a, b]\n") == "- «hidden»\n- [a, b]\n"
    assert redact_yaml_text("steps: [[a, b], {c: d}]\n") == "steps: [[a, b], {c: d}]\n"
    # a comment line that reads as a secret key's line keeps its # and its key
    assert redact_yaml_text("#  token: ghp_commented\n") == "#  token: «hidden»\n"
    assert redact_yaml_text("  # token: ${X}\n") == "  # token: ${X}\n"
    assert redact_yaml_text("#   token:\n#     - LEAK\n# next: 1\n") == \
        "#   token: «hidden»\n#     «hidden»\n# next: 1\n"
    assert redact_yaml_text("# jira: {token: LEAK}\n") == "# jira: «hidden»\n"
    # a key holding a colon, quoted or not
    assert redact_yaml_text('"x:token": abc\n') == '"x:token": «hidden»\n'
    assert redact_yaml_text("x:token: abc\n") == "x:token: «hidden»\n"


def test_redaction_fails_closed_after_an_anchor_a_tag_or_a_list_dash():
    # a flow collection after an anchor or a tag, as a key's value or a list item
    assert redact_yaml_text("a: &x {token: L}\n") == "a: «hidden»\n"
    assert redact_yaml_text("a: !!map {token: L}\n") == "a: «hidden»\n"
    assert redact_yaml_text("a: !t &x [{token: L}]\n") == "a: «hidden»\n"
    assert redact_yaml_text("- &x {token: L}\n- !!map {token: L}\n") == "- «hidden»\n- «hidden»\n"
    assert redact_yaml_text("- &x {a: 1, token: L}\n") == "- «hidden»\n"
    assert redact_yaml_text("a: &x {b: 1}\n- !!map [c]\n") == "a: &x {b: 1}\n- !!map [c]\n"
    # an anchor or a tag on the key itself
    assert redact_yaml_text("&a token: L\n") == "&a token: «hidden»\n"
    assert redact_yaml_text("&a token:\n  - L\nnext: 1\n") == "&a token: «hidden»\n  «hidden»\nnext: 1\n"
    assert redact_yaml_text("- !!str token:\n    - L\n") == "- !!str token: «hidden»\n    «hidden»\n"
    # a secret's block list at its own column after an anchor or a tag
    assert redact_yaml_text("token: &x\n- L\nnext: 1\n") == "token: «hidden»\n«hidden»\nnext: 1\n"
    assert redact_yaml_text("token: !!seq\n- L\n") == "token: «hidden»\n«hidden»\n"
    # a comment after a list's dash that reads as a secret key's line
    assert redact_yaml_text("-  # token: L\n") == "-  # token: «hidden»\n"
    assert redact_yaml_text("- - # token:\n#     - L\n") == "- - # token: «hidden»\n#     «hidden»\n"
    assert redact_yaml_text("- # a note\n") == "- # a note\n"


def test_a_value_not_of_its_fields_shape_is_sent_as_redacted_yaml(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text()
                    .replace('  name: "Example Repository"', "  name:\n    token: LEAK", 1)
                    .replace('helper_scripts: ["tools/review/*.py"]', "helper_scripts: [{token: LEAK}]", 1)
                    .replace('clone_url: "https://${GITHUB_TOKEN}@', 'clone_url: ["https://u:LEAK@', 1)
                    .replace('your-repo.git"\n', 'your-repo.git"]\n', 1))
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    assert "LEAK" not in json.dumps(out)
    assert out["values"]["repo.name"] == "token: «hidden»\n"
    assert out["values"]["reviewer.process.helper_scripts"] == "- token: «hidden»\n"
    assert out["values"]["git.clone_url"] == "- https://u:***@github.com/your-org/your-repo.git\n"


def test_values_and_effective_by_type(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace("https://${GITHUB_TOKEN}@", "https://ghp_literal@", 1))
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    assert out["values"]["reviewer.process.prepare_steps"].startswith("- - python3\n")   # yaml: its text
    assert out["values"]["reviewer.process.helper_scripts"] == ["tools/review/*.py"]     # lines: a list
    assert out["values"]["git.clone_url"] == "https://***@github.com/your-org/your-repo.git"
    assert out["effective"]["skill_flow.gates"] == "{}\n"
    assert out["effective"]["skill_flow.bug_types"] == ["Bug"]
    spec = next(f for f in out["fields"] if f["path"] == "reviewer.process.prepare_steps")
    assert spec["default"] == "[]\n"
    assert not any(p.startswith(("tracker.", "telegram.")) for p in out["effective"])   # the project's, never shown


def test_effective_leaves_out_a_value_from_the_environment(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    project = config_dir / "projects" / "example-project" / "project.yaml"
    project.write_text(project.read_text() + 'vcs:\n  gitlab:\n    url: "${GITLAB_URL}"\n')
    monkeypatch.setenv("GITLAB_URL", "https://gitlab.example.com")
    _, projects = load_config(str(config_dir))
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    assert "vcs.gitlab.url" not in out["effective"] and out["env_refs"]["vcs.gitlab.url"] == "GITLAB_URL"
    assert "gitlab.example.com" not in json.dumps(out["effective"])


def test_companions_and_templates(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    assert out["companions"]["review"]["name"] == "example-repo.review.md"
    assert out["companions"]["review"]["exists"] is True
    assert out["companions"]["environment"]["name"] == "example-repo.environment.md"
    assert "{forge}" not in out["templates"]["review"] and "{repo}" not in out["templates"]["review"]
    assert "<<FILL:" in out["templates"]["review"]                  # team rules are the operator's to write
    skill_template = open("plugins/cleave/skills/fix-this/environment.example.md").read()
    assert out["templates"]["environment"] == skill_template


def test_templates_are_filled_for_the_repos_forge(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace('  provider: "github"', '  provider: "gitlab"\n  gitlab:\n'
                                             '    url: "https://gitlab.example.com"\n'
                                             '    project_id: "team/example-repo"', 1))
    _, projects = load_config(str(config_dir))
    templates = _svc(config_dir, projects).read("example-project", "example-repo")["templates"]
    for text in (templates["review"], templates["address"]):
        assert "`team/example-repo` on `gitlab.example.com`" in text and "(GitLab)" in text
        assert not any(token in text for token in ("{forge}", "{repo}", "{host}"))
    github_dir, github_projects = make_config(tmp_path / "github", monkeypatch)
    github = _svc(github_dir, github_projects).read("example-project", "example-repo")["templates"]["review"]
    assert "`your-org/your-repo` on `github.com`" in github and "(GitHub)" in github


@pytest.mark.parametrize("name", ["../../../global.yaml", "example-repo.yaml", ".hidden.md", "notes.txt"])
def test_only_a_markdown_file_beside_the_yaml_is_read_as_a_companion(tmp_path, monkeypatch, name):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    (path.parent / ".hidden.md").write_text("x")
    (path.parent / "notes.txt").write_text("x")
    path.write_text(path.read_text().replace("  process:\n", f"  process:\n    doc_file: {name}\n", 1))
    review = _svc(config_dir, projects).read("example-project", "example-repo")["companions"]["review"]
    assert review["name"] == name and review["exists"] is False and review["text"] == "" and review["refused"]


def test_the_repo_yaml_named_as_a_companion_shows_none_of_its_text(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace("  process:\n", "  process:\n    doc_file: example-repo.yaml\n", 1)
                    .replace('    token: "${GITHUB_TOKEN}"\n', "    token: ghp_literal\n", 1))
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    assert "ghp_literal" not in json.dumps(out)


def test_changed_since_start_counts_the_yaml_only(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    later = "2999-01-01T00:00:00+00:00"
    assert _svc(config_dir, projects, later).read("example-project", "example-repo")["changed_since_start"] is False
    assert _svc(config_dir, projects).read("example-project", "example-repo")["changed_since_start"] is True


def test_repo_found_by_source_file_not_stem(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    old = repo_yaml(config_dir)
    # the id must come from the file, not the stem: the example sets repo.id
    new = old.with_name("renamed.yaml"); old.rename(new)          # repo.id stays "example-repo"
    _, projects = load_config(str(config_dir))
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    assert out["file"].endswith("repos/renamed.yaml")
    assert _svc(config_dir, projects).read("example-project", "renamed")["file"].endswith("repos/renamed.yaml")


def test_get_route(tmp_path, monkeypatch):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from dashboard.repo_settings_api import build_repo_settings_routes
    config_dir, projects = make_config(tmp_path, monkeypatch)
    client = TestClient(Starlette(routes=build_repo_settings_routes(_svc(config_dir, projects))))
    assert client.get("/api/repo-settings/example-project/example-repo").status_code == 200
    assert client.get("/api/repo-settings/example-project/nope").status_code == 404


def test_a_file_that_does_not_parse_is_refused_without_its_text(tmp_path, monkeypatch):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from dashboard.repo_settings_api import build_repo_settings_routes
    config_dir, projects = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text() + 'token: "abc123\n')
    client = TestClient(Starlette(routes=build_repo_settings_routes(_svc(config_dir, projects))))
    r = client.get("/api/repo-settings/example-project/example-repo")
    assert r.status_code == 409 and "abc123" not in r.text and "line" in r.json()["error"]


def test_create_app_serves_the_repo_settings_routes_it_is_given(tmp_path, monkeypatch):
    from starlette.testclient import TestClient
    from dashboard.event_store import EventStore
    from dashboard.events import EventBus
    from dashboard.repo_settings_api import build_repo_settings_routes
    from dashboard.web import create_app
    config_dir, projects = make_config(tmp_path, monkeypatch)
    routes = build_repo_settings_routes(_svc(config_dir, projects))
    client = TestClient(create_app(EventBus(), EventStore(str(tmp_path / "events.db")), repo_settings_routes=routes))
    assert client.get("/api/repo-settings/example-project/example-repo").status_code == 200


# --- final fix wave ---

@pytest.mark.parametrize("text,shown", [
    # a `\` line break inside double quotes: the tail sits at the key's own column
    ('token: "ghp_abc\\\ndef"\nnext: 1\n', "token: «hidden»\n«hidden»\nnext: 1\n"),
    # a double-quoted value wrapped at the key's own indent
    ('vcs:\n  github:\n    token: "abc\n    def"\n    owner: o\n',
     "vcs:\n  github:\n    token: «hidden»\n    «hidden»\n    owner: o\n"),
    # an escaped quote does not close the value; a doubled single quote does not either
    ('token: "a\\"b\nc"\nnext: 1\n', "token: «hidden»\n«hidden»\nnext: 1\n"),
    ("token: 'abc''\ndef'\nnext: 1\n", "token: «hidden»\n«hidden»\nnext: 1\n"),
    # a value closed on its own line ends there, an escaped backslash included
    ('token: "abc\\\\"\nnext: 1\n', "token: «hidden»\nnext: 1\n"),
    # a commented-out wrapped value runs on in the comment lines only
    ('# token: "abc\n# def"\nnext: 1\n', "# token: «hidden»\n# «hidden»\nnext: 1\n"),
])
def test_a_quoted_secret_wrapped_over_lines_is_hidden_whole(text, shown):
    assert redact_yaml_text(text) == shown


@pytest.mark.parametrize("text", [
    "accessToken: abc\n", "apiToken: abc\n", "APIToken: abc\n", "private_key: abc\n", "privateKey: abc\n",
    "secret_key: abc\n", "ssh_key: abc\n", "access_key: abc\n", "passwd: abc\n", "github_pat: abc\n",
    "credential: abc\n", "aws_credentials: abc\n", "my_api_key: abc\n",
])
def test_redaction_hides_common_credential_names(text):
    assert redact_yaml_text(text) == text.split(":")[0] + ": «hidden»\n"


def test_redaction_hides_the_value_of_an_explicit_secret_key():
    assert redact_yaml_text("? token\n: ghp_x\nnext: 1\n") == "? token\n: «hidden»\nnext: 1\n"
    assert redact_yaml_text("x:\n  ? 'api key'\n  : |\n    LEAK\n  y: 1\n") == \
        "x:\n  ? 'api key'\n  : «hidden»\n    «hidden»\n  y: 1\n"
    assert redact_yaml_text("? token\n: ${TOKEN}\n") == "? token\n: ${TOKEN}\n"
    assert redact_yaml_text("? name\n: kept\n") == "? name\n: kept\n"


@pytest.mark.parametrize("text", ["project_key: ABC\n", "job_key: x\n", "path: a\n", "replies_plan: p\n",
                                  "keys: [a]\n"])
def test_redaction_keeps_names_that_are_no_credential(text):
    assert redact_yaml_text(text) == text


def test_a_dotted_or_non_text_top_level_key_is_unknown_and_edited_by_hand(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace("  enabled: false\n", "", 1)       # the nested reviewer.enabled
                    + "reviewer.enabled: true\ntrue: 3\nold.key: 1\n")
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    assert "reviewer.enabled" not in out["values"]                    # the loader never reads the flat key
    by_hand = {u["path"]: u for u in out["unknown"] if u.get("by_hand")}
    assert set(by_hand) == {"reviewer.enabled", "True", "old.key"}
    assert by_hand["reviewer.enabled"]["text"] == "reviewer.enabled: true\n"
    assert by_hand["True"]["text"] == "true: 3\n"
    assert not any(u.get("by_hand") for u in out["unknown"] if u["path"] not in by_hand)


def test_a_companion_that_is_not_utf8_is_refused(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    review = repo_yaml(config_dir).with_name("example-repo.review.md")
    review.write_bytes(b"## Prepare\n\ncaf\xe9\n")                        # latin-1
    shown = _svc(config_dir, projects).read("example-project", "example-repo")["companions"]["review"]
    assert shown == {"name": "example-repo.review.md", "exists": False, "text": "", "refused": "not UTF-8 text"}


def test_a_crlf_companion_is_shown_with_lf_line_ends(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    review = repo_yaml(config_dir).with_name("example-repo.review.md")
    review.write_bytes(b"## Prepare\r\n\r\nsteps\r\n")
    shown = _svc(config_dir, projects).read("example-project", "example-repo")["companions"]["review"]
    assert shown["text"] == "## Prepare\n\nsteps\n"


@pytest.mark.parametrize("clone_url,repo", [
    ("git@gitlab.example.com:team/app.git", "team/app"),
    ("ssh://git@gitlab.example.com/team/app.git", "team/app"),
    ("https://gitlab.example.com/team/app.git", "team/app"),
])
def test_the_template_names_the_project_of_any_clone_url(clone_url, repo):
    vcs = VCSConfig(provider="gitlab", gitlab=GitLabConfig(url="https://gitlab.example.com", project_id="42"))
    assert _fill_ins(vcs, GitConfig(clone_url=clone_url))["{repo}"] == repo


def _link_project(config_dir, target):
    """projects/example-project moved to `target` and linked back; the projects as the loader then reads them."""
    project = config_dir / "projects" / "example-project"
    target.parent.mkdir(parents=True, exist_ok=True)
    project.rename(target)
    project.symlink_to(target)
    return load_config(str(config_dir))[1]


def test_a_project_dir_linked_from_outside_the_config_dir_reads(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    projects = _link_project(config_dir, tmp_path / "elsewhere" / "example-project")
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    assert out["file"] == "projects/example-project/repos/example-repo.yaml"


def test_a_repo_yaml_that_is_a_link_is_refused(tmp_path, monkeypatch):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from dashboard.repo_settings_api import build_repo_settings_routes
    config_dir, _ = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    target = config_dir / "shared" / "example-repo.yaml"
    target.parent.mkdir()
    path.rename(target)
    path.symlink_to(target)
    _, projects = load_config(str(config_dir))
    client = TestClient(Starlette(routes=build_repo_settings_routes(_svc(config_dir, projects))))
    r = client.get("/api/repo-settings/example-project/example-repo")
    assert r.status_code == 409
    assert r.json()["error"] == "projects/example-project/repos/example-repo.yaml is a symbolic link: edit it by hand"


# --- final fix wave, follow-up ---

@pytest.mark.parametrize("text,shown", [
    # a flow mapping after a key, its secret wrapped by a `\` break, or by a single-quoted value
    ('vcs:\n  github: {token: "ghp_abc\\\n  def"}\nnext: 1\n', "vcs:\n  github: «hidden»\n  «hidden»\nnext: 1\n"),
    ("vcs:\n  github: {token: 'ghp_abc''\n  def'}\nnext: 1\n", "vcs:\n  github: «hidden»\n  «hidden»\nnext: 1\n"),
    # a flow sequence after a key, a flow collection as a list item, a secret key's flow value
    ('steps: [{token: "abc\\\ndef"}]\nnext: 1\n', "steps: «hidden»\n«hidden»\nnext: 1\n"),
    ('- {token: "abc\\\ndef"}\n- b\n', "- «hidden»\n«hidden»\n- b\n"),
    ('token: ["abc\\\ndef"]\nnext: 1\n', "token: «hidden»\n«hidden»\nnext: 1\n"),
    # at the key's own column: the secret key on a further line; a bracket inside quotes closes nothing
    ('github: {a: 1,\n"x": 2, token: abc}\nnext: 1\n', "github: «hidden»\n«hidden»\nnext: 1\n"),
    ('github: {a: "}", token: "x\\\ny"}\nnext: 1\n', "github: «hidden»\n«hidden»\nnext: 1\n"),
    # a quoted bracket after a tag, an anchor or an explicit key's `?` closes nothing either
    ('vcs:\n  github: {a: !!str "}", token: "ghp_abc\\\n  def"}\n', "vcs:\n  github: «hidden»\n  «hidden»\n"),
    ('vcs:\n  github: {a: &x "}", token: "ghp_abc\\\n  def"}\n', "vcs:\n  github: «hidden»\n  «hidden»\n"),
    ('vcs:\n  github: {? "}" : x, token: "ghp_abc\\\n  def"}\n', "vcs:\n  github: «hidden»\n  «hidden»\n"),
    ('steps: [!!str "]", {token: "ghp_abc\\\ndef"}]\n', "steps: «hidden»\n«hidden»\n"),
])
def test_a_flow_collection_holding_a_wrapped_secret_is_hidden_whole(text, shown):
    assert yaml.safe_load(text) is not None             # each is YAML the loader reads
    assert redact_yaml_text(text) == shown


def test_a_wrapped_flow_collection_without_a_secret_is_kept():
    text = 'x: {a: "b\n  c"}\nnext: 1\n'
    assert redact_yaml_text(text) == text


@pytest.mark.parametrize("text,shown", [
    ("password: |\n  abc\n\n  def\n\nnext: 1\n", "password: «hidden»\n  «hidden»\n\n  «hidden»\n\nnext: 1\n"),
    ('token: "ghp_abc\\\r\ndef"\r\nnext: 1\r\n', "token: «hidden»\r\n«hidden»\r\nnext: 1\r\n"),
    ("#   token:\n#     - LEAK\n# next: 1\n", "#   token: «hidden»\n#     «hidden»\n# next: 1\n"),
])
def test_redaction_keeps_the_line_count(text, shown):
    assert redact_yaml_text(text) == shown
    assert len(redact_yaml_text(text).splitlines()) == len(text.splitlines())


# --- final fix wave, last round ---

@pytest.mark.parametrize("text,shown", [
    ('token: "abc\n  #def"\n', "token: «hidden»\n  «hidden»\n"),
    ("password: |\n  #s3cr\n  # t\n", "password: «hidden»\n  «hidden»\n  «hidden»\n"),
])
def test_a_hidden_further_line_shows_no_hash_of_the_value(text, shown):
    assert redact_yaml_text(text) == shown


def test_the_backstop_hides_every_line_when_a_secret_shows_through_a_form_the_scanners_miss():
    text = 'a:\n  "tok\\x65n": ghp_abcdef123\n\nb: [x]\n'   # an escape in the key: it loads as `token`
    assert yaml.safe_load(text)["a"]["token"] == "ghp_abcdef123"
    assert redact._scan(text) == text                                  # no scanner reads the key as a secret
    assert redact_yaml_text(text) == "«hidden»\n  «hidden»\n\n«hidden»\n"


def test_the_backstop_catches_any_scanner_miss(monkeypatch):
    monkeypatch.setattr(redact, "_hidden_value", lambda *args, **kwargs: None)   # every scanner misses
    text = "x:\n  token: |\n    s3cr3t-part-one\n    two\n  owner: o\n"
    assert redact_yaml_text(text) == "«hidden»\n  «hidden»\n    «hidden»\n    «hidden»\n  «hidden»\n"


@pytest.mark.parametrize("text", [
    # a secret's own word, also a key or a plain value elsewhere in the file
    "password: password123\nnote: password\n",
    # a reference is shown on purpose; text that is no YAML; a file holding no secret
    'token: "${GITHUB_TOKEN}"\nalso: ${GITHUB_TOKEN}\n',
    "## Prepare\n\n- token: [unclosed\n",
    "a: 1\nb: [x, y]\n",
])
def test_the_backstop_leaves_a_redacted_file_alone(text):
    assert redact_yaml_text(text) == redact._scan(text)            # the scanners' text, untouched
    assert not redact._leaks(text, redact._scan(text))


def test_the_backstop_leaves_the_example_repo_yaml_alone(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    text = path.read_text().replace('    token: "${GITHUB_TOKEN}"\n', "    token: ghp_literal_value\n", 1)
    out = redact_yaml_text(text)
    assert out.count("«hidden»") == 1 and "    token: «hidden»\n" in out and "ghp_literal" not in out


def test_the_backstop_catches_the_tail_of_a_joined_value(monkeypatch):
    """A `\\` line break joins the value's halves, so the tail shown is no whole piece of what loads: the line it is
    written on is checked."""
    monkeypatch.setattr(redact, "_quote_end", lambda value, lines, start, *, comment: start)   # the scanner misses it
    text = 'token: "ghp_abcdef\\\n12345678"\nnext: 1\n'
    assert yaml.safe_load(text)["token"] == "ghp_abcdef12345678"
    assert "12345678" in redact._scan(text)
    assert redact_yaml_text(text) == "«hidden»\n«hidden»\n«hidden»\n"


# --- follow-up: the positional check ---

S = "ghp_abcdef123456"
# A secret the scanners miss: `_FLOW_KEY` does not read an explicit key (`? "token"`) inside a flow mapping.
MISS = 'vcs:\n  github: {? "token" : ' + S + "}\n"


def _shows_part(secret, text):
    """Whether `text` shows 4 characters of `secret` in a row."""
    return any(secret[i:i + 4] in text for i in range(len(secret) - 3))


def test_a_copy_of_the_secret_the_scanners_hid_does_not_mask_a_miss_in_the_diff():
    from dashboard.repo_settings import _diff
    old = ("git:\n  clone_url: https://x-access-token:" + S + "@host/o/r.git\n" + MISS
           + "reviewer:\n  enabled: false\n")
    diff = _diff("projects/p/repo.yaml", old, old.replace("enabled: false", "enabled: true"))
    assert not _shows_part(S, diff)


@pytest.mark.parametrize("text", [
    "# token: " + S + "\n" + MISS,                                   # a commented-out copy, hidden
    "x: {token: other-value, note: " + S + "}\n" + MISS,              # a copy inside a hidden flow
])
def test_a_hidden_copy_of_the_secret_does_not_mask_a_miss(text):
    assert not _shows_part(S, redact_yaml_text(text))


@pytest.mark.parametrize("written", [
    '"gh\\x70_a\\x62cd\\x65f1\\x3234\\x356"',                       # escapes: it loads as S
    "'a''b''c''d''e''f''g''h'",                                      # doubled single quotes
    "0x1F2E3D4C5B6A",                                                # a hex int
    "1_234_567_890_123",                                             # an int with underscores
    "!!binary Z2hwX2FiY2RlZjEyMzQ1Ng==",                             # bytes
    "!!set {ghp_abcdef123: null}",                                   # a set
    "!!omap [{a: ghp_abcdef123}]",                                   # an ordered map
])
def test_a_miss_is_caught_whatever_form_the_value_is_written_in(written):
    text = 'vcs:\n  github: {? "token" : ' + written + "}\n"
    assert yaml.safe_load(text)["vcs"]["github"]["token"] is not None
    out = redact_yaml_text(text)
    assert not _shows_part(written, out) and not _shows_part(S, out)


def test_an_escaped_value_under_an_escaped_key_is_caught():
    escaped = "".join(f"\\x{ord(ch):02x}" for ch in S)
    text = '"tok\\x65n": "' + escaped + '"\n'
    assert yaml.safe_load(text) == {"token": S}
    out = redact_yaml_text(text)
    assert not _shows_part(escaped, out) and not _shows_part(S, out)


@pytest.mark.parametrize("text", [
    '"\\u0074oken": ' + S + "\n",                                    # an escape in the key
    "a: &k token\n*k : " + S + "\n",                                 # an alias as the key
    "? |-\n  token\n: " + S + "\n",                                  # an explicit block-scalar key
    "a: 1\n--- {b: 1, token: " + S + "}\n",                          # a second document
])
def test_other_forms_the_scanners_miss_are_caught(text):
    assert not _shows_part(S, redact_yaml_text(text))


def test_an_alias_of_a_hidden_secret_does_not_hide_the_file():
    text = "password: &p https-secret-value\napi_token: *p\nurl: https://example.org\n"
    assert redact_yaml_text(text) == "password: «hidden»\napi_token: «hidden»\nurl: https://example.org\n"


def test_a_secret_that_shows_at_its_anchor_hides_the_file():
    text = "a: &x ghp_abcdef123\ntoken: *x\n"
    assert redact_yaml_text(text) == "«hidden»\n«hidden»\n"


@pytest.mark.parametrize("scanned,leaks", [
    ('token: «hidden»\n  «hidden»\nnext: 1\n', False),
    ('token: "ab«hidden»\n  «hidden»\nnext: 1\n', True),            # the head runs into the value
    ('token: «hidden»\n  d«hidden»\nnext: 1\n', True),               # a further line shows more than its indent
    ('token: «hidden»\n  def"\nnext: 1\n', True),                    # a further line is not hidden
    ('token: «hidden»\n  «hidden»\n', True),                         # a line less
])
def test_each_line_a_secret_touches_shows_only_hidden(scanned, leaks):
    assert redact._leaks('token: "abc\n  def"\nnext: 1\n', scanned) is leaks


def test_a_large_secret_in_a_large_file_redacts_quickly():
    import random
    import time
    rng = random.Random(0)
    secret = "".join(rng.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(64 * 1024))
    filler = "".join(f"key_{i}: value number {i}\n" for i in range(5000))
    text = filler + "a:\n  token: " + secret + "\nb:\n  note: " + secret + "\n"
    began = time.perf_counter()
    out = redact_yaml_text(text)
    assert time.perf_counter() - began < 2
    assert "  token: «hidden»\n" in out and len(out.splitlines()) == len(text.splitlines())


def test_an_apostrophe_in_a_flow_list_does_not_hide_the_rest_of_the_file():
    text = "labels: [rock 'n roll]\nowner: me\nrepo: r\nz: {token: \"${GITHUB_TOKEN}\"}\n"
    assert redact_yaml_text(text) == "labels: [rock 'n roll]\nowner: me\nrepo: r\nz: «hidden»\n"


@pytest.mark.parametrize("text,shown", [
    ("u: 1https://u:pw@h\n", "u: 1https://u:***@h\n"),               # a digit before the scheme
    ("u: x.https://ghp_x@github.com\n", "u: x.https://***@github.com\n"),
    ("u: 9+.git+ssh://git:pw@h https://ghp_y@h\n", "u: 9+.git+ssh://git:***@h https://***@h\n"),
])
def test_a_urls_credentials_are_hidden_whatever_runs_before_its_scheme(text, shown):
    assert redact_yaml_text(text) == shown


# --- follow-up: polish ---

def test_organization_names_only_the_values_project_yaml_sets(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    assert _svc(config_dir, projects).read("example-project", "example-repo")["organization"] == []
    project = config_dir / "projects" / "example-project" / "project.yaml"
    project.write_text(project.read_text() + 'vcs:\n  default_branch: release\n  gitlab:\n'
                       '    url: "https://gitlab.example.com"\ngit:\n  cleave_attribution: false\n')
    _, projects = load_config(str(config_dir))
    out = _svc(config_dir, projects).read("example-project", "example-repo")
    # derived from this file's own keys: from jira_repo_label, and from vcs.github.default_branch (which drops the
    # organization's default_branch)
    assert out["effective"]["tracker_label"] == "example-repo" and out["effective"]["vcs.default_branch"] == "main"
    assert out["effective"]["vcs.gitlab.url"] == "https://gitlab.example.com"
    assert sorted(out["organization"]) == ["git.cleave_attribution", "vcs.gitlab.url"]


# --- second review fix wave ---

def test_a_comment_line_with_more_than_one_hash_is_hidden_too():
    assert redact_yaml_text("## token: ghp_abc123\n") == "## token: «hidden»\n"
    assert redact_yaml_text("### password: |\n###   s3cr3t\nnext: 1\n") == "### password: «hidden»\n###   «hidden»\nnext: 1\n"


def test_an_unexpected_error_in_the_check_fails_closed(monkeypatch):
    def deep(*args, **kwargs):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(redact.yaml, "compose_all", deep)
    assert redact_yaml_text("a: 1\nb:\n  c: 2\n") == "«hidden»\n«hidden»\n  «hidden»\n"


def test_a_text_that_is_no_yaml_is_left_to_the_scanners():
    text = "## Prepare\n\n- token: [unclosed\n"
    assert redact_yaml_text(text) == redact._scan(text) == "## Prepare\n\n- token: «hidden»\n"


def test_many_flows_over_two_lines_are_scanned_quickly():
    """Each flow's scan stops at its close: the line scanners read such a file once (the check is N9's test's)."""
    import time
    text = "".join(f"key_{i}: [a, b,\n  c]\n" for i in range(4000))   # 8000 lines
    began = time.perf_counter()
    out = redact._scan(text)
    assert time.perf_counter() - began < 2
    assert out == text and redact_yaml_text(text) == text


# --- second review, fix round 2 ---

PW = "ghpZqXj7Vk9WmRtQ2"


# The written forms of a URL credential the second re-review probed that load to a working credential URL. (A URL
# wrapped as a plain, single-quoted or folded scalar loads with a space: no working URL, and no userinfo to hide.)
@pytest.mark.parametrize("text", [
    # double-quoted escapes
    pytest.param('git:\n  clone_url: "https://u:' + PW + '\\x40github.com/o/r.git"\n  depth: 1\n', id='dq x40'),
    pytest.param('git:\n  clone_url: "https://u:' + PW + '\\u0040github.com/o/r.git"\n', id='dq u0040'),
    pytest.param('git:\n  clone_url: "https://u:' + PW + '\\U00000040github.com/o/r.git"\n', id='dq U00000040'),
    pytest.param('git:\n  clone_url: "https://u\\x3a' + PW + '@github.com/o/r.git"\n', id='dq escaped colon x3a'),
    pytest.param('git:\n  clone_url: "https://u:ghp\\x5fZqXj7Vk9WmRtQ2@github.com/o/r.git"\n', id='dq escape in pw only'),
    pytest.param('git:\n  clone_url: "https:\\/\\/u:' + PW + '@github.com/o/r.git"\n', id='dq / escape'),
    pytest.param('git:\n  clone_url: "https://u:' + PW + '\\N@github.com"\n', id='dq N in middle'),
    pytest.param('git:\n  clone_url: "https://u:ghp\\0ZqXj7Vk9WmRtQ2@github.com"\n', id='dq 0 octal-like'),
    pytest.param('git:\n  clone_url: "https://u:' + PW + '\\t@github.com"\n', id='dq t'),
    pytest.param('git:\n  clone_url: "https://u:ghpZqXj\\\n    7Vk9WmRtQ2@github.com/o/r.git"\n', id='dq  linebreak'),
    pytest.param('git:\n  clone_url: "https://u:' + PW + '\\\n    @github.com/o/r.git"\n', id='dq  linebreak at @'),
    pytest.param('git:\n  clone_url: "https:/\\\n  /u:' + PW + '@github.com/o/r.git"\n', id='dq  linebreak before scheme'),
    pytest.param('git:\n  clone_url: "htt\\\n  ps://u:' + PW + '@github.com/o/r.git"\n', id='dq  linebreak in scheme'),
    pytest.param('git:\n  clone_url: "https://u:' + PW + '@github.com/o/r.git\n    more"\n', id='dq multi-line no escape'),
    pytest.param('git:\n  clone_url: "https://' + PW + '\\x40github.com/o/r.git"\n', id='dq bare user x40'),
    # single-quoted
    pytest.param("git:\n  clone_url: 'https://u:" + PW + "@github.com/o/r.git'\n", id='sq plain'),
    pytest.param("git:\n  clone_url: 'https://u:ghpZq''Xj7Vk9WmRtQ2@github.com/o/r.git'\n", id='sq doubled quote in pw'),
    # plain
    pytest.param("git:\n  clone_url: https://u:" + PW + "@github.com/o/r.git\n", id='plain'),
    pytest.param("git:\n  clone_url: note\n    https://u:" + PW + "@github.com/o/r.git\n", id='plain multi-line url on 2nd'),
    # block scalars
    pytest.param("git:\n  clone_url: |\n    https://u:" + PW + "@github.com/o/r.git\n", id='literal block'),
    pytest.param("git:\n  clone_url: >-\n    https://u:" + PW + "@github.com/o/r.git\n", id='folded block'),
    # flow
    pytest.param('git:\n  urls: ["https://u:' + PW + '\\x40github.com/o/r.git", b]\n', id='flow seq dq esc'),
    pytest.param("git:\n  urls: [https://u:" + PW + "@github.com/o/r.git, b]\n", id='flow seq plain'),
    pytest.param("git: {clone_url: https://u:" + PW + "@github.com/o/r.git, depth: 1}\n", id='flow map plain'),
    pytest.param('git: {clone_url: "https://u:' + PW + '\\x40github.com/o/r.git", depth: 1}\n', id='flow map dq esc'),
    pytest.param('git: {clone_url: "https://u:ghpZqXj\\\n  7Vk9WmRtQ2@github.com/o/r.git", depth: 1}\n', id='flow map wrapped dq'),
    pytest.param('git: {"clone_url":"https://u:' + PW + '\\x40github.com"}\n', id='flow adjacent json'),
    pytest.param("git: {depth: 1,\n  clone_url: https://u:" + PW + "@github.com/o/r.git}\n", id='flow multi-line map, url line 2'),
    # list item
    pytest.param("steps:\n  - https://u:" + PW + "@github.com/o/r.git\n", id='list item plain'),
    pytest.param('steps:\n  - "https://u:' + PW + '\\x40github.com/o/r.git"\n', id='list item dq esc'),
    pytest.param('steps:\n  - "https://u:ghpZqXj\\\n    7Vk9WmRtQ2@github.com/o/r.git"\n', id='list item wrapped dq'),
    pytest.param('steps:\n- "https://u:' + PW + '\\x40github.com/o/r.git"\n', id='indentless list item esc'),
    pytest.param("a:\n  - - run: \"git clone https://u:" + PW + "\\x40h/x\"\n", id='nested list item'),
    # key holds the URL
    pytest.param("? https://u:" + PW + "@github.com\n: 1\n", id='key is url plain'),
    pytest.param('"https://u:' + PW + '\\x40github.com": 1\n', id='key is url dq esc'),
    # multi-doc
    pytest.param('a: 1\n---\ngit:\n  clone_url: "https://u:' + PW + '\\x40github.com/o/r.git"\n', id='multi-doc dq esc'),
    pytest.param("a: 1\n---\nb: 2\n--- \"https://u:ghpZqXj\\\n  7Vk9WmRtQ2@github.com\"\n", id='multi-doc wrapped'),
    pytest.param("--- https://u:" + PW + "@github.com\n", id='doc-start inline plain'),
    # alias
    pytest.param('x: &u "https://u:' + PW + '\\x40github.com/o/r.git"\ngit:\n  clone_url: *u\n', id='alias of dq esc'),
    pytest.param("x: &u https://u:" + PW + "@github.com/o/r.git\ngit:\n  clone_url: *u\n", id='alias of plain'),
    pytest.param('git:\n  clone_url: &a !!str "https://u:' + PW + '\\x40github.com"\n', id='anchor + tag'),
    # tags / misc
    pytest.param('git:\n  clone_url: !!str "https://u:' + PW + '\\x40github.com"\n', id='tag dq esc'),
    pytest.param('git:\r\n  clone_url: "https://u:' + PW + '\\x40github.com"\r\n', id='CRLF dq esc'),
    pytest.param('git:\r\n  clone_url: "https://u:ghpZqXj\\\r\n    7Vk9WmRtQ2@github.com"\r\n', id='CRLF wrapped'),
    pytest.param('\ufeffgit:\n  clone_url: "https://u:' + PW + '\\x40github.com"\n', id='BOM dq esc'),
    pytest.param('git:\n  clone_url: "x\u0085https://u:' + PW + '@github.com"\n', id='NEL in dq'),
    pytest.param("git:\n  clone_url: x\u2028https://u:" + PW + "@github.com\n", id='LS in plain'),
    pytest.param('git:\n  clone_url: "https://u:' + PW + '\\x40github.com"  # note\n', id='comment after'),
    pytest.param("git:\n  note: https://a:b@h https://u:" + PW + "@github.com\n", id='two URLs one line'),
    pytest.param("git:\n  clone_url: HTTPS://u:" + PW + "@github.com\n", id='uppercase scheme'),
    pytest.param("git:\n  clone_url: https://" + PW + "@github.com/o/r.git\n", id='bare user plain'),
    pytest.param('vcs:\n  token: "https://u:' + PW + '\\x40github.com"\n', id='secret key dq esc'),
])
def test_a_url_credential_in_any_working_written_form_never_shows(text):
    assert not _shows_part(PW, redact_yaml_text(text))


@pytest.mark.parametrize("url,shown", [
    ("https://alice@github.com/alice/repo.git", "https://***@github.com/alice/repo.git"),   # the user in the path too
    ("https://git@github.com/o/r.git", "https://***@github.com/o/r.git"),                   # `git` in the host
    ("https://u:it@github.com/o/r.git", "https://u:***@github.com/o/r.git"),                # a short password
])
def test_a_plain_clone_url_hides_only_its_credential(url, shown):
    text = f"git:\n  clone_url: {url}\n  depth: 1\n"
    assert redact_yaml_text(text) == f"git:\n  clone_url: {shown}\n  depth: 1\n"


def test_a_script_or_a_companion_over_lines_holding_a_clone_url_hides_only_its_credential():
    from dashboard.repo_settings import _yaml_text
    steps = _yaml_text([{"run": "git fetch https://oauth2@gitlab.example.com/g/r.git\nmake deps"}])
    assert "https://***@gitlab.example.com/g/r.git" in steps and "make deps" in steps and "oauth2" not in steps
    companion = ("# Environment\n\nRun git clone https://oauth2:$GITLAB_TOKEN@gitlab.example.com/g/r.git\n"
                 "before the build.\n")
    assert redact_yaml_text(companion) == companion.replace(":$GITLAB_TOKEN@", ":***@")


@pytest.mark.parametrize("text,shown", [
    ("# # token: ghp_abc123\n", "# # token: «hidden»\n"),
    ("a:\n  # # password: hunter2x\n", "a:\n  # # password: «hidden»\n"),
    ("# #  password: |\n# #    s3cr3t\n", "# #  password: «hidden»\n# #    «hidden»\n"),
])
def test_a_line_commented_out_twice_is_hidden(text, shown):
    assert redact_yaml_text(text) == shown


def test_a_url_before_a_hidden_value_on_its_line_is_redacted():
    text = "# Clone from https://bot:s3cretPw9@gitlab.example.com, token: see the vault\n"
    assert redact_yaml_text(text) == "# Clone from https://bot:***@gitlab.example.com, token: «hidden»\n"


@pytest.mark.parametrize("text,shown", [
    ("u: https://bot:S3cr@tPassw0rd@github.com/o/r.git\n", "u: https://bot:***@github.com/o/r.git\n"),
    ("u: https://a@b@github.com/o/r.git\n", "u: https://***@github.com/o/r.git\n"),
    ("u: https://u:p@h/x@y.git https://v:q@h\n", "u: https://u:***@h/x@y.git https://v:***@h\n"),   # `@` in a path
])
def test_a_urls_userinfo_runs_to_the_last_at_sign_of_its_authority(text, shown):
    assert redact_yaml_text(text) == shown


@pytest.mark.parametrize("line", ["k{}: [a,\n", "# k{}: [a,\n", "Note {}: [see below\ntext\n"])
def test_many_flows_that_never_close_are_scanned_quickly(line):
    import time
    text = "".join(line.format(i) for i in range(2000))
    began = time.perf_counter()
    redact_yaml_text(text)   # 2000 nested flows: too deep to compose, so it fails closed (a Markdown text is no YAML)
    assert time.perf_counter() - began < 2
    assert redact._scan(text) == text                     # no flow holds a secret key: every line is kept


# --- second review, fix round 3 ---

@pytest.mark.parametrize("text,shown", [
    ("# token: |\n#   # rotated 2026-12\n#   ghp_abc123secret\nnext: 1\n",
     "# token: «hidden»\n#   «hidden»\n#   «hidden»\nnext: 1\n"),
    ("a:\n  # token: |\n  #   # c\n  #   s3cr3tval\n", "a:\n  # token: «hidden»\n  #   «hidden»\n  #   «hidden»\n"),
    ("# # token: |\n# #   # c\n# #   s3cr3tval\n", "# # token: «hidden»\n# #   «hidden»\n# #   «hidden»\n"),
    ("# private_key: |\n#   # header\n#   MIIEvQIBADAN\n", "# private_key: «hidden»\n#   «hidden»\n#   «hidden»\n"),
])
def test_a_hash_inside_a_commented_out_value_is_the_values_own(text, shown):
    assert redact_yaml_text(text) == shown


def _scan_without_the_memo(monkeypatch, text):
    real = redact._secret_flow_end
    monkeypatch.setattr(redact, "_secret_flow_end", lambda *a, **kw: real(*a, **{**kw, "clean": None}))
    try:
        return redact._scan(text)
    finally:
        monkeypatch.setattr(redact, "_secret_flow_end", real)


@pytest.mark.parametrize("text", [
    '# a: [x, "y\n# b: [token: ghp_abc123, z": 2\n',    # a quoted key that runs over lines shadows `[token:`
    "a: [x,\nb: [tok\nen: 1\n",                          # a key read across a line break the line scan leaves out
])
def test_the_unclosed_flow_memo_hides_whatever_the_line_scan_hides(monkeypatch, text):
    without = _scan_without_the_memo(monkeypatch, text)
    assert redact._scan(text) == without and "ghp_abc123" not in without


# --- second review, fix round 4 ---

@pytest.mark.parametrize("text,shown", [
    ("## token: |\n#   s3cr3tval\n", "## token: «hidden»\n#   «hidden»\n"),
    ("## token:\n#   - s3cr3tval\n", "## token: «hidden»\n#   «hidden»\n"),
    ("## vcs: {token: [a,\n#   s3cr3tval]}\n", "## vcs: «hidden»\n#   «hidden»\n"),
    ("# # token: |\n#   s3cr3tval\n", "# # token: «hidden»\n#   «hidden»\n"),
    ('# # token: "abc\n#   s3cr3tval"\n', "# # token: «hidden»\n#   «hidden»\n"),
])
def test_a_commented_out_value_may_have_fewer_hashes_than_its_key(text, shown):
    assert redact_yaml_text(text) == shown


@pytest.mark.parametrize("layout", [
    # a quote-shadowed secret at the end of a comment run of unclosed flows: every flow before it is a soft hide
    lambda n: "".join(f"# k{i}: [a,\n" for i in range(n)) + '# a: [x, "y\n# b: [token: ghp_abc123, z": 2\n',
    # an unclosed flow, then lines whose left-out line break joins `tok` and `en`
    lambda n: "a: [x,\n" + "en: [y, tok\n" * n,
])
def test_many_soft_hides_after_an_unclosed_flow_are_scanned_quickly(monkeypatch, layout):
    import time
    began = time.perf_counter()
    out = redact._scan(layout(2000))
    assert time.perf_counter() - began < 2
    assert "ghp_abc123" not in out
    small = layout(200)                                       # the line scan alone is quadratic here
    mine, theirs = redact._scan(small), _scan_without_the_memo(monkeypatch, small)
    assert all(HIDDEN in a or HIDDEN not in b                 # whatever the line scan hides stays hidden
               for a, b in zip(mine.splitlines(), theirs.splitlines(), strict=True))


# --- CodeRabbit fix wave ---

@pytest.mark.parametrize("text,shown", [
    ("# token:\n##   s3cr3tval\n", "# token: «hidden»\n#«hidden»\n"),
    ("# token:\n## s3cr3tval\n", "# token: «hidden»\n#«hidden»\n"),                         # at the key's own column
    ("# token:\n# # s3cr3tval\n", "# token: «hidden»\n# «hidden»\n"),
    ("# token: |\n##   s3cr3tval\n###   more\n", "# token: «hidden»\n#«hidden»\n#«hidden»\n"),
    ("# token: |\n## s3cr3tval\n## more: x\n", "# token: «hidden»\n#«hidden»\n#«hidden»\n"),  # a block's further line
    ("# token: |\n#   s3cr3tval\n##   more\n", "# token: «hidden»\n#   «hidden»\n#«hidden»\n"),
    ("## token:\n# # # - s3cr3tval\n", "## token: «hidden»\n# # «hidden»\n"),
    ("#   token:\n## s3cr3tval\n", "#   token: «hidden»\n#«hidden»\n"),                      # left of the key
    ("a:\n  # token:\n  ##  s3cr3tval\n", "a:\n  # token: «hidden»\n  #«hidden»\n"),
])
def test_a_commented_out_value_may_have_more_hashes_than_its_key(text, shown):
    assert redact_yaml_text(text) == shown


@pytest.mark.parametrize("text,shown", [
    ("# token:\n## url: https://x\n", None),                               # a new key
    ("# token:\n\n## A heading\n", None),                                  # not directly after it
    ("# token: ${TOKEN}\n## A note\n", None),
    ("# token: ''\n## A note\n", None),
    ("# url:\n## A note\n", None),                                         # no secret's key
    ("# token: abc\n## A note\n", "# token: «hidden»\n## A note\n"),       # its value ended on its line
    ("# token: |\n#   abc\n## A note\n", "# token: «hidden»\n#   «hidden»\n## A note\n"),
    ("# token:\n##   abc\n## A note\n", "# token: «hidden»\n#«hidden»\n## A note\n"),
    ("# token:\n## abc\n## url: x\n", "# token: «hidden»\n#«hidden»\n## url: x\n"),
])
def test_a_comment_after_a_commented_out_value_is_kept(text, shown):
    assert redact_yaml_text(text) == (shown or text)


@pytest.mark.parametrize("line", ["# token:\n## s3cr3tval\n", "# token:\n", "## s3cr3tval\n", "# token: |\n\n"])
def test_many_commented_out_values_with_more_hashes_are_scanned_quickly(line):
    import time
    began = time.perf_counter()
    redact_yaml_text("# token:\n" + line * 10000)
    assert time.perf_counter() - began < 2


def _companion_text(config_dir, projects, text):
    repo_yaml(config_dir).with_name("example-repo.review.md").write_text(text)
    return _svc(config_dir, projects).read("example-project", "example-repo")


@pytest.mark.parametrize("url", ["https://bot:s3cretPw9@gitlab.example.com/g/r.git",
                                 "ssh://bot:s3cretPw9@gitlab.example.com/g/r.git",
                                 "https://s3cretPw9@github.com/o/r.git"])          # a token as the user
def test_a_companion_holding_a_url_password_is_refused(tmp_path, monkeypatch, url):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    out = _companion_text(config_dir, projects, f"## Prepare\n\ngit clone {url}\n")
    assert out["companions"]["review"] == {
        "name": "example-repo.review.md", "exists": False, "text": "",
        "refused": "it holds a password or a token, edit the file by hand"}
    assert "s3cretPw9" not in json.dumps(out)


@pytest.mark.parametrize("url", ["https://gitlab.example.com/g/r.git", "git@gitlab.example.com:g/r.git",
                                 "ssh://git@gitlab.example.com/g/r.git",
                                 "https://oauth2:${GITLAB_TOKEN}@gitlab.example.com/g/r.git"])
def test_a_companion_holding_a_url_without_a_password_stays_editable(tmp_path, monkeypatch, url):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    review = _companion_text(config_dir, projects, f"## Prepare\n\ngit clone {url}\n")["companions"]["review"]
    assert review["exists"] and url in review["text"] and "refused" not in review


def _loaded(config_dir, monkeypatch, *replacements, project="", **env):
    """The example repo's payload with its YAML's texts replaced and `project` added to project.yaml, loaded with
    `env` set."""
    path = repo_yaml(config_dir)
    for old, new in replacements:
        assert old in path.read_text()
        path.write_text(path.read_text().replace(old, new, 1))
    project_yaml = config_dir / "projects" / "example-project" / "project.yaml"
    project_yaml.write_text(project_yaml.read_text() + project)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    _, projects = load_config(str(config_dir))
    return _svc(config_dir, projects).read("example-project", "example-repo")


def test_a_value_derived_from_the_environment_is_withheld(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    out = _loaded(config_dir, monkeypatch, ('    default_branch: "main"', '    default_branch: "${PRIVATE_BRANCH}"'),
                  ("  base_branch: develop\n", ""), ('jira_repo_label: "example-repo"', 'jira_repo_label: "${LABEL}"'),
                  PRIVATE_BRANCH="hush-branch", LABEL="hush-label")
    assert "hush" not in json.dumps(out)
    assert not {"vcs.default_branch", "reviewer.base_branch", "tracker_label"} & set(out["effective"])
    assert out["derived_refs"] == {"vcs.default_branch": "PRIVATE_BRANCH", "reviewer.base_branch": "PRIVATE_BRANCH",
                                   "tracker_label": "LABEL"}


def test_a_value_derived_from_a_literal_stays_visible(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    out = _loaded(config_dir, monkeypatch, ("  base_branch: develop\n", ""),
                  ("vcs:\n", 'vcs:\n  gitlab:\n    default_branch: "${OTHER}"\n'), OTHER="hush")   # not its forge's
    assert out["effective"]["vcs.default_branch"] == out["effective"]["reviewer.base_branch"] == "main"
    assert out["effective"]["tracker_label"] == "example-repo" and out["derived_refs"] == {}


def test_what_the_forge_decides_is_withheld_when_the_environment_names_it(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text('repo:\n  id: example-repo\n  enabled: true\nvcs:\n  provider: "${FORGE}"\n')
    out = _loaded(config_dir, monkeypatch, FORGE="gitlab")
    kinds = {"vcs.provider", "reviewer.readiness.kind", "reviewer.poster.kind", "reviewer.process.address_protected"}
    assert not kinds & set(out["effective"]) and kinds - {"vcs.provider"} == set(out["derived_refs"])
    assert "(GitLab)" not in out["templates"]["review"] and "gitlab.com" not in out["templates"]["review"]


def test_a_default_the_organization_reads_from_the_environment_is_withheld(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    project_yaml = config_dir / "projects" / "example-project" / "project.yaml"
    data = yaml.safe_load(project_yaml.read_text())
    data["defaults"] = {"poll_interval_seconds": "${HUSH}"}
    project_yaml.write_text(yaml.safe_dump(data))
    out = _loaded(config_dir, monkeypatch, HUSH="hush-4242")
    assert "hush-4242" not in json.dumps(out) and "defaults.max_parallel_builds" in out["effective"]


def test_a_template_never_carries_a_value_from_the_environment(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    out = _loaded(config_dir, monkeypatch, ('    owner: "your-org"', '    owner: "${OWNER}"'), OWNER="hush-org")
    assert "hush-org" not in json.dumps(out)
    assert "`<<FILL: owner/repo>>` on `github.com`" in out["templates"]["review"]


@pytest.mark.parametrize("clone_url,repo", [
    ("https://oauth2:${GITHUB_TOKEN}@gitlab.example.com/team/app.git", "`team/app`"),   # its path is a literal
    ("https://gitlab.example.com/${TEAM}/app.git", "`<<FILL: the project's path on GitLab>>`"),
    ("${CLONE}", "`<<FILL: the project's path on GitLab>>`"),
])
def test_a_gitlab_template_reads_only_the_literal_parts(tmp_path, monkeypatch, clone_url, repo):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    out = _loaded(config_dir, monkeypatch,
                  ('  provider: "github"', '  provider: "gitlab"\n  gitlab:\n    url: "${GITLAB_URL}"\n'
                                           '    project_id: "${PROJECT}"'),
                  ("https://${GITHUB_TOKEN}@github.com/your-org/your-repo.git", clone_url),
                  GITLAB_URL="https://hush.example.com", PROJECT="hush/app", TEAM="hush", CLONE="git@h:hush/x.git")
    assert "hush" not in json.dumps(out)
    assert f"{repo} on `<<FILL: the GitLab host>>`" in out["templates"]["review"]


@pytest.mark.parametrize("clone_url", [
    "https://bot:s3cr/etPw9@gitlab.example.com/team/app.git",   # a raw `/` ends the host early
    "bot:s3cretPw9@gitlab.example.com/team/app.git",             # no scheme
])
def test_a_fill_in_never_carries_a_url_credential(clone_url):
    vcs = VCSConfig(provider="gitlab", gitlab=GitLabConfig(url="https://bot:s3cr/etPw9@gitlab.example.com",
                                                           project_id="42"))
    fills = _fill_ins(vcs, GitConfig(clone_url=clone_url))
    assert fills["{repo}"] == "<<FILL: the project's path on GitLab>>" and fills["{host}"] == "<<FILL: the GitLab host>>"


def test_a_companion_says_whether_the_running_daemon_reads_it(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace("  process:\n", "  process:\n    doc_file: example-repo.review.md\n", 1))
    before = _svc(config_dir, projects).read("example-project", "example-repo")["companions"]
    assert before["review"]["live"] is False and before["address"]["live"] is False   # named on disk only
    _, projects = load_config(str(config_dir))
    after = _svc(config_dir, projects).read("example-project", "example-repo")["companions"]
    assert after["review"]["live"] is True and after["address"]["live"] is False


# --- the second review: one mask for everything sent ---

FAKE = "FAKEfake0123456789"
GHP = "gh" + "p_" + FAKE              # built from pieces: no secret scanner reads one in this file


def test_a_literal_secret_reused_through_an_anchor_is_hidden(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    out = _loaded(config_dir, monkeypatch,
                  ('    token: "${GITHUB_TOKEN}"', '    token: &gh plain-old-literal'),
                  ('    owner: "your-org"', '    owner: *gh'),
                  ('    helper_scripts: ["tools/review/*.py"]', '    helper_scripts: [*gh, "x plain-old-literal y"]'),
                  ('jira_repo_label: "example-repo"', 'jira_repo_label: *gh\nnotes: {a: *gh}'))
    assert "plain-old-literal" not in json.dumps(out)
    assert out["values"]["vcs.github.owner"] == HIDDEN
    assert out["values"]["reviewer.process.helper_scripts"] == [HIDDEN, f"x {HIDDEN} y"]
    assert out["unknown"] == [{"path": "notes", "text": f"notes:\n  a: {HIDDEN}\n"}]
    assert "tracker_label" in out["effective"] and out["effective"]["tracker_label"] == HIDDEN


def test_a_short_literal_secret_is_hidden_only_as_a_whole_value(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    out = _loaded(config_dir, monkeypatch,
                  ('    token: "${GITHUB_TOKEN}"', '    token: &gh rev'), ('    owner: "your-org"', '    owner: *gh'),
                  ("parallelism:\n", 'notes: [*gh, "a rev b"]\nparallelism:\n'))
    assert out["values"]["vcs.github.owner"] == HIDDEN
    assert out["values"]["reviewer.process.run_dir"] == "tools/review/runs/PR_{pr}"      # an ordinary word keeps it
    assert out["unknown"] == [{"path": "notes", "text": f"notes:\n- {HIDDEN}\n- a rev b\n"}]


def test_a_token_shape_is_hidden_in_every_value(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    out = _loaded(config_dir, monkeypatch,
                  ('  run_command: "./gradlew detekt"', f'  run_command: "GITHUB_TOKEN={FAKE} ./gradlew detekt"'),
                  ('    helper_scripts: ["tools/review/*.py"]',
                   f'    helper_scripts: ["PRIVATE-TOKEN: {FAKE}", "https://h.invalid/x?private_token={FAKE}", "a.py"]'),
                  ("parallelism:\n", f"old: {GHP}\ntokens: [{FAKE}]\nauthorization: {FAKE}\nparallelism:\n"))
    assert FAKE not in json.dumps(out)
    assert out["values"]["linting.run_command"] == f"GITHUB_TOKEN={HIDDEN} ./gradlew detekt"
    assert out["values"]["reviewer.process.helper_scripts"] == [
        f"PRIVATE-TOKEN: {HIDDEN}", f"https://h.invalid/x?private_token={HIDDEN}", "a.py"]


def test_a_key_that_holds_a_token_is_named_hidden_and_edited_by_hand(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    out = _loaded(config_dir, monkeypatch, ("parallelism:\n", f"{GHP}: 1\nparallelism:\n"))
    assert out["unknown"] == [{"path": HIDDEN, "text": f"{HIDDEN}: 1\n", "by_hand": True}]


def test_what_is_no_secret_stays_in_the_payload(tmp_path, monkeypatch):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    sha, uuid = "9bd8a3f0c1d2e3f405162738495a6b7c8d9e0f12", "123e4567-e89b-12d3-a456-426614174000"
    out = _loaded(config_dir, monkeypatch, ('    helper_scripts: ["tools/review/*.py"]',
                                            f'    helper_scripts: ["{sha}", "{uuid}", "/opt/tools/check.py"]'))
    assert out["values"]["reviewer.process.helper_scripts"] == [sha, uuid, "/opt/tools/check.py"]
    assert out["values"]["git.clone_url"] == "https://${GITHUB_TOKEN}@github.com/your-org/your-repo.git"


@pytest.mark.parametrize("text,shown", [
    (f'token: "${{VAR}}"  # was {GHP}\n', f'token: "${{VAR}}"  # was {HIDDEN}\n'),
    (f"# export GITHUB_TOKEN={GHP}\n", f"# export GITHUB_TOKEN={HIDDEN}\n"),
    ("tokens: [abc]\n", f"tokens: {HIDDEN}\n"), ("authorization: abc\n", f"authorization: {HIDDEN}\n"),
    (f'a: "gh\\x70_{FAKE}"\n', f"a: {HIDDEN}\n"),                         # an escape
    (f"a: 'it''s {GHP}'\n", f"a: {HIDDEN}\n"),
    ("max_total_tokens: 5\n", None), ("a: 9bd8a3f0c1d2e3f405162738495a6b7c8d9e0f12\n", None),
])
def test_the_yaml_text_is_masked(text, shown):
    assert redact_yaml_text(text) == (shown or text)


def test_a_date_or_a_number_json_cannot_hold_is_sent_as_text(tmp_path, monkeypatch):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text().replace('    owner: "your-org"', "    owner: 2024-01-02")
                    .replace("  quiet_minutes: 30", "  quiet_minutes: .inf"))
    values = _svc(config_dir, projects).read("example-project", "example-repo")["values"]
    assert values["vcs.github.owner"] == "2024-01-02\n" and values["reviewer.quiet_minutes"] == ".inf\n"


@pytest.mark.parametrize("value", ["2024-13-45", "!!int x", "!!bool x", "!!timestamp x", '!!int ""'])
def test_a_value_yaml_cannot_build_makes_the_file_unreadable_not_a_crash(tmp_path, monkeypatch, value):
    config_dir, projects = make_config(tmp_path, monkeypatch)
    path = repo_yaml(config_dir)
    path.write_text(path.read_text() + f"x: {value}\n")
    with pytest.raises(RepoFileError, match="is not valid YAML: edit it by hand"):
        _svc(config_dir, projects).read("example-project", "example-repo")


@pytest.mark.parametrize("text", [f"## Prepare\n\nuse {GHP}\n", "## Prepare\n\ncurl -H 'X: file-literal-0'\n"])
def test_a_companion_holding_a_token_or_a_literal_of_the_yaml_is_refused(tmp_path, monkeypatch, text):
    config_dir, _ = make_config(tmp_path, monkeypatch)
    repo_yaml(config_dir).with_name("example-repo.review.md").write_text(text)
    out = _loaded(config_dir, monkeypatch, ('    token: "${GITHUB_TOKEN}"', '    token: file-literal-0'))
    assert out["companions"]["review"]["refused"] == "it holds a password or a token, edit the file by hand"
    assert GHP not in json.dumps(out) and "file-literal-0" not in json.dumps(out)
