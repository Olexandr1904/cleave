"""AssignedStore: the stored To do list of each project and its last read."""
from __future__ import annotations

import logging

import pytest

from orchestrator.reviewer.db import connect
from orchestrator.skillflow.assigned_store import AssignedRead, AssignedStore, AssignedTicket

T0, T1 = "2026-12-07T10:00:00+00:00", "2026-12-07T10:05:00+00:00"


def _ticket(key: str, **kw) -> AssignedTicket:
    base = dict(summary=f"Fix {key}", status="Open", priority="High", issue_type="Bug",
                url=f"https://acme.example/browse/{key}", labels=(), offers=("app",))
    return AssignedTicket(key=key, **{**base, **kw})


@pytest.fixture
def store(tmp_path):
    return AssignedStore(connect(tmp_path / "reviewer.db"))


def test_replace_then_listed_keeps_the_order(store):
    store.replace("acme", [_ticket("ACME-2"), _ticket("ACME-1", labels=("x",), offers=("app", "web"))], T0)
    assert store.listed("acme") == [_ticket("ACME-2"), _ticket("ACME-1", labels=("x",), offers=("app", "web"))]


def test_replace_drops_the_tickets_no_longer_listed(store):
    store.replace("acme", [_ticket("ACME-1"), _ticket("ACME-2")], T0)
    store.replace("acme", [_ticket("ACME-2")], T1)
    assert [t.key for t in store.listed("acme")] == ["ACME-2"]


def test_failed_keeps_the_list_and_the_last_read_time(store):
    store.replace("acme", [_ticket("ACME-1")], T0)
    store.failed("acme", "ConnectTimeout: Jira", T1)
    assert [t.key for t in store.listed("acme")] == ["ACME-1"]
    assert store.read_of("acme") == AssignedRead(read_at=T0, error="ConnectTimeout: Jira")


def test_a_failure_before_any_read_has_no_read_time(store):
    store.failed("acme", "boom", T1)
    assert store.read_of("acme") == AssignedRead(read_at="", error="boom")
    assert store.listed("acme") == []


def test_replace_clears_the_error(store):
    store.failed("acme", "boom", T0)
    store.replace("acme", [], T1)
    assert store.read_of("acme") == AssignedRead(read_at=T1, error="")


def test_claim_takes_the_row_once(store):
    store.replace("acme", [_ticket("ACME-1")], T0)
    assert store.claim("acme", "ACME-1") == _ticket("ACME-1")
    assert store.claim("acme", "ACME-1") is None
    assert store.listed("acme") == []


def test_restore_puts_it_back_in_place(store):
    store.replace("acme", [_ticket("ACME-1"), _ticket("ACME-2"), _ticket("ACME-3")], T0)
    claimed = store.claim("acme", "ACME-2")
    store.restore("acme", claimed)
    assert [t.key for t in store.listed("acme")] == ["ACME-1", "ACME-2", "ACME-3"]


def test_projects_are_kept_apart(store):
    store.replace("acme", [_ticket("ACME-1")], T0)
    store.replace("octo", [_ticket("OCTO-1")], T0)
    assert store.claim("octo", "ACME-1") is None
    assert [t.key for t in store.listed("acme")] == ["ACME-1"]
    assert store.projects() == ["acme", "octo"]
    assert store.read_of("nobody") is None


def test_a_damaged_row_is_skipped(store, caplog):
    store.replace("acme", [_ticket("ACME-1"), _ticket("ACME-2")], T0)
    store._conn.execute("UPDATE assigned_tickets SET data = 'not json' WHERE key = 'ACME-1'")
    with caplog.at_level(logging.WARNING):
        assert [t.key for t in store.listed("acme")] == ["ACME-2"]
    assert "ACME-1" in caplog.text


def test_hide_moves_ticket_out_of_list(store):
    store.replace("acme", [_ticket("ACME-1"), _ticket("ACME-2")], T0)
    assert store.hide("acme", "ACME-1", T1) is True
    assert [t.key for t in store.listed("acme")] == ["ACME-2"]
    assert store.hidden("acme") == [_ticket("ACME-1")]
    assert store.hidden("acme")[0].summary == "Fix ACME-1"
    assert store.hidden_keys("acme") == {"ACME-1"}


def test_hide_unlisted_is_false(store):
    store.replace("acme", [_ticket("ACME-1")], T0)
    assert store.hide("acme", "ACME-9", T1) is False
    assert store.hidden("acme") == []


def test_unhide_removes_row(store):
    store.replace("acme", [_ticket("ACME-1")], T0)
    store.hide("acme", "ACME-1", T1)
    assert store.unhide("acme", "ACME-1") is True
    assert store.unhide("acme", "ACME-1") is False
    assert store.hidden("acme") == []


def test_hidden_is_ordered_by_hidden_at_and_per_project(store):
    store.replace("acme", [_ticket("ACME-1"), _ticket("ACME-2")], T0)
    store.hide("acme", "ACME-2", T0)
    store.hide("acme", "ACME-1", T1)
    assert [t.key for t in store.hidden("acme")] == ["ACME-2", "ACME-1"]
    assert store.hidden("other") == []


def test_prune_hidden_keeps_only_the_given_keys_of_the_project(store):
    store.replace("acme", [_ticket("ACME-1"), _ticket("ACME-2")], T0)
    store.replace("other", [_ticket("ACME-1")], T0)
    for project, key in (("acme", "ACME-1"), ("acme", "ACME-2"), ("other", "ACME-1")):
        store.hide(project, key, T1)
    store.prune_hidden("acme", {"ACME-2", "ACME-9"})
    assert store.hidden_keys("acme") == {"ACME-2"} and store.hidden_keys("other") == {"ACME-1"}
    store.prune_hidden("acme", set())
    assert store.hidden_keys("acme") == set()


def test_forget_keeps_the_projects_hidden_tickets(store):
    """A project that loses its list for a while (a repo paused off the skill flow) keeps what was hidden in it."""
    store.replace("acme", [_ticket("ACME-1")], T0)
    store.hide("acme", "ACME-1", T1)
    store.forget("acme")
    assert store.listed("acme") == [] and store.hidden_keys("acme") == {"ACME-1"}
