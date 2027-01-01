from pathlib import Path

import pytest
import yaml

from config.yaml_edit import Change, YamlEditError, _check_content, _check_layout, apply_changes

EXAMPLE = Path("config-live.example/projects/example-project/repos/example-repo.yaml")

def test_set_scalar_keeps_every_other_line():
    text = "a: 1  # one\nb:\n  c: x\n# tail comment\n"
    assert apply_changes(text, [Change("b.c", "set", "y")]) == "a: 1  # one\nb:\n  c: y\n# tail comment\n"

def test_set_keeps_trailing_comment_on_the_scalar_line():
    assert apply_changes("a: 1  # keep\n", [Change("a", "set", 2)]) == "a: 2  # keep\n"

def test_unset_keeps_the_comments_after_the_key():
    text = "r:\n  x: 1\n  y: 2\n# after y\n# more\nz: 3\n"
    assert apply_changes(text, [Change("r.y", "unset")]) == "r:\n  x: 1\n# after y\n# more\nz: 3\n"

def test_unset_prunes_a_parent_left_empty():
    assert apply_changes("a: 1\nr:\n  p:\n    q: 1\n", [Change("r.p.q", "unset")]) == "a: 1\n"

def test_set_creates_missing_parents_at_the_files_indent_step():
    text = "reviewer:\n    enabled: true\n"
    assert apply_changes(text, [Change("reviewer.process.doc_file", "set", "x.md")]) == \
        "reviewer:\n    enabled: true\n    process:\n        doc_file: x.md\n"

def test_new_top_level_key_is_appended_after_trailing_comments():
    text = "a: 1\n# commented:\n#   block\n"
    assert apply_changes(text, [Change("reviewer.enabled", "set", True)]) == \
        "a: 1\n# commented:\n#   block\nreviewer:\n  enabled: true\n"

def test_set_list_replaces_a_multiline_flow_list_with_a_block_list():
    text = 'p:\n  cmd: ["a",\n        "b"]\n  k: 1\n'
    assert apply_changes(text, [Change("p.cmd", "set", ["x", "y z"])]) == "p:\n  cmd:\n  - x\n  - y z\n  k: 1\n"

def test_crlf_file_stays_crlf():
    assert apply_changes("a: 1\r\nb: 2\r\n", [Change("b", "set", 3)]) == "a: 1\r\nb: 3\r\n"

@pytest.mark.parametrize("value, written", [
    ("true", '"true"'), ("123", '"123"'), ("", '""'), ("Привіт: світ", '"Привіт: світ"'), ("plain", "plain"),
])
def test_strings_are_quoted_only_when_they_must_be(value, written):
    assert apply_changes("a: x\n", [Change("a", "set", value)]) == f"a: {written}\n"

@pytest.mark.parametrize("text, change", [
    ("p: {a: 1}\n", Change("p.b", "set", 2)),            # a flow mapping must grow
    ("a: &x 1\nb: *x\n", Change("b", "set", 2)),           # alias
    ("base: &b {k: 1}\nr:\n  <<: *b\n", Change("r.k", "set", 2)),  # merge key
    ("a: 1\na: 2\n", Change("a", "set", 3)),               # duplicate key
    ("a: 1\n---\nb: 2\n", Change("a", "set", 3)),          # multi-document
])
def test_refuses_what_it_cannot_edit_exactly(text, change):
    with pytest.raises(YamlEditError):
        apply_changes(text, [change])

def test_example_yaml_edits_touch_only_their_lines():
    old = EXAMPLE.read_text()
    new = apply_changes(old, [Change("reviewer.quiet_minutes", "set", 45),
                              Change("reviewer.poster.confirm_flag", "unset"),
                              Change("reviewer.poster.review_command", "set", ["python3", "post.py", "{pr}"])])
    comments = lambda t: [l for l in t.splitlines() if l.lstrip().startswith("#")]
    assert comments(new) == comments(old)                      # the commented GitLab block after confirm_flag stays
    assert yaml.safe_load(new)["reviewer"]["quiet_minutes"] == 45
    assert "confirm_flag" not in yaml.safe_load(new)["reviewer"]["poster"]

@pytest.mark.parametrize("text, change, expected", [
    ("a:\n  b: 1\n\n  c: 2\n", Change("a.b", "set", 5), "a:\n  b: 5\n\n  c: 2\n"),        # blank line inside a block
    ("a:\n  b:\n    1\n", Change("a.b", "set", 5), "a:\n  b: 5\n"),                      # value on the next line
    ("a:\n  s: |\n    one\n    two\n  t: 1\n", Change("a.s", "set", "x"),
     "a:\n  s: x\n  t: 1\n"),                                                                   # block scalar
    ('"a":\n  b: 1\n', Change("a.b", "set", 5), '"a":\n  b: 5\n'),                        # quoted key
    ("a:\n  b: 1\n  # between\n  c: 2\n", Change("a.b", "unset"), "a:\n  # between\n  c: 2\n"),  # comment between keys
])
def test_odd_layouts_edit_only_the_lines_of_the_key(text, change, expected):
    assert apply_changes(text, [change]) == expected

def test_content_guard_catches_a_wrong_value():
    with pytest.raises(YamlEditError):
        _check_content("a: 1\nb: 2\n", "a: 1\nb: 9\n", [Change("b", "set", 3)])

def test_layout_guard_catches_a_changed_line_outside_the_span():
    with pytest.raises(YamlEditError):
        _check_layout("a: 1  # c\nb: 2\n", "a: 1\nb: 3\n", allowed={1}, inserts=set())

def test_refusal_tells_the_operator_to_edit_by_hand():
    with pytest.raises(YamlEditError, match="^edit this key in the file by hand: "):
        apply_changes("a: 1\na: 2\n", [Change("a", "set", 3)])

@pytest.mark.parametrize("text", [
    'a: 1\nvcs:\n    token: "glpat-AAAABBBBCCCC\n',     # an unclosed quote
    "a: 1\ntoken: glpat-AAAABBBBCCCC: oops\n",         # a mapping value where none may be
    "a: 1\nb: *glpat-AAAABBBBCCCC\n",                   # an undefined alias, caught by the content guard
])
def test_an_unreadable_file_is_refused_without_quoting_it(text):
    with pytest.raises(YamlEditError) as refused:
        apply_changes(text, [Change("a", "set", 2)])
    assert "AAAABBBBCCCC" not in str(refused.value)
    assert str(refused.value).startswith("edit this key in the file by hand: the file does not read as YAML (line ")

def test_several_changes_build_one_new_section():
    changes = [Change("reviewer.enabled", "set", True), Change("reviewer.process.doc_file", "set", "x.md")]
    assert apply_changes("a: 1\n", changes) == "a: 1\nreviewer:\n  enabled: true\n  process:\n    doc_file: x.md\n"

def test_set_through_an_empty_parent_fills_it():
    text = "reviewer:  # off\n#   enabled: true\nz: 1\n"
    assert apply_changes(text, [Change("reviewer.enabled", "set", True)]) == \
        "reviewer:  # off\n  enabled: true\n#   enabled: true\nz: 1\n"
    assert apply_changes(text, [Change("reviewer.enabled", "unset")]) == text

def test_a_key_appended_after_an_earlier_insert_lands_at_the_end():
    changes = [Change("a.c", "set", 2), Change("z", "set", 3)]
    assert apply_changes("a:\n  b: 1\n# tail\n", changes) == "a:\n  b: 1\n  c: 2\n# tail\nz: 3\n"

def test_set_map_is_a_block_at_the_files_indent_step():
    assert apply_changes("r:\n    a: 1\n", [Change("r.m", "set", {"k": "v", "l": [1]})]) == \
        "r:\n    a: 1\n    m:\n        k: v\n        l:\n        - 1\n"

def test_long_list_items_stay_on_one_line():
    item = "cd {worktree} && " + " ".join(["./gradlew"] * 12)
    assert apply_changes("a: 1\n", [Change("a", "set", [item])]) == f"a:\n- {item}\n"

def test_file_without_a_final_newline_keeps_it_that_way():
    assert apply_changes("a: 1", [Change("a", "set", 2)]) == "a: 2"
    assert apply_changes("a: 1", [Change("b", "set", 2)]) == "a: 1\nb: 2"

def test_unset_of_a_missing_key_changes_nothing():
    assert apply_changes("a: 1  # c\n", [Change("b.c", "unset")]) == "a: 1  # c\n"
    assert apply_changes("a: {}\n", [Change("a.x", "unset")]) == "a: {}\n"

def test_a_scalar_inside_a_flow_mapping_is_replaced_in_place():
    assert apply_changes("p: {a: 1, b: x}\n", [Change("p.b", "set", "y, z")]) == 'p: {a: 1, b: "y, z"}\n'
    with pytest.raises(YamlEditError):
        apply_changes("p: {a: 1, b: 2}\n", [Change("p.a", "unset")])

def test_refuses_a_path_through_a_scalar():
    with pytest.raises(YamlEditError):
        apply_changes("a: 1\n", [Change("a.b", "set", 2)])

@pytest.mark.parametrize("text, change, reason", [
    ("a: &x 1\nb: 2\n", Change("a", "set", 3), "a holds a YAML anchor (&) or alias (*)"),        # an anchored value
    ("r: &m\n  k: 1\n", Change("r.k", "set", 2), "r has a YAML anchor (&)"),                       # an anchored mapping
    ("a:\n  s: |+\n    x\n\nb: 1\n", Change("a.t", "set", 1),                                      # a kept tail (`|+`)
     "the edit would change more than the keys it names"),
    ("a: 1\n...\n", Change("b", "set", 2), "the file would not read as YAML after the edit (line 3)"),  # `...` at the end
    ("a: ~\n", Change("a.b", "set", 1), "a is not a mapping"),                                    # an explicit null
    ("a: null\n", Change("a.b", "unset"), "a is not a mapping"),
])
def test_refuses_anchors_a_kept_tail_a_document_end_and_an_explicit_null(text, change, reason):
    with pytest.raises(YamlEditError) as refused:
        apply_changes(text, [change])
    assert str(refused.value) == "edit this key in the file by hand: " + reason


# --- CodeRabbit fix wave ---

@pytest.mark.parametrize("text, change", [
    ("git:\n  name: |\n    Cleave Bot", Change("reviewer.quiet_minutes", "set", 45)),  # it would gain a newline
    ("git:\n  name: >\n    Cleave Bot", Change("git.depth", "set", 1)),
    ("name: |\n  Cleave Bot\nb: 2", Change("b", "unset")),                              # it would lose its newline
])
def test_an_edit_at_an_unended_files_end_never_changes_a_block_scalar(text, change):
    with pytest.raises(YamlEditError, match="the edit would change more than the keys it names"):
        apply_changes(text, [change])

@pytest.mark.parametrize("text, change, expected", [
    ("b: 1\nname: |\n  Cleave Bot", Change("b", "set", 2), "b: 2\nname: |\n  Cleave Bot"),       # an edit above it
    ("name: |\n  Cleave Bot", Change("name", "set", "x"), "name: x"),
    ("name: |-\n  Cleave Bot", Change("b", "set", 2), "name: |-\n  Cleave Bot\nb: 2"),            # no newline to gain
    ("name: |\n  Cleave Bot\nb: 1", Change("c", "set", [1]), "name: |\n  Cleave Bot\nb: 1\nc:\n- 1"),
])
def test_an_unended_file_with_a_block_scalar_is_edited_when_it_stays_the_same(text, change, expected):
    assert apply_changes(text, [change]) == expected
