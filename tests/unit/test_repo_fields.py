import dataclasses, time, typing

import pytest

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
        "vcs.default_branch", "vcs.github.default_branch", "vcs.gitlab.default_branch", "reviewer.base_branch",
        "reviewer.process.address_protected", "reviewer.process.lint_paths", "skill_flow.base_rules",
    } | helpers | secret

def test_every_other_key_is_pinned_as_not_privileged():
    """A new key of the schema fails here until someone decides whether it runs something on the host, or decides
    where code and credentials go (`_PRIVILEGED`)."""
    assert {s.path for s in repo_fields() if not s.privileged and not s.ignored} == {
        "repo.id", "repo.name", "repo.enabled", "vcs.provider", "vcs.branch_prefix", "vcs.github.branch_prefix",
        "vcs.github.merge_method", "vcs.gitlab.branch_prefix", "vcs.skip_pre_push_hook", "ci.provider",
        "ci.jenkins.url", "ci.jenkins.job_key", "ci.jenkins.username", "git.commit_author_name",
        "git.commit_author_email", "git.depth", "git.cleave_attribution", "architecture.rules_file",
        "architecture.protected_files", "linting.hard_gate", "testing.hard_gate", "build.hard_gate",
        "tracker_label", "jira_repo_label", "pr_description_template", "parallelism.max_concurrent_tickets",
        "defaults.poll_interval_seconds", "defaults.max_iterations.scope_guard", "defaults.max_iterations.fix",
        "defaults.max_iterations.qa", "defaults.max_iterations.dev", "defaults.max_parallel_tickets",
        "defaults.max_parallel_builds", "defaults.cap_build_memory", "defaults.build_gradle_heap_mb",
        "defaults.build_kotlin_heap_mb", "defaults.pr_comment_fetch_delay_minutes",
        "defaults.agent_budget.max_tool_rounds", "defaults.agent_budget.max_cli_turns",
        "defaults.agent_budget.wall_clock_seconds", "defaults.agent_budget.max_total_tokens",
        "defaults.agent_budget.effort", "defaults.agent_budget_overrides", "reviewer.enabled",
        "reviewer.poll_interval_seconds", "reviewer.quiet_minutes", "reviewer.max_files_auto",
        "reviewer.readiness.kind", "reviewer.process.doc", "reviewer.process.doc_file",
        "reviewer.process.prepare_section", "reviewer.process.recheck_section", "reviewer.process.run_dir",
        "reviewer.process.replies_plan", "reviewer.process.worktree_dir", "reviewer.process.address_doc",
        "reviewer.process.address_doc_file", "reviewer.process.sharded_section",
        "reviewer.process.sharded_min_files", "reviewer.poster.kind", "ticket_flow", "skill_flow.bug_skill",
        "skill_flow.task_skill", "skill_flow.bug_types", "skill_flow.notes_dir", "skill_flow.worktree_dir",
        "skill_flow.required_files", "skill_flow.host_notes", "skill_flow.gate_rounds", "skill_flow.effort",
        "skill_flow.timeout_seconds", "skill_flow.plan_review", "skill_flow.environment_file",
    }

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


# --- CodeRabbit fix wave ---

@pytest.mark.parametrize("path,text,where", [
    ("skill_flow.gates", "test: !<https://user:s3cretPw9@host.invalid/tag> x\n", "line 1, column 7"),
    ("skill_flow.gates", "a: 1\nb: *s3cretPw9\n", "line 2, column 4"),       # an undefined alias
    ("skill_flow.base_rules", "- base: !!int s3cretPw9\n", None),              # a value its tag cannot read
])
def test_a_yaml_error_quotes_nothing_of_the_text(path, text, where):
    message = check_value(field_by_path(path), text)
    assert message.startswith(f"{path} is not valid YAML") and "s3cretPw9" not in message
    if where:
        assert message == f"{path} is not valid YAML ({where})"


@pytest.mark.parametrize("text", [
    "&rules\n- labels: [Bug]\n  base: *rules\n",
    "- &rule {labels: *rule}\n",
    "&rules\n- labels: !!pairs [a: *rules]\n",     # through a tuple
])
def test_a_yaml_value_that_holds_itself_is_a_problem(text):
    message = check_value(field_by_path("skill_flow.base_rules"), text)
    assert message == "skill_flow.base_rules holds an alias (*) of a value it is inside"


def test_an_alias_without_a_cycle_is_accepted():
    text = "- {labels: &bug [Bug], base: develop}\n- {labels: *bug, types: *bug, base: main}\n"
    assert check_value(field_by_path("skill_flow.base_rules"), text) is None


@pytest.mark.parametrize("path", ["vcs.default_branch", "vcs.github.default_branch", "vcs.gitlab.default_branch",
                                  "reviewer.base_branch", "reviewer.process.address_protected",
                                  "reviewer.process.lint_paths", "skill_flow.base_rules"])
def test_a_key_that_guards_a_push_takes_no_substitution(path):
    value = {"lines": ["${X}"], "yaml": "- {base: '${X}'}\n"}.get(field_by_path(path).type, "${X}")
    assert "may not contain" in check_value(field_by_path(path), value)


def test_the_help_of_the_paths_that_guard_a_push():
    assert "push anyway" in field_by_path("reviewer.process.address_protected").help
    assert "host" in field_by_path("reviewer.process.lint_paths").help


@pytest.mark.parametrize("text", ["test: 2024-13-45\n", "test: !!int x\n", "test: !!bool x\n", "test: !!timestamp x\n",
                                  'test: !!int ""\n', "test: !!float zz\n"])
def test_a_value_yaml_cannot_build_is_a_problem(text):
    assert check_value(field_by_path("skill_flow.gates"), text) == "skill_flow.gates is not valid YAML"


@pytest.mark.parametrize("levels", [6, 9, 12])
@pytest.mark.parametrize("level", ["- {{base: &a{n} [{uses}]}}\n", "- &a{n} {{labels: [{uses}]}}\n", "- &a{n} {{<<: [{uses}]}}\n"],
                         ids=["lists", "mappings", "merge keys"])
def test_aliases_that_multiply_are_a_problem_at_once(level, levels):
    text = "- &a0 {labels: [x]}\n" + "".join(
        level.format(n=n, uses=", ".join([f"*a{n - 1}"] * 9)) for n in range(1, levels + 1))
    began = time.perf_counter()
    message = check_value(field_by_path("skill_flow.base_rules"), text)
    assert message == "skill_flow.base_rules holds more than 20000 values when its aliases (*) are written out"
    assert time.perf_counter() - began < 0.5
