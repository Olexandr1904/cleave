import json
from pathlib import Path

import httpx
import pytest
import yaml
from starlette.applications import Starlette
from starlette.testclient import TestClient

from dashboard import setup_validate
from dashboard.setup_validate import build_validate_routes
from health.validators import ValidatorResult

FORGE_SECRET = "forge-secret-1"
BOT_SECRET = "bot-secret-2"

R5 = ("A ticket is taken for this repo only when it carries every trigger label of the project ({labels}) "
      "and also '{label}'.")
S5 = ('A repo\'s own skill must keep the contract in docs/skill-flow.md, section "A repo\'s own skill". '
      "A repo's own skill gets no plan review.")


def write_project(config_dir: Path, *, project="acme", trigger_labels=("ai-pipeline",),
                  repos=(("app", "app"),)) -> None:
    pdir = config_dir / "projects" / project
    (pdir / "repos").mkdir(parents=True, exist_ok=True)
    (pdir / "project.yaml").write_text(yaml.safe_dump({
        "project": {"id": project, "name": project.title()},
        "tracker": {"provider": "jira", "jira": {"trigger_labels": list(trigger_labels)}},
        "telegram": {"default_chat_id": "-100"},
    }))
    for repo, label in repos:
        (pdir / "repos" / f"{repo}.yaml").write_text(yaml.safe_dump({
            "repo": {"id": repo, "name": repo},
            "tracker_label": label,
            "vcs": {"provider": "github", "github": {"token": "${ACME_GITHUB_TOKEN}"}},
        }))


def make_client(config_dir: Path, *, global_chat_id="-100", global_bot_token=BOT_SECRET, environ=None):
    routes = build_validate_routes(config_dir=config_dir, global_chat_id=global_chat_id,
                                   global_bot_token=global_bot_token, environ=environ or {})
    return TestClient(Starlette(routes=routes))


@pytest.fixture
def config_dir(tmp_path):
    write_project(tmp_path)
    return tmp_path


@pytest.fixture
def client_with_config(config_dir):
    return make_client(config_dir)


def post(client, step, data):
    r = client.post("/api/projects/validate-step", json={"step": step, "data": data})
    assert r.status_code == 200
    return r.json()


def ok_result(name="github"):
    return ValidatorResult(ok=True, name=name, target="acme/app", reason="", fix_hint="")


@pytest.fixture
def forge(monkeypatch):
    """The forge's calls, recorded; check_github passes, validate_github gives main, no skills."""
    calls = {}

    async def check_github(token, owner, repo):
        calls["check_github"] = token
        return ok_result()

    async def check_gitlab(token, project_id, url="https://gitlab.com"):
        calls["check_gitlab"] = (token, project_id, url)
        return ok_result("gitlab")

    async def validate_github(token, owner, repo):
        calls["validate_github"] = token
        return {"success": True, "full_name": "acme/app", "default_branch": "main"}

    async def list_repo_skills(provider, token, *, branch, owner="", repo="", project_id="",
                               url="https://gitlab.com"):
        calls["list_repo_skills"] = (provider, token, branch, owner, repo, project_id)
        return calls.get("skills_result", {"success": True, "skills": []})

    monkeypatch.setattr(setup_validate.validators, "check_github", check_github)
    monkeypatch.setattr(setup_validate.validators, "check_gitlab", check_gitlab)
    monkeypatch.setattr(setup_validate.config_tools, "validate_github", validate_github)
    monkeypatch.setattr(setup_validate.config_tools, "list_repo_skills", list_repo_skills)
    return calls


GITHUB = {"provider": "github", "owner": "acme", "repo": "app", "url": "", "project_path": ""}


# --- trackers -----------------------------------------------------------------------------------------------


def test_trello_gives_its_lists(client_with_config, monkeypatch):
    async def check_trello(api_key, token, board_id):
        return ValidatorResult(ok=True, name="trello", target=board_id, reason="", fix_hint="",
                               extra={"lists": [{"id": "L1", "name": "To Do"}]})

    monkeypatch.setattr(setup_validate.validators, "check_trello", check_trello)
    body = post(client_with_config, "trello", {"api_key": "k", "token": "t", "board_id": "board-1"})
    assert body == {"ok": True, "checks": [{"name": "trello", "ok": True, "reason": "", "fix_hint": ""}],
                    "lists": [{"id": "L1", "name": "To Do"}]}


@pytest.mark.parametrize("passed", [True, False])
def test_jira_notes_an_organization_that_reads_the_same_jira_project(tmp_path, monkeypatch, passed):
    """A note, not an error: it comes with the check's answer, passed or not."""
    pdir = tmp_path / "projects" / "initech"
    pdir.mkdir(parents=True)
    (pdir / "project.yaml").write_text(yaml.safe_dump({
        "project": {"id": "initech"},
        "tracker": {"provider": "jira", "jira": {"url": "https://initech.atlassian.net", "project_key": "SHOP"}}}))

    async def check_jira(url, email, token, project_key):
        return ValidatorResult(ok=passed, name="jira", target=project_key, reason="" if passed else "401",
                               fix_hint="")

    monkeypatch.setattr(setup_validate.validators, "check_jira", check_jira)
    client = make_client(tmp_path)
    data = {"url": "https://Initech.atlassian.net", "email": "bot@example.com", "token": "t", "project_key": "SHOP"}
    body = post(client, "jira", data)
    assert body["ok"] is passed
    assert body["note"] == "Organization initech also reads SHOP: your assigned tickets will be listed in both Unsorted columns."
    assert post(client, "jira", {**data, "project_key": "POS"})["note"] == ""
    assert post(client, "jira", {**data, "url": "https://other.atlassian.net"})["note"] == ""


# --- identity -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("org", [{"mode": "new_project", "project_id": "beta", "display_name": "Beta"},
                                 {"mode": "add_repo", "project_id": "acme"}])
@pytest.mark.parametrize("repo", [{"repo_id": "app", "repo_display_name": "App"},
                                  {"repo_id": "Web!", "repo_display_name": "${X}"},
                                  {"repo_id": "../x", "repo_display_name": "X"},
                                  {"repo_id": "", "repo_display_name": ""}, {}])
def test_identity_leaves_the_repo_to_the_repository_step(client_with_config, org, repo):
    """The repo id and name are the Repository step's (repo_label): taken, malformed or not given yet, they do not
    hold the Organization step."""
    mode, identity = org["mode"], {k: v for k, v in org.items() if k != "mode"}
    body = post(client_with_config, "identity", {"mode": mode, "identity": {**identity, **repo}})
    assert body == {"ok": True, "errors": {}}


def test_identity_reports_a_taken_project_id(client_with_config):
    body = post(client_with_config, "identity", {
        "mode": "new_project",
        "identity": {"project_id": "acme", "display_name": "Acme", "repo_id": "web", "repo_display_name": "Web"},
    })
    assert body["ok"] is False
    assert list(body["errors"]) == ["identity.project_id"]


def test_identity_that_is_free_passes(client_with_config):
    body = post(client_with_config, "identity", {
        "mode": "add_repo", "identity": {"project_id": "acme", "repo_id": "web", "repo_display_name": "Web"},
    })
    assert body == {"ok": True, "errors": {}}


def test_identity_with_a_bad_slug_gives_the_shape_error(client_with_config):
    body = post(client_with_config, "identity", {
        "mode": "new_project", "identity": {"project_id": "Beta!", "display_name": "Beta", "repo_id": "Web!"},
    })
    assert body["ok"] is False
    assert list(body["errors"]) == ["identity.project_id"]


def test_identity_reports_an_organization_without_a_telegram_chat(config_dir):
    project_yaml = config_dir / "projects" / "acme" / "project.yaml"
    project = yaml.safe_load(project_yaml.read_text())
    del project["telegram"]
    project_yaml.write_text(yaml.safe_dump(project))
    body = post(make_client(config_dir, global_chat_id=""), "identity", {
        "mode": "add_repo", "identity": {"project_id": "acme", "repo_id": "app", "repo_display_name": "App"},
    })
    assert body == {"ok": False, "errors": {"identity.project_id": (
        "Organization 'acme' has no Telegram chat and global.yaml has none (telegram.default_chat_id): "
        "a repo added to it would not be served.")}}


# --- vcs ----------------------------------------------------------------------------------------------------


def test_vcs_adds_githubs_default_branch(client_with_config, forge):
    body = post(client_with_config, "vcs", {**GITHUB, "token": FORGE_SECRET})
    assert body["ok"] is True
    assert body["default_branch"] == "main"
    assert forge["check_github"] == FORGE_SECRET


def test_vcs_passes_on_no_default_branch_that_is_not_a_plain_name(client_with_config, forge, monkeypatch):
    async def hidden(token, owner, repo):
        return {"success": True, "full_name": "acme/app",
                "default_branch": "main" + "\u2800" * 80 + "${ACME_GITLAB_TOKEN}"}

    monkeypatch.setattr(setup_validate.config_tools, "validate_github", hidden)
    body = post(client_with_config, "vcs", {**GITHUB, "token": FORGE_SECRET})
    assert body["ok"] is True and "default_branch" not in body


def test_vcs_without_githubs_branch_when_the_second_call_fails(client_with_config, forge, monkeypatch):
    async def failing(token, owner, repo):
        return {"success": False, "error": "GitHub returned HTTP 500 for acme/app"}

    monkeypatch.setattr(setup_validate.config_tools, "validate_github", failing)
    body = post(client_with_config, "vcs", {**GITHUB, "token": FORGE_SECRET})
    assert body["ok"] is True
    assert "default_branch" not in body


def test_vcs_on_gitlab_passes_the_project_path(client_with_config, forge):
    body = post(client_with_config, "vcs", {"provider": "gitlab", "owner": "", "repo": "",
                                            "url": "https://gitlab.example.com", "project_path": "acme/app",
                                            "token": FORGE_SECRET})
    assert body["ok"] is True
    assert "default_branch" not in body
    assert forge["check_gitlab"] == (FORGE_SECRET, "acme/app", "https://gitlab.example.com")


def test_vcs_with_a_borrowed_token_reads_that_repos_variable(config_dir, forge):
    client = make_client(config_dir, environ={"ACME_GITHUB_TOKEN": FORGE_SECRET})
    body = post(client, "vcs", {**GITHUB, "token_from": {"project_id": "acme", "repo_id": "app"}})
    assert body["ok"] is True
    assert forge["check_github"] == FORGE_SECRET


def test_vcs_with_a_borrowed_token_that_is_unset_is_refused(config_dir, forge):
    client = make_client(config_dir, environ={})
    body = post(client, "vcs", {**GITHUB, "token_from": {"project_id": "acme", "repo_id": "app"}})
    assert body["ok"] is False
    assert body["checks"][0]["reason"] == "ACME_GITHUB_TOKEN is not set in the daemon's environment"
    assert "check_github" not in forge


def test_vcs_borrowing_from_a_repo_without_a_token_variable_is_refused(config_dir, forge):
    write_project(config_dir, repos=(("app", "app"),))
    (config_dir / "projects" / "acme" / "repos" / "app.yaml").write_text(yaml.safe_dump({
        "repo": {"id": "app"}, "tracker_label": "app",
        "vcs": {"provider": "github", "github": {"token": "literal"}}}))
    client = make_client(config_dir, environ={"ACME_GITHUB_TOKEN": FORGE_SECRET})
    body = post(client, "vcs", {**GITHUB, "token_from": {"project_id": "acme", "repo_id": "app"}})
    assert body["ok"] is False
    assert "check_github" not in forge


def write_gitlab_source(config_dir: Path, url: str | None) -> None:
    """Repo 'app' of acme keeps a GitLab token variable, with `url` as its vcs.gitlab.url (None: absent)."""
    gitlab = {"token": "${ACME_GITLAB_TOKEN}", **({"url": url} if url is not None else {})}
    (config_dir / "projects" / "acme" / "repos" / "app.yaml").write_text(yaml.safe_dump({
        "repo": {"id": "app"}, "tracker_label": "app", "vcs": {"provider": "gitlab", "gitlab": gitlab}}))


def borrowed_gitlab(url, **extra):
    return {"provider": "gitlab", "owner": "", "repo": "", "url": url, "project_path": "acme/web",
            "token_from": {"project_id": "acme", "repo_id": "app"}, **extra}


FOREIGN = "repo 'app' has its token for gitlab.example.com, not for evil.example.net"


def test_vcs_sends_a_borrowed_gitlab_token_to_no_other_host(config_dir, forge):
    write_gitlab_source(config_dir, "https://gitlab.example.com")
    client = make_client(config_dir, environ={"ACME_GITLAB_TOKEN": FORGE_SECRET})
    body = post(client, "vcs", borrowed_gitlab("https://evil.example.net"))
    assert body["ok"] is False
    assert body["checks"][0]["reason"] == FOREIGN
    assert "check_gitlab" not in forge


def test_skills_send_a_borrowed_gitlab_token_to_no_other_host(config_dir, forge):
    write_gitlab_source(config_dir, "https://gitlab.example.com")
    client = make_client(config_dir, environ={"ACME_GITLAB_TOKEN": FORGE_SECRET})
    body = post(client, "skills", borrowed_gitlab("https://evil.example.net", default_branch="main"))
    assert body["outcome"] == "failed"
    assert body["line"] == f"Could not look for the repo's own skills: {FOREIGN}."
    assert "list_repo_skills" not in forge


def test_a_borrowed_gitlab_token_goes_to_its_host_in_other_letters(config_dir, forge):
    write_gitlab_source(config_dir, "https://gitlab.example.com")
    client = make_client(config_dir, environ={"ACME_GITLAB_TOKEN": FORGE_SECRET})
    body = post(client, "vcs", borrowed_gitlab("https://GitLab.Example.COM"))
    assert body["ok"] is True
    assert forge["check_gitlab"][0] == FORGE_SECRET


NOT_HTTPS = "must be an https URL with a host that can be read and no user or password"


@pytest.mark.parametrize("url", ["http://gitlab.example.com", "https://user:pw@gitlab.example.com",
                                 "https://user@gitlab.example.com", "https://[bad", "https://tok/en@gitlab.example.com",
                                 "https://gitlab.example.com:x"])
@pytest.mark.parametrize("borrowed", [False, True])
@pytest.mark.parametrize("step", ["vcs", "skills"])
def test_a_gitlab_url_that_is_not_plain_https_gets_no_token(config_dir, forge, url, borrowed, step):
    write_gitlab_source(config_dir, "https://gitlab.example.com")
    client = make_client(config_dir, environ={"ACME_GITLAB_TOKEN": FORGE_SECRET})
    data = (borrowed_gitlab(url) if borrowed else
            {"provider": "gitlab", "owner": "", "repo": "", "url": url, "project_path": "acme/web",
             "token": FORGE_SECRET})
    body = post(client, step, {**data, "default_branch": "main"})
    if step == "vcs":
        assert body["ok"] is False and body["checks"][0]["reason"] == NOT_HTTPS
    else:
        assert body["outcome"] == "failed"
        assert body["line"] == f"Could not look for the repo's own skills: {NOT_HTTPS}."
    assert "check_gitlab" not in forge and "list_repo_skills" not in forge


@pytest.mark.parametrize("source_url", ["https://bot:pw1#pw2@gitlab.example.com",
                                        "https://bot:pw1/pw2@gitlab.example.com",
                                        "https://bot:pw1?pw2@gitlab.example.com",
                                        "https://bot:12#pw2@gitlab.example.com",
                                        "https://bot:pw1@gitlab.example.com:port", "https://[bad"])
def test_a_borrowed_token_whose_host_cannot_be_read_is_sent_nowhere(config_dir, forge, source_url):
    write_gitlab_source(config_dir, source_url)
    client = make_client(config_dir, environ={"ACME_GITLAB_TOKEN": FORGE_SECRET})
    r = client.post("/api/projects/validate-step",
                    json={"step": "vcs", "data": borrowed_gitlab("https://gitlab.example.com")})
    assert r.status_code == 200 and r.json()["checks"][0]["reason"] == (
        "repo 'app' has its token for a URL whose host cannot be read, not for gitlab.example.com")
    for secret in ("bot", "pw1", "pw2", "12"):
        assert secret not in r.text
    assert "check_gitlab" not in forge


@pytest.mark.parametrize("source_url", [None, ""])
def test_a_borrowed_gitlab_token_without_a_source_url_goes_only_to_gitlab_com(config_dir, forge, source_url):
    write_gitlab_source(config_dir, source_url)
    client = make_client(config_dir, environ={"ACME_GITLAB_TOKEN": FORGE_SECRET})
    assert post(client, "vcs", borrowed_gitlab("https://gitlab.com"))["ok"] is True
    refused = post(client, "vcs", borrowed_gitlab("https://gitlab.example.com"))
    assert refused["checks"][0]["reason"] == "repo 'app' has its token for gitlab.com, not for gitlab.example.com"


@pytest.mark.parametrize("token_from, reason", [
    ({"repo_id": "app"}, "token_from needs an organization"),
    ({"project_id": "acme"}, "organization 'acme' has no shared token"),
    ({"project_id": "acme", "repo_id": ""}, "organization 'acme' has no shared token"),
    ({"project_id": "ghost", "repo_id": "app"}, "no organization 'ghost'"),
])
def test_a_token_from_without_a_project_or_a_shared_token_is_answered(config_dir, forge, token_from, reason):
    client = make_client(config_dir, environ={"ACME_GITHUB_TOKEN": FORGE_SECRET})
    vcs = post(client, "vcs", {**GITHUB, "token_from": token_from})
    assert vcs["ok"] is False
    assert vcs["checks"][0]["reason"] == reason
    skills = post(client, "skills", {**GITHUB, "token_from": token_from, "default_branch": "main"})
    assert skills["outcome"] == "failed"
    assert forge == {}


def write_initech(config_dir: Path) -> None:
    """Organization initech: label-free, with a shared GitLab token in its project.yaml."""
    pdir = config_dir / "projects" / "initech"
    (pdir / "repos").mkdir(parents=True)
    (pdir / "project.yaml").write_text(yaml.safe_dump({
        "project": {"id": "initech", "name": "Initech"},
        "tracker": {"provider": "jira", "jira": {"trigger_labels": []}},
        "vcs": {"provider": "gitlab", "gitlab": {"url": "https://gitlab.initech.example.com", "token": "${INITECH_GITLAB_TOKEN}"}},
    }))


INITECH_REPO = {"provider": "gitlab", "url": "https://gitlab.initech.example.com", "project_path": "team/app",
              "token_from": {"project_id": "initech"}}


def test_the_vcs_check_uses_the_org_token(config_dir, forge):
    write_initech(config_dir)
    client = make_client(config_dir, environ={"INITECH_GITLAB_TOKEN": "t"})
    assert post(client, "vcs", INITECH_REPO)["ok"] is True
    assert forge["check_gitlab"] == ("t", "team/app", "https://gitlab.initech.example.com")
    forge.clear()
    other = post(client, "vcs", {**INITECH_REPO, "url": "https://gitlab.example.com"})
    assert other["ok"] is False
    assert other["checks"][0]["reason"] == (
        "organization 'initech' has its token for gitlab.initech.example.com, not for gitlab.example.com")
    github = post(client, "vcs", {**GITHUB, "token_from": {"project_id": "initech"}})
    assert github["checks"][0]["reason"] == "organization 'initech' has no shared token"
    unset = post(make_client(config_dir, environ={}), "vcs", INITECH_REPO)
    assert unset["checks"][0]["reason"] == "INITECH_GITLAB_TOKEN is not set in the daemon's environment"
    assert forge == {}


# --- repo_label ---------------------------------------------------------------------------------------------


def add_repo_with_label(label):
    return {"mode": "add_repo", "identity": {"project_id": "acme", "repo_id": "web", "repo_display_name": "Web"},
            "vcs": {"tracker_label": label}}


def test_repo_label_gives_r4_and_the_r5_note(client_with_config):
    taken = post(client_with_config, "repo_label", add_repo_with_label("app"))
    assert taken == {"ok": False, "errors": {"vcs.tracker_label": "Label 'app' already routes tickets to repo 'app'."},
                     "note": ""}

    free = post(client_with_config, "repo_label", add_repo_with_label("web"))
    assert free == {"ok": True, "errors": {}, "note": R5.format(labels="ai-pipeline", label="web")}


@pytest.mark.parametrize("data", [
    add_repo_with_label("web"),
    {"mode": "new_project", "identity": {"project_id": "beta", "display_name": "Beta"},
     "tracker": {"provider": "jira", "jira": {"trigger_labels": ["ai-pipeline"]}}, "vcs": {"tracker_label": "web"}},
])
def test_repo_label_reports_a_taken_repo_id(client_with_config, data):
    """The repo id is the Repository step's: one any organization has is refused there."""
    body = post(client_with_config, "repo_label", {
        **data, "identity": {**data["identity"], "repo_id": "app", "repo_display_name": "App"}})
    assert body == {"ok": False, "errors": {"identity.repo_id": (
        "Repo ID 'app' is taken (projects/acme/repos/app.yaml). "
        "Two projects that share a repo ID are not served by the skill flow.")}, "note": ""}


def test_repo_label_that_is_a_trigger_label_has_no_note(client_with_config):
    body = post(client_with_config, "repo_label", add_repo_with_label("ai-pipeline"))
    assert body == {"ok": True, "errors": {}, "note": ""}


def test_repo_label_of_a_new_project_before_its_telegram_step(tmp_path):
    client = make_client(tmp_path, global_chat_id="")
    body = post(client, "repo_label", {
        "mode": "new_project",
        "identity": {"project_id": "beta", "display_name": "Beta", "repo_id": "app", "repo_display_name": "App"},
        "tracker": {"provider": "jira", "jira": {"trigger_labels": ["ai-pipeline"]}},
        "vcs": {"tracker_label": "app"},
    })
    assert body == {"ok": True, "errors": {}, "note": R5.format(labels="ai-pipeline", label="app")}


@pytest.mark.parametrize("data, path", [
    ({"identity": {"project_id": "acme", "repo_id": "web", "repo_display_name": "Web"},
      "vcs": {"tracker_label": "web"}}, "mode"),
    ({"mode": "add_repo", "vcs": {"tracker_label": "web"}}, "identity.project_id"),
    ({"mode": "add_repo", "identity": {"project_id": "acme", "repo_display_name": "Web"},
      "vcs": {"tracker_label": "web"}}, "identity.repo_id"),
    ({"mode": "add_repo", "identity": {"project_id": "acme", "repo_id": "Web!", "repo_display_name": "Web"},
      "vcs": {"tracker_label": "web"}}, "identity.repo_id"),
    ({"mode": "add_repo", "identity": {"project_id": "acme", "repo_id": "web"},
      "vcs": {"tracker_label": "web"}}, "identity.repo_display_name"),
    ({"mode": "add_repo", "identity": {"project_id": "../x", "repo_id": "web", "repo_display_name": "Web"},
      "vcs": {"tracker_label": "web"}}, "identity.project_id"),
])
def test_a_malformed_repo_label_request_is_answered(client_with_config, data, path):
    body = post(client_with_config, "repo_label", data)
    assert body["ok"] is False
    assert path in body["errors"]
    assert body["note"] == ""


def test_an_empty_repo_label_is_required(client_with_config):
    body = post(client_with_config, "repo_label", add_repo_with_label(""))
    assert body == {"ok": False, "errors": {"vcs.tracker_label": "required"}, "note": ""}


def test_a_label_free_org_takes_no_repo_label(config_dir):
    write_initech(config_dir)
    client = make_client(config_dir)
    identity = {"project_id": "initech", "repo_id": "web", "repo_display_name": "Web"}
    assert post(client, "repo_label", {"mode": "add_repo", "identity": identity, "vcs": {}}) == {
        "ok": True, "errors": {}, "note": ""}
    labelled = post(client, "repo_label", {"mode": "add_repo", "identity": identity, "vcs": {"tracker_label": "web"}})
    assert labelled == {"ok": False, "errors": {"vcs.tracker_label": "a label-free organization takes no repo label"},
                        "note": ""}


# --- skills -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("result, outcome, line", [
    ({"success": True, "skills": []}, "none", "The repo has no skills of its own (.claude/skills/ on main). Cleave's skills will be used: cleave:fix-this for bugs, cleave:implement-this for tasks."),
    ({"success": True, "skills": ["fix-bug", "do-task"]}, "some", "The repo has skills of its own on main: fix-bug, do-task."),
    ({"success": False, "error": "GitHub returned HTTP 500 for .claude in acme/app at 'main'"}, "failed",
     "Could not look for the repo's own skills: GitHub returned HTTP 500 for .claude in acme/app at 'main'."),
])
def test_skills_outcomes(client_with_config, forge, result, outcome, line):
    forge["skills_result"] = result
    body = post(client_with_config, "skills", {**GITHUB, "token": FORGE_SECRET, "default_branch": "main"})
    assert body == {"ok": True, "outcome": outcome, "skills": result.get("skills", []), "line": line,
                    "contract": "" if outcome == "none" else S5}
    assert forge["list_repo_skills"] == ("github", FORGE_SECRET, "main", "acme", "app", "")


def test_a_failed_look_is_never_none(config_dir, forge):
    forge["skills_result"] = {"success": False, "error": "GitHub returned HTTP 404 for acme/app", "skills": []}
    body = post(make_client(config_dir), "skills", {**GITHUB, "token": FORGE_SECRET, "default_branch": "main"})
    assert body["outcome"] == "failed"
    assert body["ok"] is True

    unset = post(make_client(config_dir, environ={}), "skills",
                 {**GITHUB, "token_from": {"project_id": "acme", "repo_id": "app"}, "default_branch": "main"})
    assert unset["outcome"] == "failed"
    assert unset["line"] == ("Could not look for the repo's own skills: "
                             "ACME_GITHUB_TOKEN is not set in the daemon's environment.")


def test_skills_on_gitlab_look_at_the_project_path(client_with_config, forge):
    post(client_with_config, "skills", {"provider": "gitlab", "owner": "", "repo": "",
                                        "url": "https://gitlab.example.com", "project_path": "acme/app",
                                        "token": FORGE_SECRET, "default_branch": "develop"})
    assert forge["list_repo_skills"] == ("gitlab", FORGE_SECRET, "develop", "", "", "acme/app")


# --- telegram -----------------------------------------------------------------------------------------------


class FakeTelegram:
    """httpx.AsyncClient stand-in: records the request, answers `reply` or raises `error`."""
    sent: list = []
    reply: dict = {"ok": True}
    error: Exception | None = None

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, json):
        FakeTelegram.sent.append((url, json))
        if FakeTelegram.error is not None:
            raise FakeTelegram.error
        return httpx.Response(200, json=FakeTelegram.reply)


@pytest.fixture
def telegram(monkeypatch):
    FakeTelegram.sent, FakeTelegram.reply, FakeTelegram.error = [], {"ok": True}, None
    monkeypatch.setattr(setup_validate.httpx, "AsyncClient", FakeTelegram)
    return FakeTelegram


def test_telegram_without_any_chat_is_refused(tmp_path, telegram):
    body = post(make_client(tmp_path, global_chat_id=""), "telegram", {"token": BOT_SECRET})
    assert body["ok"] is False
    assert body["checks"][0]["reason"] == (
        "No Telegram chat: give one here, or set telegram.default_chat_id in global.yaml.")
    assert telegram.sent == []


def test_telegram_without_any_bot_is_refused(tmp_path, telegram):
    body = post(make_client(tmp_path, global_bot_token=""), "telegram", {"chat_id": "-200"})
    assert body["ok"] is False
    assert body["checks"][0]["reason"] == (
        "No Telegram bot: give a bot token here, or set telegram.bot_token in global.yaml.")
    assert telegram.sent == []


def test_telegram_uses_the_globals_when_the_step_gives_none(tmp_path, telegram):
    body = post(make_client(tmp_path, global_chat_id="-100", global_bot_token=BOT_SECRET), "telegram", {})
    assert body["ok"] is True
    url, sent = telegram.sent[0]
    assert url == f"https://api.telegram.org/bot{BOT_SECRET}/sendMessage"
    assert sent["chat_id"] == "-100"


def test_telegram_prefers_the_steps_values(tmp_path, telegram):
    post(make_client(tmp_path), "telegram", {"token": "step-bot", "chat_id": "-200"})
    url, sent = telegram.sent[0]
    assert "step-bot" in url
    assert sent["chat_id"] == "-200"


def test_telegram_that_telegram_refuses_gives_its_description(tmp_path, telegram):
    telegram.reply = {"ok": False, "description": "Bad Request: chat not found"}
    body = post(make_client(tmp_path), "telegram", {})
    assert body["ok"] is False
    assert body["checks"][0]["reason"] == "Bad Request: chat not found"


def test_a_telegram_request_that_raises_does_not_quote_the_bot_token(tmp_path, telegram):
    telegram.error = httpx.ConnectError(f"cannot reach https://api.telegram.org/bot{BOT_SECRET}/sendMessage")
    r = make_client(tmp_path).post("/api/projects/validate-step", json={"step": "telegram", "data": {}})
    assert BOT_SECRET not in r.text
    assert r.json()["checks"][0]["reason"] == "ConnectError"


def test_telegram_globals_reads_what_it_was_given(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "env-bot")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-1")

    def globals_of(**kwargs):
        return make_client(tmp_path, **kwargs).get("/api/projects/telegram-globals").json()

    assert globals_of(global_chat_id="", global_bot_token="") == {
        "has_bot": False, "has_chat": False, "has_global": False}
    assert globals_of(global_chat_id="-100", global_bot_token="") == {
        "has_bot": False, "has_chat": True, "has_global": False}
    assert globals_of(global_chat_id="-100", global_bot_token=BOT_SECRET) == {
        "has_bot": True, "has_chat": True, "has_global": True}


# --- secrets ------------------------------------------------------------------------------------------------


def test_no_answer_holds_the_token(config_dir, forge, telegram, monkeypatch):
    async def echoing_check(token, owner, repo):
        return ValidatorResult(ok=False, name="github", target="acme/app", reason="HTTP 401", fix_hint="")

    client = make_client(config_dir, environ={"ACME_GITHUB_TOKEN": FORGE_SECRET}, global_bot_token=FORGE_SECRET)
    borrowed = {"token_from": {"project_id": "acme", "repo_id": "app"}}
    answers = [
        post(client, "identity", {"mode": "add_repo",
                                  "identity": {"project_id": "acme", "repo_id": "web", "repo_display_name": "W"},
                                  "vcs": {"token": FORGE_SECRET}}),
        post(client, "vcs", {**GITHUB, "token": FORGE_SECRET}),
        post(client, "vcs", {**GITHUB, **borrowed}),
        post(client, "skills", {**GITHUB, "token": FORGE_SECRET, "default_branch": "main"}),
        post(client, "skills", {**GITHUB, **borrowed, "default_branch": "main"}),
        post(client, "repo_label", {**add_repo_with_label("web"), "vcs": {"tracker_label": "web",
                                                                          "token": FORGE_SECRET}}),
        post(client, "telegram", {"token": FORGE_SECRET, "chat_id": "-100"}),
    ]
    monkeypatch.setattr(setup_validate.validators, "check_github", echoing_check)
    answers.append(post(client, "vcs", {**GITHUB, "token": FORGE_SECRET}))
    telegram.reply = {"ok": False, "description": "Unauthorized"}
    answers.append(post(client, "telegram", {"token": FORGE_SECRET, "chat_id": "-100"}))
    assert FORGE_SECRET not in json.dumps(answers)
    assert FORGE_SECRET not in client.get("/api/projects/telegram-globals").text
