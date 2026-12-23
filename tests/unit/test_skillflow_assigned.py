"""The To do column's poll and its Take: the operator's assigned tickets Cleave does not take."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from config.schemas import LoadedProject, ProjectConfig, ProjectInfo, RepoConfig, RepoInfo
from integrations.base.tracker import TicketData
from orchestrator.reviewer.db import connect
from orchestrator.skillflow.assigned import TODO_LIMIT, AssignedPoll
from orchestrator.skillflow.assigned_store import AssignedRead, AssignedStore
from orchestrator.skillflow.store import SkillStore
from orchestrator.switches import scope_of

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=timezone.utc)


class FakeTracker:
    def __init__(self):
        self.tickets: list[TicketData] | None = []
        self.error: Exception | None = None
        self.reads = 0
        self.labelled: list[tuple[str, list[str]]] = []
        self.label_error: Exception | None = None

    async def list_assigned_todo(self):
        self.reads += 1
        if self.error is not None:
            raise self.error
        return self.tickets

    async def add_labels(self, ticket_id, labels):
        await asyncio.sleep(0)
        if self.label_error is not None:
            raise self.label_error
        self.labelled.append((ticket_id, labels))


def repo(repo_id: str, served: bool = True) -> RepoConfig:
    """A repo of the project; one not `served` has no skill_flow section, so no skill runner serves it."""
    return RepoConfig(repo=RepoInfo(id=repo_id), tracker_label=f"repo-{repo_id}", skill_flow_set=served)


def ticket(key: str, *labels: str) -> TicketData:
    return TicketData(id=key, url=f"https://acme.example/browse/{key}", summary=f"Fix {key}", description="",
                      labels=list(labels), priority="High", issue_type="Bug", status="Open")


@pytest.fixture
def rig(tmp_path):
    conn = connect(tmp_path / "reviewer.db")
    r = SimpleNamespace(store=AssignedStore(conn), runs=SkillStore(conn), projects={}, trackers={}, served=set())

    def add(project_id, *repos, tracker=True):
        config = ProjectConfig(project=ProjectInfo(id=project_id))
        config.tracker.provider = "jira"
        config.tracker.jira.trigger_labels = ["ai-pipeline"]
        config.tracker.jira.ignore_labels = ["blocked"]
        r.projects[project_id] = LoadedProject(config=config, repos={cfg.repo.id: cfg for cfg in repos})
        r.served |= {scope_of(project_id, cfg.repo.id) for cfg in repos if cfg.skill_flow_set}
        if tracker:
            r.trackers[project_id] = FakeTracker()
        return r.trackers.get(project_id)

    def poll():
        return AssignedPoll(r.projects, r.trackers.get, r.store, r.runs, frozenset(r.served), now=lambda: NOW)

    r.add, r.poll = add, poll
    return r


@pytest.fixture
def acme(rig):
    """acme: `app` served, `web` not (no skill_flow section)."""
    return rig.add("acme", repo("app"), repo("web", served=False))


def listed(rig, project="acme"):
    return {t.key: t for t in rig.store.listed(project)}


async def test_a_ticket_without_labels_is_listed(rig, acme):
    acme.tickets = [ticket("ACME-1")]
    await rig.poll().cycle()
    got = listed(rig)["ACME-1"]
    assert (got.offers, got.blocked, got.summary, got.status, got.priority, got.issue_type) == (
        ("app",), "", "Fix ACME-1", "Open", "High", "Bug")
    assert got.url == "https://acme.example/browse/ACME-1"


async def test_a_ticket_with_every_trigger_label_and_its_repo_label_is_not_listed(rig, acme):
    acme.tickets = [ticket("ACME-1", "ai-pipeline", "repo-app")]
    await rig.poll().cycle()
    assert listed(rig) == {}


async def test_a_ticket_with_the_trigger_label_but_no_repo_label_is_listed(rig, acme):
    acme.tickets = [ticket("ACME-1", "ai-pipeline")]
    await rig.poll().cycle()
    assert listed(rig)["ACME-1"].offers == ("app",)
    assert listed(rig)["ACME-1"].labels == ("ai-pipeline",)


async def test_a_ticket_labelled_for_its_repo_without_the_trigger_is_offered_that_repo_only(rig):
    tracker = rig.add("acme", repo("app"), repo("api"))
    tracker.tickets = [ticket("ACME-1", "repo-api")]
    await rig.poll().cycle()
    assert listed(rig)["ACME-1"].offers == ("api",)


async def test_a_ticket_without_a_repo_label_is_offered_every_eligible_repo(rig):
    tracker = rig.add("acme", repo("app"), repo("web", served=False), repo("api"))
    tracker.tickets = [ticket("ACME-1")]
    await rig.poll().cycle()
    assert listed(rig)["ACME-1"].offers == ("app", "api")


async def test_a_ticket_labelled_for_an_unserved_repo_is_listed_blocked(rig, acme):
    acme.tickets = [ticket("ACME-1", "repo-web")]
    await rig.poll().cycle()
    got = listed(rig)["ACME-1"]
    assert (got.offers, got.blocked) == ((), "web")


async def test_an_ignore_label_keeps_a_ticket_out(rig, acme):
    acme.tickets = [ticket("ACME-1", "blocked")]
    await rig.poll().cycle()
    assert listed(rig) == {}


async def test_a_ticket_with_a_run_not_ended_is_not_listed(rig, acme):
    acme.tickets = [ticket("ACME-1"), ticket("ACME-2")]
    waiting = rig.runs.add_run("acme/web", "ACME-1", NOW.isoformat(), skill="fix-this")
    waiting.state = "waiting"
    rig.runs.save(waiting, NOW.isoformat())
    dropped = rig.runs.add_run("acme/app", "ACME-2", NOW.isoformat(), skill="fix-this")
    dropped.state = "dropped"
    rig.runs.save(dropped, NOW.isoformat())
    await rig.poll().cycle()
    assert list(listed(rig)) == ["ACME-2"]


async def test_a_project_without_an_eligible_repo_is_not_read(rig):
    tracker = rig.add("acme", repo("web", served=False))
    tracker.tickets = [ticket("ACME-1")]
    await rig.poll().cycle()
    assert tracker.reads == 0
    assert rig.store.read_of("acme") is None


async def test_a_repo_not_served_is_not_eligible(rig):
    tracker = rig.add("acme", repo("app"))
    rig.served.clear()
    tracker.tickets = [ticket("ACME-1")]
    await rig.poll().cycle()
    assert tracker.reads == 0


async def test_a_tracker_that_does_not_support_it_is_skipped(rig, acme):
    acme.tickets = None
    await rig.poll().cycle()
    assert rig.store.read_of("acme") is None


async def test_a_failed_read_keeps_the_list_and_records_the_error(rig, acme, caplog):
    acme.tickets = [ticket("ACME-1")]
    await rig.poll().cycle()
    acme.error = httpx.ConnectTimeout("slow")
    with caplog.at_level(logging.WARNING):
        await rig.poll().cycle()
    assert list(listed(rig)) == ["ACME-1"]
    assert rig.store.read_of("acme") == AssignedRead(read_at=NOW.isoformat(), error="ConnectTimeout")
    assert "Assigned poll of acme failed: ConnectTimeout" in caplog.text


async def test_the_list_is_cut_at_the_limit(rig, acme):
    acme.tickets = [ticket(f"ACME-{n}") for n in range(1, TODO_LIMIT + 6)]
    await rig.poll().cycle()
    assert len(rig.store.listed("acme")) == TODO_LIMIT
    assert rig.store.listed("acme")[0].key == "ACME-1"


async def test_one_failing_project_does_not_stop_the_next(rig, acme):
    acme.error = RuntimeError("down")
    octo = rig.add("octo", repo("app"))
    octo.tickets = [ticket("OCTO-1")]
    await rig.poll().cycle()
    assert list(listed(rig, "octo")) == ["OCTO-1"]


async def test_loop_stops_by_its_event(rig, acme):
    stop = asyncio.Event()
    task = asyncio.create_task(AssignedPoll(rig.projects, rig.trackers.get, rig.store, rig.runs,
                                            frozenset(rig.served), interval_seconds=3600, now=lambda: NOW).loop(stop))
    await asyncio.sleep(0.01)
    stop.set()
    await asyncio.wait_for(task, 1)
    assert acme.reads == 1


# --- Take ---

from orchestrator.skillflow.assigned import AssignedTake, TakeAnswer  # noqa: E402


class FakeTake:
    def __init__(self, answer=None):
        self.calls: list[list[str]] = []
        self.answer = answer

    async def __call__(self, keys):
        self.calls.append(keys)
        return self.answer or {"valid": list(keys), "invalid": []}


async def _listed(rig, tracker, *tickets):
    tracker.tickets = list(tickets)
    await rig.poll().cycle()


def _take(rig, take):
    return AssignedTake(rig.projects, rig.trackers.get, rig.store, take, runs=rig.runs, served=frozenset(rig.served))


async def test_take_labels_then_takes(rig, acme):
    await _listed(rig, acme, ticket("ACME-1"))
    take = FakeTake()
    answer = await _take(rig, take)("acme", "ACME-1", "app")
    assert answer == TakeAnswer("done", "Labelled and taken.")
    assert acme.labelled == [("ACME-1", ["ai-pipeline", "repo-app"])]
    assert take.calls == [["ACME-1"]]
    assert listed(rig) == {}


async def test_only_missing_labels_are_added(rig, acme):
    await _listed(rig, acme, ticket("ACME-1", "ai-pipeline"))
    await _take(rig, FakeTake())("acme", "ACME-1", "app")
    assert acme.labelled == [("ACME-1", ["repo-app"])]


async def test_no_label_call_when_none_is_missing(rig, acme):
    from orchestrator.skillflow.assigned_store import AssignedTicket
    # A stored ticket that already carries every label Take would add (labelled since the last poll, say).
    rig.store.replace("acme", [AssignedTicket("ACME-1", "s", "Open", "", "", "", ("ai-pipeline", "repo-app"),
                                              ("app",))], NOW.isoformat())
    take = FakeTake()
    assert (await _take(rig, take)("acme", "ACME-1", "app")).state == "done"
    assert acme.labelled == []
    assert take.calls == [["ACME-1"]]


async def test_a_failed_label_write_takes_nothing_and_keeps_the_card(rig, acme):
    await _listed(rig, acme, ticket("ACME-1"))
    acme.label_error = httpx.HTTPStatusError("no", request=httpx.Request("PUT", "https://acme.example"),
                                             response=httpx.Response(400))
    take = FakeTake()
    answer = await _take(rig, take)("acme", "ACME-1", "app")
    assert answer == TakeAnswer("refused", "Not labelled: HTTPStatusError 400. Nothing was taken.")
    assert take.calls == []
    assert list(listed(rig)) == ["ACME-1"]


async def test_a_refused_take_says_the_scan_takes_it(rig, acme):
    await _listed(rig, acme, ticket("ACME-1"))
    take = FakeTake({"valid": [], "invalid": ['ACME-1: tickets are paused globally — send "tickets start"']})
    answer = await _take(rig, take)("acme", "ACME-1", "app")
    assert answer == TakeAnswer(
        "refused", 'Labelled; not taken: tickets are paused globally — send "tickets start". '
                   "The label scan takes it when it can.")


async def test_a_key_not_listed_is_refused(rig, acme):
    await _listed(rig, acme, ticket("ACME-1"))
    assert await _take(rig, FakeTake())("acme", "ACME-9", "app") is None
    assert await _take(rig, FakeTake())("octo", "ACME-1", "app") is None
    assert acme.labelled == []


async def test_a_repo_not_offered_is_refused_and_the_card_stays(rig, acme):
    await _listed(rig, acme, ticket("ACME-1"))
    assert await _take(rig, FakeTake())("acme", "ACME-1", "web") is None
    assert acme.labelled == []
    assert list(listed(rig)) == ["ACME-1"]


async def test_a_second_press_is_refused(rig, acme):
    await _listed(rig, acme, ticket("ACME-1"))
    take = _take(rig, FakeTake())
    answers = await asyncio.gather(take("acme", "ACME-1", "app"), take("acme", "ACME-1", "app"))
    assert sorted(answers, key=lambda a: a is None) == [TakeAnswer("done", "Labelled and taken."), None]
    assert len(acme.labelled) == 1


async def test_a_project_no_longer_eligible_is_forgotten(rig, acme):
    await _listed(rig, acme, ticket("ACME-1"))
    del rig.projects["acme"].repos["app"]          # hot reload took the repo away
    await rig.poll().cycle()
    assert rig.store.listed("acme") == [] and rig.store.read_of("acme") is None


async def test_take_refuses_a_repo_no_longer_eligible(rig, acme):
    await _listed(rig, acme, ticket("ACME-1"))
    del rig.projects["acme"].repos["app"]          # hot reload took the repo away
    take = FakeTake()
    assert await _take(rig, take)("acme", "ACME-1", "app") is None
    assert acme.labelled == [] and take.calls == []


async def test_take_refuses_a_ticket_that_got_a_run_since_the_poll(rig, acme):
    await _listed(rig, acme, ticket("ACME-1"))
    rig.runs.add_run("acme/app", "ACME-1", NOW.isoformat(), skill="fix-this")   # queued: taken by the scan
    take = FakeTake()
    answer = await _take(rig, take)("acme", "ACME-1", "app")
    assert answer == TakeAnswer("refused", "ACME-1 already has a run: nothing was labelled.")
    assert acme.labelled == [] and take.calls == []


async def test_a_take_that_raises_is_refused(rig, acme):
    await _listed(rig, acme, ticket("ACME-1"))

    async def boom(keys):
        raise RuntimeError("intake down")

    answer = await _take(rig, boom)("acme", "ACME-1", "app")
    assert answer == TakeAnswer("refused", "Labelled; not taken: RuntimeError. The label scan takes it when it can.")


# --- a label-free organization ---

class FakeTakeInto:
    def __init__(self, answer=None):
        self.calls: list[tuple[str, str, str]] = []
        self.answer = answer

    async def __call__(self, key, project_id, repo_id):
        self.calls.append((key, project_id, repo_id))
        return self.answer or {"valid": [key], "invalid": []}


@pytest.fixture
def free(rig):
    """initech, label-free (trigger_labels: []): `pos` and `kds` served (`kds` without a repo label), `web` not."""
    kds = repo("kds")
    kds.tracker_label = ""
    tracker = rig.add("initech", repo("pos"), kds, repo("web", served=False))
    rig.projects["initech"].config.tracker.jira.trigger_labels = []
    return tracker


def _take_free(rig, take_into, take=None):
    return AssignedTake(rig.projects, rig.trackers.get, rig.store, take or FakeTake(), runs=rig.runs,
                        served=frozenset(rig.served), take_into=take_into)


async def test_label_free_lists_every_assigned_ticket_offering_every_served_repo(rig, free):
    free.tickets = [ticket("SHOP-1"), ticket("SHOP-2", "ai-pipeline", "repo-pos")]
    await rig.poll().cycle()
    assert [(t.key, t.offers, t.blocked) for t in listed(rig, "initech").values()] == [
        ("SHOP-1", ("pos", "kds"), ""), ("SHOP-2", ("pos", "kds"), "")]


async def test_label_free_take_writes_no_label(rig, free):
    await _listed(rig, free, ticket("SHOP-1"))
    take, take_into = FakeTake(), FakeTakeInto()
    answer = await _take_free(rig, take_into, take)("initech", "SHOP-1", "kds")
    assert answer == TakeAnswer("done", "Taken.")
    assert free.labelled == [] and take.calls == []
    assert take_into.calls == [("SHOP-1", "initech", "kds")]
    assert listed(rig, "initech") == {}


async def test_label_free_refused_take(rig, free):
    await _listed(rig, free, ticket("SHOP-1"))
    take_into = FakeTakeInto({"valid": [], "invalid": [
        'SHOP-1: tickets are paused for initech/kds — send "tickets start initech/kds"']})
    answer = await _take_free(rig, take_into)("initech", "SHOP-1", "kds")
    assert answer == TakeAnswer(
        "refused", 'Not taken: tickets are paused for initech/kds — send "tickets start initech/kds".')
    assert free.labelled == []
    assert list(listed(rig, "initech")) == ["SHOP-1"]


async def test_label_free_take_refused_for_a_run_does_not_bring_the_card_back(rig, free):
    """The ticket got a run since the poll (taken by hand, say): take_into refuses it, and the card stays away."""
    await _listed(rig, free, ticket("SHOP-1"))
    rig.runs.add_run("initech/pos", "SHOP-1", NOW.isoformat(), skill="fix-this")
    take_into = FakeTakeInto({"valid": [], "invalid": ["SHOP-1: already has a run (queued)"]})
    answer = await _take_free(rig, take_into)("initech", "SHOP-1", "kds")
    assert answer == TakeAnswer("refused", "Not taken: already has a run (queued).")
    assert free.labelled == [] and listed(rig, "initech") == {}


async def test_label_free_ignore_label_keeps_a_ticket_out(rig, free):
    free.tickets = [ticket("SHOP-1", "blocked"), ticket("SHOP-2")]
    await rig.poll().cycle()
    assert list(listed(rig, "initech")) == ["SHOP-2"]


async def test_label_free_take_that_raises_is_refused_and_keeps_the_card(rig, free):
    await _listed(rig, free, ticket("SHOP-1"))

    async def boom(key, project_id, repo_id):
        raise RuntimeError("intake down")

    assert await _take_free(rig, boom)("initech", "SHOP-1", "pos") == TakeAnswer("refused", "Not taken: RuntimeError.")
    assert list(listed(rig, "initech")) == ["SHOP-1"]


async def test_label_free_unserved_repo_is_refused(rig, free):
    await _listed(rig, free, ticket("SHOP-1"))
    take_into = FakeTakeInto()
    assert await _take_free(rig, take_into)("initech", "SHOP-1", "web") is None
    assert free.labelled == [] and take_into.calls == []
    assert list(listed(rig, "initech")) == ["SHOP-1"]


async def test_the_poll_reports_the_tracker_answered(rig, free):
    polled: list[int] = []
    poll = AssignedPoll(rig.projects, rig.trackers.get, rig.store, rig.runs, frozenset(rig.served), now=lambda: NOW,
                        on_polled=lambda: polled.append(1))
    free.tickets = [ticket("SHOP-1")]
    await poll.cycle()
    assert polled == [1]
    free.error = httpx.ConnectTimeout("slow")
    await poll.cycle()
    assert polled == [1]


async def test_a_labelled_projects_poll_leaves_the_report_to_the_label_scan(rig, acme):
    polled: list[int] = []
    poll = AssignedPoll(rig.projects, rig.trackers.get, rig.store, rig.runs, frozenset(rig.served), now=lambda: NOW,
                        on_polled=lambda: polled.append(1))
    acme.tickets = [ticket("ACME-1")]
    await poll.cycle()
    assert acme.reads == 1 and polled == []


async def test_poll_skips_hidden_keys(rig, acme):
    acme.tickets = [ticket("ACME-1"), ticket("ACME-2")]
    await rig.poll().cycle()
    assert rig.store.hide("acme", "ACME-1", NOW.isoformat())
    await rig.poll().cycle()
    assert list(listed(rig)) == ["ACME-2"]


async def test_poll_forgets_hidden_keys_the_tracker_no_longer_lists(rig, acme):
    """A hidden ticket done, reassigned or moved out of To Do is gone from Hidden at the next read."""
    acme.tickets = [ticket("ACME-1"), ticket("ACME-2")]
    await rig.poll().cycle()
    assert rig.store.hide("acme", "ACME-1", NOW.isoformat()) and rig.store.hide("acme", "ACME-2", NOW.isoformat())
    acme.tickets = [ticket("ACME-2")]
    await rig.poll().cycle()
    assert rig.store.hidden_keys("acme") == {"ACME-2"} and listed(rig) == {}


async def test_a_failed_read_keeps_the_hidden_keys(rig, acme):
    acme.tickets = [ticket("ACME-1")]
    await rig.poll().cycle()
    assert rig.store.hide("acme", "ACME-1", NOW.isoformat())
    acme.error = RuntimeError("down")
    await rig.poll().cycle()
    assert rig.store.hidden_keys("acme") == {"ACME-1"}
