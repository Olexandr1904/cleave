# tests/unit/test_skillflow_manual.py
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from config.schemas import (
    JiraConfig,
    LoadedProject,
    ProjectConfig,
    ProjectInfo,
    RepoConfig,
    RepoInfo,
    TrackerConfig,
)
from integrations.base.tracker import TicketData
from orchestrator.reviewer.db import connect
from orchestrator.skillflow.intake import Taken
from orchestrator.skillflow.manual import ManualTake
from orchestrator.skillflow.store import SkillStore
from orchestrator.switches import scope_of
from orchestrator.ticket_prioritizer import route_tickets

NOW = "2026-12-01T10:00:00+00:00"
INITECH_JIRA = "https://initech.atlassian.net"
REFUSAL = "SHOP-1: Initech works without labels — take it from To do, where you pick the repo."


class FakeTracker:
    """get_ticket answers with the ticket it knows under the key in any case, as Jira does, and raises for any other
    key; `asked` records every key."""

    def __init__(self, *tickets: TicketData):
        self.tickets = {t.id: t for t in tickets}
        self.asked: list[str] = []

    async def get_ticket(self, key):
        self.asked.append(key)
        if key.upper() not in self.tickets:
            raise LookupError(f"{key} does not exist")
        return self.tickets[key.upper()]


class FakeIntake:
    """The entrance: a ticket of a repo no runner serves (no skill_flow section) or with a run is refused, any other
    gets a queued run in the store, a ticket in `failing` raises. `calls` records every take."""

    def __init__(self, store: SkillStore):
        self.store = store
        self.calls: list[tuple] = []
        self.carried: list[tuple] = []   # (carry, handoff) of every take
        self.failing: dict[str, Exception] = {}
        self.held_ok: list[bool] = []

    async def take(self, ticket, project_id, repo_id, repo_cfg, tracker, *, explicit, carry=None, handoff="",
                   held_ok=False):
        self.calls.append((ticket.id, project_id, repo_id, repo_cfg, tracker, explicit))
        self.carried.append((carry, handoff))
        self.held_ok.append(held_ok)
        if ticket.id in self.failing:
            raise self.failing[ticket.id]
        scope = scope_of(project_id, repo_id)
        if not repo_cfg.skill_flow_set:
            return Taken(None, f"no skill runner serves {scope}")
        runs = self.store.runs_for_ticket(scope, ticket.id)
        if runs:
            return Taken(None, f"already has a run ({runs[-1].state})")
        return Taken(self.store.add_run(scope, ticket.id, NOW, skill="fix-this"))

    @property
    def offered(self) -> list[str]:
        return [key for key, *_ in self.calls]


def repo(repo_id: str, served: bool = True) -> RepoConfig:
    """A repo of the project; one not `served` has no skill_flow section, so no skill runner serves it."""
    return RepoConfig(repo=RepoInfo(id=repo_id), tracker_label=f"repo-{repo_id}", skill_flow_set=served)


def ticket(key: str, repo_id: str | None = "app") -> TicketData:
    labels = ["ai-pipeline"] + ([f"repo-{repo_id}"] if repo_id else [])
    return TicketData(id=key, url=f"https://acme.example/browse/{key}", summary=key, description="", labels=labels)


def label_free(project_id: str, name: str) -> LoadedProject:
    """A label-free project on the Initech Jira, project key SHOP, with repos pos and kds and no repo labels."""
    jira = JiraConfig(url=INITECH_JIRA, project_key="SHOP", trigger_labels=[])
    return LoadedProject(config=ProjectConfig(project=ProjectInfo(id=project_id, name=name),
                                              tracker=TrackerConfig(jira=jira)),
                         repos={repo_id: RepoConfig(repo=RepoInfo(id=repo_id)) for repo_id in ("pos", "kds")})


def shop(key: str, *labels: str) -> TicketData:
    return TicketData(id=key, url=f"{INITECH_JIRA}/browse/{key}", summary=key, description="", labels=list(labels))


def taken(rig) -> list[tuple[str, str, str]]:
    return [(key, project_id, repo_id) for key, project_id, repo_id, *_ in rig.intake.calls]


@pytest.fixture
def rig(tmp_path):
    """Project acme: app served, web and api not. Its tracker knows ACME-1, of app. Project initech (Initech) is
    label-free on the Initech Jira, project key SHOP, its repos pos and kds served; its own tracker knows SHOP-1, which has
    no label. `served` are the scopes a skill runner serves. The staged path answers every key it is given as queued,
    but those in `staged_refusing` with their reason."""
    store = SkillStore(connect(tmp_path / "reviewer.db"))
    tracker = FakeTracker(ticket("ACME-1"))
    initech_tracker = FakeTracker(shop("SHOP-1"))
    r = SimpleNamespace(store=store, intake=FakeIntake(store), tracker=tracker, initech_tracker=initech_tracker,
                        trackers={"acme": tracker, "initech": initech_tracker},
                        served={"acme/app", "initech/pos", "initech/kds"},
                        paused=set(), globally=False, staged_calls=[], staged_refusing={})
    r.projects = {"acme": LoadedProject(config=ProjectConfig(project=ProjectInfo(id="acme")),
                                        repos={cfg.repo.id: cfg for cfg in (repo("app"), repo("web", served=False),
                                                                            repo("api", served=False))}),
                  "initech": label_free("initech", "Initech")}

    async def staged(ticket_ids):
        r.staged_calls.append(list(ticket_ids))
        return {"valid": [key for key in ticket_ids if key not in r.staged_refusing],
                "invalid": [f"{key}: {r.staged_refusing[key]}" for key in ticket_ids if key in r.staged_refusing]}

    def manual():
        return ManualTake(r.projects, r.trackers, r.intake, staged=staged,
                          is_running=lambda project_id, repo_id: (not r.globally
                                                                  and scope_of(project_id, repo_id) not in r.paused),
                          paused_globally=lambda: r.globally, runs=r.store, served=frozenset(r.served))

    async def take(ticket_ids, **kwargs):
        return await manual()(ticket_ids, **kwargs)

    async def take_into(key, project_id, repo_id, **kwargs):
        return await manual().take_into(key, project_id, repo_id, **kwargs)

    async def take_placed(key, project_id, repo_id, **kwargs):
        return await manual().take_placed(key, project_id, repo_id, **kwargs)

    def run(scope, ticket_id, state, at=NOW):
        stored = r.store.add_run(scope, ticket_id, at, skill="fix-this")
        stored.state = state
        r.store.save(stored, at)
        return stored

    r.take, r.take_into, r.take_placed, r.run = take, take_into, take_placed, run
    return r


async def test_a_skill_repos_ticket_goes_to_the_entrance_as_explicit(rig):
    assert await rig.take(["ACME-1"]) == {"valid": ["ACME-1"], "invalid": []} and rig.staged_calls == []
    [(key, project_id, repo_id, repo_cfg, given, explicit)] = rig.intake.calls
    assert (key, project_id, repo_id, explicit) == ("ACME-1", "acme", "app", True)
    assert repo_cfg is rig.projects["acme"].repos["app"] and given is rig.tracker

async def test_a_routed_ticket_goes_to_the_entrance_and_any_other_to_the_staged_path(rig):
    for known in (ticket("ACME-2", "web"), ticket("ACME-3", "app"), ticket("ACME-4", "api"), ticket("ACME-5", None),
                  ticket("ACME-6", "app")):
        rig.tracker.tickets[known.id] = known
    rig.run("acme/app", "ACME-6", "queued")
    rig.staged_refusing["ACME-5"] = "no matching repo label in any project"
    answer = await rig.take(["ACME-2", "ACME-3", "ACME-4", "ACME-5", "ACME-6"])
    assert rig.staged_calls == [["ACME-5"]]                                    # routed to no repo
    assert rig.intake.offered == ["ACME-2", "ACME-3", "ACME-4", "ACME-6"]
    assert answer == {"valid": ["ACME-3"],
                      "invalid": ["ACME-2: no skill runner serves acme/web", "ACME-4: no skill runner serves acme/api",
                                  "ACME-6: already has a run (queued)",
                                  "ACME-5: no matching repo label in any project"]}

async def test_the_entrances_reason_is_the_answers(rig):
    rig.run("acme/app", "ACME-1", "pr_open")
    assert (await rig.take(["ACME-1"]))["invalid"] == ["ACME-1: already has a run (pr_open)"]

@pytest.mark.parametrize("globally", [True, False])
async def test_a_pause_refuses_the_take(rig, globally):
    if globally:
        rig.globally = True
        reason = 'tickets are paused globally — send "tickets start"'
    else:
        rig.paused.add("acme/app")
        reason = 'tickets are paused for acme/app — send "tickets start acme/app"'
    assert await rig.take(["ACME-1"]) == {"valid": [], "invalid": [f"ACME-1: {reason}"]}
    assert rig.intake.calls == [] and rig.staged_calls == []

async def test_a_ticket_no_tracker_knows_goes_to_the_staged_path(rig):
    rig.staged_refusing["ACME-9"] = "not found in any tracker"
    assert await rig.take(["ACME-9"]) == {"valid": [], "invalid": ["ACME-9: not found in any tracker"]}
    assert rig.staged_calls == [["ACME-9"]] and rig.intake.calls == []

async def test_the_first_tracker_that_knows_the_key_finds_it(rig):
    """A tracker that raises does not know the key; the next one is asked, and the ticket goes to the entrance with
    the tracker that answered. The answer names the ticket as that tracker does."""
    later = FakeTracker(ticket("ACME-1"))
    rig.trackers = {"beta": FakeTracker(), "acme": rig.tracker, "gamma": later}
    assert await rig.take(["acme-1", "acme-1"]) == {"valid": ["ACME-1"],
                                                    "invalid": ["ACME-1: already has a run (queued)"]}
    assert rig.trackers["beta"].asked == ["acme-1"] * 2 and later.asked == []
    assert [given for *_, given, _ in rig.intake.calls] == [rig.tracker] * 2

async def test_a_take_that_raises_holds_back_only_its_ticket(rig, caplog):
    rig.tracker.tickets["ACME-2"] = ticket("ACME-2")
    rig.intake.failing["ACME-1"] = OSError("no space at a private path")
    with caplog.at_level(logging.WARNING):
        answer = await rig.take(["ACME-1", "ACME-2"])
    assert answer == {"valid": ["ACME-2"], "invalid": ["ACME-1: internal error (OSError)"]}
    [record] = [r for r in caplog.records if r.name == "orchestrator.skillflow.manual"]
    assert "OSError at " in record.getMessage() and "private path" not in caplog.text

@pytest.mark.parametrize("android, backend", [(False, True), (True, False)])
async def test_a_ticket_with_two_repo_labels_goes_where_the_scan_sends_it(rig, android, backend):
    """android (label mobile) comes first in the config, backend (label api) second; ACME-5 carries api before mobile.
    The scan routes it by the first of its labels that names a repo (route_tickets): to backend, as "analyze" does."""
    project = LoadedProject(config=ProjectConfig(project=ProjectInfo(id="acme")), repos={
        "android": RepoConfig(repo=RepoInfo(id="android"), tracker_label="mobile", skill_flow_set=android),
        "backend": RepoConfig(repo=RepoInfo(id="backend"), tracker_label="api", skill_flow_set=backend)})
    rig.projects = {"acme": project}
    acme_5 = TicketData(id="ACME-5", url="https://acme.example/browse/ACME-5", summary="ACME-5", description="",
                        labels=["ai-pipeline", "api", "mobile"])
    rig.tracker.tickets["ACME-5"] = acme_5
    assert [pt.repo_id for pt in route_tickets([acme_5], project)] == ["backend"]
    await rig.take(["ACME-5"])
    # Served or not, backend's: the entrance refuses a repo no runner serves.
    assert [repo_id for _, _, repo_id, *_ in rig.intake.calls] == ["backend"] and rig.staged_calls == []


async def test_a_label_free_ticket_with_one_served_repo_is_taken_into_it(rig):
    rig.served.discard("initech/kds")
    assert await rig.take(["SHOP-1"]) == {"valid": ["SHOP-1"], "invalid": []}
    [(key, project_id, repo_id, repo_cfg, given, explicit)] = rig.intake.calls
    assert (key, project_id, repo_id, explicit) == ("SHOP-1", "initech", "pos", True)
    assert repo_cfg is rig.projects["initech"].repos["pos"] and given is rig.initech_tracker

async def test_a_label_free_ticket_with_several_repos_is_refused(rig):
    assert await rig.take(["SHOP-1"]) == {"valid": [], "invalid": [REFUSAL]}
    assert rig.intake.calls == []

@pytest.mark.parametrize("newest, older", [("kds", "pos"), ("pos", "kds")])
async def test_a_label_free_ticket_goes_to_the_repo_of_its_latest_run(rig, newest, older):
    """The newest run by created_at: not the last one stored, nor the first or last repo of the config (pos, kds)."""
    rig.run(f"initech/{newest}", "SHOP-1", "dropped")
    rig.run(f"initech/{older}", "SHOP-1", "failed", at="2026-12-01T09:00:00+00:00")
    await rig.take(["SHOP-1"])
    assert taken(rig) == [("SHOP-1", "initech", newest)]

@pytest.mark.parametrize("kds_served", [True, False])
async def test_a_label_free_ticket_never_reaches_the_staged_path(rig, kds_served):
    if not kds_served:
        rig.served.discard("initech/kds")
    await rig.take(["SHOP-1"])
    assert rig.staged_calls == []

@pytest.mark.parametrize("kds_served", [True, False])
async def test_a_lower_case_key_is_owned(rig, kds_served):
    if not kds_served:
        rig.served.discard("initech/kds")
    answer = await rig.take(["shop-1"])
    assert answer == ({"valid": [], "invalid": [REFUSAL]} if kds_served else {"valid": ["SHOP-1"], "invalid": []})
    assert rig.staged_calls == []

async def test_a_labelled_projects_repo_label_still_wins(rig):
    """A ticket of the label-free organization's Jira that carries acme's repo label goes to acme/app, with the
    tracker that found it, as before."""
    rig.initech_tracker.tickets["SHOP-2"] = shop("SHOP-2", "ai-pipeline", "repo-app")
    assert await rig.take(["SHOP-2"]) == {"valid": ["SHOP-2"], "invalid": []}
    [(key, project_id, repo_id, _, given, _)] = rig.intake.calls
    assert (key, project_id, repo_id) == ("SHOP-2", "acme", "app") and given is rig.initech_tracker

async def test_a_label_free_projects_repo_label_does_not_route(rig):
    rig.projects["initech"].repos["pos"].tracker_label = "repo-pos"
    rig.initech_tracker.tickets["SHOP-1"] = shop("SHOP-1", "repo-pos")
    assert await rig.take(["SHOP-1"]) == {"valid": [], "invalid": [REFUSAL]}
    assert rig.intake.calls == []

async def test_a_latest_run_in_a_repo_no_longer_served_falls_back(rig):
    rig.run("initech/kds", "SHOP-1", "dropped")
    rig.served.discard("initech/kds")
    await rig.take(["SHOP-1"])
    assert taken(rig) == [("SHOP-1", "initech", "pos")]

async def test_the_owners_tracker_makes_the_take(rig):
    """acme's tracker is on the same Jira site and is asked first: it finds SHOP-1, but the take (and its move to in
    progress) is made with initech's."""
    rig.projects["acme"].config.tracker.jira.url = INITECH_JIRA
    rig.tracker.tickets["SHOP-1"] = rig.initech_tracker.tickets["SHOP-1"]
    rig.served.discard("initech/kds")
    assert await rig.take(["SHOP-1"]) == {"valid": ["SHOP-1"], "invalid": []}
    assert rig.tracker.asked == ["SHOP-1"] and rig.initech_tracker.asked == []
    [(*_, given, _)] = rig.intake.calls
    assert given is rig.initech_tracker

async def test_a_finder_on_another_jira_host_sends_the_ticket_to_the_staged_path(rig):
    """acme's tracker, on another Jira, is asked first and returns an unlabelled SHOP-1: initech does not own it there."""
    rig.projects["acme"].config.tracker.jira.url = "https://acme.atlassian.net"
    rig.tracker.tickets["SHOP-1"] = shop("SHOP-1")
    assert await rig.take(["SHOP-1"]) == {"valid": ["SHOP-1"], "invalid": []}    # the staged path's answer
    assert rig.staged_calls == [["SHOP-1"]] and rig.intake.calls == [] and rig.initech_tracker.asked == []


@pytest.mark.parametrize("acme_url, initech_url", [("", ""), ("https://[bad", INITECH_JIRA)])
async def test_a_finder_with_no_host_finds_no_owner(rig, acme_url, initech_url):
    """acme's Jira URL is empty as initech's is, or cannot be read: a host that is not there is no host."""
    rig.projects["acme"].config.tracker.jira.url = acme_url
    rig.projects["initech"].config.tracker.jira.url = initech_url
    rig.tracker.tickets["SHOP-1"] = shop("SHOP-1")
    assert await rig.take(["SHOP-1"]) == {"valid": ["SHOP-1"], "invalid": []}    # the staged path's answer
    assert rig.staged_calls == [["SHOP-1"]] and rig.intake.calls == []


@pytest.mark.parametrize("field", ["url", "project_key"])
async def test_a_label_free_jira_url_or_key_with_no_value_owns_nothing(rig, field):
    """`url:` or `project_key:` left with no value in initech's project.yaml loads as None: a key no repo label routes
    still goes to the staged path, as before, and take_into refuses."""
    setattr(rig.projects["initech"].config.tracker.jira, field, None)
    rig.projects["acme"].config.tracker.jira.url = INITECH_JIRA if field == "project_key" else "https://acme.atlassian.net"
    rig.tracker.tickets["ACME-7"] = ticket("ACME-7", repo_id=None)
    assert await rig.take(["ACME-7"]) == {"valid": ["ACME-7"], "invalid": []}    # the staged path's answer
    assert rig.staged_calls == [["ACME-7"]] and rig.intake.calls == []
    if field == "project_key":
        assert await rig.take_into("SHOP-1", "initech", "pos") == {"valid": [], "invalid": ["SHOP-1: not a ticket of Initech"]}


async def test_an_owner_without_a_tracker_is_refused(rig):
    """initech owns SHOP-1, found by acme's tracker on its Jira, but no tracker was built for initech: nothing is taken."""
    rig.projects["acme"].config.tracker.jira.url = INITECH_JIRA
    rig.tracker.tickets["SHOP-1"] = shop("SHOP-1")
    rig.served.discard("initech/kds")
    del rig.trackers["initech"]
    assert await rig.take(["SHOP-1"]) == {"valid": [], "invalid": ["SHOP-1: not found"]}
    assert rig.intake.calls == [] and rig.staged_calls == []


@pytest.mark.parametrize("name, names", [("Initech Two", "Initech, Initech Two"), ("", "Initech, initech2")])
async def test_two_label_free_owners_refuse(rig, name, names):
    rig.projects["initech2"] = label_free("initech2", name)
    rig.served.discard("initech/kds")    # initech alone would take it into pos
    assert await rig.take(["SHOP-1"]) == {
        "valid": [], "invalid": [f"SHOP-1: {names} works without labels — take it from To do, where you pick the repo."]}
    assert rig.intake.calls == [] and rig.staged_calls == []

async def test_take_into_takes_into_the_named_repo(rig):
    assert await rig.take_into("SHOP-1", "initech", "kds") == {"valid": ["SHOP-1"], "invalid": []}
    [(key, project_id, repo_id, repo_cfg, given, explicit)] = rig.intake.calls
    assert (key, project_id, repo_id, explicit) == ("SHOP-1", "initech", "kds", True)
    assert repo_cfg is rig.projects["initech"].repos["kds"] and given is rig.initech_tracker

async def test_take_into_hands_the_carry_and_the_handoff_to_the_entrance(rig):
    await rig.take_into("SHOP-1", "initech", "kds", carry={"status": "Open"}, handoff="# Handoff")
    assert rig.intake.carried == [({"status": "Open"}, "# Handoff")]

async def test_a_call_hands_the_carry_and_the_handoff_on_for_one_key_only(rig):
    await rig.take(["ACME-1"], carry={"status": "Open"}, handoff="# Handoff")
    await rig.take(["SHOP-1"], scope="initech/pos", carry={"status": "Done"}, handoff="# Two")
    assert rig.intake.carried == [({"status": "Open"}, "# Handoff"), ({"status": "Done"}, "# Two")]
    rig.intake.carried.clear()
    rig.tracker.tickets["ACME-2"] = ticket("ACME-2")
    await rig.take(["ACME-2", "ACME-3"], carry={"status": "Open"}, handoff="# Handoff")
    assert rig.intake.carried == [(None, "")]

@pytest.mark.parametrize("globally", [True, False])
async def test_take_into_keeps_the_pause_refusals(rig, globally):
    if globally:
        rig.globally = True
        reason = 'tickets are paused globally — send "tickets start"'
    else:
        rig.paused.add("initech/kds")
        reason = 'tickets are paused for initech/kds — send "tickets start initech/kds"'
    assert await rig.take_into("SHOP-1", "initech", "kds") == {"valid": [], "invalid": [f"SHOP-1: {reason}"]}
    assert rig.intake.calls == []

async def test_take_into_refuses_another_projects_key(rig):
    assert await rig.take_into("ACME-1", "initech", "pos") == {"valid": [], "invalid": ["ACME-1: not a ticket of Initech"]}
    assert rig.intake.calls == [] and rig.initech_tracker.asked == []

async def test_take_into_refuses_a_labelled_project_and_an_unserved_repo(rig):
    rig.served.discard("initech/kds")
    assert await rig.take_into("ACME-1", "acme", "app") == {"valid": [],
                                                           "invalid": ["ACME-1: acme takes its tickets by label"]}
    assert await rig.take_into("SHOP-1", "initech", "kds") == {"valid": [],
                                                           "invalid": ["SHOP-1: no skill runner serves initech/kds"]}
    assert rig.intake.calls == [] and rig.tracker.asked == rig.initech_tracker.asked == []

async def test_take_into_refuses_a_project_this_daemon_does_not_know(rig):
    assert await rig.take_into("SHOP-1", "ghost", "pos") == {
        "valid": [], "invalid": ["SHOP-1: organization 'ghost' is not known to this daemon"]}
    assert rig.intake.calls == [] and rig.initech_tracker.asked == []


async def test_take_into_answers_a_key_its_tracker_does_not_know(rig):
    assert await rig.take_into("SHOP-9", "initech", "pos") == {"valid": [], "invalid": ["SHOP-9: not found"]}
    assert rig.initech_tracker.asked == ["SHOP-9"]
    del rig.trackers["initech"]    # no tracker was built for it (a Jira URL left empty)
    assert await rig.take_into("SHOP-1", "initech", "pos") == {"valid": [], "invalid": ["SHOP-1: not found"]}
    assert rig.intake.calls == []

async def test_a_scope_takes_a_label_free_ticket_into_its_repo(rig):
    assert await rig.take(["SHOP-1"], scope="initech/kds") == {"valid": ["SHOP-1"], "invalid": []}
    assert taken(rig) == [("SHOP-1", "initech", "kds")]

async def test_a_scope_on_a_labelled_ticket_is_ignored(rig):
    assert await rig.take(["ACME-1"], scope="acme/web") == {"valid": ["ACME-1"], "invalid": []}
    assert taken(rig) == [("ACME-1", "acme", "app")]

async def test_a_scope_goes_with_one_key_and_a_served_repo(rig):
    """With more keys each is taken as without it: SHOP-1 has two served repos and is refused. A scope whose repo is
    no longer served is refused: the ticket does not go to the organization's other repo."""
    assert await rig.take(["SHOP-1", "ACME-1"], scope="initech/kds") == {"valid": ["ACME-1"], "invalid": [REFUSAL]}
    rig.served.discard("initech/kds")
    assert await rig.take(["SHOP-1"], scope="initech/kds") == {
        "valid": [], "invalid": ["SHOP-1: no skill runner serves initech/kds"]}
    assert taken(rig) == [("ACME-1", "acme", "app")]


async def test_take_into_refuses_a_ticket_jira_answers_under_another_projects_key(rig):
    """A ticket moved to another Jira project still answers to its old key."""
    rig.initech_tracker.tickets["SHOP-9"] = shop("MOVED-3")
    assert await rig.take_into("SHOP-9", "initech", "pos") == {"valid": [], "invalid": ["MOVED-3: not a ticket of Initech"]}
    assert rig.intake.calls == []


# --- take_placed: Move's take, into the repo chosen ---

async def test_take_placed_takes_into_the_chosen_repo_whatever_the_labels(rig):
    """A ticket that also carries another repo's label, which the label routing would pick first."""
    rig.tracker.tickets["ACME-7"] = TicketData(id="ACME-7", url="https://acme.example/browse/ACME-7", summary="",
                                               description="", labels=["ai-pipeline", "repo-web", "repo-app"])
    assert await rig.take(["ACME-7"]) == {"valid": [], "invalid": ["ACME-7: no skill runner serves acme/web"]}
    rig.intake.calls.clear()
    answer = await rig.take_placed("ACME-7", "acme", "app", carry={"status": "Open"}, handoff="# Handoff",
                                   held_ok=True)
    assert answer == {"valid": ["ACME-7"], "invalid": []}
    assert taken(rig) == [("ACME-7", "acme", "app")] and rig.intake.calls[0][5] is True
    assert rig.intake.carried[-1] == ({"status": "Open"}, "# Handoff") and rig.intake.held_ok[-1] is True


async def test_take_placed_takes_a_label_free_ticket(rig):
    assert await rig.take_placed("SHOP-1", "initech", "kds") == {"valid": ["SHOP-1"], "invalid": []}
    assert taken(rig) == [("SHOP-1", "initech", "kds")] and rig.intake.held_ok == [False]


@pytest.mark.parametrize("globally", [True, False])
async def test_take_placed_keeps_the_pause_refusals(rig, globally):
    if globally:
        rig.globally = True
        reason = 'tickets are paused globally — send "tickets start"'
    else:
        rig.paused.add("acme/app")
        reason = 'tickets are paused for acme/app — send "tickets start acme/app"'
    assert await rig.take_placed("ACME-1", "acme", "app") == {"valid": [], "invalid": [f"ACME-1: {reason}"]}
    assert rig.intake.calls == []


async def test_take_placed_refuses_an_unknown_repo_and_answers_an_unknown_key(rig):
    assert await rig.take_placed("ACME-1", "acme", "gone") == {
        "valid": [], "invalid": ["ACME-1: acme/gone is not known to this daemon"]}
    assert await rig.take_placed("ACME-1", "ghost", "app") == {
        "valid": [], "invalid": ["ACME-1: ghost/app is not known to this daemon"]}
    assert await rig.take_placed("ACME-9", "acme", "app") == {"valid": [], "invalid": ["ACME-9: not found"]}
    assert rig.intake.calls == []


async def test_take_placed_refuses_a_ticket_jira_answers_under_another_key(rig):
    """A moved ticket: Jira answers it under its new key, which is not the run's ticket."""
    rig.tracker.tickets["ACME-8"] = TicketData(id="MOVED-3", url="https://acme.example/browse/MOVED-3", summary="",
                                               description="", labels=["ai-pipeline", "repo-app"])
    assert await rig.take_placed("ACME-8", "acme", "app") == {"valid": [], "invalid": ["MOVED-3: not a ticket of acme"]}
    assert rig.intake.calls == []
    assert await rig.take_placed("acme-1", "acme", "app") == {"valid": ["ACME-1"], "invalid": []}   # any case
