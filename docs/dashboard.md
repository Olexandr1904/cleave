# Dashboard Reference

Tour of the Cleave web dashboard: every view, every button, what each one does.

This doc is a user-facing reference.

---

## Starting and reaching it

The dashboard runs in-process with the daemon — when you start Cleave (`./run.sh` or `python main.py --config config-live`), the dashboard comes up at the same time.

- **URL:** [http://localhost:8080](http://localhost:8080) (defaults; the daemon binds to `dashboard.host` `0.0.0.0` and listens on `dashboard.port` `8080`)
- **Configured at:** `global.yaml` → `dashboard.host`, `dashboard.port`
- **Disable:** `dashboard.enabled: false` in `global.yaml`
- **Who can reach it:** `dashboard.allowed_networks`, a list of CIDR ranges. Default: `["127.0.0.0/8", "::1/128", "100.64.0.0/10", "fd7a:115c:a1e0::/48"]` (the host itself and the Tailscale ranges). A peer outside the list gets `403 Forbidden`, whatever `dashboard.host` binds to. Add a range to open the dashboard to another network
- **Which names it answers:** a request must name the dashboard (its `Host` header) by an IP address, `localhost`, a Tailscale name (`*.ts.net`), this machine's hostname in full or short (`box.local` or `box`), or a name in `dashboard.allowed_hosts` (a list, default empty); any other `Host`, or none, gets `403 Forbidden`. That stops a DNS-rebinding page, whose own name points at this host, from reaching the dashboard through the operator's browser. Add a name to reach the dashboard by another DNS name. Checked with `allowed_networks`
- **Cross-site writes:** on every route, a write (`POST`/`PUT`/`PATCH`/`DELETE`) whose `Origin` or `Sec-Fetch-Site` header names another site is refused with `403 cross-site request refused`. The reviews routes (`/api/reviews/…`), the Tickets view's writes (`/api/runs/…`), `PUT /api/settings/telegram-language` and `PUT /api/settings/commit-attribution` also refuse a body not sent as `Content-Type: application/json`, which another site's page cannot send without a CORS preflight. curl, which sends neither header, passes
- **Database:** `dashboard.db_path` (default `data/events.db`) — SQLite event store
- **Auto-refresh:** every 30 s, toggle off via the **Auto (30s)** checkbox
- **URL hash routing:** the active view and the tree's selected node are saved in the URL hash, so refreshing keeps you on the same page: `#/tickets[/<organization>[/<repo>]]`, `#/reviews[/<organization>[/<repo>]]` (the ids, as in the config, each percent-encoded: `my org` is `my%20org`), `#/eventlog`, `#/settings`. Tickets of All is the home view: no hash, an unknown one, and the hashes of the views that are gone (`#/board`, `#/comparison`, `#/ticket/…`) open it. A hash naming an organization or a repo the tree does not have (one since removed, say) shows All; an older `#/reviews/<project>/<repo>` link still opens that repo

If `projects` is empty when the daemon starts, the dashboard still comes up so you can create your first organization from the wizard.

---

## Sidebar

The sidebar is a tree of the loaded config. The dashboard calls a project an **organization**; the config, the API and the addresses keep `project`.

- **All** — every organization
- each **organization**: its `project.name`, else its id, with a ▾/▸ toggle that shows or hides its repos (the browser remembers it), and, on hover, **+ repo**, which opens the [wizard](#-new-organization-wizard) to add a repo to that organization
- its **repos**: each repo's `name`, else its id; a repo this daemon neither serves on the skill flow nor reviews is muted, with `Not served by this daemon` on hover
- **+ New organization** — opens the [wizard](#-new-organization-wizard) on a new organization

A row opens its node in the tab shown ([Tabs](#tabs)) and is marked while it is open; opening a repo unfolds its organization. Each row has its node's count in that tab, none for 0. The tree is read again on each refresh, and at once when the wizard writes a config: an organization the running daemon loads while it runs (a project hot reload adds) appears at the first read after the daemon's project rescan has loaded it, its repos neither served nor reviewed until a restart; a repo added to an organization that is already loaded appears only after a restart.

Under the tree:

- **Event Log** / **Settings** — the views the tree does not filter
- **Daemon** — live status block: the mode (auto/manual) and `Active: n · Blocked: n`, the skill runs the runner works or queues (`queued`, `running`, `gates`, `deferred`) and those parked for you (`waiting`, `stopped`, `interrupted`); `Offline` when the daemon does not answer

---

## Toolbar

- **Title** — the selected node: `All`, an organization (`Initech`), or an organization and its repo (`Initech › android-app`); `Event Log` or `Settings` on those views
- **Mode indicator** — an `Auto` / `Manual` pill; click it to switch the mode, after a confirmation. In auto mode each skill run is unattended; in manual mode a skill may stop and ask you (see [docs/telegram.md](telegram.md#manual-vs-auto-mode))
- **Refresh** — manual reload (the view, the tree and the counts)
- **Auto (30s)** — toggle auto-refresh

In the Event Log view, an additional event-type filter dropdown appears.

---

## Tabs

Under the toolbar, **Tickets** and **Reviews** show the selected node, each with the node's count (none for 0). A tab keeps the node: beside Tickets of `Initech › android-app` (`#/tickets/initech/pos`) is Reviews of the same repo (`#/reviews/initech/pos`). Event Log and Settings have no tabs: the tree does not filter them, and no row is marked on them.

The counts are the moves that are yours:

- **Tickets** — the node's [skill runs](#columns) that wait for you (`waiting`, `stopped`, `interrupted`, `no_change`; not the runs Cleave is working on), plus, on an organization or All, its [Unsorted](#unsorted) cards. A repo's count has no Unsorted cards: they belong to the organization until a repo is picked.
- **Reviews** — the node's PRs that need you, the number the Reviews view's [**Need you**](#reviews-view) tile shows on that node: a PR where the move is yours, plus one of yours with a fix ready to push (done, with a patch, not pushed); a PR you have no role on is not counted.

Each refresh reads both, so the tab not shown is current too; a read that fails keeps the counts of the last answer read (0 before any). The tab shown counts from the same answer its board is drawn from, so the board and its count agree, and a press that reloads the board (Approve, Take, Skip, Merge…) updates the counts at once, with Auto off too.

---

## Tickets view

The **Tickets** tab (`#/tickets`, the home view) has a card for every [skill run](skill-flow.md) of the selected node: what it is doing, whose move it is, and the buttons of its Telegram message. All shows every run, an organization the runs of its repos, a repo its own. Each press is answered on its card. The view refreshes with the toolbar's **Refresh** and **Auto (30s)**, and after every press. On a daemon that serves no repo it says `No repo is served` and `This daemon runs no skill flow: add an organization, or a skill_flow section to a repo, and restart it.`, with a **+ New organization** button.

### Tickets switch panel

Above the board, the Tickets view has a **Tickets** switch panel: one global pill (`Tickets: running ▶` or `Tickets: paused ⏸`) plus one pill per repo of the selected node, each `running` or `paused`. Click a pill to flip it. While a switch is paused, no ticket of that scope is taken (by the label scan, `analyze`, the take field or Unsorted) **and** no queued skill run of it starts. A run already working goes on until it parks. Approve and a reply are still accepted, but the run waits until tickets run again.

When the global switch is paused, every repo is paused with it. A repo pill whose own switch is still running is then drawn dimmed with a dashed border, and hovering it shows the tooltip `Paused globally — start Tickets first`. There is no banner. Those pills cannot be clicked until the global switch is running again.

The switches are stored in `~/CleaveData/reviewer/reviewer.db` and survive daemon restarts. **First start after upgrading:** the daemon creates that database with **tickets paused** and reviews running, so Cleave takes no ticket until you click the `Tickets: paused ⏸` pill to switch it to running, or send `tickets start` in Telegram (see [docs/telegram.md](telegram.md#switch-commands)).

### Credential strip

Above the board, under the switch panel, a strip shows one chip per credential that needs attention. The credentials checked are the forge and tracker tokens (per repo / project), the Telegram bot token, and the `claude` login on the host. Each chip shows one of these states:

- **invalid** (red, chip text `invalid or expired`) — the credential was rejected or has expired
- **no_access** (red, chip text `no access`) — the credential is valid but cannot reach the repo or project
- **expiring** (yellow, chip text `expires <local time>`) — the `claude` login expires within 3 days
- **unreachable** (grey, chip text `unreachable`) — the service could not be reached (or `claude` is not on the daemon's PATH), so the credential could not be judged

Click a chip to see the env var name (never the value), `since <local time>` (when it entered this state), `checked <local time>` (when it was last checked) and the fix, e.g. `Create a new token, put it in .env as GITHUB_TOKEN, restart the daemon.` The strip is hidden when every credential is ok.

Credentials are re-checked in the background every 15 minutes, and immediately after any adapter gets a 401/403. Telegram gets a line when a credential changes state, and again 3 days and 1 day before the `claude` login expires (nothing is sent about the Telegram token itself):

- `⚠️ <label>: invalid or expired. <fix>`
- `⚠️ <label>: no access (HTTP 403). <fix>`
- `✅ <label>: working again.`
- `⏳ The claude login on the host expires 2026-11-24 12:00. Log in again on the host in a GUI terminal.`

### Columns

| Column | A run is in it in the states | Order |
|---|---|---|
| **In progress** | `queued`, `running`, `gates`, `deferred`, `waiting`, `stopped`, `interrupted`, `no_change` | the runs that wait for you (`waiting`, `stopped`, `interrupted`, `no_change`) first, the longest wait on top; then the working ones, the oldest first |
| **Done** | `pr_open`, `dropped`, `failed` | the newest first |

The times are when the run entered its state, not its last save. A run stored before this version of Cleave has no such time and goes by its last save, which the worktree sweep can move: such an old Done run can come back into the window once.

A run whose stored row cannot be read (a time that cannot be parsed, a field stored in another shape) is left off the board, the other runs are shown, and the daemon log says `Skill run <id> not read: <error>` (the error's class, `ValueError` say). A press on such a run is still answered and its Telegram line still sent; only its card is not redrawn.

In progress has no time limit: every run there waits for someone. Done shows the runs that got there in the last seven days, at most 50; **show older**, above the board, shows the newest 200 Done runs whatever their age. An empty column says `Nothing in progress`, `Nothing done in the last seven days`, or, with show older, `Nothing done`.

A run that ended without a change (`no_change`) stays In progress until you reply to it or close it (**Close**, below). A run with a PR goes to Done and stays there: Cleave does not follow the PR to its merge. From there the PR is run from the [Reviews view](#reviews-view).

### A card

A card shows, top to bottom:

- the ticket key and the skill (`fix-this`); the key and the title link to the ticket when the run's project tracks tickets in Jira
- the ticket's title
- one line of state (below)
- for a run with a PR: `PR #214 → Reviews`, which opens the Reviews view at the run's repo (`#/reviews/<project>/<repo>`) when reviewer mode serves it; else `PR #214`, the PR on the forge (no link when its address is no web address). The PR's number is on this line only
- whose move it is and for how long, `waiting for you · 14 min` or `working · 12 min` (in minutes, from an hour in hours, from 48 hours in days); on a Done card, how long ago it got there (`2 h ago`)
- the answer to the last press on it, its first line (with ` …` when it has more)
- its buttons; the open card has none, its panel has them

| State | The line of state |
|---|---|
| `queued` | `queued` |
| `running` | `working: <phase>` (`work`, `commit`, `push`); in a plan review `plan review: the reader reads the plan`, `plan review: the author answers` or `plan review: the stop is on its way` |
| `gates` | `gates` |
| `deferred` | `deferred until 14:05` (the browser's local time) |
| `waiting` | `asked you` |
| `stopped` | `stopped: <reason>` when the run has a reason: Cleave stopped it, or the skill stopped with a change in the worktree (`stopped: the skill stopped with a change in the worktree: <condition>`); `stopped by the skill` when it has none: the skill stopped with nothing to publish |
| `interrupted` | `interrupted by a restart` |
| `no_change` | `no change: <outcome>` |
| `pr_open` | `PR open` |
| `dropped`, `failed` | `dropped: <reason>`, `failed: <reason>`; a reason that begins with the word `dropped` or `closed` alone: `dropped by the operator`, `closed by the operator` (after Close) |

A card shows what Telegram got. While a message of the run is still going out to Telegram, the line reads `its message is going out to Telegram` and the panel shows the message before it. Approve and Drop are not offered while the message going out is one that asks (with Telegram's Approve and Drop), and Close is not offered while any is going out; they come with the send.

### Buttons

Which buttons a card has is decided on the server, by the rules Telegram's replies and taps go by (`SkillActions`).

| Button | When it appears | What it does |
|---|---|---|
| **Approve** | `waiting`, `stopped`, `interrupted`, once the run's message that asks is out in Telegram | What Telegram's Approve does ([Replies and buttons](skill-flow.md#replies-and-buttons)): the session goes on, or the run continues from its step |
| **Drop** | `queued`, `deferred`, `waiting`, `stopped`, `interrupted`; not while a message that asks is going out | Asks `Drop ACME-12? Nothing more is pushed.` first, every time; then what Telegram's Drop does: the run ends as `dropped`, answered `Dropped. Nothing was pushed.` or with the branch that was pushed |
| **Send** (the panel's reply box) | `waiting`, `stopped`, `interrupted`, `no_change`, also while a message is going out | What a typed reply in Telegram does. `ok` typed in the box is a reply, not an approval: Approve is the button |
| **Close** | `no_change`, once its message is out | Ends the run (below) |
| **Back to Unsorted** | `waiting`, `stopped`, `interrupted`, `no_change`, when nothing of the run was pushed, once its message is out | Asks first (`Send ACME-1 back to Unsorted? …`). Removes the repo and trigger labels, restores the ticket's earlier status and comments in the tracker ([Back to Unsorted and Move](skill-flow.md#back-to-unsorted-and-move)). The run ends as `dropped`, answered `Back in Unsorted.`; when a write failed (`Not all of it is done. …`) the run ends all the same and is announced, but the card shows it as a refusal |
| **Move to** | As Back to Unsorted, and only when the organization has another served repo that is not paused | One target: a plain button `Move to <repo>`. Several: a picker of them and a **Move** button, disabled until one is picked (the pick survives the refresh). Asks first (`Move ACME-1 to <repo>? …`). Ends the run as `dropped` and takes the ticket into that repo, answered `Moved to <repo>; a new run is queued.` A move that did not happen (`Not moved to <repo>: …`) ends the run all the same and is announced, but the card shows it as a refusal |
| **Take again** | A Done card in `dropped` or `failed`, when the [take field](#taking-a-ticket) is there, the run's repo is served, its ticket key has the shape the field takes (`ACME-1`), no other run of the ticket has not ended, and the run was not ended by a Back to Unsorted or Move that went through (reason `back to unsorted by the operator` or `moved to <repo> by the operator`: its ticket is in Unsorted or another repo now; one that failed or was cut short keeps Take again) | Takes the card's ticket as the take field does: `Taken: ACME-3`, or the refusal. In a [label-free organization](labels.md#a-label-free-organization) it takes the ticket into the card's repo (its run's), with no label |

**Back to Unsorted** and **Move to** are the run's two ways out for a ticket that belongs elsewhere; their tracker writes, answers and failures are in [Back to Unsorted and Move](skill-flow.md#back-to-unsorted-and-move). A card says which repos it can move to in its `targets` (the API below); a card offers Move only when `targets` is not empty. A run that pushed a branch offers neither: its press is refused `This run pushed <branch>; it cannot go back to Unsorted or move; nothing was done.`

**Close** is the dashboard's: Telegram's message of a `no_change` run has no such button. It makes the run `dropped`, with the reason `closed by the operator`, and its card goes to Done. The answer is `Closed. Nothing was pushed.`, or, for a branch that was pushed, Drop's wording with `Closed.` in front (`Closed. The branch <branch> is on the forge; Cleave pushes nothing more.`, `Closed. A push of <branch> was started and may have reached the forge; Cleave pushes nothing more.`). The run's worktree is then removed as any dropped run's ([Known limits](skill-flow.md#known-limits), Worktrees); nothing is written to the tracker; the ticket can be taken again.

### A press

A press is held by the card it was made on: the card carries the time the run entered its state, and a run that has changed state since is refused with `The run has moved on since this card was drawn; nothing was done.`, and its card is redrawn. That stands where Telegram's rule of the run's newest message stands, so a reply sent from the dashboard has no age limit (Telegram's is 15 minutes). After that refusal on a button, read the redrawn card and press again if the press still applies. A reply goes with the card as it was when its first character was typed: when a newer message of the run came meanwhile, it is refused so, the text stays in the box, and the next **Send** goes with the card the refusal redrew. Any other refusal of a reply keeps the text too, held to the card that refusal redrew: when a newer message comes after it, the next **Send** is refused as above. While a **Send** waits for its answer, the box and **Send** are locked, so nothing typed then can be lost. An empty reply is not sent (`A reply needs a text: nothing was sent.`); one of more than 4000 characters is refused.

While a press waits for its answer its card says `Working…` and its buttons wait; a second press on that card is not sent (`Working… A press on this card still waits for its answer: this one was not sent.`). Presses on different cards run at once. The answer shows on the card (its first line) and in full in the panel, in English, in the words Telegram answers with (`Approved — the session goes on.`, `Got it — the session continues with your reply.`, `Dropped. Nothing was pushed.`), or why nothing was done:

- `The run has moved on since this card was drawn; nothing was done.`
- `This skill run is not known; nothing was done.`
- `The run is working (running); nothing was done. Reply again when it stops.` or `The run is finished (pr_open); nothing was done.`: the run moved meanwhile, through Telegram or the runner
- `This run's newest message has not gone out yet; nothing was done. Wait for it.`, also for an Approve of a run with no message that asks in Telegram (one stored before live messages, say)

**In Telegram.** After a press that did something, the run's [live message](telegram.md#live-messages) gets one line of its log, in the run's Telegram language, after the card has its answer: `🖥 Dashboard: Approve — Approved — the session goes on.` (`Approve`, `Drop`, `Reply`, `Close`, `Back to Unsorted` or `Move`). A refusal is not announced. Beyond that line, a press changes the run's message only as a tap in Telegram does: after Approve or a reply the message that asked keeps Drop alone. No line is sent when the run has no live message or the line is longer than 200 characters; the log then says `Skill run <id>: the dashboard's line is not in its live message`. A line that fails never fails the press.

**In the log.** Each press is one line of the daemon log: `Dashboard approve on run 3f2a9c1b7d10 (acme/app ACME-12): done`, or `refused '<the answer>'`; the press is `approve`, `drop`, `reply`, `close`, `unsort` or `move`. A reply's text is never logged. A take logs `Dashboard take of 2 key(s): 1 taken, 1 refused`.

### The panel

Click a card (outside its links and buttons), or press `Enter` on it, to open its run in a side panel, as a PR opens in the Reviews view; **← Back** or `Esc` closes it. The panel shows:

- the card's lines and buttons, and the whole answer to the last press
- **The newest message**: the run's newest message as Telegram got it (in the project's Telegram language), the session's question or plan with its plan review block, a stop's reason, the gates' output, and when it was sent. The result note, the `worktree left at` line and the `deferred until` line do not replace it. A run stored before this version of Cleave has no copy: `No copy is kept here: the message is in Telegram.`
- **Reply**: a text box and **Send**, when the run takes a reply. The draft stays across refreshes, and so does where you type: a refresh keeps the box's caret, selection and scroll. While a message of the run is still going out to Telegram, **The newest message** starts with `A newer message is going out to Telegram and is not shown here yet.`: a reply sent then answers that newer message, as one typed in Telegram would
- **Facts**: the skill, model, phase, turns, tokens (`<in> in · <out> out`), when it started, the repo, and the run's notes directory on the host

### Taking a ticket

Under the board, **Take a ticket:** takes tickets by their keys (`ACME-1, ACME-2`: commas or spaces between them, any case, at most 20; the field is one line, so keys pasted on several lines run together), as `analyze ACME-1` takes it ([Taking a ticket by hand](skill-flow.md#taking-a-ticket-by-hand)): under the same pauses, with no trigger label needed. The answer under the field gives the keys taken, then each refusal in the words Telegram gives (`ACME-1: already has a run (waiting)`). A key no tracker knows, or one routed to no repo, is refused with `ACME-1: not found, or its repo is not on the skill flow`; one routed to a repo the daemon does not serve, with `ACME-1: no skill runner serves acme/app`. A word that is not a key of the shape `ACME-1` is left out (`No ticket key in the field (as ACME-1): nothing was sent.` when none is left), so a tracker whose keys have another shape (Trello's) is taken from in Telegram only.

The field, and **Take again**, are there only when the daemon serves a repo.

### Unsorted

A first column, **Unsorted**, lists your own tickets that Cleave does not take yet, so one press hands one over. It is the list that was called To do: the same read, the same tickets. A run's **Back to Unsorted** ([Buttons](#buttons)) puts its ticket back here, if it still meets the filters below (assigned to Cleave's account, in a To Do status not hidden). It is there only when the daemon serves a repo (as the take field is), and only for a project on Jira. "Your own" means assigned to the Jira account Cleave signs in with (the project's `tracker.jira.email`): with a bot's account it lists the bot's tickets.

A ticket is listed when it is assigned to that account, in a status of Jira's **To Do** category (`statusCategory = "To Do"`) other than those the project's `tracker.jira.todo_hidden_statuses` lists (a list of status names, empty by default; `[On Hold]` for a workflow that keeps On Hold in the To Do category), carries none of the project's ignore labels, has no run that has not ended under any repo of the project, nor under another organization that reads the same Jira project when one of the two is label-free ([one run between them](skill-flow.md#taking-a-ticket-by-hand)), and is not one the label scan takes as it is: it lacks a trigger label, or it carries every trigger label but no repo's label (labelled by hand without the repo's label, such a ticket is taken by nothing else). At most 100 per project, in Jira's order (priority, then the oldest).

The daemon reads the list every poll interval (`defaults.poll_interval_seconds`) and stores it; the page never asks Jira. Under the title, `read 3 min ago` (`read just now`, `read 2 h ago`), or, when the last read failed, `Jira not read: <error> (list from 25 min ago)` (`Jira not read: <error>` before any read), the list kept as it was. The error is its class, with Jira's HTTP status (`HTTPStatusError 401`). The column shows the lists of the selected node's organization: on All every list, each organization's cards under its name in the tree (else its id) when there are several; on an organization or one of its repos that organization's list only (no column when it has none). A project with nothing listed says `Nothing assigned to you`.

A card: the key and the summary (Jira links), then `status · priority · type`, then **Take** and **Hide**. A ticket that already carries a repo's label is offered that repo only; one with no repo label is offered every served repo of the project, and with more than one a choice of them comes first, **Take** waiting until one is picked (the choice survives the 30-second refresh). On a repo node the choice starts at that repo when the card offers it, so **Take** is ready at once; a pick is forgotten when another node is opened. On a repo node, a card whose **Take** goes into another repo (the only repo it offers, or another one picked) says so beside the button: `into kds`. A ticket labelled for a repo the daemon does not serve says `labelled for <repo>, which is not on the skill flow` and has no button.

**Take** adds to the ticket, in Jira, the project's trigger labels and the repo's `tracker_label` (only those it lacks), then takes it as the field above does. The card shows `Working…`, then one of:

- `Labelled and taken.` — the run's card is in In progress;
- `Labelled; not taken: <why>. The label scan takes it when it can.` — the take refused it (a pause, say), in the take's words; the labels stay, so the label scan takes it later;
- `Not labelled: <error>. Nothing was taken.` — Jira refused the labels; the card stays.
- `ACME-1 already has a run: nothing was labelled.` — the ticket was taken since the last read (by the label scan, say); its run is in In progress, this organization's or that of a label-free organization reading the same Jira project.

An answer other than `Labelled and taken.` stays on its card, without the button, until the list is read again.

**In a label-free organization** ([labels.md](labels.md#a-label-free-organization)) no label routes a ticket and the label scan takes none, so a ticket is listed by the rules above without their last one (only an ignore label keeps a ticket out: a ticket that carries trigger labels or a repo label is listed too), every card offers every served repo of the organization (a repo needs no `tracker_label`), and none says `labelled for <repo>`. **Take** writes no label: it takes the ticket into the repo picked, under the same pauses as the take field. The card shows `Working…`, then one of:

- `Taken.` — the run's card is in In progress;
- `Not taken: <why>.` — the take refused it, in the take's words (`Not taken: tickets are paused for initech/kds — send "tickets start initech/kds".`, `Not taken: already has a run (queued).`, or `Not taken: <organization> already has a run for it.` when another organization reading the same Jira project runs it); the card stays with its button, so Take can be pressed again, unless the ticket has a run by then (as in the last two examples): that card leaves the list.

A successful read of a label-free organization's list counts as a Jira poll for `/status` (`Last Jira poll`), since the label scan never reads it.

#### Hide and Unhide

**Hide** on an Unsorted card keeps the ticket out of Unsorted from then on, for tickets of apps that are not in Cleave. It writes nothing to the tracker: the key goes into a table of Cleave's own (`hidden_tickets`, in `reviewer.db`), and the assigned poll leaves hidden keys out of every list it stores. A hidden ticket the tracker no longer lists (done, reassigned, out of To Do) is forgotten at the next successful read; a project that loses its Unsorted list keeps its hidden tickets. The card answers `Hidden.` and keeps that answer until the list is read again, when it is gone; a ticket not in the stored list (another tab hid it, or a poll took it off) is refused `Not in the Unsorted list of <project>.`

Under an organization's Unsorted list a collapsed section **Hidden (n)** lists its hidden tickets (key, summary, status), each with **Unhide**. **Unhide** deletes the key from the table, and answers `Back in Unsorted after the next read.`; it does not read Jira, so the ticket is listed again at the next poll, when it is still assigned to the account and in a To Do status. Until that read the ticket's row stays in Hidden with the answer and no button; with the read the answer goes, and is not shown on the card listed again. A key that is not hidden is refused `Not hidden.` Hidden tickets are counted nowhere: not on the tree, not on the Tickets tab. A project with no hidden tickets has no section.

A second press on the same card while the first waits (another tab, say) is refused with `ACME-1 is not in the To do list of acme.`. A ticket that got a run since the last read is not shown in Unsorted, and a project that no longer has a served repo loses its list at the next read.

---

## Reviews view

The **Reviews** tab (`#/reviews`) shows the reviews board of every repo of the selected node with `reviewer.enabled: true` in its repo YAML: the open PRs the repo's `readiness.status_command` lists on GitHub (those that involve you, or every open PR when the command takes `--all`), or on GitLab the open merge requests that involve you, as Cleave reads them itself (see [GitLab repos](#gitlab-repos)), and whose turn it is on each. With no such repo in the node the view says `No repo has reviews enabled.`; on a repo whose reviews are off, `Reviews are off for this repo.` It refreshes with the toolbar's **Refresh** and **Auto** like Tickets.

Nothing is posted from the dashboard: Telegram is the only posting path. Queued reviews and re-checks run unattended, up to `reviewer.max_parallel_jobs` (default 6) at once and one per PR, and their result comes to Telegram (see [review and re-check messages](telegram.md#review-and-re-check-messages)); you post it by replying there (see [replying to reviewer messages](telegram.md#replying-to-reviewer-messages)). The dashboard shows what was posted.

### Reviews switch panel

The same pill panel as the Tickets view's [Tickets switch panel](#tickets-switch-panel), for reviews: one global pill (`Reviews: running ▶` or `Reviews: paused ⏸`) plus one pill per repo of the selected node with reviews enabled. While reviews are paused, the board keeps refreshing and the [reviewer lines](telegram.md#reviewer-lines) are still sent, but no job is queued automatically and none starts (a running one finishes). **Review now** still queues one; it starts once reviews run again.

### Repo status

Each repo of the selected node has a status line above the board: `<project>/<repo>`, its status when it is not `ok`, `synced <time> ago` (the last poll) and its jobs (`no jobs running`, or `1 running · 2 queued`); for every status but `ok`, the line under it gives the reason:

| Status | Meaning |
|---|---|
| `new` | Not polled yet |
| `ok` | The last poll succeeded |
| `doc_missing` | The base branch has no process document (`reviewer.process.doc`). The board refreshes, but no job is queued. The line reads `reviews are off: <doc> not on <base>`. A `reviewer.process.doc_file` beside the repo's YAML is checked when the config loads instead |
| `token_failing` | Credential health reports the repo's forge token as failing (see the [credential strip](#credential-strip)). The repo is not read until the token passes again |
| `readiness_failed` | The readiness command failed, timed out or printed something that is not a board snapshot |
| `error` | Updating the review clone or a GitHub read failed |

Each repo is polled every `reviewer.poll_interval_seconds` (default 300, at least 60). A failed poll keeps the last board and backs off: the next try comes after twice the poll interval, the delay doubles after each further failure up to 1 hour (never less than the poll interval), and the first poll that succeeds resets it.

### Board

The PRs of every repo with reviews are on one board of four columns, by whose move it is:

| Column | A PR is in it when |
|---|---|
| **To review** | one of your turns is `review` or `recheck`, or you have no role on the PR (you are not its author, an assignee or a reviewer) |
| **To fix** | else you have any other turn but `merge` (`resolve_conflicts`, `request_review`, `answer_threads`, `resolve_threads`, `address_review`, `finish_draft`, `fix_checks`, or any new action), or the PR's newest fix (of its threads or of its findings) is `done`, made a patch and is not pushed: pushing it, here or in Telegram, is your move |
| **With others** | you have no turn (and no fix to push): someone else has, or nobody |
| **To merge** | else your only turn is `merge` (with no fix to push) |

A PR you have no role on (listed by a status command with `--all`) has a dashed card tagged **Not involved**, and a `not involved` flag in its panel. Its move line says whose move it really is (`<login>: finish draft`); **Review now** reviews it, and no review of it starts by itself, since none of its turns is yours.

A PR changes column when a poll shows its new turns: at the repo's poll interval, and within a minute after a move on GitHub, a post or a push made here or in Telegram that may have landed (posted, partly posted or not verified), so a posted review or pushed fix moves its card to whose move it is now. Each column lists its PRs the longest unchanged first; an empty one shows a dashed `Nothing to review`, `Nothing to fix`, `Nobody else's move` or `Nothing to merge`. A skill run's PR is on the board as any other PR.

The board holds the PRs of the selected node's repos: the [tree](#sidebar) chooses them, and the address keeps the choice (`#/reviews/<project>/<repo>`). With more than one repo with reviews, each card names its repo.

Four tiles count the PRs the board shows (the search does not change them):

| Tile | Value | Under it |
|---|---|---|
| **Need you** | the PRs in To review, To fix and To merge where the move is yours: a PR you have no role on (**Not involved**) is not counted. The Reviews tab and the tree's rows show the same count | how many in each: `2 to fix · 1 to merge` |
| **Critical in your PRs** | the critical findings of the reviews of your own PRs (self-reviews) at their current head, `done`, `posted` or `stale`; red above 0 | the PRs with the most: `self-reviews: 15 in #1712 · 4 in #1715`, or `no self-reviews` |
| **Waiting on others** | the PRs in With others | who holds them: `all on <login>`, or `<login> 3 · <login> 1` |
| **Longest wait** | how long the oldest PR in With others has been unchanged | its number and what it waits for: `#1708 · re-check` |

A card shows, top to bottom:

- `YOUR PR` or `REVIEWING`, `#<number>` (links to GitHub), the ticket key (links to `<jira url>/browse/<key>` when the repo's project tracks tickets in Jira, else plain text) and the flags `large` (at least `reviewer.max_files_auto` changed files) and `draft`
- the PR's title as it is, without a leading ticket key; at most two lines, the whole title in its tooltip
- for a PR whose newest review is `done`, `posted` or `stale`: on your own PR `self-review · <when>`; a bar of its critical, major, minor and question findings, on a scale shared by the whole board (15 critical draws longer than 4); the counts in words (`15 critical · 3 minor · 7 questions`; critical red, major orange, minor yellow, question blue, each beside its word) and `posted`, `report in Telegram` or `not delivered yet`. A review of an older commit is dimmed and says `on an older commit`. A review your turn left (`stale`: you reviewed the PR on GitHub, say, or your review request was removed) keeps its findings on the card, dimmed, and says `turn gone`, since Telegram no longer posts from its message. Pre-existing findings and the dropped candidates are in the [side panel](#pr-detail-view)
- while a job is queued, running, deferred or failed, a line saying so: `Cleave review running · 12 min`, `Claude fixing · 8 min`, `Cleave re-check deferred · next try 14:20`, `Cleave review failed: <reason>`; `skipped` when you skipped the current head
- whose move it is (your avatar, or the logins holding it; GitHub pictures, the login's initials when one does not load), what to do in words (`resolve conflicts, request review`, `octo-reviewer: answer threads`, `post the review` once its message was delivered, `fix ready: push and reply`, `fix pushed: post the replies`; a fix of the findings says `fix ready: push` until it is pushed, and nothing once pushed or without a patch; the line names no channel: each is done here or in Telegram) and how long the PR has been unchanged (amber from 2 days)

Click a card (outside its links and buttons) to open the PR in the [side panel](#pr-detail-view); the open card is outlined. Keyboard: `j` / `k` move the card focus (down a column, then the next), `Enter` opens the focused card, `Esc` closes the panel and `/` goes to the search box, which hides the cards whose number, title or ticket key do not contain the text (the column counts follow). No key queues a job.

A review is queued automatically when your turn is a review, the head has been quiet for `reviewer.quiet_minutes` (default 30), the head is not skipped, reviews are running and the process document is on the base branch. A PR with at least `reviewer.max_files_auto` (default 40) changed files is not reviewed automatically: Telegram gets a line instead.

The job runner starts queued jobs as they become runnable, up to `reviewer.max_parallel_jobs` at once (one per PR; none while the work volume has less free space than `workspaces.min_free_disk_gb`), and writes these states:

| State | Meaning |
|---|---|
| `running` | Cleave is preparing the PR, or the model session is running |
| `done` | The session ended well, its report (a replies plan for a re-check) was read and the PR still has that head and your turn (a **Review now** review needs no turn); its message goes to Telegram |
| `failed` | Prepare or the session failed; the reason is in the detail view and Telegram gets a `failed` line (none for a job interrupted by a daemon restart). Queued again on the next poll, until two jobs have failed at that head |
| `deferred` | The session hit the Claude usage limit, or the `claude` CLI is not logged in. The detail view shows its next try; the job runs again then. Its third deferral fails it |
| `posted` | A post from a Telegram reply landed on GitHub, in full or in part. The numbers that did not land can still be posted from the same message. A newer review supersedes it like a `done` one. A posted re-check holds back a new re-check of the same threads until your own thread turns change after the post: another reviewer's turn, a role or the draft flag does not count |

A job whose PR moved on meanwhile ends `superseded` (a new head, or a newer job), `stale` (the PR or your turn is gone) or `skipped` (you skipped that head while it ran), and nothing is sent for it.

Card buttons, shown while the pointer is on the card, the card has the keyboard focus or its panel is open, and always on touch screens. The main button is always shown, except on the open card (its panel's header has it): the move the card's line names, Cleave's own (Push, Reply all, Post review…), else one on GitHub (Re-request, Request review…, Ready for review, Merge…, Re-run CI), else **Review now** or **Fix now** when the line is your review or your threads. A re-check, `resolve conflicts` and `fix checks` have none. What any card button did shows on its card in one line (in full in the panel while that PR is open); actions on different PRs run at once: while a PR's push, post or move waits for its answer, its card says `Working…` and its main button and panel wait, and every other card acts meanwhile (the server still posts one at a time, so a second post starts when the first ends). A panel action whose panel shows another PR by the time it answers shows its answer on its card. A question the model's understanding of a typed command asks names its PR (`Confirm on #<n>`). A card of your own PR has none but its main button and **Fix now**; its **Self-review** is in the [side panel](#pr-detail-view). `#<number>` opens the PR on GitHub.

| Button | When it appears | What it does |
|---|---|---|
| **Push + reply all**, **Push**, **Push anyway…**, **Reply all**, **Post review…** (the main button, first) | The card's line names a move Cleave makes: `fix ready: push and reply` (a threads fix: **Push + reply all**, **Push anyway + reply all…** when the fix touches protected files or failed lint), `fix ready: push` (a findings fix: **Push**, **Push anyway…**), `fix pushed: post the replies`, `replies ready: post` or `post the replies`, `post the review`. None while a post of the fix is under way. The panel's header shows the same button | Reads the PR's detail, then sends the panel's command (`POST /api/reviews/action`): `push_post` while the fix has a reply not posted yet (pushing and replying is one move), else `push`; `post_replies` of every reply, or `post` of every confirmed finding and question. **Push anyway…** asks `The fix touches protected files: <files>. Push it anyway?`, or `The fix failed lint. Push it anyway?` for a fix that failed lint and touches no protected file; **Post review…** asks for Comment, Approve or Request changes (Comment checked) and shows the report's suggested event. What it did shows on the card, and in the panel while that PR is open, as the panel's result line; Telegram gets its `🖥 Dashboard: …` line |
| **Re-request &lt;login&gt;** (the main button) | Your own PR whose line is `request review` because a reviewer asked for changes on an older head (the status command names them), and nobody new is to be asked (else **Request review…**) | Asks them to review again on GitHub (`POST /api/reviews/pr-move`), at once. The repo is then polled within a minute, so the card's line follows |
| **Request review…** (the main button) | Your own PR whose line is `request review` and nobody asked yet | Opens a dialog listing GitHub's suggested reviewers and the people who reviewed the author's 20 newest PRs (how many of them), as checkboxes, with a field for other logins (commas or spaces; a leading `@` is dropped); asks the ticked and typed ones on GitHub. None picked: `Pick at least one reviewer.` |
| **Ready for review** (the main button) | Your own draft PR (`finish draft`) | Marks it ready for review on GitHub, at once |
| **Merge…** (the main button) | Your own PR whose line is `merge` | Opens a dialog with the merge methods the repo allows (merge commit checked when allowed, else squash, else rebase); merges at the head the card shows: if the PR moved since, nothing is merged (`The PR's head moved on GitHub: refresh the board.`). GitHub refuses a merge that checks, reviews or conflicts block (405): the card then says what blocks it, read from GitHub's merge state of the PR (conflicts, behind its base, a draft, changes requested, an approval missing, no checks ran, which checks failed or still run, GitHub still computing, else a rule of the base), and the board polls the repo soon. Until a poll shows the merge, a second **Merge…** answers `Already merged: the board shows it within a minute.` |
| **Re-run CI** (the main button, in place of **Merge…**) | Your own PR whose line is `merge`, while GitHub blocks the merge, no check ran on its head and no review blocks it (the line says `merge: no checks ran, re-run CI`); never on an empty commit Cleave pushed, as after a stacked PR's base merged and GitHub moved the PR to the next base, which starts no workflow. Each poll reads it for every `merge` row | Pushes an empty commit to the PR's branch at once, at the head the card shows, which starts every check: `Pushed an empty commit <sha> to #<n>: its checks start now; merge once they pass.` Nothing is pushed when the PR moved since (`The PR's head moved…`), a check now runs on it, or its branch is in a fork; the branch is read just before it is moved, and moved without force, so a branch that moved meanwhile is left as it is. The commit's message is `<ticket>: re-run CI (no checks ran on <sha>)` |
| **Review now** (**Review anyway** on a large PR) | A PR you do not author, with no report of its current head; while a review at the current head is queued, running or deferred, a disabled **Queued**, **Running** or **Deferred** in its place (**Deferred** names its next try: `Deferred; retries at HH:MM`, or `Deferred; retries automatically` without one) | Queues a review at the PR's current head, whatever the quiet window, the PR's size, a skip or the reviews switch. Refused with `already queued` when a review at that head is queued, running or deferred |
| **Review again…** | In place of Review now when the PR's newest review is of its current head and `done`, `posted` or `stale` | Asks first (`Review #1720 again at the same commit?`, with when the last one finished, how long it took and its cost), since the new review replaces that report; then as Review now |
| **Skip** | Your turn is a review and the current head is not skipped yet, or a review is queued or deferred at it (**Review now** after a skip) | Skips this head: its queued or deferred review is dropped and none is queued for it again. A new push makes a new head, reviewed as usual |
| **Fix now** | Your own PR in a repo with `reviewer.process.address_doc`, one of your turns is `answer_threads`, `resolve_threads` or `address_review` (on GitLab, `address_review` alone does not count: see [GitLab repos](#gitlab-repos)). Its state comes from the PR's newest address job, whatever job is newer (a self-review after a fix does not hide the fix): while that job is queued, running or deferred, a disabled **Queued**, **Fixing** or **Deferred**; while a `push` or a post of its replies is under way, a disabled **Posting** | Queues its address job (the threads message of your own PR, see [replying to reviewer messages](telegram.md#replying-to-reviewer-messages)) at once instead of after the quiet window (`POST /api/reviews/fix-now`). The result comes to Telegram as usual; `push` and `post replies …` there, or the panel's controls, act on it |
| **Fix again…** | In place of Fix now when the PR's newest fix job is an address job `done`, `posted` or `stale` | Asks first: the fix from then is replaced (push it first, here or in Telegram, to keep it), or, once pushed, its drafted replies are (post them first); then as Fix now |
| **Fix findings…** (panel only) | Your own PR in a repo with `reviewer.process.address_doc`, whose newest review at its current head (its self-review) is `done` or `posted` and has a confirmed finding (🔴 🟠 🟡). One fix of a PR at a time: while the PR's newest fix of either kind is queued, running or deferred, a disabled **Queued**, **Running** or **Deferred**, and while a `push` or a post of a fix is under way a disabled **Posting** (once, when Fix now shows it too) | Asks first: **Fix the findings of the self-review?** `Claude (Opus) weighs each of the 4 confirmed findings of the self-review at 8f01a2b3c, fixes those that hold and says why for the rest. Nothing is pushed until you push it, here or in Telegram.` Then queues a findings job (`POST /api/reviews/fix-findings`); its result comes to Telegram (see [fixing the findings of a self-review](telegram.md#fixing-the-findings-of-a-self-review)), where `push` (or the panel's **Push**) acts on it |
| **Fix findings again…** (panel only) | In place of Fix findings… when the PR's newest fix job is a findings job `done`, `posted` or `stale` | Asks the same, adding `The fix from <when> is replaced; it was not pushed.`; then as Fix findings… |

While a button runs, it reads `Queuing…` or `Skipping…`; then a line at the bottom of the screen says what happened (`Queued a review of #1712 at 26c4929c5`, `Queued a fix of #1712 at 26c4929c5`, `Queued a fix of the findings of #1712 at 26c4929c5`, `Skipped this head of #1712 (26c4929c5)`) or why it failed (`Review now of #1720 failed: no PR #1720 on the acme/app board` when the PR left the board after the last refresh, `Fix now of #1720 failed: not fixable: no thread turn`, `… failed: a post is under way`).

Polls, new turns and job changes are also recorded in the [Event Log](#event-log-view) as `reviewer_poll`, `reviewer_poll_failed`, `reviewer_turn` and `reviewer_job` events (only `reviewer_job` is in its type filter).

### PR detail view

A PR opens in a side panel beside the board, which stays visible (at a width of 760 px or less the panel covers the screen, and Tab stays inside it); the keyboard focus moves to its **← Back**, and **← Back** or `Esc` closes it and returns the focus to the PR's card. The toolbar's **Refresh** and **Auto** redraw the board and the panel in place: the panel stays open, the findings you expanded stay expanded, and the search text and the card focus are kept. It changes nothing but through its buttons:

- **Header** — the PR number (links to GitHub), the ticket key (a Jira link, as on the card), the number of changed files and the flags; the title, whole; then whose move it is and what to do, in the card's words, the job line while a job is queued, running, deferred or failed, and the buttons, the card's main button first; `not on the board` once the PR has left it. The buttons are the card's (**Review now** / **Review anyway** / **Review again…**, **Skip**) on a PR you do not author; on your own PR, **Self-review** (a review of your PR at its current head, as Review now), **Fix now** / **Fix again…** under the card's rule and **Fix findings…** / **Fix findings again…**. When a report of the current head exists, **Self-review** reads **Self-review again…** and asks first: `Run a self-review of #1712 again at the same commit?`, with when the last one finished, how long it took and its cost (API-equivalent), since the new report replaces it. Nothing in the panel opens GitHub but `#<number>`
- **Verdict** — for a PR with a review report: the suggested event (`REQUEST_CHANGES` red, `APPROVE` green, `COMMENT` plain) and its reason, then the report's summary; a bar with one segment per finding colored by kind, the count of each kind and of the dropped candidates; and the Telegram line of that review's message: `sent in <n> parts`, `not delivered yet` (followed by `message not delivered after 5 attempts` once Cleave has stopped trying), or `not sent: the job ended <state>` for a review whose PR moved on before its message went out. The run's other notes are in the Jobs table
- **Findings** — grouped Confirmed (critical, major, minor), Questions and Pre-existing. Each shows its kind, number, title, post state, file and line and any note; click it for its text. Critical findings start expanded. The post state is a badge with its word: `posted` (landed on GitHub at the report's head), `ticked` (named in a post that did not land in full: one still under way, failed, partly posted, unverified or interrupted; see **Posts**) or `open` (not posted). After an edit or a draft, the findings show the edited report
- **Dropped (never posted)** — the candidates the review dropped, and why
- **Fix of the findings** — under the report, when the newest findings job that wrote verdicts fixes that report: `n. VERDICT — why` per finding of the self-review, then, when it is the PR's newest fix, its **Fix** block (its files, the protected ones, its lint: `lint passed` beside `not built or tested by Cleave`; `lint passed on its changes` there and `Lint passed on the fix's changes; <n> findings elsewhere:` with their lines Cleave kept, when the lint's findings are all in other files or on lines the fix did not change (see [linting a fix](telegram.md#linting-a-fix)); or `Lint failed: <why>` / `Lint not run: <why>` with every line of the lint's output Cleave kept; `Pushed <sha>` or `Not pushed yet: push here or in Telegram.`, and the patch). A fix is only ever shown beside the job that made it
- **Replies** — when the newest re-check (or address job) that wrote a plan is newer than the report and than a fix of that report's findings: its drafted replies (number, post state as for findings, target thread or review, text), in place of the verdict and the findings
- With neither: one line saying why there is no report — the job is queued or running, deferred until its next try, failed (with the reason), or the PR is too large for an automatic review
- **Posts** — every post Cleave made from a Telegram reply, newest first: its state (`posting`, `posted`, `partial`, `failed`, `unverified` or `interrupted`), its kind (`review`, `approve` for an approve without a body, `replies`), its event, the numbers it named, the comments it landed, the head and when; the links to what landed on GitHub (links to anything but `https://github.com/` show as text); and its error. With none: `Nothing posted yet. Posting is done by replying to the review in Telegram.`
- **Jobs** — every job of the PR, newest first, the edit and draft jobs too: kind (`review`, `recheck`, `edit`, `draft`), state (a `deferred` job also shows its next try), the reason and the job's notes (a worktree left behind, a message not delivered after 5 attempts), the head, when it started, how long it ran, its cost and the Telegram message ids of its message. The cost is the API-equivalent estimate the Claude Code CLI reports; the sessions run on the claude.ai login, so it is not what you pay
- **Raw report** — the newest review report as the session wrote it (as edited, after an edit or a draft), collapsed; a report Cleave could not read shows only this

#### Push, post and commands from the panel

The panel can do what a reply to the job's Telegram message does, through one shared layer, so a push or post from either place gives the same outcome and the same refusals. The controls follow the PR's newest job, as the buttons of its Telegram message do:

- **Push + reply all** (beside replies to post: pushing and replying is one move; `push` in the command field still pushes alone) / **Push** (a fix without replies, such as a findings fix), and **Push anyway + reply all…** / **Push anyway…** for a fix that touches protected files (asks first, naming the files) or failed lint (asks `The fix failed lint. Push it anyway?`), under a fix that is not pushed yet. Once it is pushed, **Reply all** posts its drafted replies
- **Reply all** and **Reply to checked** under the drafted replies of a re-check or an address job (the checked rows; none checked does nothing)
- **Post confirmed + questions** (every confirmed finding and question not posted yet; a pre-existing issue only when checked) and **Post checked** under a review report, with the review event chosen beside them (Comment, Approve, Request changes)
- A **command field** for free text to the newest job you could reply to (`push`, `post replies 1 2`, `again: …`), worded as in Telegram. A command Cleave only understood through the model is not run at once: the panel asks `Yes` / `No` first, and a `Yes` more than 15 minutes later is refused (`Expired …`)

A control acts on the job the panel showed. If a newer job has replaced it meanwhile, the action is refused with the outdated line and nothing runs. Pushing the same fix from the panel and from Telegram at the same moment pushes once: the second is refused with `Already pushed as …`. The line under the buttons says what the action did or why it was refused, in English whatever the project's Telegram language.

Each action is announced in Telegram as a reply to the job's message: `🖥 Dashboard: <the command> — <outcome>` (with the commit or review link when there is one), see [telegram.md](telegram.md#actions-from-the-dashboard). A refusal and a read-only command (`text`, `diff`) are not announced. If Telegram is down, the action still completes and the failure is logged.

The `/api/reviews/action`, `/api/reviews/confirm`, `/api/reviews/pr-move`, `/api/reviews/candidates` and `/api/reviews/merge-options` routes exist only when the daemon has reviews enabled. Every dashboard action logs one line to the daemon log (`Dashboard <what> on <repo> #<n>: <outcome>`); a refused, failed or unverified one adds Cleave's answer, quoted (`refused 'Not posted on #12: …'`; for a GitHub move only GitHub's answer to a failed or unverified one, since a refusal may name a typed login). A typed command's text is never logged.

Each job's files are kept in `<reviewer data dir>/jobs/<job id>/`: what the session's run directory held (`meta.env`, the report, `tg_lines.json`, …), the session's settings and transcript, and `posting/`, Cleave's own copy of the report that edits, drafts and posts work on. The poster tool's ledgers are in `<reviewer data dir>/ledgers/<project_id>/<repo_id>/PR_<number>/`. Once a day, a PR closed 14 days ago or more loses its job directories, its ledgers and its `pr-review/<number>` branch in the review clone; its rows in `reviewer.db` stay.

### GitLab repos

A repo with `vcs.provider: gitlab` and reviewer mode on (its section: [GitLab integration](features/gitlab-integration.md#reviewer-mode)) has its merge requests on the same board, read by Cleave itself rather than by a status command: the open MRs that involve you (you authored it, are an assignee or a reviewer, wrote a note on it or approved it), never an MR from a fork. Everything above holds for them, with these differences:

- The MR is written `!12` (`#12` on GitHub) on its card, in its panel, in the tiles and in the dialogs, and its links name GitLab (`Open !12 on GitLab`). With repos of both forges on the board, the search box reads `Search number, title, ticket`.
- The avatars are the pictures GitLab gives for each person, else their initials. A post's links are links when they point at the repo's GitLab host (a note, `…#note_<id>`); anything else shows as text.
- Turns move only on notes people write: a push alone neither answers a discussion nor brings a re-check. `resolve threads` is never your turn: once you answered, resolving the discussion is the reviewer's move.
- A reviewer's requested changes (`address_review`) with no discussion waiting on you starts no address job and shows no **Fix now** (`not fixable: no thread turn`): GitLab has no review bodies, so the job would have nothing to answer. The card still shows the turn, and **Re-request** asks the reviewer again.
- **Post review…** and the panel's event choice offer **Comment** and **Approve** only: Cleave does not post Request changes on GitLab. A report that suggests `REQUEST_CHANGES` shows `REQUEST_CHANGES (GitLab: posted as comments)` and checks Comment. A review lands as notes: the Summary with the findings outside the diff, then one diff discussion per inline finding, then the approval.
- **Re-run CI** is the main button of your own MR whose line is `fix checks: re-run CI`: its head pipeline failed, or the head has none while GitLab merges it only once one passed. It retries the failed jobs of the head pipeline (`Retried the failed jobs of pipeline <id>.`), or starts one where the head has none, or where no job GitLab lists failed, one allowed to fail aside (a job GitLab does not list, such as a trigger job, did, which its retry does not run again): an MR pipeline, else, unless the head has an MR pipeline already, a pipeline of its branch on a project that refuses MR pipelines (`Started pipeline <id>.`). No commit is pushed. Refused when the MR moved since the board showed it (`The PR's head moved since the board showed it: refresh it.`), its pipeline did not fail or a job of it runs again (`The pipeline of !12's head did not fail: nothing started. Refresh the board.`), or a press of it, from any tab, still waits for GitLab's answer (`Re-run CI of !12 is starting already: nothing more was sent.`). Once GitLab started it, the button does not come back from a poll that read the MR's pipeline before the press.
- **Request review…** lists who reviewed or approved the author's 20 newest MRs (GitLab suggests nobody). **Re-request**, or asking anyone who is a reviewer of the MR already, asks them again by removing them and adding them back, which GitLab notifies as a new request (`Asked <login> again on !12 (GitLab: removed and re-added as reviewer).`). The ones asked come first in the MR's reviewers: on an instance that keeps one reviewer per MR (GitLab Free), asking replaces the one there. After either, the reviewers are read back, and when they are not who was asked and who was there the answer names who GitLab shows (`GitLab shows reviewers: <logins> on !12 (asked <logins>).`).
- **Merge…** offers `Merge` (the project's own merge method) and `Squash and merge`, without squash when the project's squash option is `never` and only squash when it is `always`. A merge GitLab blocks says why, from GitLab's merge status of the MR.
- **Ready for review** takes the draft prefix (`Draft:`, `[Draft]`, `(Draft)`) off the MR's title.

### Review clone

Each reviewed repo has a Cleave-owned single-branch clone of its base branch at `<reviewer data dir>/repos/<project_id>/<repo_id>` (default `~/CleaveData/reviewer/repos/<project_id>/<repo_id>`), created on the first poll. A PR stacked on another PR's branch (its base is that branch, not the repo's base branch) gets that branch fetched beside it: the job's merge base (`MB`) and `BASE` in `meta.env` are that branch's, as GitHub diffs the PR, while the process document, the prepare steps and the session still run from the base branch's checkout; nothing from the unmerged branch runs. The same holds for a PR into any other branch (a release branch, main). A base name that is not a plain branch name, or one that differs from the base branch or `pr-review/…` only in case (the clone may sit on a case-insensitive disk), is refused (`'<name>' is not a branch Cleave fetches`), and a base branch deleted on GitHub fails the job until GitHub retargets the PR. Whatever the base, the job clone's checkout must be the base branch commit just fetched, or no step runs. The forge token reaches git only through the environment of that one git process: it is never written to `.git/config` or the keychain.

No review session runs in it. Each review or re-check gets a **job clone** of its own, `git clone --local` from it (objects hard-linked, no token, its origin the review clone's path) at `<reviewer data dir>/work/<project_id>/<repo_id>/<job_id>/clone`, with the PR's worktree beside it; the job's directory is removed when the job ends, and any left at start-up is removed then. The review clone is locked only for a job's git there (refresh, the PR head, the readiness threads, the job clone), for a poll's refresh and readiness, and for a post's poster runs.

The [wizard](#-new-organization-wizard) does not turn reviewer mode on, on GitHub or GitLab: a repo is on the Reviews view once its YAML has `reviewer.enabled: true` (set by hand) and the daemon has restarted.

---

## Event Log view

Every event the daemon emits (the skill runs, the reviewer, the switches, Telegram, the start), persisted to SQLite (`data/events.db`).

- **Filter by type** dropdown: `skill_run_state`, `reviewer_job`, `switch_changed`, `project_loaded`, `mode_changed`, `intent_parsed`, `tg_message_received`, `tg_message_sent`, `daemon_started`. With no type chosen, every row is shown, the rows of other types (older ones the staged flow wrote, say) included

Useful when something looks wrong and you want to see exactly what the daemon did, in order.

---

## Settings view

- **Claude model picker** — `Haiku` / `Sonnet` / `Opus`. The choice is the global default model, given to a ticket taken without a `model-*` Jira label. Changes are stored in dashboard SQLite (`settings` table) and read when a ticket is taken — no daemon restart required. A run keeps the model it was taken with.
- **Telegram language** — `English` / `Українська`, one row for `Global (no project)` and one per loaded project, each showing the language it uses now (a project without its own setting shows the global one). **Save** writes `telegram.language` into that project's `project.yaml` (`global.yaml` for the global row): only that line changes, added to the `telegram:` block (or a new block) when missing, and the file is read back to check that nothing else did. A `telegram:` section written inline (`telegram: {…}`) is refused with a message: edit that file by hand. The running daemon uses the new language from the next message; no restart. See [docs/telegram.md](telegram.md#language) for what is translated.
- **Quiet hours** — an **On** checkbox and **From** / **To** times (default: on, `22:00`–`09:00`, the host's local time; a window that starts later than it ends runs past midnight). Inside the window every message the bot sends arrives silent: no sound or vibration, nothing held back. **Save** stores it in dashboard SQLite (`settings` table, key `quiet_hours`) and applies to the next message; no restart. Equal times are refused. See [docs/telegram.md](telegram.md#quiet-hours).
- **Commit attribution** — one checkbox, **Cleave signs its commits (author Cleave Bot and the Co-Authored-By line)**: the daemon-wide default of `git.cleave_attribution`. Unchecked, the commits Cleave makes (the skill session's and an address job's fix) carry the host's own git identity (its `user.name` and `user.email`) and no Co-Authored-By line. **Save** writes `git.cleave_attribution` into `global.yaml` the way the Telegram language is written (that line only, added to the `git:` block, or a new block, when missing; an inline `git: {…}` is refused with a message). An organization's `project.yaml` or a repo's YAML that sets the key keeps its own. Repos read it when the config loads: it applies once the daemon restarts (**Daemon**, below), and the pill says `Saved ✓ — restart the daemon to apply`. See [configuration-cascade](features/configuration-cascade.md#commit-attribution-2026-12-11).
- **Daemon** — **Restart daemon**, the same button as on the wizard's Done screen ([Restart daemon](#restart-daemon)); once the daemon answers again it says `The daemon is back.`

See [docs/labels.md](labels.md) for per-ticket overrides.

---

## Credential health (cross-cutting)

Credential checks run in the background every 15 minutes (and at once after an adapter 401/403); the results feed the [credential strip](#credential-strip) on the Tickets view:

| Credential | What it verifies | Fix hint shown on failure |
|---|---|---|
| Forge token (GitHub / GitLab), per repo | Token is accepted and can reach the repo | New token in `.env`, or check access (SSO for classic GitHub tokens) |
| Tracker token (Jira / Trello), per project | Token is accepted and can reach the project | New token in `.env`, or check access |
| Telegram bot token | `getMe` succeeds | New token in `.env` |
| `claude` login on the host | Logged in, and not expiring within 3 days | Log in again on the host; if `claude` is not found, add its directory to the daemon's PATH |

---

## + New organization wizard

**+ New organization**, under the sidebar's tree (and on the Tickets view of a daemon that serves no repo), opens the wizard (its title: **New organization**) on a new organization; **+ repo**, on an organization's row, opens it on a repo added to that organization, already chosen (its title: **Add a repo to <organization>**, the organization's name, else its id). While a setup is in progress, both open it at its step, under the title of that setup's mode. Otherwise **+ repo** on an organization whose config the wizard cannot read (it lists no such organization) opens no form: it says `<organization id>: the wizard cannot read this organization's config.`, and the form the wizard had is kept as it was. The wizard sets a repo up on the [skill flow](skill-flow.md): a new organization with its first repo, or one more repo in an organization that exists. It does not run the setup agent (Atlas, [project-setup-agent](features/project-setup-agent.md)): its only model is the read-only draft session below, and plain code writes the config. `/add-project` in a terminal on the host is the other way in; for the same answers both write the same files and run the same config check ([deploy/README.md](../deploy/README.md#skill-flow-host-prerequisites)), but for two things only the wizard does: a new organization's forge goes into `project.yaml` (its `vcs` block) and its repos' YAML carries no token, and Jira's trigger labels may be left empty (a label-free organization, whose repos get no `tracker_label`). The steps are defined in `dashboard/static/js/project-wizard.js` and `project-wizard-model.js`:

1. **Organization** — **A new organization** (organization name and organization id, and the checkbox **Cleave signs its commits (author Cleave Bot and the Co-Authored-By line)**) or **A repo in an organization that exists** (one of the organizations on disk). The wizard does not ask for the repo id and the repo name: **Repository**, below, takes them from the repo's path. The checkbox starts at the daemon-wide default of the Settings view (checked unless it was turned off there); left as it is, nothing is written and the organization follows that default; changed, the write puts `git: {cleave_attribution: false}` (or `true`) into its `project.yaml` ([commit attribution](features/configuration-cascade.md#commit-attribution-2026-12-11)). A repo added to an organization that exists takes the organization's. **Next** checks them against the config on disk: an organization id that is taken (`Organization ID '<id>' is taken (projects/<id>/project.yaml).`), and an organization that exists with no Telegram chat while `global.yaml` has none either (`Organization '<id>' has no Telegram chat and global.yaml has none (telegram.default_chat_id): a repo added to it would not be served.`).
2. **Tracker** (a new organization only) — Jira (URL, project key, email, API token, trigger labels, ignore labels; **Check Jira connection**) or Trello (API key, token, board, trigger and ignore labels; **Validate & fetch columns**, then a list for each status). The check must pass before **Next**. When another organization reads the same Jira project (its host and key), **Check Jira connection** also shows, under the project key, `Organization <other> also reads <KEY>: your assigned tickets will be listed in both Unsorted columns.`: a note, which does not hold **Next**. Jira's trigger labels are optional: left empty, the field says `No labels: Cleave writes none to your tickets and takes them only from Unsorted.`, the organization is written with `trigger_labels: []` and is [label-free](labels.md#a-label-free-organization), and none of its repos is asked for a tracker label, now or when added later. Trello's are still required.
3. **Repository** — GitHub (owner, repo) or GitLab (URL, project path); the repo's id and name in Cleave are not asked: they come from the last part of GitLab's project path or of GitHub's repo, whichever forge is chosen; choosing the other forge, or an organization whose shared forge is the other one, takes them from that forge's path, so the repo written is always the one the path on screen names. The repo name is that part as typed (`team/sample-app` gives `sample-app`, `team/Sub/My_App` gives `My_App`); the repo id is that part made into an id (lower case, each run of other characters one `-`, from its first letter on, 63 characters at most: `My_App` gives `my-app`). Then the token; the default branch, which GitHub's check fills in when it is empty. A repo added to an organization with a shared forge (every organization the wizard makes has one: [Write config](#the-draft-screen), step 3) starts on the organization's forge, already chosen, and while it stays there gets the organization's: the step says `Uses <organization>'s GitLab token (<VAR>) at <host>.` (or `Uses <organization>'s GitHub token (<VAR>) at github.com.`), asks for no GitLab URL and no token, and **Check repository access** uses the organization's token, read from the daemon's environment by its variable and sent to the organization's GitLab host only. Choose the other forge (a GitHub repo in a GitLab organization, say) and the repo brings its own token, as in an organization without a shared forge; choose the organization's again and its token is used again. A repo added to an organization without one (made before shared forges), or on the other forge, gives its token, or **the token of repo `<repo_id>`** of one of its repos on the same forge (shown by its variable's name only). A repo on another host of the organization's forge (a second GitLab) is not offered: on the organization's forge the URL is the organization's. Write such a repo by hand, in `repos/<repo>.yaml` with its own `vcs.gitlab.url` and `vcs.gitlab.token`. A GitLab URL that is not `https`, whose host cannot be read (a port that is not a number, say), or that holds a user or a password, gets no token, typed or borrowed: **Check repository access** answers `must be an https URL with a host that can be read and no user or password` and sends nothing. **Check repository access** checks the token, then looks for the repo's own skills on that branch and says one of `The repo has no skills of its own (.claude/skills/ on <branch>). Cleave's skills will be used: cleave:fix-this for bugs, cleave:implement-this for tasks.`, `The repo has skills of its own on <branch>: <names>.` or `Could not look for the repo's own skills: <the error>.` After the last two, **Skill for bugs** and **Skill for tasks** appear, Cleave's by default. **Tracker label** (not asked in a label-free organization) is the label that routes a ticket to this repo (default: the repo id): one another repo of the project has is refused (`Label '<label>' already routes tickets to repo '<repo_id>'.`), and one that is not a trigger label of the project gets a note, shown once before the wizard goes on. **Next** also refuses a repo id any organization already has (`Repo ID '<repo_id>' is taken (projects/<project_id>/repos/<repo_id>.yaml). Two projects that share a repo ID are not served by the skill flow.`), and a path whose last part has no Latin letter (`Its last part gives no repo id: it needs a Latin letter`), shown under the path. A repo whose id has to differ from its path is written by hand, in `repos/<repo>.yaml`.
4. **Notifications** (a new organization only) — Telegram bot token, chat id and language. The bot token and the chat are optional when `global.yaml` has `telegram.bot_token` and `telegram.default_chat_id`. **Test Telegram** sends a message and must pass.
5. **Draft** — [below](#clone-and-draft). The button of the last form step (step 4, or step 3 for a repo added to an organization that exists) is **Clone and draft**.
6. **Done** — [below](#done).

Nothing is stored on the host before **Clone and draft**. A field refused on any step is marked on its field, and the wizard does not go on.

### Clone and draft

**Clone and draft** checks the whole form again, then:

- **Writes the tokens you typed into `.env`** and into the daemon's environment. `<PROJECT>` is the project id upper-cased, with `-` as `_`: `<PROJECT>_JIRA_TOKEN`, or `<PROJECT>_TRELLO_KEY` and `<PROJECT>_TRELLO_TOKEN`; `<PROJECT>_TELEGRAM_BOT_TOKEN` when you gave a bot token; `<PROJECT>_GITHUB_TOKEN` or `<PROJECT>_GITLAB_TOKEN` for a new organization's forge, and `<PROJECT>_<REPO>_GITHUB_TOKEN` (or `_GITLAB_TOKEN`) for a repo added with a token of its own: to an organization without a shared forge, or on another forge than the organization's; a repo that takes the organization's shared forge adds no variable. A name `.env` already holds is refused (`.env already holds <names>.`), and so is a value with a `'`, a line break or a NUL: nothing is written then.
- **Clones the repo** in full (no `--depth`, no submodules) into the skill checkout, `<the directory of reviewer.db>/skill/repos/<project_id>/<repo_id>` (by default under `~/CleaveData/reviewer/`), and moves it, detached, to `origin/<default branch>`. The token goes only into git's environment: never into the URL or the checkout's `.git/config`. A branch the forge does not have fails the clone (`the forge has no branch '<branch>'`). A directory already at that path is used only when it is a full clone of the same URL: it is fetched, and **Discard** leaves it. Anything else there fails the clone, naming the path.
- **Drafts**: one `claude` session reads the clone and drafts the repo's facts. It has the tools Read, Glob and Grep and no other, no MCP server, its working directory outside the clone, and nothing of the repo loaded as its configuration (`--safe-mode`, `--restricted`). It cannot read anything outside the clone (`.env` and the config directory included) or an uploaded file, gets the host's few variables and no token, runs on the model the Settings view holds, and stops after 20 minutes. The repo's text is data to it: whatever the repo says, the worst outcome is a bad draft that you read.

The clone of a large repo and the session take minutes. The page polls, and a closed tab loses nothing: **+ New organization** or **+ repo** opens the setup in progress at its step. One setup is in progress at a time; another **Clone and draft** is refused with `Another setup is in progress: <project_id>/<repo_id> (<state>).` A failed clone or draft shows its reason (git's words with the token masked, the usage limit and when it lifts, a lost `claude` login, `the session's reply was not a draft`) with **Try again**, which runs the failed step only, and **Discard**. A clone or draft cut by a restart is failed with `cut by a restart`; **Try again** goes on. A clone that fails with `<VAR> is not set in the daemon's environment` names the variable of a token borrowed from another repo of the organization, or of the organization's shared token, that the daemon does not have: put it into `.env` and restart the daemon, then **Try again**; for a borrowed token, **Discard** and starting again with a token of the repo's own works too.

The setup's record is `<the directory of reviewer.db>/setup/<project_id>/<repo_id>/record.json`, in a directory of mode 0700, with the session's settings, progress log and stream in `session/` beside it. It names each secret by its variable only and holds no uploaded byte.

### The draft screen

Each fact is a field, filled from the draft (or a default where the session gave none). Under it is where it was found: the file's path in the repo, `the session named no file` (the session gave the fact without naming a file of the clone), or `not found in the repo`:

- **Commands** — all tests, one test, lint, build, notes. Cleave runs the test, lint and build commands as gates after every session, on the host, as the daemon's user.
- **Files a build needs** — one row per path: why, whether it is in the checkout, and an upload. Rows can be added and removed.
- **Variables a build needs** — one row per name, with whether the daemon's environment has it; a name it lacks gets a value field, written to `.env` by **Write config** and never shown again. While a row it lacks has no value, the group says `<n> variable(s) are not set in the daemon's environment and have no value here: a run stops on a missing variable. Give a value or remove the row.` It does not block **Write config**.
- **Tickets** — the issue types that are bugs (default `Bug`), the branch for a bug and for a task.
- **The repo** — what it owns, the shared base layer (default `None.`), how to run the app, where plans are kept, the commit convention, traps.
- **Open** — what the session looked for and did not find, and what the draft left out: `build_env: '<name>' is not one variable name` (several names in one row, say) and `required_files: '<path>' is a directory`.
- **Preview** — the environment file as it will be written, read-only (the template `plugins/cleave/skills/fix-this/environment.example.md` filled from the fields), and the files the write makes.

When both skills are the repo's own, the screen shows only what the repo's YAML takes: **All tests**, **Lint** and **Build**, the files and the variables a build needs, and the issue types that are bugs (not **One test**, **Notes**, the branches, **The repo** or **Open**); no environment file is written. Edits are saved as you make them. **Draft again** runs the session again and drops the edits. **Discard** removes the variables the setup added to `.env` and to the daemon's environment, the clone when the setup made it (uploads included) and the record.

**Uploads.** A file is uploaded for one of the listed paths and written into the checkout at that path, mode 0600; the bytes go nowhere else. Refused: a path that is not listed, is not relative, holds `..`, leaves the checkout, passes through a symbolic link or goes into `.git`; a file git tracks; a file larger than 10 MB. A file can be uploaded again, also from the Done screen.

**Write config** is enabled once **What the repo owns** and **Shared base layer** are filled (`None.` is a value; neither is needed when both skills are the repo's own). A file still missing does not block it: the screen says how many are missing, and a run stops on a missing file. The write involves no model:

1. Each field is checked: a file's path is inside the repo, without `..` and not in `.git`, and names a file (`must be a file, not a directory` for one that ends with `/`: say a directory the build needs in **Notes**); a variable's name is `[A-Z_][A-Z0-9_]*`, is not one Cleave's config reads a secret from, and is not `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `CLAUDE_CODE_USE_BEDROCK` or `CLAUDE_CODE_USE_VERTEX`; no field holds a `<<FILL:` mark. The config replaces `${NAME}` in the repo's YAML with the variable's value, so `${` in **All tests**, **Lint**, **Build**, a file's path or an issue type is refused with `the config replaces ${NAME} with the variable's value: write $NAME`: write `$NAME`, which the shell reads when the gate runs. A line break in a field that is one line (the commands but **Notes**, the branches, where plans are kept, the commit convention, a file's path, a variable's name, an issue type) is refused with `must be one line`: join several commands with ` && `. The draft already gives those fields on one line, every run of spaces and line breaks made one space, so no part of a command hides past the edge of its field. A build value is refused with `holds a quote or a line break: put it into .env by hand` when it holds one, `already in .env` when `.env` has the name (the daemon will have it after a restart: leave the value empty), and `not a variable this repo needs` for a name not in the rows the daemon's environment lacks.
2. The values of the missing build variables go into `.env`.
3. The new files are built in a copy of the config directory: `project.yaml` (a new organization only), `<repo_id>.environment.md` (when a skill is Cleave's) and `<repo_id>.yaml`, with `ticket_flow: skill`, the `skill_flow` block and no `reviewer` section. A new organization's `project.yaml` holds its forge in a `vcs` block (the provider, GitLab's URL, the token's variable), which every repo of it inherits ([configuration-cascade.md](features/configuration-cascade.md#organization-level-vcs-and-ci-2026-12-10)); a repo on that shared forge has no token in its YAML (on GitLab, no URL either), and a repo of a label-free organization no `tracker_label`.
4. That copy is checked with `python -m integrations.config.setup_cli check-config`, as the daemon would load it.
5. Only when the check passes are the new files moved into the config directory.

A failure at any step is shown at the top of the screen and on its field; the build variables the write added are taken back, and the config directory is as it was. A write cut by a restart before its files were moved is taken back the same way: when it had build values to add, the screen says `the write was cut by a restart: press Write config again`; otherwise the setup simply stays on the draft screen, and **Write config** goes on. A write cut at its very end, after its files were moved into the config directory, reopens as written, on the Done screen, with the build variables it added kept; it cannot be discarded.

### Done

The Done screen lists the files written, the names of the variables added to `.env`, the checkout's path, the files a build needs that are still missing (each with an upload), **Left on the host**, and **Restart daemon**. **Left on the host** is what the wizard does not do, each line only when it applies:

- `Install the plugins the skills call for the host user (superpowers for Cleave's skills): once per host.`
- `The repo's own skill reads its own environment file in the checkout, not the one Cleave's skills read.`
- `Reviewer mode is off for this repo: Cleave answers no review comments on its PRs until it is set up by hand.`
- `See deploy/README.md, section "Skill flow: host prerequisites".`

Until the daemon restarts, the repo's tickets get no runs. A new organization shows in the sidebar's tree once the running daemon has loaded it (project hot reload), its repo neither served nor reviewed until the restart; a repo added to an organization that exists shows in the tree only after the restart. After the restart the screen shows `Served: bugs <skill>, tasks <skill>`, or `Not served: <reason>` with the reason of the daemon's startup line (`no forge token`, `no Telegram chat`, `a repo id two projects share`, `no Telegram`, `dry-run`). `Not served: the daemon did not list this repo` means the restarted daemon did not read the repo as one on the skill flow at its start: the repo or its project is disabled, or the config it loaded does not hold the repo. Look at the daemon's startup lines, which it prints on stdout (`cleave.log` under launchd), and at `cleave-error.log` for a configuration error. The restart's answer, or **Close**, ends the setup. A written repo has no **Discard**: `/remove-project` removes it.

### Restart daemon

On the wizard's Done screen and in the Settings view. It refuses, and says why beside the button:

- when the config check (`check-config` on the config directory and `.env`) fails: `Not restarted, the config check failed (<file>, <field>): <error>`, since the daemon would not start again;
- while anything is live: `Not restarted: still live:` and a line for each, `skill run <project>/<repo> <KEY> (running)` or `(gates)` (the plan reader runs inside such a run), `review job <project>/<repo> #<n>`, `a post to <project>/<repo> #<n>`, `the setup of <project>/<repo> (cloning)`, `(drafting)` or `(writing its config)`, `staged stage <…>`. A run that waits for you, or is queued, does not block: it survives a restart;
- when nothing would start the daemon again: `Nothing would start the daemon again: it is not run by launchd or systemd. Restart it by hand.` launchd is told by `XPC_SERVICE_NAME=com.cleave.daemon`, systemd by `INVOCATION_ID`; a daemon started with `./run.sh` in a terminal is refused.

Otherwise the daemon shuts down as on a SIGTERM and its supervisor starts it again: launchd within 60 s of its last start (`ThrottleInterval`), systemd after `RestartSec`. The page asks `GET /api/daemon/started` every 3 s until a later start time answers. When none has after two minutes it says `The daemon has not answered for two minutes. Look at cleave-error.log on the host.`

---

## REST API

The dashboard frontend is a thin client over a JSON API. Useful if you want to script against it. Routes are registered in `dashboard/web.py` and the modules it adds them from (`runs_api.py`, `reviews_api.py`, `switches_api.py`, `tree_api.py`, `daemon_api.py`, `telegram_language.py`) — that's the source of truth; the list below is the headline shape.

Read endpoints (`GET`):

- `/api/health` — health probe + event count
- `/api/events` — recent events with optional `project_id` / `ticket_id` filters
- `/api/projects` — the project ids the event log holds
- `/api/projects/{id}/tickets` — ticket history per project
- `/api/health/credentials` — credential states (`?refresh=1` re-checks now)
- `/api/switches` — running/paused switches (also `PUT` with `{"mode": "tickets"|"reviews", "state": "running"|"paused", "scope": "*"|"<project>/<repo>"}`)
- `/api/tree` — the sidebar's tree: `{"orgs": [{"id", "name", "label_free", "repos": [{"id", "name", "tickets", "reviews"}]}]}`, every organization (project) and its repos in config order, each named by its `name`, else its id. `label_free` says the organization works without trigger labels (for API clients: the page does not show it); a repo's `tickets` says the skill flow serves it, `reviews` that the reviewer works it (the tree mutes a repo with neither). Read from the live config, so a project hot reload adds shows at once, its repos with `tickets` and `reviews` false until a restart. It exists on every daemon, one that serves no repo and has no reviewer too
- `/api/reviews` — per repo with reviews enabled: its forge (`forge`, `GitHub` or `GitLab`) and the sign it writes before a PR's number (`pr_sign`, `#` or `!`), status, reason, poll times, your login (`me`), the Jira base URL of its project (`jira_url`, `""` when the project does not track tickets in Jira) and the `my_turn` / `waiting` PRs. Each PR carries its row's job (`job`: its newest review, re-check or address job), its newest review whatever job is newer (`review`: state, head, findings, start and finish times, duration and API-equivalent cost), its newest fix job of either kind (`fix`: `kind` — `address` or `findings` —, state, head, start time, whether it made a fix, whether that fix was pushed, whether a post of it is under way, whether it touches protected files (`protected`), whether it is pushed only on "push anyway", for protected files or a failed lint (`needs_anyway`), and its lint (`lint`: `{"result": "passed"}`, `{"result": "passed", "elsewhere", "lines"}` when its findings are all in other files or on lines the fix did not change, `{"result": "failed" | "not run", "reason", "lines"}`, or `null` when it was not linted)), whether Fix now applies (`can_fix`), whether Fix findings… applies (`can_fix_findings`), the reviewers Re-request asks (`rerequest`: who asked for changes on an older head, from the status command's `request_review` turns), whether Re-run CI applies (`no_checks`) and each person's picture where the forge gives one (`avatars`, login to URL: GitLab's). The board is computed in the browser from these (the `/api/reviews` routes exist only when at least one repo has reviews enabled)
- `/api/reviews/pr?scope=<project>/<repo>&number=<PR number>` — one PR for the detail view: its board row, its jobs (newest first), the newest review report (parsed and raw), the newest re-check's drafted replies, the newest findings job's verdicts (`verdicts_job`, `verdicts`, and the review they fix, `verdicts_review`), the fix, patch and pushed commit of the newest fix job of either kind (`fix`, `fix_patch`, `pushed_sha`, and that job, `fix_job`), each number's post state (`number_states`, `reply_states`) and the PR's posts; 400 without a scope or with a number that is not an integer, 404 for a PR with neither a board row nor a job
- `/api/runs` — the Tickets view's cards: `{"runs": [<card>, …], "take": true|false, "todo": [<project>, …]}`, every run In progress and the Done runs of the last seven days (at most 50); `?older=1` gives the newest 200 Done runs instead. A card holds the run's id, ticket, skill, state, phase, column, whose move it is (`waits_for`), its `version` (the time it entered its state, which a press sends back), whether a message is going out (`sending`), its PR, the buttons it offers (`offers`: `approve`, `drop`, `reply`, `close`, `unsort`, `move`, `take`) and, for Move, `targets`: the repos of its organization it can move the ticket to, `[]` for none. `take` says whether the take route exists. `todo` holds the [Unsorted](#unsorted) lists, one per project the daemon read: `{"project", "read_at", "error", "cards": [{"key", "url", "summary", "status", "priority", "issue_type", "offers": [<repo>, …], "blocked": "<repo>" or ""}], "hidden": [{"key", "url", "summary", "status"}, …]}`, `hidden` being the tickets hidden from that list; empty when the daemon has no Unsorted column. The `/api/runs` routes exist only when the daemon serves a repo; the page reads their `404` as no skill flow
- `/api/runs/run?id=<run id>` — one card with the panel's detail: the newest message as sent (`text`, `shown_at`; `has_text` false for a run stored before this version), the model, turns, tokens, start time and notes directory; `404` `run not known` for an id that is no run's or is not a short hex token
- `/api/settings/model` — global default model (also `PUT` to change)
- `/api/settings/quiet-hours` — `{"enabled": true, "start": "22:00", "end": "09:00"}`; `PUT` the same shape stores it and applies it to the next message → 200 with the saved value, 400 `{"error"}` for a body that is not JSON, a time not `HH:MM`, equal times, a non-boolean `enabled`, or a key missing or extra
- `/api/settings/telegram-language` — `{"options": ["en", "uk"], "global": "<lang>", "projects": [{"id", "name", "language", "effective"}]}` (`language` is the project's own setting, `""` when it follows the global one); `PUT` with `{"project_id": "<id>" | null, "language": "en" | "uk"}` writes it (null: `global.yaml`) → 200 `{"language", "effective"}`, 400 for another language, 404 for a project not loaded, 409 when the YAML's `telegram:` section cannot be edited line by line, 403 `cross-site request refused` under the same rule as the reviews routes
- `/api/settings/commit-attribution` — `{"enabled": true | false}`, the daemon-wide default of `git.cleave_attribution`; `PUT` the same shape writes it into `global.yaml` (applies from the daemon's next start) → 200 `{"enabled"}`, 400 when `enabled` is not `true` or `false`, 409 when `global.yaml`'s `git:` section cannot be edited line by line, 403 `cross-site request refused` under the same rule as the reviews routes
- `/api/daemon/status` — `{"mode", "active", "blocked"}`: the mode, the skill runs the runner works or queues (`queued`, `running`, `gates`, `deferred`) and those parked for you (`waiting`, `stopped`, `interrupted`)
- `/api/daemon/started` — `{"started_at", "served": {"<project>/<repo>": {"served": true, "bugs", "tasks"} | {"served": false, "reason"}}}`: the daemon's start time and, for each repo that asked for the skill flow, whether this start serves it; the [restart](#restart-daemon) waits for a later start time
- `/api/projects/telegram-globals` — `{"has_bot", "has_chat", "has_global"}`: whether `global.yaml` gives the wizard a Telegram bot and chat
- `/api/projects/setup` — `{"setup": <the setup in progress, or null>, "projects": [<the projects on disk, each repo's token by its variable's name>]}`
- `/api/projects/setup/preview` — `{"environment": <the environment file the write would make, or null>, "files": [<the files it makes>]}`

Write endpoints (`POST`):

- `/api/daemon/mode` — body `{"mode": "auto"|"manual"}`: switches the mode, answered `{"status": "ok", "mode"}`; `400` with `{"status": "error", "message": "<why>"}` for a bad body or mode
- `/api/projects/validate-step` — body `{"step", "data"}` with `step` one of `identity`, `jira`, `trello`, `vcs`, `skills`, `repo_label`, `telegram`: checks one step of the [wizard](#-new-organization-wizard) against the config on disk or a live API
- `/api/projects/setup` — body: the wizard's form; Clone and draft, answered `202` `{"setup"}`. `/api/projects/setup/retry` (Try again) and `/api/projects/setup/redraft` (Draft again) answer `202` too; `/api/projects/setup/write` takes `{"build_values": {"<NAME>": "<value>"}}`; `/api/projects/setup/discard` and `/api/projects/setup/close` answer `{"setup": null}`. `PUT /api/projects/setup/fields` takes `{"fields": {…}}`, and `PUT /api/projects/setup/upload?path=<path in the repo>` the file as the raw body (`413` over 10 MB). A refusal is `{"error": "<code>", …}`: `invalid_json` (a body that is not a JSON object), `validation_failed`, `upload` and `write` with `400`, `no_setup` with `404`, `busy`, `project_exists`, `repo_exists`, `env_var_conflict` and `state` with `409`. Routes in `dashboard/setup_api.py` and `dashboard/setup_validate.py`
- `/api/daemon/restart` — [Restart daemon](#restart-daemon): `202` `{"restarting": true, "started_at"}`, or `409` with `{"error": "config", "text", "file", "field"}`, `{"error": "live", "live": [<lines>]}` or `{"error": "unsupervised", "text"}` (`dashboard/daemon_restart.py`)
- `/api/reviews/action` — body `{"scope", "number", "job_id"}` and exactly one of `"command": {…}` (a button's command) or `"text": "<command>"` (typed): a push, post or reply command on a job, answered `{"state", "texts", "command"}` with its outcome, or `{"state": "confirm", "question", "confirmation"}` for a command the model understood, to answer at `/api/reviews/confirm` (body `{"confirmation": "<id>", "yes": true|false}`). A refusal (why the command cannot run, in the words Telegram answers with; at confirm also `Cancelled`, `Already handled` or `Expired`) is a `200` with `{"state": "refused", "texts": ["<why>"]}`; `400` for a bad body, `404` for an unknown job or a confirmation that is not the dashboard's. Present only with reviews enabled
- `/api/reviews/pr-move` — body `{"scope", "number", "move"}` with `move` `request_review` (and `"reviewers": ["<login>", …]`, 1 to 10, never the author), `ready`, `merge` (and `"method": "merge"|"squash"|"rebase"`, on GitLab `"merge"|"squash"`, `"head": "<the head the board showed, 7+ characters>"`), or `rerun_ci` (and `"head"`; while the row's `no_checks` holds: on GitHub an empty commit, on GitLab the head pipeline again, see [GitLab repos](#gitlab-repos)): a move on the repo's forge (GitHub below; GitLab's answers name GitLab and `!<n>`), answered `{"state": "done"|"refused"|"failed"|"unverified", "text"}`. It runs only while the PR's board row names it as your turn (`request_review`, `finish_draft`, `merge`; for `rerun_ci`, `merge` on GitHub and `fix_checks` on GitLab); `failed` when GitHub refuses it, `unverified` when GitHub does not answer (it may have landed: `check #<n> on GitHub before trying again`). After a move the repo is polled within a minute, even when a poll was running at the time. `400` for a bad body or an unknown move, `404` for a PR not on the board. `GET /api/reviews/candidates?scope=&number=` (`{"candidates": [{"login", "reason"}]}`) and `GET /api/reviews/merge-options?scope=` (`{"methods", "default"}`) feed the dialogs; `502` with GitHub's status when GitHub fails
- `/api/reviews/review-now`, `/api/reviews/skip`, `/api/reviews/fix-now` and `/api/reviews/fix-findings` (fix-now only queues the PR's address job, fix-findings its findings job; pushing and posting go through `/api/reviews/action`) — body `{"scope": "<project>/<repo>", "number": <PR number>}`; 404 for a PR not on the board (or a repo no longer configured), 409 from review-now when a review at that head is already queued, running or deferred, 409 from fix-now with `already queued` (a fix of either kind is pending), `a post is under way` or `not fixable: <why>` (`no address_doc`, `not your PR`, `no thread turn`), 409 from fix-findings with `already queued`, `a post is under way` or `not fixable: <why>` (`no address_doc`, `not your PR`, `no finished self-review at this head`, `no confirmed findings`); 403 `cross-site request refused` under the cross-site rule in [Starting and reaching it](#starting-and-reaching-it)
- `/api/runs/act` — body `{"id", "what": "approve"|"drop"|"reply"|"close"|"unsort"|"move", "version", "text", "repo"}`, `text` for a reply only (1 to 4000 characters, not white space alone), `repo` for a move only (the repo id, as a card's `targets` lists it): a press on a run's card ([A press](#a-press)), answered `{"state": "done"|"refused", "text", "card"}` with the answer and the run's card as it is now. A refusal is a `200`; `400` for a bad body (`a press needs the run's id, what (approve, drop, reply, close, unsort or move) and the card's version`, `a reply needs a text`, `a reply is at most 4000 characters`, `a move needs the repo to move the ticket to`)
- `/api/runs/take` — body `{"keys": ["ACME-1", …]}`, 1 to 20 keys of the shape `ACME-1`: takes the tickets ([Taking a ticket](#taking-a-ticket)), answered `{"taken": [<keys>], "refused": ["ACME-1: <reason>", …]}`; `400` `keys: 1 to 20 ticket keys, as ACME-1`. **Take again** adds its card's `"scope": "<project>/<repo>"`: in a label-free organization the key is taken into that repo, or refused when no skill runner serves it (`no skill runner serves <project>/<repo>`); for a labelled project the scope changes nothing; `400` `scope goes with one key` with more than one key, `400` `scope: a project's repo, as acme/app` for a scope that is not a text. It exists only when the daemon serves a repo
- `/api/runs/take-assigned` — body `{"project", "key", "repo"}`: Take on an Unsorted card ([Unsorted](#unsorted)), answered `{"state": "done"|"refused", "text"}`; in a label-free organization nothing is labelled. `400` `a take from To do needs the project, the ticket's key (as ACME-1) and the repo` for a bad body, and `400` `ACME-1 is not in the To do list of acme.` for a key the stored list of that project does not hold or a repo its card does not offer: nothing is written to Jira then. It exists only when the daemon serves a repo. The write routes (act, take, take-assigned, hide, unhide) refuse `403` `cross-site request refused` under the same rule as the reviews routes
- `/api/runs/hide` and `/api/runs/unhide` — body `{"project", "key"}`: Hide on an Unsorted card and Unhide on a Hidden one ([Hide and Unhide](#hide-and-unhide)), answered `{"state": "done"|"refused", "text"}`: `Hidden.` or `Not in the Unsorted list of <project>.`; `Back in Unsorted after the next read.` or `Not hidden.` `400` `needs the project and the ticket's key (as ACME-1)` for a bad body. They exist only when the daemon serves a repo, and are guarded as the other write routes.

---

## See also

- [docs/labels.md](labels.md) — per-ticket model selection via Jira label
- [docs/telegram.md](telegram.md) — equivalent operations from Telegram (most dashboard buttons have a Telegram counterpart)
- [docs/troubleshooting.md](troubleshooting.md) — when the dashboard isn't reachable or shows red health
