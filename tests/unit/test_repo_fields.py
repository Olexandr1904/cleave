import dataclasses, typing
from config.repo_fields import repo_fields, field_by_path, check_value, SECRET_NAMES
from config.schemas import RepoConfig

EXCLUDED = {"env_refs", "skill_flow_set"}

def _leaves(cls, prefix=""):
    hints = typing.get_type_hints(cls)
    for f in dataclasses.fields(cls):
        if not f.init or (not prefix and f.name in EXCLUDED):
            continue
        t = hints[f.name]
        if dataclasses.is_dataclass(t):
            yield from _leaves(t, f"{prefix}{f.name}.")
        else:
            yield f"{prefix}{f.name}"

def test_every_repo_leaf_is_in_the_catalogue():
    assert {s.path for s in repo_fields()} == set(_leaves(RepoConfig))

def test_types():
    t = lambda p: field_by_path(p).type
    assert (t("reviewer.enabled"), t("reviewer.poll_interval_seconds")) == ("bool", "int")
    assert t("reviewer.readiness.status_command") == "argv"
    assert t("reviewer.process.prepare_steps") == "yaml"
    assert t("skill_flow.bug_types") == "lines"
    assert t("skill_flow.gates") == "yaml" and t("skill_flow.base_rules") == "yaml"
    assert field_by_path("vcs.provider").choices == ("github", "gitlab")

def test_forge_defaults():
    assert field_by_path("reviewer.readiness.kind").forge_defaults == {"gitlab": "gitlab"}
    assert field_by_path("reviewer.poster.kind").forge_defaults == {"gitlab": "gitlab"}
    assert field_by_path("reviewer.process.address_protected").forge_defaults == \
        {"gitlab": [".gitlab-ci.yml", ".gitlab/**"]}

def test_secret_set_follows_the_names():
    secret = {s.path for s in repo_fields() if s.secret}
    assert {"vcs.github.token", "vcs.gitlab.token", "ci.jenkins.token", "telegram.bot_token"} <= secret
    assert secret == {s.path for s in repo_fields() if s.path.rsplit(".", 1)[-1] in SECRET_NAMES}

def test_privileged_set_is_pinned():
    privileged = {s.path for s in repo_fields() if s.privileged}
    helpers = {s.path for s in repo_fields() if s.path.startswith("helpers.")}
    secret = {s.path for s in repo_fields() if s.secret}
    assert privileged == {
        "reviewer.readiness.status_command", "reviewer.readiness.threads_command",
        "reviewer.poster.review_command", "reviewer.poster.replies_command",
        "reviewer.poster.dry_run_flag", "reviewer.poster.confirm_flag",
        "reviewer.process.prepare_steps", "reviewer.process.helper_scripts",
        "linting.run_command", "testing.run_command", "build.check_command",
        "skill_flow.gates", "skill_flow.build_env", "git.clone_url",
        "vcs.github.owner", "vcs.github.repo", "vcs.gitlab.url", "vcs.gitlab.project_id",
    } | helpers | secret

def test_flags():
    assert field_by_path("git.clone_url").env_ref and field_by_path("git.clone_url").privileged
    assert field_by_path("reviewer.process.doc_file").file_ref
    assert field_by_path("skill_flow.environment_file").file_ref
    assert field_by_path("ticket_flow").obsolete and field_by_path("tracker_label").obsolete is False
    assert field_by_path("telegram.language").ignored
    assert field_by_path("parallelism.max_concurrent_tickets").unused and field_by_path("git.depth").unused

def test_check_value():
    p = field_by_path
    assert check_value(p("vcs.gitlab.token"), "${GITLAB_TOKEN}") is None
    assert check_value(p("vcs.gitlab.token"), "") is None
    assert check_value(p("vcs.gitlab.token"), "glpat-abc") is not None
    assert check_value(p("reviewer.base_branch"), "${BRANCH}") is not None          # `$` would be substituted
    assert check_value(p("git.clone_url"), "https://x:${T}@h/r.git") is None        # env_ref
    assert check_value(p("reviewer.quiet_minutes"), "5") is not None                # a string is not an int
    assert check_value(p("reviewer.quiet_minutes"), True) is not None               # nor is a bool
    assert check_value(p("vcs.provider"), "bitbucket") is not None
    assert check_value(p("skill_flow.bug_types"), ["Bug", "Defect"]) is None
    assert check_value(p("reviewer.process.prepare_steps"), "- [make, deps]\n") is None
    assert check_value(p("reviewer.process.prepare_steps"), "make deps\n") is not None  # not list[list[str]]
    assert check_value(p("skill_flow.gates"), "test: make test\n") is None
    assert check_value(p("telegram.language"), "uk") is not None                    # ignored: unset only

def test_unused_paths_are_those_no_runtime_code_reads():
    unused = {s.path for s in repo_fields() if s.unused}
    assert {"helpers.fetch_mr_comments", "ci.provider", "ci.jenkins.token", "architecture.protected_files",
            "vcs.github.branch_prefix", "vcs.gitlab.branch_prefix", "defaults.poll_interval_seconds",
            "defaults.max_iterations.fix"} <= unused
    assert not {"git.clone_url", "git.cleave_attribution", "reviewer.enabled", "skill_flow.gates"} & unused

def test_yaml_shapes_and_to_json():
    p = field_by_path
    assert check_value(p("skill_flow.gates"), "- test\n") is not None
    assert check_value(p("skill_flow.base_rules"), "- {base: develop}\n") is None
    assert check_value(p("skill_flow.base_rules"), "- just text\n") is not None
    assert check_value(p("defaults.agent_budget_overrides"), "dev-agent: {max_cli_turns: 5}\n") is None
    assert check_value(p("defaults.agent_budget_overrides"), "dev-agent: {nope: 5}\n") is not None
    assert check_value(p("skill_flow.gates"), "test: ${CMD}\n") is None  # privileged
    assert check_value(p("skill_flow.gates"), "a: [unclosed\n") is not None
    assert check_value(p("reviewer.readiness.status_command"), ["glab", "mr", "list"]) is None
    assert check_value(p("reviewer.readiness.status_command"), "glab mr list") is not None
    assert check_value(p("skill_flow.effort"), "") is None
    js = p("reviewer.readiness.kind").to_json()
    assert js["choices"] == ["command", "gitlab"] and js["forge_defaults"] == {"gitlab": "gitlab"}
    assert js["type"] == "enum" and js["default"] == "command"

def test_privileged_fields_accept_env_references_and_others_refuse_them():
    p = field_by_path
    assert check_value(p("reviewer.poster.review_command"), ["${HOME}/post.py", "--x"]) is None
    assert check_value(p("reviewer.process.prepare_steps"), "- ['${HOME}/prep', x]\n") is None
    assert check_value(p("skill_flow.bug_types"), ["${X}"]) is not None
    assert check_value(p("skill_flow.base_rules"), "- {base: '${X}'}\n") is not None
    assert check_value(p("skill_flow.base_rules"), "- {base: develop}  # not ${X}\n") is None


# --- final fix wave ---

def test_a_secret_takes_any_reference_the_loader_reads_and_nothing_after_it():
    p = field_by_path
    assert check_value(p("vcs.github.token"), "${gh_token2}") is None             # the loader reads any ${…}
    assert check_value(p("vcs.github.token"), "${TOKEN}\n") is not None            # the token would end in "\n"
    assert check_value(p("vcs.github.token"), "${TOKEN} ") is not None
