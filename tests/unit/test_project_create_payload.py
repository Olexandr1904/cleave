import copy
import json
from pathlib import Path

import pytest
import yaml

from config.config_loader import load_config
from dashboard.project_create_payload import (
    MODES,
    PayloadValidationError,
    borrowed_token_refusal,
    check_against_config,
    derive_env_vars,
    existing_projects,
    forge_token_var,
    raw_label_free,
    redacted,
    telegram_language,
    validate_payload,
)
from orchestrator.skillflow.labelfree import is_label_free

JIRA_SECRET = "jira-secret-1"
FORGE_SECRET = "forge-secret-2"
BOT_SECRET = "bot-secret-3"

R5 = ("A ticket is taken for this repo only when it carries every trigger label of the project ({labels}) "
      "and also '{label}'.")


def jira_tracker(labels=("ai-pipeline",)):
    return {
        "provider": "jira",
        "jira": {
            "url": "https://tracker.example.com",
            "project_key": "ACME",
            "email": "bot@example.com",
            "token": JIRA_SECRET,
            "trigger_labels": list(labels),
            "ignore_labels": [],
            "statuses": {"todo": "To Do", "in_progress": "In Progress", "in_review": "In Review", "done": "Done"},
        },
    }


def trello_tracker():
    return {
        "provider": "trello",
        "trello": {
            "api_key": "trello-key-4",
            "token": "trello-token-5",
            "board_id": "board-1",
            "trigger_labels": ["ai-pipeline"],
            "ignore_labels": [],
            "lists": {"todo": "L1", "in_progress": "L2", "in_review": "L3", "done": "L4"},
        },
    }


def github_vcs(label="app", **extra):
    return {"provider": "github", "github": {"owner": "acme", "repo": "app"},
            "default_branch": "main", "tracker_label": label, **extra}


def new_project(label="app", trigger_labels=("ai-pipeline", "app"), **telegram):
    return {
        "mode": "new_project",
        "identity": {"project_id": "acme", "display_name": "Acme", "repo_id": "app", "repo_display_name": "App"},
        "tracker": jira_tracker(trigger_labels),
        "vcs": github_vcs(label, token=FORGE_SECRET),
        "telegram": telegram or {"bot_token": BOT_SECRET, "chat_id": "-100", "language": "en"},
    }


def add_repo(project="acme", repo="web", label="web", token=FORGE_SECRET, token_from_repo=None):
    vcs = github_vcs(label)
    if token is not None:
        vcs["token"] = token
    if token_from_repo is not None:
        vcs["token_from_repo"] = token_from_repo
    return {
        "mode": "add_repo",
        "identity": {"project_id": project, "repo_id": repo, "repo_display_name": "Web"},
        "vcs": vcs,
    }


def write_repo(config_dir: Path, project: str, repo: str, *, label: str, provider="github",
               token="${ACME_GITHUB_TOKEN}") -> None:
    repos = config_dir / "projects" / project / "repos"
    repos.mkdir(parents=True, exist_ok=True)
    (repos / f"{repo}.yaml").write_text(yaml.safe_dump({
        "repo": {"id": repo, "name": repo},
        "tracker_label": label,
        "vcs": {"provider": provider, provider: {"token": token}},
    }))


def config_with(config_dir: Path, *, project="acme", trigger_labels=("ai-pipeline",), chat_id="-100",
                repos=(("app", "app"),), vcs=None, jira=None) -> Path:
    """A config with one Jira project and its repos (repo id, tracker label); `vcs`: project.yaml's block, `jira`:
    more keys of its Jira section."""
    pdir = config_dir / "projects" / project
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "project.yaml").write_text(yaml.safe_dump({
        "project": {"id": project, "name": project.title()},
        "tracker": {"provider": "jira", "jira": {"token": "${ACME_JIRA_TOKEN}",
                                                 "trigger_labels": list(trigger_labels), **(jira or {})}},
        "telegram": {"default_chat_id": chat_id},
        **({"vcs": vcs} if vcs is not None else {}),
    }))
    for repo, label in repos:
        write_repo(config_dir, project, repo, label=label)
    return config_dir


def refusal(fn, *args, **kwargs) -> dict[str, str]:
    with pytest.raises(PayloadValidationError) as exc:
        fn(*args, **kwargs)
    return exc.value.field_errors


# --- validate_payload ---------------------------------------------------------------------------------------


def test_modes():
    assert MODES == ("new_project", "add_repo")


def test_a_new_project_payload_passes():
    validate_payload(new_project())


def test_a_new_trello_project_payload_passes():
    p = new_project()
    p["tracker"] = trello_tracker()
    validate_payload(p)


def test_an_add_repo_payload_passes():
    validate_payload(add_repo())


def test_an_add_repo_payload_that_borrows_a_token_passes():
    validate_payload(add_repo(token=None, token_from_repo="app"))


def test_a_gitlab_payload_passes():
    p = add_repo()
    p["vcs"] = {"provider": "gitlab", "gitlab": {"url": "https://gitlab.example.com", "project_path": "acme/app"},
                "default_branch": "main", "tracker_label": "web", "token": FORGE_SECRET}
    validate_payload(p)


def test_an_unknown_mode_is_refused():
    p = new_project()
    p["mode"] = "staged"
    assert "mode" in refusal(validate_payload, p)


def test_a_missing_mode_is_refused():
    p = new_project()
    del p["mode"]
    assert "mode" in refusal(validate_payload, p)


@pytest.mark.parametrize("key", ["project_id", "repo_id"])
@pytest.mark.parametrize("value", ["Bad Slug!", "acme\n", ""])
def test_ids_must_be_slugs(key, value):
    p = new_project()
    p["identity"][key] = value
    assert f"identity.{key}" in refusal(validate_payload, p)


def test_a_new_project_needs_a_display_name():
    p = new_project()
    del p["identity"]["display_name"]
    assert "identity.display_name" in refusal(validate_payload, p)


def test_add_repo_needs_no_display_name():
    p = add_repo()
    assert "display_name" not in p["identity"]
    validate_payload(p)


def test_add_repo_with_a_tracker_section_is_refused():
    p = add_repo()
    p["tracker"] = jira_tracker()
    assert "tracker" in refusal(validate_payload, p)


def test_add_repo_with_a_telegram_section_is_refused():
    p = add_repo()
    p["telegram"] = {"chat_id": "-100"}
    assert "telegram" in refusal(validate_payload, p)


def test_a_new_project_needs_a_tracker():
    p = new_project()
    del p["tracker"]
    assert "tracker.provider" in refusal(validate_payload, p)


def test_jira_trigger_labels_may_be_empty_trello_ones_may_not():
    p = new_project(trigger_labels=())
    del p["vcs"]["tracker_label"]
    validate_payload(p)
    t = _trello_project()
    t["tracker"]["trello"]["trigger_labels"] = []
    assert refusal(validate_payload, t) == {"tracker.trello.trigger_labels": "must be a non-empty list"}


def test_a_label_free_new_org_takes_no_repo_label():
    p = new_project(trigger_labels=())
    assert refusal(validate_payload, p) == {"vcs.tracker_label": "a label-free organization takes no repo label"}
    p["vcs"]["tracker_label"] = ""
    validate_payload(p)


def test_a_labelled_new_org_needs_one():
    p = new_project()
    del p["vcs"]["tracker_label"]
    assert refusal(validate_payload, p) == {"vcs.tracker_label": "required"}


def test_a_trello_list_is_required():
    p = new_project()
    p["tracker"] = trello_tracker()
    p["tracker"]["trello"]["lists"]["in_review"] = ""
    assert "tracker.trello.lists.in_review" in refusal(validate_payload, p)


def test_an_unknown_tracker_is_refused():
    p = new_project()
    p["tracker"]["provider"] = "linear"
    assert "tracker.provider" in refusal(validate_payload, p)


def test_a_legacy_top_level_jira_is_not_lifted():
    p = new_project()
    p["jira"] = p.pop("tracker")["jira"]
    assert "tracker.provider" in refusal(validate_payload, p)


def test_an_unknown_forge_is_refused():
    p = new_project()
    p["vcs"]["provider"] = "bitbucket"
    assert "vcs.provider" in refusal(validate_payload, p)


@pytest.mark.parametrize("key", ["owner", "repo"])
def test_github_fields_are_required(key):
    p = new_project()
    del p["vcs"]["github"][key]
    assert f"vcs.github.{key}" in refusal(validate_payload, p)


@pytest.mark.parametrize("key", ["default_branch", "tracker_label"])
def test_branch_and_label_are_required(key):
    p = new_project()
    del p["vcs"][key]
    assert f"vcs.{key}" in refusal(validate_payload, p)


def gitlab_payload(url="https://gitlab.example.com", path="acme/app"):
    p = new_project()
    p["vcs"] = {"provider": "gitlab", "gitlab": {"url": url, "project_path": path},
                "default_branch": "main", "tracker_label": "app", "token": FORGE_SECRET}
    return p


@pytest.mark.parametrize("url", ["http://gitlab.example.com", "https://user:pw@gitlab.example.com",
                                 "https://user@gitlab.example.com", "gitlab.example.com", "https://",
                                 "https://[bad", "https://tok/en@gitlab.example.com", "https://gitlab.example.com:x",
                                 "https://:8080", "https://@:443"])
def test_the_gitlab_url_is_https_without_credentials(url):
    assert refusal(validate_payload, gitlab_payload(url=url))["vcs.gitlab.url"] == (
        "must be an https URL with a host that can be read and no user or password")


def test_the_gitlab_project_path_is_not_a_numeric_id():
    errors = refusal(validate_payload, gitlab_payload(path="1234"))
    assert errors["vcs.gitlab.project_path"] == "the project's path, not its numeric id"


def test_the_gitlab_project_path_is_required():
    assert "vcs.gitlab.project_path" in refusal(validate_payload, gitlab_payload(path=""))


def test_both_token_and_token_from_repo_is_refused():
    assert "vcs.token" in refusal(validate_payload, add_repo(token=FORGE_SECRET, token_from_repo="app"))


def test_a_new_project_without_a_token_is_refused():
    p = new_project()
    del p["vcs"]["token"]
    assert refusal(validate_payload, p) == {"vcs.token": "required"}


def test_an_added_repo_may_name_no_token_by_its_shape():
    validate_payload(add_repo(token=None))


def test_token_from_repo_only_with_add_repo():
    p = new_project()
    del p["vcs"]["token"]
    p["vcs"]["token_from_repo"] = "app"
    assert "vcs.token_from_repo" in refusal(validate_payload, p)


@pytest.mark.parametrize("skills", [{"bug_skill": "fix-bug", "task_skill": "cleave:implement-this"},
                                    {"bug_skill": "plugin:skill_2"}, {}])
def test_good_skill_names_pass(skills):
    p = new_project()
    p["skills"] = skills
    validate_payload(p)


@pytest.mark.parametrize("name", ["-fix", "fix bug", "fix/bug", "", "cleave:other"])
def test_bad_skill_names_are_refused(name):
    p = new_project()
    p["skills"] = {"bug_skill": "fix-bug", "task_skill": name}
    assert "skills.task_skill" in refusal(validate_payload, p)


def test_an_unknown_language_is_refused():
    p = new_project(language="fr")
    assert "telegram.language" in refusal(validate_payload, p)


def test_telegram_fields_are_each_optional():
    validate_payload(new_project(language="uk"))
    p = new_project()
    del p["telegram"]
    validate_payload(p)


def test_telegram_language():
    assert telegram_language(new_project(language="uk")) == "uk"
    assert telegram_language(add_repo()) == ""


# --- check_against_config -----------------------------------------------------------------------------------


def test_a_free_new_project_has_no_refusal(tmp_path):
    assert check_against_config(new_project(), tmp_path, global_chat_id="") == {}


def test_a_new_project_that_is_on_disk_is_refused(tmp_path):
    errors = refusal(check_against_config, new_project(), config_with(tmp_path), global_chat_id="1")
    assert errors["identity.project_id"] == "Organization ID 'acme' is taken (projects/acme/project.yaml)."


def test_add_repo_to_a_project_not_on_disk_is_refused(tmp_path):
    errors = refusal(check_against_config, add_repo(project="other"), config_with(tmp_path), global_chat_id="1")
    assert errors == {"identity.project_id": "no such organization"}


def test_add_repo_to_a_project_without_any_chat_is_refused(tmp_path):
    config = config_with(tmp_path, chat_id="")
    errors = refusal(check_against_config, add_repo(), config, global_chat_id="")
    assert errors["identity.project_id"] == (
        "Organization 'acme' has no Telegram chat and global.yaml has none (telegram.default_chat_id): "
        "a repo added to it would not be served.")


def test_the_shape_refusals_name_the_organization():
    p = add_repo()
    p["tracker"], p["telegram"] = jira_tracker(), {"chat_id": "-100"}
    errors = refusal(validate_payload, p)
    assert errors["tracker"] == errors["telegram"] == (
        "a repo added to an organization that exists takes the organization's")
    borrowing = new_project()
    borrowing["vcs"]["token_from_repo"] = "app"
    del borrowing["vcs"]["token"]
    assert refusal(validate_payload, borrowing) == {
        "vcs.token_from_repo": "only for a repo added to an organization that exists"}


def test_add_repo_to_a_project_without_a_chat_passes_with_a_global_chat(tmp_path):
    config = config_with(tmp_path, chat_id="", trigger_labels=["ai-pipeline", "web"])
    assert check_against_config(add_repo(), config, global_chat_id="-1") == {}


@pytest.mark.parametrize("make", [lambda: add_repo(repo="app", label="other"), lambda: new_project()])
def test_a_repo_id_taken_in_any_project_is_refused(tmp_path, make):
    config = config_with(tmp_path, project="beta", repos=[("app", "app")])
    config_with(tmp_path, project="acme", repos=[])
    payload = make()
    if payload["mode"] == "new_project":
        payload["identity"]["project_id"] = "gamma"
    errors = refusal(check_against_config, payload, config, global_chat_id="1")
    assert errors["identity.repo_id"] == (
        "Repo ID 'app' is taken (projects/beta/repos/app.yaml). "
        "Two projects that share a repo ID are not served by the skill flow.")


def test_a_label_another_repo_of_the_project_has_is_refused(tmp_path):
    errors = refusal(check_against_config, add_repo(label="app"), config_with(tmp_path), global_chat_id="1")
    assert errors["vcs.tracker_label"] == "Label 'app' already routes tickets to repo 'app'."


@pytest.mark.parametrize("provider, token", [("github", "${A_GITHUB_TOKEN} "), ("github", "plain"),
                                             ("gitlab", "${A_GITLAB_TOKEN}")])
def test_a_token_from_a_repo_without_a_variable_of_the_forge_is_refused(tmp_path, provider, token):
    config = config_with(tmp_path, repos=[])
    write_repo(config, "acme", "app", label="app", provider=provider, token=token)
    errors = refusal(check_against_config, add_repo(token=None, token_from_repo="app"), config, global_chat_id="1")
    assert errors["vcs.token_from_repo"] == "repo 'app' has no github token variable"


def test_a_token_from_a_repo_not_in_the_project_is_refused(tmp_path):
    config = config_with(tmp_path)
    errors = refusal(check_against_config, add_repo(token=None, token_from_repo="nope"), config,
                     global_chat_id="1")
    assert errors["vcs.token_from_repo"] == "repo 'nope' has no github token variable"


def gitlab_source(config_dir: Path, url: str | None) -> Path:
    """A project whose repo 'app' keeps a GitLab token variable, with `url` as its vcs.gitlab.url (None: absent)."""
    config = config_with(config_dir, repos=[])
    gitlab = {"token": "${ACME_GITLAB_TOKEN}", **({"url": url} if url is not None else {})}
    (config / "projects" / "acme" / "repos").mkdir()
    (config / "projects" / "acme" / "repos" / "app.yaml").write_text(yaml.safe_dump({
        "repo": {"id": "app"}, "tracker_label": "app", "vcs": {"provider": "gitlab", "gitlab": gitlab}}))
    return config


def borrowing_gitlab(url: str) -> dict:
    p = add_repo(token=None, token_from_repo="app")
    p["vcs"] = {**p["vcs"], "provider": "gitlab", "gitlab": {"url": url, "project_path": "acme/web"}}
    del p["vcs"]["github"]
    return p


def test_a_borrowed_gitlab_token_for_another_host_is_refused(tmp_path):
    config = gitlab_source(tmp_path, "https://gitlab.example.com")
    errors = refusal(check_against_config, borrowing_gitlab("https://evil.example.net"), config, global_chat_id="1")
    assert errors == {"vcs.token_from_repo":
                      "repo 'app' has its token for gitlab.example.com, not for evil.example.net"}


def test_a_borrowed_gitlab_token_for_its_host_in_other_letters_passes(tmp_path):
    config = gitlab_source(tmp_path, "https://gitlab.example.com:8443/")
    check_against_config(borrowing_gitlab("https://GitLab.Example.com:8443"), config, global_chat_id="1")
    errors = refusal(check_against_config, borrowing_gitlab("https://gitlab.example.com"), config,
                     global_chat_id="1")
    assert errors == {"vcs.token_from_repo":
                      "repo 'app' has its token for gitlab.example.com:8443, not for gitlab.example.com"}


@pytest.mark.parametrize("source_url", [None, ""])
def test_a_borrowed_gitlab_token_without_a_source_url_goes_only_to_gitlab_com(tmp_path, source_url):
    config = gitlab_source(tmp_path, source_url)
    check_against_config(borrowing_gitlab("https://gitlab.com"), config, global_chat_id="1")
    errors = refusal(check_against_config, borrowing_gitlab("https://gitlab.example.com"), config,
                     global_chat_id="1")
    assert errors == {"vcs.token_from_repo":
                      "repo 'app' has its token for gitlab.com, not for gitlab.example.com"}


def test_a_new_project_without_any_chat_is_refused(tmp_path):
    p = new_project(language="en")
    errors = refusal(check_against_config, p, tmp_path, global_chat_id="")
    assert errors["telegram.chat_id"] == (
        "No Telegram chat: give one here, or set telegram.default_chat_id in global.yaml.")


def test_a_new_project_without_a_chat_passes_with_a_global_chat(tmp_path):
    assert check_against_config(new_project(language="en"), tmp_path, global_chat_id="-1") == {}


def test_the_label_note_names_every_trigger_label(tmp_path):
    notes = check_against_config(add_repo(label="backend"), config_with(tmp_path, trigger_labels=["ai-pipeline"]),
                                 global_chat_id="1")
    assert notes == {"vcs.tracker_label": R5.format(labels="ai-pipeline", label="backend")}


def test_the_label_note_of_a_new_project_uses_the_payloads_labels(tmp_path):
    p = new_project(label="backend", trigger_labels=("ai-pipeline", "team"))
    notes = check_against_config(p, tmp_path, global_chat_id="1")
    assert notes == {"vcs.tracker_label": R5.format(labels="ai-pipeline, team", label="backend")}


# --- organizations: a shared forge, no labels ---------------------------------------------------------------

INITECH_FORGE = {"provider": "gitlab", "gitlab": {"url": "https://gitlab.example.com", "token": "${INITECH_GITLAB_TOKEN}"}}


def add_to_initech(**vcs) -> dict:
    """A GitLab repo added to organization initech, with no token."""
    return {
        "mode": "add_repo",
        "identity": {"project_id": "initech", "repo_id": "app", "repo_display_name": "App"},
        "vcs": {"provider": "gitlab", "gitlab": {"url": "https://gitlab.example.com", "project_path": "team/app"},
                "default_branch": "develop", "tracker_label": "app", **vcs},
    }


def test_add_repo_to_a_shared_forge_org_takes_no_token(tmp_path):
    config = config_with(tmp_path, project="initech", trigger_labels=["ai-pipeline", "app"], repos=[],
                         vcs=INITECH_FORGE)
    for key, value in (("token", FORGE_SECRET), ("token_from_repo", "pos")):
        payload = add_to_initech(**{key: value})
        validate_payload(payload)
        errors = refusal(check_against_config, payload, config, global_chat_id="1")
        assert errors == {f"vcs.{key}": "the organization's token is used"}
    payload = add_to_initech()
    validate_payload(payload)
    assert check_against_config(payload, config, global_chat_id="1") == {}
    assert forge_token_var(payload, config) == "INITECH_GITLAB_TOKEN"
    assert derive_env_vars(payload) == {} and redacted(payload, config) == payload


def test_add_repo_to_a_shared_forge_org_on_another_host_is_refused(tmp_path):
    config = config_with(tmp_path, project="initech", trigger_labels=["ai-pipeline", "app"], repos=[],
                         vcs=INITECH_FORGE)
    payload = add_to_initech()
    payload["vcs"]["gitlab"]["url"] = "https://user:pw@GitLab.Example.com:8443/"
    assert refusal(check_against_config, payload, config, global_chat_id="1") == {
        "vcs.gitlab.url": "organization 'initech' has its token for gitlab.example.com, not for gitlab.example.com:8443"}
    payload["vcs"]["gitlab"]["url"] = "https://gitlab.example.com/"
    assert check_against_config(payload, config, global_chat_id="1") == {}


def test_a_repo_on_another_forge_than_the_orgs_brings_its_own_token(tmp_path):
    config = config_with(tmp_path, project="initech", trigger_labels=["ai-pipeline", "web"], repos=[],
                         vcs=INITECH_FORGE)
    payload = add_repo(project="initech", token=None)
    assert refusal(check_against_config, payload, config, global_chat_id="1") == {"vcs.token": "required"}
    payload = add_repo(project="initech")
    assert check_against_config(payload, config, global_chat_id="1") == {}
    assert forge_token_var(payload, config) == "INITECH_WEB_GITHUB_TOKEN"


def test_add_repo_to_an_old_project_still_needs_a_token(tmp_path):
    config = config_with(tmp_path, trigger_labels=["ai-pipeline", "web"])
    payload = add_repo(token=None)
    validate_payload(payload)
    assert refusal(check_against_config, payload, config, global_chat_id="1") == {"vcs.token": "required"}
    assert check_against_config(add_repo(), config, global_chat_id="1") == {}
    assert check_against_config(add_repo(token=None, token_from_repo="app"), config, global_chat_id="1") == {}


def test_a_labelled_org_needs_a_repo_label(tmp_path):
    payload = add_repo()
    del payload["vcs"]["tracker_label"]
    validate_payload(payload)
    errors = refusal(check_against_config, payload, config_with(tmp_path), global_chat_id="1")
    assert errors == {"vcs.tracker_label": "required"}


def test_a_label_free_org_skips_the_label_checks(tmp_path):
    config = config_with(tmp_path, trigger_labels=[], repos=[("app", "")])
    payload = add_repo()
    del payload["vcs"]["tracker_label"]
    assert check_against_config(payload, config, global_chat_id="1") == {}
    assert refusal(check_against_config, add_repo(label="web"), config, global_chat_id="1") == {
        "vcs.tracker_label": "a label-free organization takes no repo label"}
    new = new_project(trigger_labels=())
    del new["vcs"]["tracker_label"]
    assert check_against_config(new, tmp_path / "elsewhere", global_chat_id="1") == {}


@pytest.mark.parametrize("raw, free", [
    ({"tracker": {"provider": "jira", "jira": {"trigger_labels": []}}}, True),
    ({"tracker": {"provider": "jira", "jira": {"trigger_labels": None}}}, True),     # the key with no value
    ({"tracker": {"jira": {"trigger_labels": []}}}, True),                           # no provider: Jira
    ({"jira": {"trigger_labels": []}}, True),                                        # the legacy top-level block
    ({"jira": {"trigger_labels": ["ai-pipeline"]}}, False),
    ({"jira": {"project_key": "SHOP"}}, False),                                       # absent: ["ai-pipeline"]
    ({"tracker": {"provider": "jira", "jira": {}}, "jira": {"trigger_labels": []}}, False),   # tracker: wins
    ({"tracker": {"provider": "trello", "trello": {"trigger_labels": []}}}, False),
])
def test_raw_label_free_reads_the_yaml_as_the_config_loader_does(tmp_path, raw, free):
    assert raw_label_free(raw) is free
    (tmp_path / "global.yaml").write_text("os: mac\n")
    (tmp_path / "projects" / "n").mkdir(parents=True)
    (tmp_path / "projects" / "n" / "project.yaml").write_text(yaml.safe_dump({"project": {"id": "n"}, **raw}))
    assert is_label_free(load_config(str(tmp_path))[1]["n"]) is free


def test_a_second_org_on_the_same_jira_project_gets_a_note(tmp_path):
    config_with(tmp_path, project="initech", repos=[],
                jira={"url": "https://initech.atlassian.net", "project_key": "SHOP"})
    config_with(tmp_path, project="other", repos=[],
                jira={"url": "https://other.atlassian.net", "project_key": "SHOP"})
    p = new_project()
    p["identity"]["project_id"] = "shop"
    p["tracker"]["jira"]["url"] = "https://Initech.atlassian.net/"
    p["tracker"]["jira"]["project_key"] = "shop"
    assert check_against_config(p, tmp_path, global_chat_id="1") == {"tracker.jira.project_key": (
        "Organization initech also reads shop: your assigned tickets will be listed in both Unsorted columns.")}
    p["tracker"]["jira"]["project_key"] = "POS"
    assert check_against_config(p, tmp_path, global_chat_id="1") == {}


@pytest.mark.parametrize("layout", [
    {"jira": {"url": "https://initech.atlassian.net", "project_key": "SHOP"}},              # the legacy block
    {"tracker": {"jira": {"url": "https://initech.atlassian.net", "project_key": "SHOP"}}},  # no provider: Jira
])
def test_the_note_reads_an_organization_as_the_loader_does(tmp_path, layout):
    (tmp_path / "projects" / "initech").mkdir(parents=True)
    (tmp_path / "projects" / "initech" / "project.yaml").write_text(yaml.safe_dump({"project": {"id": "initech"}, **layout}))
    p = new_project()
    p["tracker"]["jira"].update(url="https://initech.atlassian.net", project_key="SHOP")
    assert check_against_config(p, tmp_path, global_chat_id="1") == {"tracker.jira.project_key": (
        "Organization initech also reads SHOP: your assigned tickets will be listed in both Unsorted columns.")}


# --- variables ----------------------------------------------------------------------------------------------


def test_forge_token_var_of_a_new_project(tmp_path):
    assert forge_token_var(new_project(), tmp_path) == "ACME_GITHUB_TOKEN"
    assert forge_token_var(gitlab_payload(), tmp_path) == "ACME_GITLAB_TOKEN"


def test_forge_token_var_of_an_added_repo(tmp_path):
    assert forge_token_var(add_repo(project="my-co", repo="web-app"), tmp_path) == "MY_CO_WEB_APP_GITHUB_TOKEN"


def test_forge_token_var_of_a_borrowed_token(tmp_path):
    config = config_with(tmp_path, repos=[])
    write_repo(config, "acme", "app", label="app", token="${SHARED_GITHUB_TOKEN}")
    assert forge_token_var(add_repo(token=None, token_from_repo="app"), config) == "SHARED_GITHUB_TOKEN"


def test_env_vars_of_a_new_project():
    assert derive_env_vars(new_project()) == {"ACME_JIRA_TOKEN": JIRA_SECRET, "ACME_GITHUB_TOKEN": FORGE_SECRET,
                                              "ACME_TELEGRAM_BOT_TOKEN": BOT_SECRET}


def test_env_vars_of_a_new_trello_project_without_a_bot():
    p = new_project(chat_id="-100")
    p["tracker"] = trello_tracker()
    assert derive_env_vars(p) == {"ACME_TRELLO_KEY": "trello-key-4", "ACME_TRELLO_TOKEN": "trello-token-5",
                                  "ACME_GITHUB_TOKEN": FORGE_SECRET}


def test_env_vars_of_an_added_repo_with_its_own_token():
    assert derive_env_vars(add_repo(project="acme", repo="web-app", token="g")) == {"ACME_WEB_APP_GITHUB_TOKEN": "g"}


def test_an_added_repo_that_borrows_a_token_adds_no_variable(tmp_path):
    assert derive_env_vars(add_repo(token=None, token_from_repo="app")) == {}


def test_redacted_holds_no_secret(tmp_path):
    payload = new_project()
    before = copy.deepcopy(payload)
    out = redacted(payload, tmp_path)
    text = json.dumps(out)
    assert all(secret not in text for secret in (JIRA_SECRET, FORGE_SECRET, BOT_SECRET))
    assert out["tracker"]["jira"]["token"] == {"var": "ACME_JIRA_TOKEN"}
    assert out["vcs"]["token"] == {"var": "ACME_GITHUB_TOKEN"}
    assert out["telegram"]["bot_token"] == {"var": "ACME_TELEGRAM_BOT_TOKEN"}
    assert payload == before


def test_redacted_trello_holds_no_secret(tmp_path):
    p = new_project()
    p["tracker"] = trello_tracker()
    out = redacted(p, tmp_path)
    assert out["tracker"]["trello"]["api_key"] == {"var": "ACME_TRELLO_KEY"}
    assert out["tracker"]["trello"]["token"] == {"var": "ACME_TRELLO_TOKEN"}


def test_redacted_of_a_borrowed_token_keeps_the_repo_name(tmp_path):
    p = add_repo(token=None, token_from_repo="app")
    assert redacted(p, tmp_path) == p


# --- existing_projects --------------------------------------------------------------------------------------


def test_existing_projects_lists_repos_with_variable_names_only(tmp_path):
    config = config_with(tmp_path, trigger_labels=["ai-pipeline", "app"], chat_id="", repos=[("app", "app")])
    write_repo(config, "acme", "web", label="web", provider="gitlab", token="literal-secret-6")
    config_with(tmp_path, project="beta", chat_id="-200", repos=[])
    projects = existing_projects(config, global_chat_id="")
    assert projects == [
        {"id": "acme", "name": "Acme", "has_chat": False, "trigger_labels": ["ai-pipeline", "app"],
         "tracker": "jira", "label_free": False, "forge": None,
         "repos": [{"id": "app", "provider": "github", "tracker_label": "app", "token_var": "ACME_GITHUB_TOKEN"},
                   {"id": "web", "provider": "gitlab", "tracker_label": "web", "token_var": ""}]},
        {"id": "beta", "name": "Beta", "has_chat": True, "trigger_labels": ["ai-pipeline"], "tracker": "jira",
         "label_free": False, "forge": None, "repos": []},
    ]
    assert "literal-secret-6" not in json.dumps(projects)


def test_existing_projects_report_forge_and_label_free(tmp_path):
    config = config_with(tmp_path, project="initech", trigger_labels=[], repos=[], vcs=INITECH_FORGE)
    config_with(tmp_path, project="octo", repos=[], vcs={"provider": "github", "github": {"token": "${OCTO_GH}"}})
    config_with(tmp_path, project="hub", repos=[], vcs={"provider": "gitlab", "gitlab": {"token": "${HUB_GL}"}})
    config_with(tmp_path, project="lit", repos=[], vcs={"provider": "gitlab", "gitlab": {"token": "literal-7"}})
    config_with(tmp_path, project="acme", repos=[], vcs={"default_branch": "develop"})
    projects = {p["id"]: (p["label_free"], p["forge"]) for p in existing_projects(config, global_chat_id="")}
    assert projects == {
        "acme": (False, None),
        "hub": (False, {"provider": "gitlab", "url": "https://gitlab.com", "token_var": "HUB_GL"}),
        "lit": (False, None),
        "initech": (True, {"provider": "gitlab", "url": "https://gitlab.example.com", "token_var": "INITECH_GITLAB_TOKEN"}),
        "octo": (False, {"provider": "github", "url": "", "token_var": "OCTO_GH"}),
    }
    assert "literal-7" not in json.dumps(existing_projects(config, global_chat_id=""))


@pytest.mark.parametrize("url", ["https://bot:s3cret@gitlab.example.com", "https://bot@gitlab.example.com",
                                 "http://gitlab.example.com", "https://bot:s3/cret@gitlab.example.com",
                                 "https://gitlab.example.com:x", "https://[bad", "https://:8080"])
def test_an_org_whose_gitlab_url_gets_no_token_has_no_shared_forge(tmp_path, url):
    """Its URL never reaches the page: not with a password (one with a '/' included), nor with a host that cannot be
    read."""
    vcs = {"provider": "gitlab", "gitlab": {"url": url, "token": "${INITECH_GITLAB_TOKEN}"}}
    config = config_with(tmp_path, project="initech", trigger_labels=["ai-pipeline", "app"], repos=[], vcs=vcs)
    projects = existing_projects(config, global_chat_id="")
    assert projects[0]["forge"] is None
    assert "s3" not in json.dumps(projects) and "bot@" not in json.dumps(projects) and url not in json.dumps(projects)
    payload = add_to_initech()
    assert refusal(check_against_config, payload, config, global_chat_id="1") == {"vcs.token": "required"}
    assert check_against_config(add_to_initech(token=FORGE_SECRET), config, global_chat_id="1") == {}
    assert forge_token_var(add_to_initech(token=FORGE_SECRET), config) == "INITECH_APP_GITLAB_TOKEN"


UNREADABLE = "a URL whose host cannot be read"
UNREADABLE_URLS = ["https://bot:pw1#pw2@gitlab.example.com", "https://bot:pw1/pw2@gitlab.example.com",
                   "https://bot:pw1?pw2@gitlab.example.com", "https://bot:12#pw2@gitlab.example.com",
                   "https://bot:s3cret@GitLab.Example.com:x/", "https://[bad"]


@pytest.mark.parametrize("source_url", UNREADABLE_URLS)
def test_a_borrowed_token_whose_host_cannot_be_read_goes_to_no_host(source_url):
    """The text names no piece of a user or a password; two hosts that cannot be read are not one host."""
    source = {"vcs": {"gitlab": {"url": source_url}}}
    assert borrowed_token_refusal("gitlab", "app", source, "https://gitlab.example.com") == (
        f"repo 'app' has its token for {UNREADABLE}, not for gitlab.example.com")
    assert borrowed_token_refusal("gitlab", "app", source, source_url) == (
        f"repo 'app' has its token for {UNREADABLE}, not for {UNREADABLE}")


@pytest.mark.parametrize("url", ["https://gitlab.example.com:x", "https://[bad"])
def test_add_repo_to_a_shared_forge_org_at_a_url_whose_host_cannot_be_read_is_refused(tmp_path, url):
    config = config_with(tmp_path, project="initech", trigger_labels=["ai-pipeline", "app"], repos=[],
                         vcs=INITECH_FORGE)
    payload = add_to_initech()
    payload["vcs"]["gitlab"]["url"] = url
    assert refusal(check_against_config, payload, config, global_chat_id="1") == {
        "vcs.gitlab.url": f"organization 'initech' has its token for gitlab.example.com, not for {UNREADABLE}"}


def test_existing_projects_has_chat_from_the_global_chat(tmp_path):
    config = config_with(tmp_path, chat_id="")
    assert existing_projects(config, global_chat_id="-1")[0]["has_chat"] is True


def test_no_projects_on_disk(tmp_path):
    assert existing_projects(tmp_path, global_chat_id="") == []


def test_existing_projects_go_by_directory_and_leave_out_one_that_does_not_read(tmp_path, caplog):
    config = config_with(tmp_path, repos=[])
    config_with(tmp_path, project="octo", repos=[])
    project_yaml = config / "projects" / "octo" / "project.yaml"
    project_yaml.write_text(project_yaml.read_text().replace("id: octo", "id: octopus"))   # its id is not its dir's
    broken = config / "projects" / "beta"
    broken.mkdir()
    (broken / "project.yaml").write_text("project: [unclosed\n")
    with caplog.at_level("WARNING"):
        projects = existing_projects(config, global_chat_id="")
    assert [(p["id"], p["name"]) for p in projects] == [("acme", "Acme"), ("octo", "Octo")]
    assert "beta" in caplog.text and "(ParserError)" in caplog.text


# --- no ${NAME} through the form's own fields ---------------------------------------------------------------

HIDDEN_BRANCH = "main" + "⠀" * 80 + "${ACME_GITLAB_TOKEN}"
PLAIN = "must be a plain branch name: letters, digits, '.', '_', '-' and '/'"
VAR_REF = "must not hold ${: the config would replace ${NAME} with a variable's value"


@pytest.mark.parametrize("branch", [HIDDEN_BRANCH, "${X}", "main branch", "-main", "/main"])
def test_a_default_branch_that_is_not_a_plain_name_is_refused(branch):
    p = new_project()
    p["vcs"]["default_branch"] = branch
    assert refusal(validate_payload, p) == {"vcs.default_branch": PLAIN}


def _gitlab_project() -> dict:
    p = new_project()
    p["vcs"] = {"provider": "gitlab", "gitlab": {"url": "https://gitlab.example.com", "project_path": "acme/app"},
                "default_branch": "main", "tracker_label": "app", "token": FORGE_SECRET}
    return p


def _trello_project() -> dict:
    p = new_project()
    p["tracker"] = trello_tracker()
    return p


def _set(payload: dict, path: str, value) -> dict:
    *parents, last = path.split(".")
    node = payload
    for key in parents:
        node = node[key]
    if isinstance(node, list):
        node[int(last)] = value
    else:
        node[last] = value
    return payload


@pytest.mark.parametrize("make, path", [
    (new_project, "identity.display_name"),
    (new_project, "identity.repo_display_name"),
    (new_project, "vcs.tracker_label"),
    (new_project, "vcs.github.owner"),
    (new_project, "vcs.github.repo"),
    (_gitlab_project, "vcs.gitlab.project_path"),
    (new_project, "tracker.jira.url"),
    (new_project, "tracker.jira.email"),
    (new_project, "tracker.jira.project_key"),
    (new_project, "tracker.jira.trigger_labels.0"),
    (new_project, "tracker.jira.statuses.done"),
    (_trello_project, "tracker.trello.board_id"),
    (_trello_project, "tracker.trello.lists.todo"),
    (new_project, "telegram.chat_id"),
])
def test_a_variable_reference_in_a_field_written_to_yaml_is_refused(make, path):
    payload = _set(make(), path, "x${ACME_GITLAB_TOKEN}")
    assert refusal(validate_payload, payload) == {path: VAR_REF}


def test_a_variable_reference_in_an_ignore_label_and_the_gitlab_url_is_refused():
    p = _gitlab_project()
    p["tracker"]["jira"]["ignore_labels"] = ["ok", "${X}"]
    p["vcs"]["gitlab"]["url"] = "https://gitlab.example.com/${X}"
    assert refusal(validate_payload, p) == {"tracker.jira.ignore_labels.1": VAR_REF, "vcs.gitlab.url": VAR_REF}


def test_a_secret_is_not_checked_for_a_variable_reference():
    p = new_project()
    p["tracker"]["jira"]["token"] = "tok${en"
    p["vcs"]["token"] = "${X}"
    p["telegram"]["bot_token"] = "${Y}"
    validate_payload(p)


def test_ordinary_values_still_pass():
    p = new_project(label="app-web")
    p["vcs"]["default_branch"] = "release/2.0"
    p["tracker"]["jira"]["url"] = "https://tracker.example.com/jira"
    validate_payload(p)
    for branch in ("main", "v1.2_x", "_tmp", ".hidden-ish"):
        p["vcs"]["default_branch"] = branch
        validate_payload(p)


# --- the payload by shape: no nested value reaches the config -----------------------------------------------

STRING = "must be a string"
NESTED = [{"token": "${ACME_GITHUB_TOKEN}"}, [{"token": "${ACME_GITHUB_TOKEN}"}], 7]


@pytest.mark.parametrize("value", NESTED)
@pytest.mark.parametrize("make, path", [
    (new_project, "identity.display_name"),
    (new_project, "identity.repo_display_name"),
    (new_project, "vcs.tracker_label"),
    (new_project, "vcs.github.owner"),
    (new_project, "vcs.github.repo"),
    (_gitlab_project, "vcs.gitlab.url"),
    (_gitlab_project, "vcs.gitlab.project_path"),
    (new_project, "telegram.chat_id"),
    (new_project, "tracker.jira.url"),
    (new_project, "tracker.jira.email"),
    (new_project, "tracker.jira.project_key"),
    (new_project, "tracker.jira.statuses.done"),
    (_trello_project, "tracker.trello.board_id"),
    (_trello_project, "tracker.trello.lists.todo"),
    (new_project, "tracker.jira.token"),
    (_trello_project, "tracker.trello.api_key"),
    (_trello_project, "tracker.trello.token"),
    (new_project, "vcs.token"),
    (new_project, "telegram.bot_token"),
])
def test_a_field_that_is_not_a_string_is_refused(make, path, value):
    assert refusal(validate_payload, _set(make(), path, value)) == {path: STRING}


def test_a_branch_that_is_not_a_string_is_refused():
    p = new_project()
    p["vcs"]["default_branch"] = {"token": "${X}"}
    assert refusal(validate_payload, p) == {"vcs.default_branch": STRING}


def test_a_tracker_field_sent_as_a_variable_is_refused():
    p = new_project()
    p["tracker"]["jira"]["email"] = {"var": "ACME_JIRA_TOKEN"}
    assert refusal(validate_payload, p) == {"tracker.jira.email": STRING}


def test_a_borrowed_token_name_that_is_not_a_string_is_refused():
    p = add_repo(token=None, token_from_repo={"x": "app"})
    assert refusal(validate_payload, p) == {"vcs.token_from_repo": STRING}


@pytest.mark.parametrize("labels", [{"${X}": "x"}, ["ok", {"token": "${X}"}], ["ok", 3], "ai-pipeline"])
@pytest.mark.parametrize("key", ["trigger_labels", "ignore_labels"])
def test_labels_that_are_not_a_list_of_strings_are_refused(key, labels):
    p = new_project()
    p["tracker"]["jira"][key] = labels
    assert refusal(validate_payload, p) == {f"tracker.jira.{key}": "must be a list of strings"}


def test_absent_ignore_labels_pass():
    p = new_project()
    del p["tracker"]["jira"]["ignore_labels"]
    validate_payload(p)


def test_missing_jira_statuses_are_field_errors():
    p = new_project()
    del p["tracker"]["jira"]["statuses"]
    assert refusal(validate_payload, p) == {f"tracker.jira.statuses.{s}": "required"
                                            for s in ("todo", "in_progress", "in_review", "done")}


def test_a_section_that_is_not_an_object_is_refused():
    p = new_project()
    p["identity"] = ["acme"]
    errors = refusal(validate_payload, p)
    assert errors["identity"] == "must be an object"


@pytest.mark.parametrize("branch", ["a..b", "x.lock", "a//b", "main/"])
def test_a_branch_git_refuses_is_refused(branch):
    p = new_project()
    p["vcs"]["default_branch"] = branch
    assert refusal(validate_payload, p) == {"vcs.default_branch": PLAIN}


def test_a_non_string_trigger_label_is_a_field_error_at_the_route(tmp_path):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from dashboard.setup_validate import build_validate_routes
    p = new_project()
    p["tracker"]["jira"]["trigger_labels"] = [{"a": 1}]
    client = TestClient(Starlette(routes=build_validate_routes(
        config_dir=tmp_path, global_chat_id="-100", global_bot_token="", environ={})))
    r = client.post("/api/projects/validate-step", json={"step": "repo_label", "data": p})
    assert r.status_code == 200


# --- git.cleave_attribution: a new organization's, from the Organization step ---

@pytest.mark.parametrize("value", [False, True])
def test_a_new_organization_may_set_the_attribution(value):
    p = new_project()
    p["git"] = {"cleave_attribution": value}
    validate_payload(p)
    assert redacted(p, Path("/nowhere"))["git"] == {"cleave_attribution": value}


@pytest.mark.parametrize("value", ["false", 0, None])
def test_an_attribution_not_true_or_false_is_refused(value):
    p = new_project()
    p["git"] = {"cleave_attribution": value}
    assert refusal(validate_payload, p) == {"git.cleave_attribution": "must be true or false"}


def test_a_repo_added_to_an_organization_takes_its_attribution():
    p = add_repo()
    p["git"] = {"cleave_attribution": False}
    assert refusal(validate_payload, p) == {
        "git": "a repo added to an organization that exists takes the organization's"}


def test_the_org_token_refuses_another_path_of_its_host():
    from dashboard.project_create_payload import org_token_refusal
    forge = {"provider": "gitlab", "url": "https://gitlab.example.com", "token_var": "INITECH_GITLAB_TOKEN"}
    assert org_token_refusal("initech", forge, "https://gitlab.example.com/") == ""
    assert "another path" in org_token_refusal("initech", forge, "https://gitlab.example.com/second")
