# Jira Labels Reference

Every Jira label Cleave reads, what it does, where it's configured, and how it behaves on conflicts.

This doc is a user-facing reference. For the implementation/spec, see [docs/features/jira-integration.md](features/jira-integration.md); for how the skill flow takes a ticket, [docs/skill-flow.md](skill-flow.md#when-a-ticket-is-taken).

---

## Trigger labels

Tickets are picked up only if **all** trigger labels are set. The list is per-project.

- **Configured at:** `project.yaml` → `jira.trigger_labels` (list of strings)
- **Default:** `["ai-pipeline"]`
- **Empty:** a Jira project with `trigger_labels: []` is label-free: the label scan skips it and Cleave writes no label to its tickets ([below](#a-label-free-organization)).
- **Semantics:** AND. A ticket needs every label in the list. If you set `trigger_labels: [ai-pipeline, ready]`, only tickets carrying both labels are taken.
- **Why:** lets a project use one Jira instance for both AI-driven and human-only tickets without accidentally sweeping in everything.

```yaml
# config-live/projects/<project-id>/project.yaml
jira:
  trigger_labels:
    - ai-pipeline
```

## Ignore labels

If any of these labels is set on a ticket, it's skipped — even if it has all the trigger labels.

- **Configured at:** `project.yaml` → `jira.ignore_labels` (list of strings)
- **Default:** `[]` (empty)
- **Semantics:** OR. Any single match excludes the ticket.
- **Use cases:** `wip`, `human-only`, `do-not-automate`, …

```yaml
jira:
  ignore_labels:
    - human-only
    - do-not-automate
```

---

## Model selection labels

Override the Claude model for a single ticket.

| Label | Model |
|---|---|
| `model-haiku` | Claude Haiku |
| `model-sonnet` | Claude Sonnet |
| `model-opus` | Claude Opus |
| `model-fable` | Claude Fable |

- **Where:** add the label on the Jira ticket itself, **before** Cleave takes it.
- **Snapshot timing:** the model is resolved once, when the ticket is taken, and stored with its skill run. Re-labeling later does not affect that run; drop the run and take the ticket again (`analyze ACME-1`) if you need to switch.
- **Case rules:** the prefix `model-` must be lowercase. The short name (`opus`/`sonnet`/`haiku`) is matched case-insensitively, so `model-OPUS` works.
- **Conflicts:** if a ticket has multiple model labels (e.g. `model-opus` + `model-haiku`), or an unknown short name (`model-llama`), the global default is used **and** Cleave posts a Jira comment explaining which labels were ignored.
- **Default model:** set in the dashboard's **Settings** view. Stored in the dashboard SQLite and read when a ticket is taken.

---

## Repo-routing label (multi-repo projects)

When a project has more than one repo (`config-live/projects/<id>/repos/*.yaml`), every repo can declare a unique label that routes a ticket to it.

- **Configured at:** `repos/<repo-id>.yaml` → `tracker_label` (single string; the older name `jira_repo_label` is still read)
- **Default:** `""` (no routing label)
- **Semantics:** if the ticket carries this label, it is taken into that repo; with the labels of two repos, the first of its labels that names a repo decides. A ticket that carries no repo's label is taken into no repo: the daemon log says `Ticket ACME-1 has no matching repo label (labels: …)`.
- **Use case:** a project with `frontend.yaml` and `backend.yaml` repos can label tickets `repo-frontend` or `repo-backend` to route them.

```yaml
# config-live/projects/<id>/repos/frontend.yaml
repo:
  id: frontend
  name: ...
tracker_label: repo-frontend
```

---

## A label-free organization

An organization (a project, in the YAML) on Jira whose trigger labels are an explicit empty list is **label-free**: Cleave never writes a label to its tickets and takes them without one.

```yaml
# config-live/projects/<project-id>/project.yaml
tracker:
  provider: jira
  jira:
    project_key: SHOP
    trigger_labels: []
```

- **The signal:** `trigger_labels: []` in `project.yaml`, on Jira (under `tracker.jira`, or in the older top-level `jira:` block). An absent key still loads as `["ai-pipeline"]`, so only the key given with no label makes an organization label-free: `[]`, or the key with no value. A Trello project with an empty list is not label-free: its label scan takes nothing, as before.
- **No label scan.** The label scan does not poll a label-free organization. Its tickets come from the dashboard's [Unsorted](dashboard.md#unsorted) column (the To Do tickets assigned to the account Cleave signs in with), into the repo you pick on the card, or by `analyze` and the take field ([Taking a ticket by hand](skill-flow.md#taking-a-ticket-by-hand)).
- **No label written** by any of the label-free organization's own paths: Take on its Unsorted cards, `analyze`, the take field. The moves to In Progress and In Review and the `PR opened: <url>` comment stay. The exception is a run published from the skill's stop: it makes no move to In Review and leaves the status as it is, and its comment says what the PR does ([What the run publishes](skill-flow.md#what-the-run-publishes)). A labelled organization that reads the same Jira project still labels the tickets it takes, its Unsorted Take included.
- **No repo label.** `tracker_label` is not needed: Unsorted offers every served repo of the organization on every card, and a repo label the organization has routes nothing.
- **Labels Cleave still reads:** the ignore labels leave a ticket out of Unsorted, and a `model-*` label put on a ticket by hand still chooses its model.
- **Which organization a key belongs to** (`analyze`, the take field): a ticket that carries a repo label of a labelled project goes there, as before. Otherwise it belongs to the label-free organization on the Jira host of the tracker that returned it (the host of `tracker.jira.url`; an empty URL, or one whose host cannot be read, is on no host) whose `project_key` is the key's prefix (`SHOP-1` → `SHOP`), and is taken into a repo as [Taking a ticket by hand](skill-flow.md#taking-a-ticket-by-hand) says.
- **One run between organizations on one Jira project.** When two organizations read the same Jira project (the same host and `project_key`) and one of them is label-free, a ticket gets one run between them: while one has a run of it that has not ended, the other's takes are refused (`SHOP-1: <organization> already has a run for it`), its label scan included, and its Unsorted leaves the ticket out. Two labelled organizations on one Jira project each take a ticket by their own labels, as before.
- **A project that already had `trigger_labels: []`** (its label scan took nothing) is label-free now: its Unsorted Take no longer writes labels, every Unsorted card offers every served repo, and its repo labels no longer route a ticket.

---

## Quick reference table

| Label pattern | Where set | Where read | Effect |
|---|---|---|---|
| Custom (e.g. `ai-pipeline`) | Jira ticket | `project.yaml: jira.trigger_labels` | Ticket can be taken (AND across list) |
| Custom (e.g. `human-only`) | Jira ticket | `project.yaml: jira.ignore_labels` | Skip ticket (OR across list) |
| `model-haiku` / `model-sonnet` / `model-opus` / `model-fable` | Jira ticket | Hard-coded in `orchestrator/model_resolver.py` | Override Claude model for this ticket |
| Custom (e.g. `repo-frontend`) | Jira ticket | `repos/<repo-id>.yaml: tracker_label` | Route ticket to a specific repo |

## Anti-patterns to avoid

- **Don't put `model-*` in `trigger_labels`.** Trigger labels decide which tickets are taken; model labels select a model. Mixing them means tickets without a model preference are not taken.
- **Don't expect mid-flight relabeling to switch the model.** It won't. The take is the snapshot point.
- **Don't reuse the same label as both `trigger_labels` and `tracker_label`.** It works mechanically, but the intent is muddled — keep them in different namespaces (e.g. `ai-pipeline` for trigger, `repo-frontend` for routing).
