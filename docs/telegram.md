# Telegram Bot Reference

Every command, switch command, free-text intent, inline button, and reply pattern Cleave's Telegram bot understands.

This doc is a user-facing reference. A skill run's messages, replies and buttons are in [docs/skill-flow.md](skill-flow.md#telegram).

---

## Setup

Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env`.

- **Bot token:** create a bot via [@BotFather](https://t.me/BotFather)
- **Chat id:** message [@userinfobot](https://t.me/userinfobot) for a personal chat id; for a group, add the bot to the group and use the negative group id

The bot polls (no webhooks) and starts automatically when the daemon starts. If `TELEGRAM_BOT_TOKEN` is empty, Telegram is disabled, and so is the skill flow (`Skill flow: off (no Telegram)…` at start): a run nobody could be told about is never made.

## Allowlist

The bot ignores messages from chat ids that aren't on its allowlist. The allowlist is built at startup from:

- `global.yaml` → `telegram.default_chat_id`
- Each project's `project.yaml` → `telegram.default_chat_id`

If the allowlist ends up empty for any reason, the bot is locked down (fail-safe) — it accepts no messages until at least one chat id is configured. New projects added through the dashboard wizard extend the allowlist live.

Replies to [reviewer messages](#replying-to-reviewer-messages) and taps on its **Yes** / **No** buttons are read only in these chats too, and never in any chat when none is configured. `reviewer.telegram_chat_id` in `global.yaml` is not added to the allowlist: set it to one of the chats above. When it is none of them (or none is configured), replies to reviewer messages there are ignored: they reach neither the reviewer nor the intent parser, and get no answer. The daemon says so at startup (and logs a warning), and leaves `, posting from Telegram` off its `Reviewer:` line:

```
  Reviewer: replies are ignored — reviewer.telegram_chat_id is not an allowed chat
```

## Language

The bot writes in English (the default) or Ukrainian, per project:

```yaml
# config-live/projects/<id>/project.yaml
telegram:
  language: uk        # en (default) or uk
```

A project without `telegram.language` follows `telegram.language` in `global.yaml`, and English when that has none too. Any other value stops the config from loading (`'telegram.language' must be one of ('en', 'uk')`). Set it in the dashboard (**Settings → Telegram language**, or the **+ New organization** wizard's Notifications step), or in the YAML. A change made in Settings applies to the next message; one made in the YAML by hand, after a restart.

**Which language a message takes:**

| Message | Language |
|---|---|
| A ticket's messages, buttons, and the answers to replies and taps on them | the ticket's project's |
| Reviewer messages and lines (the reviewer chat is shared by every repo) | the project of the PR's repo |
| Answers to replies on reviewer messages, and to taps on their **Yes** / **No** | the anchored job's project's (`global.yaml`'s when none is known, e.g. reviewer mode off) |
| Free-text and switch commands (`status`, `tickets start`, …) | the language of the projects whose `default_chat_id` is that chat when they agree, else `global.yaml`'s |
| Credential lines (no project) | `global.yaml`'s |

**What is translated:** everything the bot sends, including what models wrote. Cleave's own texts (notifications, hints, errors, button labels) come from a hand-written Ukrainian catalogue (`orchestrator/tg_uk/`). Text a model wrote — finding titles and Telegram lines, the suggested event's reason, why a candidate was dropped, drafted re-check replies, the `text N` text, edit and draft results, a [skill run](skill-flow.md)'s relayed text, an error's detail — is translated when the message is sent: one `claude -p` turn on `haiku` per message (no tools, the reviewer sessions' scrubbed environment, on the claude.ai login), 60 s at most. Code spans and blocks, links, paths and `file:line` anchors, `#N`, ticket keys, SHAs and @-mentions are masked before the model sees the text and put back after; a text whose masks or numbers do not come back intact is shown as written, and so is everything in the message when the turn fails or times out: a translation never holds back or loses a message. An English project never makes the call. A review or re-check message is translated once, before its first part goes out, and kept with the job's run (a skill run's message, with the skill run): a resend sends exactly the same parts, even after the project's language changed.

**What stays as it is:**

- **Commands.** Hints quote them in the grammar's words (`"post 1 2 4 approve"`, `"edit 2: …"`, `"review again"`, `"skip"`, `fix`), and every reply works as before, in English or with the Russian/Ukrainian synonyms.
- **GitHub.** Reviews and replies are posted in English, from the job copy's report and replies plan, which never hold a translation; edit and draft sessions still write English whatever language your instruction is in. In Ukrainian, `text N` and edit/draft results end with `(На GitHub піде англійський текст.)`.
- **What people wrote:** PR and ticket titles, quoted review comments, branch names, your own words (an edit instruction, a reply to a skill run).
- **Names Cleave and GitHub use:** state ids (`pr_open`, `superseded`), events (`REQUEST_CHANGES`), `Summary`, repo and project ids.
- **Everything outside Telegram:** the dashboard, stored job and run reasons, events and logs.

The cost: haiku turns of a few hundred to a few thousand tokens, only for messages that hold model text (a review message, a skill run's message, a `text N`), on the claude.ai subscription's usage like the reviewer's sessions.

---

## Quiet hours

From 22:00 to 09:00 (the host's local time) the bot's messages arrive silent: Telegram shows them as usual, without sound or vibration. Nothing is held back or delayed, and there are no exceptions: a reply while you are writing to the bot at night is silent too. Edits of a sent message and its buttons never notify anyway.

Change the window or switch it off in the dashboard (**Settings → Quiet hours**); a save applies to the next message, no restart. The setting is global, not per project. A silent send carries `"silent": true` in its [traffic log](#traffic-log) line.

---

## Switch commands

Fixed commands pause and resume the tickets and reviewer mode, and show the status. They are not replies, and they run before the LLM intent parser (allowlisted chats only):

| Command | Effect |
|---|---|
| `tickets pause` / `tickets start` | Pause / resume the tickets globally: while paused, no ticket is taken and no queued [skill run](skill-flow.md#how-a-run-goes) starts (a run already working goes on until it parks) |
| `reviews pause` / `reviews start` | Pause / resume reviews globally |
| any of the above + a repo id, e.g. `tickets pause app` or `reviews start acme/app` | Same, for one repo (`repo` or `project/repo`) |
| `status`, `/status` | The switch block (tickets and reviews, global and per repo), then the status summary (see [The status summary](#the-status-summary)) |
| `status ACME-12`, `/status 12` | The ticket's newest [skill run](skill-flow.md#status) that has not ended; `No skill run found for ACME-12.` when it has none |
| `retry ACME-12`, `retry ACME-12 from <stage>` | Gone with the old pipeline: answered `This command was for the old pipeline and is gone; use the ticket's own message.` A skill run is continued by **Approve** or a reply on its own message |

These answer at once: no model turn and no `⚙️ Processing...` line. A ticket key may be typed in any case or as its number alone (`12` names `ACME-12` when it is the only ticket with a run ending in `-12`; when several do, the bot lists them and does nothing). For the number alone a [skill run](skill-flow.md#status) with a PR open is not counted, since such a run never ends; its full key still finds it. A slash command may carry the bot's name (`/status@CleaveBot`). Any other wording (`what's stuck?`, `resume ACME-12`) goes to the [intent parser](#free-text-commands).

Commands are case-insensitive. Russian/Ukrainian words are accepted as input synonyms: `тикеты` / `тікети` for `tickets`; `ревью` / `рев'ю` (ASCII or typographic apostrophe) for `reviews`; `пауза` for `pause`; `старт` for `start`; `статус` for `status`. Replies are in the chat's [language](#language) whichever spelling you use.

The switch block looks like this (`(global)` marks a repo that is paused only because the global switch is):

```
Tickets: paused
· acme/app — paused (global)
· acme/web — paused
Reviews: running
· acme/app — running
```

With no repos it shows `· no repos` for tickets and `· no repos with reviews` for reviews. Errors for a repo id:

- `Unknown repo "nope". Known: acme/app, acme/web`
- `"app" exists in several projects: acme/app, beta/app — use project/repo`
- `Reviews are not enabled for acme/web (reviewer.enabled in YAML)` — `reviews pause <repo>` or `reviews start <repo>` for a repo whose `reviewer.enabled` is off

While tickets are paused, `analyze` refuses the ticket and names the command that resumes it: `ACME-1: tickets are paused globally — send "tickets start"`, or `ACME-1: tickets are paused for acme/app — send "tickets start acme/app"` when only that repo is paused.

The switches are stored in `~/CleaveData/reviewer/reviewer.db` and survive restarts. **First start after upgrading:** the database is created with **tickets paused** and reviews running, so Cleave takes no ticket until you send `tickets start` (or click the `Tickets: paused ⏸` pill on the dashboard's Tickets view to switch it to running).

### The status summary

The summary has the mode, the uptime and `Last Jira poll`, when a tracker last answered the [label scan](skill-flow.md#when-a-ticket-is-taken) (or, for a [label-free organization](labels.md#a-label-free-organization), the Unsorted column's read). Then comes a block of the [skill runs](skill-flow.md): those that wait for you, a line each with what it waits on (`a question`, `stopped: <reason>`, `stopped by the skill`, `interrupted by a restart`, `no change: <outcome>`), and those that work, by key on one line. A run with a PR is not counted. No block when no run waits or works; `Skill runs: not read (<error>)` when the runs cannot be read.

```
Cleave Status

Mode: manual
Uptime: 2h 5m
Last Jira poll: 3m ago

Skill runs
Waiting for you (2):
  ACME-1 — a question
  ACME-2 — stopped: gates still failing after 2 rounds: test
Working (1): ACME-3
```

`status ACME-5` answers for the ticket's newest run that has not ended, with no buttons (`No skill run found for ACME-5.` when it has none):

```
ACME-5 — Add the login page

Skill run: waiting
Waiting for you: a question
Since: 2026-12-05 10:00 UTC
```

A `stopped` or `interrupted` run has one more line under its wait, the step **Approve** continues from: `Step: gates`. A run that works says its phase: `Working: work`.

---

## Free-text commands

The bot does not require slash prefixes. Free-text messages are classified by Claude, told the mode and how many skill runs wait for you and how many work.

Recognized intents (from `integrations/telegram/intent_parser.py`):

| Intent | Trigger phrases | Effect |
|---|---|---|
| `status` | `what's running`, `what's stuck?` (`status` and `/status` are [fixed commands](#switch-commands)) | The switch block first, then [the status summary](#the-status-summary) |
| `status` (drill-down) | `status of TICKET-123` | The ticket's newest skill run, as `status TICKET-123` |
| `analyze` | `analyze TICKET-1, TICKET-2`, `pick up TICKET-1` | Look the tickets up and take them: each gets a skill run ([skill-flow.md](skill-flow.md#taking-a-ticket-by-hand)) |
| `set_mode` | `/auto`, `/manual`, `auto mode`, `manual mode` | Switch the mode (see [Manual vs auto mode](#manual-vs-auto-mode)) |

`approve`, `reject`, `retry`, `provide_input`, `reviewed` and `unanswered` were commands of the old pipeline. A message that asks for one of them (`approve ACME-1`, `resume ACME-1`, `/unanswered`) is answered `This command was for the old pipeline and is gone; use the ticket's own message.`: a skill run is answered by a reply to its own message, or by its buttons.

Unrecognized text gets a fallback reply listing what the bot can do. If intent classification itself errors out (network/timeout), the bot says so and asks you to retry.

---

## Inline buttons

For messages that expect discrete choices, Cleave attaches inline keyboard buttons. Pressing a button is equivalent to typing the corresponding free-text — the bot echoes the recorded decision back as a reply to the original message (on a [live message](#live-messages), as a line of its log).

| Button label | Where it appears | Callback action |
|---|---|---|
| **Approve** / **Drop** | A [skill run](skill-flow.md#replies-and-buttons)'s message that waits for you (after Approve or a reply, **Drop** alone while the run can still be dropped) | `sk_ok:<run>` / `sk_drop:<run>` |
| **Yes** / **No** | The reviewer's echo of a reply it understood through the model (see [replies the grammar does not know](#replies-the-grammar-does-not-know)), and of **Push anyway…** | `rv_ok:<id>` / `rv_no:<id>` |
| **Push + reply all** · **Diff** | A threads message of your own PR whose fix Cleave may push: pushing and replying is one move (without replies, and on a findings message: **Push** · **Diff**; replying `push` still pushes alone) | `rv_pushpost:<job>` / `rv_push:<job>` / `rv_diff:<job>` — the same as replying `push and post`, `push`, `diff` |
| **Push anyway + reply all…** / **Push anyway…** · **Diff** | A threads or findings message whose fix touches protected files or [failed lint](#linting-a-fix) | `rv_pushx:<job>` — echoes `Push the fix with protected files (<paths>) to #1712, then post every drafted reply?` (or `… to #1712?`; for a fix held by its lint alone, `Push the fix that failed lint to #1712, then post every drafted reply?` or `… to #1712?`) with **Yes** / **No**; Yes runs `push and post anyway` (or `push anyway`) |
| **Reply all** | A threads message without a fix, or a re-check message, with drafted replies | `rv_post:<job>` — the same as replying `post all` |
| **Comment** · **Approve** · **Request changes** (the suggested event first) | A review message whose job is `done` (on your own PR **Comment** only; **Comment** only with a confirmed finding or a question) | `rv_comment:<job>` / `rv_approve:<job>` / `rv_changes:<job>` — the same as replying `post <every confirmed finding's and question's number>` with that event (`approve`, `request changes`) |

Only the buttons of what can run are shown. A tap on a reviewer button runs nothing unless the tapped message is that job's own message.

A tap on a button of the old pipeline's messages (Approve or Reject at a gate, Retry, Fix, Review Complete, …) is answered `This button was for the old pipeline and is gone; nothing was done.`

**Push anyway…** while the repo's forge token is failing is refused at once, without the Yes / No question: `The forge token is failing (see the dashboard): nothing posted.`

A fix message's buttons follow the job's state. After any action on the job, from Telegram or from the dashboard, the buttons of its message are recomputed from the job as it is now: a button of something already done (a push, say) goes, and when nothing can run any more the keyboard is removed. A [live](#live-messages) fix or re-check message with nothing left but **Diff** also shrinks to its first two lines and the PR's link.

### Actions from the dashboard

The [dashboard](dashboard.md) can do what Telegram does: Approve, Drop or a reply on a skill run's card (and Close, the dashboard's own), and push, post or send a command on a reviewer job. Each one runs through the same code as the Telegram answer, so the outcome is the same.

So that this chat stays the full record, an action taken from the dashboard is announced here, in the project's Telegram language, as a line of the log of the job's [live message](#live-messages) or as a reply to the message it acted on (a skill run's press: a line only, below):

```
🖥 Dashboard: push — done
```

- A reviewer command is a line of the log of the job's message when that is live and the announcement is one line of at most 200 characters (`again: …` and `edit 2: …` repeat your text, which may not be), its outcome word linking the commit or review that landed: `— 13:04 🖥 Dashboard: push — done`. Otherwise it replies to the job's message, the link after it. A push or post adds the commit or review link
- The line is short; the full outcome text is shown in the dashboard
- A refusal (nothing was done) and a read-only command (`text`, `diff`) are not announced
- If this announcement cannot be sent, the dashboard action is still done and the failure is logged
- A [skill run](skill-flow.md#the-runs-card-on-the-dashboard)'s press (**Approve**, **Drop**, **Reply**, **Close** on its card in the Tickets view) that did something is a line of the log of the run's live message, in the run's language: `🖥 Dashboard: Approve — Approved — the session goes on.` It has no fallback reply: when the run has no live message, or the line is over 200 characters, nothing is sent and the daemon log says `Skill run <id>: the dashboard's line is not in its live message`
- The dashboard only answers the host itself and the Tailscale ranges by default; see `dashboard.allowed_networks` in [dashboard.md](dashboard.md#starting-and-reaching-it)

---

## Replies

A reply (Telegram's "Reply to", not a new message) is read in this order:

- A reply to a [skill run](skill-flow.md#replies-and-buttons)'s message goes to its run: your answer to the session, or **Approve** when it is one OK word.
- A reply to a reviewer message goes to the reviewer (see [replying to reviewer messages](#replying-to-reviewer-messages)).
- A reply to an old comparison message is answered `Comparisons with the staged flow are gone; nothing was done.`
- Any other reply, one to a message of the old pipeline (an escalation, a PR-comment message) included, is read as a new message, by the intent parser.

---

## Per-message project tagging

Reviewer messages start with `[project/repo]`, and a skill run's with its ticket key and skill (`ACME-1 · skill run (fix-this)`), so you can tell which project a message is for when several projects share a chat. Per-project chat routing is supported — set `telegram.default_chat_id` on `project.yaml` to send that project's skill-run messages to a different chat than the global one. Reviewer messages go to the [reviewer chat](#reviewer-lines).

---

## Notification types

Cleave sends Telegram messages in these situations:

- **A skill run's messages** — its questions and stops, the result note, the PR, a failure, a deferral (see [skill-flow.md](skill-flow.md#messages))
- **Reviewer lines** and the review, re-check, threads and findings messages (below)
- **Credential lines** — a credential that changes state, and the `claude` login's expiry (see the [credential strip](dashboard.md#credential-strip))
- **Answers** to your commands, replies and taps

While the intent parser reads a free-text message, a `⚙️ Processing...` line shows; the answer replaces it.

### Live messages

The reviewer's messages and the [skill runs'](skill-flow.md#telegram) are live: a PR, and a ticket before it has a PR, has one message in the chat that changes as things happen, instead of a new message for each event. A press on it (a tap, a typed reply, a command run from the dashboard) is answered inside it, as a line of its log, and a new status for the same PR replaces the message or edits it. The chat then holds one message per live thing, each with its state, its buttons and what was last done to it. There is no setting for this.

**Subjects.** Each live message is about one subject, and a chat has one live message per subject. The daemon log names the subject in its warnings (`Live message acme/app#12/address not edited: …`).

| Subject | Its live message |
|---|---|
| `acme/app#12`, a PR | A skill run's message once its PR is open, else the PR's [turn line](#reviewer-lines) |
| `acme/app#12/review`, `…/recheck`, `…/address`, `…/findings` | The review, re-check, threads or findings message of the PR's latest job of that kind |
| `acme/app:ACME-512`, a ticket that has no PR yet | A skill run's messages until it opens the PR |
| `acme/app!poll`, a repo's poll | The repo's poll-failed or readiness-failed line |

**Replaced or edited.** A new message about a subject replaces its live message: it arrives at the bottom of the chat, with sound (quiet hours aside), the old message is deleted, and the new one carries the old one's log and state line over. Everything else is an edit of the message, which never notifies: a press and its result, an answer that fits a line, the buttons following the job's state, a turn while you are looking at the message (below).

A job's message replaces the previous message of its kind on the PR, the PR's own message (its turn line, or the skill run's PR message), and the messages of the PR's other kinds that have no button left but **Diff**. A message that still waits for a press stays beside it: a review waiting for its event buttons beside the re-check of an earlier review, a self-review beside the fix of its findings, a threads fix beside a findings fix. So a PR shows one message, except while two or more of its jobs wait for a press. Any job message with nothing left to press is replaced by the PR's next job message, a posted review's too, although a posted review still takes `post 4`, `text 4` and `fix` typed as a reply; once it is replaced, send those from the dashboard. A skill run's message that waits for **Approve** or **Drop** is never replaced by a reviewer message.

**The footer.** Under its text a live message shows two kinds of line, when it has them: the state line, `→` and the PR's turns that stand (or `the PR is no longer on the board`), then the log, oldest first, one line per press or answer: `—`, the host's local time and what was done. One PR from its ticket to its merge turn: a skill run on ACME-512 asks, a new message with **Approve** and **Drop**. **Approve** is tapped: the message is edited, `— 23:06 Approved — the session goes on.` under it and **Drop** alone left. The PR opens: the PR message replaces the question, the log kept. Review threads arrive: the threads message replaces the PR message, the log kept again:

```
[acme/app] Threads on your PR #412 "ACME-512: …"
head 1a2b3c4d5 · 2 drafted replies · fix: 1 file, +1 −0 — lint passed, not built or tested here

1. fixed · …
2. …

Reply to this message: "push" · "post replies 1 2" · "text 1" · "diff" · "again: …"
https://github.com/acme-org/acme-app/pull/412

— 23:06 Approved — the session goes on.
[Push + reply all] [Diff]
```

**Push + reply all** is tapped, and a minute later the board says the PR can be merged. Both are edits of the same message, which, with nothing left to press but **Diff**, has shrunk to its first two lines and the PR's link:

```
[acme/app] Threads on your PR #412 "ACME-512: …"
head 1a2b3c4d5 · 2 drafted replies · fix: 1 file, +1 −0 — lint passed, not built or tested here
https://github.com/acme-org/acme-app/pull/412

→ your turn — merge
— 23:06 Approved — the session goes on.
— 12:22 push and post → pushed 0f1e2d3c4 · replies 1 2 posted
[Diff]
```

Had the turn come an hour later, the same message would have moved to the bottom of the chat, with sound. The log keeps its last 5 entries (a press that still runs is never dropped), and a message that would pass Telegram's 4,096 characters leaves its oldest entries out of the text. A word of an entry can be a link: the hash of a push links the commit, each number of a replies post its reply, the event of a review post the review, the outcome of a dashboard command what landed.

**A press.** A post or a push on a job's live message, tapped or typed (`post 1 2 4 approve`, `post replies 1 3`, `push`, `push and post`), is one entry of its log: `— 12:22 push and post → ⏳` while it runs, then its result in place of the ⏳. No progress line (`Checking before posting: …`) is sent. A clean result is a few words: `pushed 0f1e2d3c4`, `replies 1 2 posted`, `APPROVE posted`. A result that says more but is one line of at most 200 characters (`Already approved #1712 at 26c4929c5. Nothing was done.`) goes into the entry whole. A result you need to read in full (several lines or longer: a partial post, a refusal with its reasons, an unverified post, a push whose text still says which replies to post) is still a reply to the message, as before, and the entry gets its word: `done`, `partly done`, `failed`, `not verified`, `refused` or `nothing to do`.

Every other answer about a job is an entry of its own when it is one line of at most 200 characters: a reply that cannot run (`— 12:22 Unknown number: 12. Nothing was done.`), `Queued a review of #1712 at 26c4929c5.`, `Editing 2: …`, the **No** of an echo, an internal error. It goes to the job's live message whichever of the job's messages you replied to (an edit's result, say). An answer of several lines (`text 2`, `diff`), an answer with buttons (the **Yes** / **No** echo) and anything the message cannot show whole (its edit failed, or the line would be cut or left out to stay within Telegram's 4,096 characters) are replies, as before. An answer the message could not show can appear twice: as that reply, and as a line of the log once the next edit of the message works. Once you tap **Yes** or **No**, the echo is deleted and what follows goes to the job's message. A command run from the dashboard is an entry too: `— 13:04 🖥 Dashboard: push — done` (see [Actions from the dashboard](#actions-from-the-dashboard)).

**Turns.** A PR's turns the reviewer makes no job for, such as `merge`, `resolve_conflicts`, `finish_draft`, `request_review`, `fix_checks` and replies in threads that Cleave does not fix, are the state line of the PR's message, all of those that stand joined: `→ your turn — merge · your turn — resolve_conflicts`. They go on the PR's skill-run message, or message of a job that still takes a command, touched last (sent, pressed or moved): a superseded or stale job's message never moves with buttons that no longer act. The PR's other messages lose their state line, so the turns show once. A new turn on a message touched in the last 10 minutes is a silent edit: you are looking at it. On an older message the turn moves it: the message is sent again at the bottom of the chat, with sound (quiet hours aside), and the old one is deleted; its buttons, its log and replies work on the new one. A turn that goes while others stand edits the state line in place, silently, and the last one gone removes it.

A PR without such a message gets its turn line instead ([Reviewer lines](#reviewer-lines)): one message for the PR, a line of text per turn that stands. A new turn sends a new line and deletes the old one, a turn that goes while others stand edits it, and it is deleted when its last turn goes. A job's message that arrives later replaces the line and shows the turns as its state line. A turn the PR's message could not show (it was deleted meanwhile, say) is sent as a line of its own, as before.

When a PR leaves the board, the reviewer reads its state on GitHub. A PR closed or merged there has its job messages get the state line `→ the PR is no longer on the board`, lose their buttons for good and shrink; its turn line is deleted. A PR that is still open (its review request removed for a while, say), or whose state could not be read, keeps its messages and their buttons (its job can come back) and only loses its turns: the turn line is deleted, the state line removed. A skill run's message about the PR keeps its text and buttons (its **Approve** and **Drop** still act on the run) and loses its turns' state line: no turn stands on a PR off the board. A PR back on the board loses that state line; its old messages' buttons do not come back.

**Shrinking.** A threads, findings or re-check message with nothing left to press but **Diff** (the fix pushed, every reply posted), and any job message whose job takes no command any more (superseded or stale), shrinks to its first two lines and the PR's link, with its footer. A job the poll finds superseded or stale does not shrink its message by itself: the message keeps its buttons until your next post or push on it, which is refused, and shrinks then. A posted review stays whole: it still takes `post 4`, `text 4` and `fix`, until the PR's next job message replaces it (above).

**Skill runs.** A run's messages are the live message of its ticket, then of its PR ([skill-flow.md](skill-flow.md#messages)): each replaces the run's previous one, an answer to a tap or a reply is a line of its log, and after **Approve** or a reply the message keeps **Drop** while the run can still be dropped. The PR message replaces the run's last message, and, when the reviewer chat is the run's chat, the reviewer's first message for the PR replaces the PR message, the log carried over. A PR message that leaves tracker writes or a ticket update to you is not live (below): it replaces nothing, and nothing replaces it.

**Never live.** These are ordinary messages, sent as before, and nothing replaces or edits them:

- the command answers (`/status`, the switch commands);
- a skill run's result note (`Cleave publishes it now …`), its `worktree left at` line and its `deferred until` line;
- a skill run's PR message that leaves tracker writes to you (`PR opened, tracker writes left to you`, also when a restart cut them): the reviewer's first message for the PR would otherwise delete the only notice of writes only you can make;
- a skill run's PR message when the run was published from the skill's stop (`PR opened, ticket update left to you`): it carries the ticket update you are to make;
- the reviewer's other lines: a failed or deferred job, a large PR, a missing process document, the login line, the changed Prepare section, an edit's or a draft's result;
- the lines of posts a restart interrupted ([After a restart](#after-a-restart)): nobody pressed anything, and they ask you to check the PR;
- an answer of several lines, of more than 200 characters, or that the message cannot show whole.

Messages sent before this version of Cleave are not live: a press on one is answered as before, all of it, with replies.

| Limit | What happens |
|---|---|
| 5 log entries | The oldest entry goes; a press that still runs stays until it ends |
| 10 minutes | A turn on a message touched within them is a silent edit; on an older one the message moves to the bottom |
| 48 hours | Telegram deletes no message older than that: a message replaced then reads `Moved: the newest message about this is below.`, without buttons. A turn line that is only removed, and a part dropped when a message shrinks, stay as they are |
| 30 days | A live message untouched for that long and without buttons is forgotten at the next start: it stays in the chat as it is, nothing replaces or edits it any more, and a press on it is answered as before. One with buttons is kept: they still act |

A press that a shutdown cuts ends with `interrupted: the daemon is shutting down`; one cut harder (the daemon killed) loses its ⏳ with the message's next edit. A live message you delete yourself is noticed at its next edit: until the next message about it, answers come as replies again. A poll line the live layer could not send (its store failed) is sent as before.

### Reviewer lines

For each repo with reviews enabled (see the [Reviews view](dashboard.md#reviews-view)), the reviewer sends one-line messages (a turn line holds one line per turn that stands) to `reviewer.telegram_chat_id` in `global.yaml`, or, when that is empty, to the operator chat (`telegram.default_chat_id` in `global.yaml`, else the first project's). They are sent while reviews are paused too.

| Line | When |
|---|---|
| `[acme/app] #1720: your turn — merge · https://github.com/acme-org/acme-app/pull/1720` | A new turn of yours that is not a review or a re-check (those queue jobs instead), on a PR with no live reviewer or skill-run message: one message for the PR, a line of text per turn that stands. A new turn replaces it, a turn that goes while others stand edits it, the last one gone deletes it. On a PR with such a message the turns are its state line instead (see [Live messages](#live-messages)) |
| `[acme/app] #1718: replies in 3 thread(s) — handle them locally · <PR url>` | New replies to you in review threads; a turn line as above |
| `[acme/app] #1730 is large (57 files) — no automatic review · <PR url>` | Once per head, after the quiet window, for a PR to review with at least `reviewer.max_files_auto` changed files. **Review now** on the dashboard still queues a review |
| `[acme/app] readiness command failed: <reason>. Keeping the last board; next try in 10 min.` | The first failed poll of a streak, when the repo's readiness command is what failed. The later failures of the streak send nothing, whatever fails, until a poll succeeds. It replaces the repo's previous poll-failed or readiness-failed line |
| `[acme/app] poll failed: <reason>. Keeping the last board; next try in 10 min.` | The first failed poll of a streak, when the review clone, a GitHub read or anything else is what failed. The later failures of the streak send nothing, a readiness failure included. It replaces the repo's previous poll-failed or readiness-failed line |
| `[acme/app] reviews are off: docs/review/code-review-process.md is not on develop.` | Once, when the base branch has no process document (again if it goes missing after coming back) |
| `[acme/app] #1712: review failed — <reason>` (or `recheck failed`) | A review or re-check job failed: Prepare could not get the PR ready (the process document or its `reviewer.process.prepare_section` missing, the PR's base is not `reviewer.base_branch`, a prepare step, git, a GitHub read or the readiness command failed), the session failed or ran past `reviewer.jobs.<kind>.timeout_seconds`, it wrote no report (no replies plan for a re-check) or one Cleave cannot read, or it changed its job clone's git config (`the session changed its job clone's git config`: the job clone is removed with the job, so nothing of it is used again). A failed job is queued again on the next poll; after two failures at the same head it is not (**Review now** still queues a review) |
| `[acme/app] #1712: review deferred — usage limit reached; next try at 14:00 UTC` | The session hit the Claude usage limit. The job runs again at the limit's reset time (an hour later when the CLI gives none), and no other job starts before then. Sent once per streak: again only after a session has ended some other way. A job's third deferral (usage limit or login) fails it instead: `review failed — deferred 3 times (usage limit or login)` |
| `[reviewer] claude is not logged in on the host. Log in from a GUI Terminal (run claude, then /login); reviews wait until then.` | A session failed because the `claude` CLI says it is not logged in (its error starts with `Not logged in` or `Failed to authenticate`). The job is deferred 15 minutes and credential health re-checks the claude login (see the [credential strip](dashboard.md#credential-strip)); no job starts while that check fails, nor within 15 minutes of the last login failure. Sent once per streak: again only after a session has ended some other way |
| `[acme/app] The "Prepare" section of docs/review/code-review-process.md changed on the base branch: check that Cleave's Prepare still matches it.` | A job found the process document's preparation section (`reviewer.process.prepare_section`, default `Prepare`) changed since the repo's previous job. Cleave does that section's work itself, so check that it still matches. Sent whatever the job's outcome; the repo's first job records the section without a line |

A job whose PR got a new head or was closed while it was being prepared ends `superseded` or `cancelled` without a line; with the forge token failing, it goes back to the queue. With GitHub unavailable (a 5xx, a timeout or no connection) it is queued again after 1, 5, 15 and then 60 minutes, other jobs running meanwhile; the sixth time in a row fails it (`review failed — GitHub unavailable (6 attempts)`). A re-check waits while a review of the same PR is queued, deferred or running, and until a poll has recorded your login (`waiting for the first poll`). A job interrupted by a daemon restart is marked failed (`interrupted (daemon restarted)`) without a line.

The first poll of a repo records the turns that already exist without sending a line for them. Once credential health has flagged the forge token as failing, the reviewer sends no line for it: credential health sends its own (see the [credential strip](dashboard.md#credential-strip)). Until then (say, at daemon start with a rejected token), the first poll can fail and send one `poll failed: git clone failed …` line (`git fetch failed …` once the review clone exists). A line that could not be sent is not sent again, except the large-PR and missing-document lines, which are retried on the next poll (with no Telegram bot or chat configured, on the first start that has both).

### Review and re-check messages

Reviews and re-checks run unattended, up to `reviewer.max_parallel_jobs` (default 6) at once and one per PR: Cleave prepares each PR in a job clone of its own, made from its [review clone](dashboard.md#review-clone), runs the repo's review process in an isolated Claude Code session on the host's claude.ai login, and sends the result to the same chat as the [reviewer lines](#reviewer-lines). Nothing is posted to GitHub until you reply to the message (see [replying to reviewer messages](#replying-to-reviewer-messages)) or tap one of its buttons.

A review sends the review message:

```
[acme/app] Review of PR #1712 "ACME-1234 Fix cart sync" · ACME-1234
head 26c4929c5 · 14 files · 9 candidates → 3 confirmed · 2 questions · 1 pre-existing · 3 dropped
Suggested: REQUEST_CHANGES — crash on an empty server response

🔴 1. CartRepository.kt:88 — NPE when the server returns an empty list
🟠 2. SyncWorker.kt:41 — retry without backoff (network retry rule)
🟡 3. CartMapper.kt:17 — date parsed in the local zone instead of UTC
❓ 4. CartViewModel.kt:60 — refresh called twice on rotation?
❓ 5. strings.xml:212 — key not translated?
🟣 6. LegacySync.kt:300 — old cursor leak (not from this PR)
Dropped: 7 — unreachable; 8 — duplicate; 9 — pre-dates the PR

Reply to this message: "post 1 2 4 approve" · "text 2" · "edit 2: …" · "review again"
https://github.com/acme-org/acme-app/pull/1712
```

- **Header** — the repo, the PR, its title and, when the title holds one, the ticket key
- **Counts** — the head reviewed (its first 9 characters), the PR's changed files, then the report's counts: candidates (the number the report's `**Candidates:**` line starts with, else findings plus dropped), confirmed findings, questions, pre-existing issues and dropped candidates
- **Suggested** — the report's suggested event (`COMMENT`, `APPROVE` or `REQUEST_CHANGES`) and why
- **One line per finding**, numbered as in the report: 🔴 🟠 🟡 a confirmed finding (by the report's severity section), ❓ a question, 🟣 a pre-existing issue; then the file name and line, and the session's one-line summary of it (the finding's title when it wrote none)
- **Dropped** — the candidates the review dropped, each with why; `No findings.` when the report has neither findings nor dropped candidates
- **Reply hint** and the PR's URL
- **Buttons** on its last part, one per event, the suggested one first: **Comment**, **Approve**, **Request changes** (in Ukrainian **Коментувати**, **Схвалити**, **Запросити зміни**). A tap posts every confirmed finding and question with that event at once, as the reply `post` with the event and their numbers would (the same checks first; its result is a line of the message's log when the message is [live](#live-messages), else its progress line and result answer the message); a pre-existing issue, and a dropped candidate drafted as a question, is posted only by number. A typed `post all confirmed` still posts the confirmed findings alone; `post all confirmed and questions` posts what a tap does. A review of your own PR offers **Comment** only: GitHub refuses approving or requesting changes on one's own PR. Without a confirmed finding or a question there is no **Comment** (a Summary alone is posted only with an approval or a request for changes), so a self-review with none has no buttons. Once a review of the job is posted, here or on the dashboard, its buttons go; on a review that was superseded or went stale since, the first tap answers why and takes them away

A re-check sends the re-check message: the header, the head and the number of drafted replies, then one line per drafted reply, with its number and the session's verdict line (fixed, not fixed, convinced or not convinced · path:line · gist), else the reply's first line; `No replies drafted.` when there is none.

```
[acme/app] Re-check of PR #1712 "ACME-1234 Fix cart sync"
head 26c4929c5 · 2 drafted replies

1. fixed · CartRepository.kt:88 · null check added
3. Agreed, renamed.

Reply to this message: "post replies 1 3" · "text 1"
https://github.com/acme-org/acme-app/pull/1712
```

Reply to the message to act on it: see [replying to reviewer messages](#replying-to-reviewer-messages). A later review of a head that already has posts says so under the Suggested line: `Already posted at this head: 3 comments and the Summary`. Each text taken from the report, the replies plan or the PR's title is cut at 200 characters; the full report is on the dashboard's [PR detail view](dashboard.md#pr-detail-view), and `text 2` sends a finding's full text.

The message is sent once the job is done: the session wrote a report (a replies plan for a re-check) that Cleave could read, and the PR still has that head (Cleave asks GitHub once, then checks the board) and your turn — a **Review now** review needs no review turn. Otherwise the job ends `superseded` (a new head, or a newer job), `stale` (the PR is closed or gone, or the turn is gone) or `skipped` (you skipped that head while the review ran) and nothing is sent.

A long message comes in parts: it is split at line ends into messages of at most 3,900 characters (an emoji such as 🔴 counts as two), sent in order, at most 10 of them: a longer message is cut, its last part ending with `… <k> more lines — the full report is on the dashboard`. A message that could not be delivered is tried again from its first part not delivered yet (a part already out is never sent again), after waits of 1, 5, 15 and then 60 minutes between attempts; a retry that is due goes out before the next job, and Cleave looks for one every 30 seconds while no job runs. Each retry first checks the job against the board, so a message that is no longer current is not sent. The fifth failed attempt is the last: the job's notes on the dashboard say the message was not delivered. With no Telegram bot or chat configured, it waits for the first start that has both.

### Replying to reviewer messages

Every message the reviewer sends — its lines, the review and re-check messages, and its answers — is a reply anchor. Reply to one (Telegram's **Reply**, not a new message) and Cleave acts on the reply, or answers why it does nothing. When the job's message is [live](#live-messages), a post or a push is a line of its log, and so is an answer of one line of at most 200 characters. Every other answer is a reply to the message you replied to and is anchored like it, so you can reply to an answer too; a long one (a posting result with many replies, say) comes in up to 3 parts, each anchored the same way. A reply to a reviewer message never reaches the intent parser (there, the review message's own hint `post 1 2 4 approve` would read as an approval). Replies are read in [allowlisted](#allowlist) chats only. When `reviewer.db` cannot be read, a reply that matches no skill run's message is answered `Reply not handled: the reviewer's store could not be read; nothing was done.` Cleave records each message as an anchor right after it is sent, trying 3 times 0.2 seconds apart. When that still fails, the message is out but a reply to it is not recognised: the daemon log has an error, and the job's notes on the dashboard say `message <id> is not registered; replies to it are not recognised`.

While a repo is in reviewer mode, a reviewer command sent as a new message rather than a reply (or as a reply to a message that is not the reviewer's), in any [allowlisted](#allowlist) chat, runs nothing and never reaches the intent parser either: one that names numbers (`post 1 2 4 approve`, `text 2`, `edit 2: …`), says `all confirmed`, or is any other command of the table below (`post replies 1 3`, `draft 7`, `review again`, `skip`) is answered `Reply to the reviewer's message to act on it; nothing was done.` A bare event without numbers (`approve`, `апрув`, `request changes`) and every other message go to the intent parser. With no repo in reviewer mode, every message goes there.

A reply runs at once only when every word in it is in the table below. Case does not matter, commas separate words, `#2` is `2`, and one final `.` or `!` is dropped. Between the words of a post you may write `comments`, `comment`, `questions`, `question` (accepted synonyms: `коментарии`, `комментарии`, `коменты`, `комменты`, `коментарі`, `коменти`, `вопросы`, `вопрос`, `питання`) and `and`, `also`, `+`, `&` (`и`, `і`, `й`, `та`). Any other reply goes to the [model fallback](#replies-the-grammar-does-not-know), which never runs anything without your **Yes**.

| Reply | Accepted synonyms | Does |
|---|---|---|
| `post 1 2 4` | `пости`, `постни`, `запости`, `публикуй`, `опубликуй`, `публікуй`, `опублікуй` | Posts exactly those numbers in a `COMMENT` review, the report's Summary as its body |
| `post 1 2 4 approve` | `апрув`, `аппрув`, `ставь апрув`, `поставь апрув`, `став апрув`, `постав апрув`, `ставь approve` | The same with the `APPROVE` event |
| `post 1 2 4 request changes` | `request-changes`, `реквест ченджес`, `реквест ченджиз` | The same with the `REQUEST_CHANGES` event |
| `post all confirmed` | `все подтверждённые`, `всі підтверджені`, `усі підтверджені` | Adds every confirmed finding (🔴 🟠 🟡) not posted at this head yet to the numbers; with `questions` (`вопросы`, `питання`) and no number, the questions ❓ too, as a review button does |
| `post … no summary` | `without summary`, `без summary`, `без саммари`, `без самари` | Leaves the Summary out of the review body |
| `post … anyway` | `всё равно`, `все одно`, `однаково` | Posts although you submitted a review yourself since the review started, or after an approve of Cleave's that may have landed (see [posting a review](#posting-a-review)) |
| `approve`, `request changes` | as above | That event with the Summary as the body and no inline comment. `approve no summary` approves without a body; `request changes no summary` is refused |
| `text 2` (`text 2 3`) | `текст` | Sends each finding's full text: its place, title and body. On a re-check message, each drafted reply in full: where it goes (`#1 · reply in thread <id>, then resolve it`, `left unresolved`, or `#3 · answer to review <id>`), then its text, so you see what you post rather than the session's one-line gist |
| `edit 2: <what to change>` | `измени`, `исправь`, `поменяй`, `зміни`, `виправ` | An [edit job](#edit-and-draft-jobs): rewrites finding 2's text as you ask. Nothing is posted |
| `draft 7` | `черновик`, `чернетка` | A [draft job](#edit-and-draft-jobs): writes dropped candidate 7 as a question you can post. Nothing is posted |
| `post replies 1 3` (re-check message) | `reply`, `answers`, `ответы`, `ответ`, `відповіді`, `відповідь` for `replies` | Posts those drafted replies (see [posting re-check replies](#posting-re-check-replies)) |
| `post all` (re-check or threads message) | `post replies`, `post replies all`, `post all replies`; `опублікуй всі`, `опубликуй все`, `пости ответы` | Posts every drafted reply not posted at this head yet, as `post replies` with their numbers |
| `review again` | `re-review`, `rereview`, `ревью заново`, `заново ревью`, `ревью ще раз`, `рев'ю заново` | Queues a review of the PR's current head, as **Review now** does: `Queued a review of #1712 at 26c4929c5.` |
| `skip` | `пропусти`, `пропусть` | Skips the PR's current head, as **Skip** does: `Skipped #1712 at 26c4929c5: no automatic review of this head.` |
| `push` (threads or findings message of your own PR) | `commit and push`, `пуш`, `пушь`, `запушь`, `запуш`, `закоммить и запушь` | Commits the job's fix on the PR head the job ran on and pushes it to the PR branch, never forced and only while the branch is still at that head: `Pushed 9c2e41d07 to #1712: <commit url>`. Refused when the head moved, the branch is in a fork or is the base branch, the fix touches `reviewer.process.address_protected` files (`The fix touches protected files (…): Cleave pushes it only on "push anyway". Nothing was done.`), the fix [failed lint](#linting-a-fix) (`The fix failed lint: Cleave pushes it only on "push anyway". Nothing was done.`), or it was pushed already |
| `push anyway` (threads or findings message) | `пуш все одно`, `запушь все равно` (any push word with `anyway`, `все одно`, `все равно`, `однаково`) | The same push, of a fix that touches protected files or failed lint too |
| `push and post` (threads message) | `push + post`, `push and post all`, `запушь и опубликуй все`; add `anyway` for a fix with protected files or a failed lint | Pushes, then, once GitHub shows the pushed commit as the head, posts every drafted reply not posted at the new head. A push that is refused or not seen on GitHub posts nothing |
| `diff` (threads or findings message) | `patch`, `дифф`, `диф`, `патч` | Sends the fix's patch, in up to 3 parts (cut with a note; the dashboard has all of it) |
| `again` / `again: <instruction>` (threads or findings message) | `redo`, `заново`, `переделай`, `наново` | A new run on the PR's current head, your instruction passed to the session as your own words; the old job is superseded. Works on a failed run's line too. On a findings message it fixes the findings of the PR's self-review at its current head |
| `fix` (review message of a self-review of your own PR) | `fix findings`, `пофикси`, `почини`, `фикс`, `пофікси`, `полагодь` | Claude fixes the self-review's confirmed findings (see [fixing the findings of a self-review](#fixing-the-findings-of-a-self-review)): `Fixing the findings of #1712 at 8f01a2b3c: the result comes here; nothing is pushed until you reply "push".` Only the whole reply: `fix 2` goes to the model fallback, which never runs it |

Numbers need the post word: `approve 1 2`, or `post` with no number and no event, goes to the model fallback. An event alone takes only the joining words: `approve comments` goes to the fallback too, because a bare approve is never guessed. All of this works while reviews are paused; a review queued by `review again` starts once reviews run.

A reply that cannot run is answered (on a job's live message, as a line of its log), and nothing from it runs:

| Answer | When |
|---|---|
| `Unknown number: 12. Nothing was done.` | A number that is not in the report (nor among the drafted replies of a re-check) |
| `#7 was dropped: reply "draft 7" first. Nothing was done.` | `post`, `text` or `edit` of a dropped candidate that is not drafted |
| `#1 is already posted at this head. Nothing was done.` | A number that landed at this head (see [never twice](#never-twice)) |
| `Nothing to post: name numbers or keep the Summary. Nothing was done.` | `request changes no summary`, or `post all confirmed` with no confirmed finding |
| `Nothing left to post: every confirmed finding is already posted at this head. Nothing was done.` | `post all confirmed` (with no other number) once every confirmed finding landed at this head |
| `Nothing left to post: every confirmed finding and question is already posted at this head. Nothing was done.` | A review button (**Comment**, **Approve**, **Request changes**, or the dashboard's post) once every confirmed finding and question landed at this head |
| `Nothing left to post: every drafted reply is already posted at this head. Nothing was done.` | `post all` (or the `push and post` that follows a push) when no drafted reply is left to post |
| `#1 reports a fix that is not pushed: reply "push" first. Nothing was done.` (`"push anyway"` for a fix with protected files or a failed lint) | `post replies` names a reply that reports the fix before the fix is pushed |
| `Outdated: there is a review of a newer head. Nothing was done.` (or `there is a newer review`, or `this report no longer matches the PR (<reason>)`) | The job was superseded by a newer review or is stale (`PR gone`: it left the board, merged or closed, or without `--all` no longer yours; `turn gone`: your turn left a PR still on it): nothing runs from its messages, `review again` and `skip` included. Use the newer review's message, or **Review now** |
| `This job ended failed: only "review again" and "skip" work here. Nothing was done.` | A command about the report on a job that is not done or posted (failed, deferred, …) |
| `#7 is not a dropped number. Nothing was done.` | `draft` of a number that is not a dropped candidate |
| `#7 is drafted already: reply "text 7". Nothing was done.` | `draft` of a candidate drafted before |
| `A review of #1712 at this head is already queued.` | `review again` while a review of the current head is queued, running or deferred |
| `#1712 is not on the board any more; nothing was done.` | `review again` or `skip` after the PR left the board |
| `This is a re-check message: reply "post replies 1 3". Nothing was done.` | `post`, `edit` or `draft` on a re-check message (and the reverse for `post replies` on a review message) |
| `"push" works on a fix message of your own PR (threads or self-review findings). Nothing was done.` | `push`, `diff` or `again` on a review or re-check message |
| `"fix" works on the message of a self-review of your own PR. Nothing was done.` | `fix` on any message but a review's |
| `The forge token is failing (see the dashboard): nothing posted.` | A post while credential health flags the repo's forge token |
| `This reply is from 14:05 UTC; send it again to act on it. Nothing was done.` | The reply is older than 15 minutes (`20 Nov 14:05 UTC` past a day): say, sent while the daemon was down. Telegram delivers it at the next start, where it runs nothing |
| `Reviewer mode is off on this daemon: nothing was done.` | No repo is reviewed by this daemon (no repo with `reviewer.enabled` and a forge token, or a dry run) |
| `This repo is no longer reviewed; nothing was done.` | The message's repo has reviews turned off now |
| `Not understood; nothing was done. Reply like "post 1 2 4 approve", "text 2", "edit 2: …", "draft 7" or "review again".` | Neither the grammar nor the model fallback understood it (`"post replies 1 3", "text 1" or "review again"` on a re-check) |
| `Internal error (<class>); nothing was done.` | Something failed in Cleave outside a post; details are in the daemon log (a post that stops on an error answers `Posting stopped on an internal error (<class>); …` before its confirm run, or `Posting on #1712 ran, but stopped on an internal error (<class>): …` after it, see [posting a review](#posting-a-review)) |

#### Replies the grammar does not know

A reply to a review or re-check message whose job is done or posted, made of other words (`post everything but 3`, a typo, a question), goes to a one-turn `claude -p` on the host's claude.ai login with no tools and no MCP server (`reviewer.jobs.command` in `global.yaml`, default `sonnet`, 60 seconds). It sees only your reply and the message's numbers with their kinds: never a title, a finding's text or the PR's. Its command is checked like a grammar reply, then echoed with two buttons:

```
Understood: post 1 2 4 + APPROVE at 26c4929c5. Correct?      [Yes] [No]
```

Nothing runs until you tap **Yes**, which runs the echoed command against the job as it is then, checked again. **No** answers `Cancelled: nothing was done.` When the job's message is [live](#live-messages), your tap deletes the echo, and the answer, or the command's line, goes to the job's message. A tap counts once (`Already handled.` after that), only in the chat of the echo, and only within 15 minutes of it (`Expired: reply again; nothing was done.`). With the claude login failing, the fallback does not run: `claude is not logged in on the host: only exact replies work now; nothing was done.`

#### Posting a review

`post …` answers `Checking before posting: post 1 2 4 + APPROVE at 26c4929c5.` (on a [live](#live-messages) job message, the line `— 12:22 post 1 2 4 + APPROVE at 26c4929c5 → ⏳` of its log instead), then posts through the repo's own poster tool (`reviewer.poster.review_command`, run from the [review clone](dashboard.md#review-clone) with the forge token), never through the model. Posts run one at a time, across all repos. Cleave checks, in this order, and the first check that fails stops the post before anything is posted:

1. **The job as it is now** — still done or posted; your GitHub login known from a poll (`Waiting for the first poll: nothing posted.`); the numbers checked again, since an identical post may have landed after your reply was checked.
2. **GitHub's head** — the PR is open (`PR #1712 is closed: nothing posted.`) and still at the reviewed head (`Head moved (26c4929c5 → 8f01a2b3c): nothing posted. Reply "review again" for a review of the new head.`). Every GitHub read before the confirm run (or the approve) that fails stops the post: `GitHub could not be read for #1712 (<error>): nothing posted.`
3. **Your reviews on GitHub** — a second approve at the same head is refused, with `anyway` too: `Already approved #1712 at 26c4929c5. Nothing was done.` (a review of yours that approved that head, Cleave's own included, or an approve Cleave recorded there). An approve where an approving post of Cleave's ended unknown at this head (unverified, or interrupted by a restart) needs `anyway`: `An approve of #1712 at 26c4929c5 may have landed: check the PR, then add "anyway" to your reply to approve again. Nothing was done.` A review you submitted yourself after the review job started needs `anyway` too: `You already submitted a review on this PR after the report (<time>): nothing posted. Add "anyway" to your reply to post regardless.`
4. **The named findings' text** — the [body check](#the-body-check).
5. **The ticked copy** — `approve no summary` uses no tool: right before the approve, GitHub's head is checked again, your reviews are read again for step 3's approve rule (not for a review of your own since the job started, already checked), and the job must still be done or posted; then one approve call goes to GitHub, never retried, then step 9. Otherwise the job's copy of the report is ticked on exactly the numbers you named (with `no summary`, without its Summary). Cleave keeps its own copy of the report in the job's directory; the review session cannot change it.
6. **The dry run** — the tool with `reviewer.poster.dry_run_flag` (default `--dry-run`), from the review clone (while a job's Prepare or another post holds the clone, Cleave waits for it up to 10 minutes, then refuses: `the review clone is in use; try again in a minute`). It must exit 0, print nothing Cleave does not understand, and plan exactly what you named: it lists your numbers, at the job's head, with your event; each inline comment is one of your numbers; each of your numbers is inline, in the review body, or skipped by the tool's ledger as already posted; no number you did not name is in a comment or the body; its `Summary:` line agrees with the payloads (the report's Summary is in a review body exactly when it says `yes`); and each comment and the review body (the Summary too) pass the body check. Else: `Not posted on #1712: <why>.` (a dry run that runs out of time: `the dry run failed: timed out after <n> s`). A dry run that plans nothing answers `Nothing left to post on #1712 at 26c4929c5: what you named is already posted.` (after a bare `approve`, it adds `Reply "approve no summary" to approve without a body.`).
7. **Right before the confirm run** — GitHub's head again, your reviews again (the approve rule of step 3), the job still done or posted, and the named findings unchanged: an edit that landed during the dry run answers `The report changed while posting (an edit landed): look at it again and reply. Nothing was done.`
8. **The confirm run** — the dry run's command with `reviewer.poster.confirm_flag` (default `--yes`) in place of the dry-run flag, nothing else changed.
9. **The post-condition, on GitHub only** — read up to 3 times, 2 seconds apart: exactly the planned number of new reviews by you since right before the confirm run, each with your event at the head, the planned number of comments, and the planned body in the first. GitHub is the truth whatever the tool's exit or output says: a confirm run that failed, timed out or printed something Cleave does not understand is checked the same way, and only what GitHub shows is recorded as landed.

The result:

| Answer | Means |
|---|---|
| `Posted on #1712 at 26c4929c5 — APPROVE, 1 review: <url>`, then `inline: 1 2 · moved anchor: 2 · in the review body: 5` (`already posted, skipped: …` for numbers the tool's ledger skipped; `Summary only` with no number) | GitHub shows all of it as planned. A tool that exited non-zero adds `The tool exited 1, but GitHub shows everything posted.`, one whose output Cleave did not understand `The tool's output was not understood (<error>), but GitHub shows everything posted.` |
| `Approved #1712 at 26c4929c5 without a body: <url>` | `approve no summary` landed |
| `Partly posted on #1712 at 26c4929c5: batch 1 of 2 landed (<url>); landed 1 2; not landed 4 — <why>.`, then `Reply "post 4" to post the rest.` | The tool posts in batches and only some are on GitHub. The last line is the exact command for the rest, with your flags, but without `approve` when batch 1 approved already: the rest goes as a `COMMENT` review, since a second approve is refused; and with `no summary` when batch 1 carried the Summary, which landed with it. What landed is refused as already posted. When the tool reports a batch that GitHub does not show, the line says so: check the PR on GitHub |
| `Not posted on #1712: <why>.` | GitHub shows nothing new, and the tool failed without reporting a batch posted, with output Cleave understood (or GitHub refused the approve) |
| `Posting on #1712 ran, but GitHub does not show it as planned (<why>). Check the PR on GitHub before posting again: <url>` | Unverified: the tool reports a post, says something Cleave does not understand (`the tool's output was not understood (<error>)` in `<why>`), or GitHub shows something else new, and GitHub does not show it as planned. It may have landed, so it is never called "Not posted". If it landed, its review is not known as Cleave's, so the next post at that head needs `anyway` |
| `Posting on #1712 ran, but GitHub could not be read to check it (<error>). Check the PR before posting again: <url>` | Unverified: GitHub could not be read after the confirm run |
| `Posting on #1712 ran, but stopped on an internal error (<class>): it may have landed. Check the PR before posting again.` | Unverified: Cleave itself failed once the confirm run (or the approve) had run (details in the daemon log). An approve at that head then needs `anyway` |
| `Posting stopped on an internal error (<class>); check the PR before posting again.` | Cleave itself failed before the confirm run (details in the daemon log): nothing was posted |

On a [live](#live-messages) job message the result goes into the post's line of its log. A post GitHub shows in full whose answer says nothing more is `APPROVE posted` (`COMMENT posted`, `REQUEST_CHANGES posted`), the event linking the review; `approve no summary` too. A result of one line of at most 200 characters goes in whole. Any other (a post with a moved anchor, a finding in the review body, a number skipped or two reviews, a tool that exited non-zero, a partial or unverified post) is a reply as in the table, and the line gets its word: `done`, `partly done`, `failed` or `not verified`.

A post that landed, in full or in part, sets the job `posted`; you can still post the numbers that did not land from the same message. A job superseded since the post started keeps that state, and so does one stale for another reason than its turn going. A poll that sees your turn gone while a post runs (the post itself takes it away) leaves the job to the post.

#### Never twice

Cleave records in `reviewer.db` what landed at each head (each finding and whether the Summary went with it) and refuses those numbers, once when your reply is checked and again under the posting lock: the same reply delivered twice, or sent again, runs the tool once and then answers `#1 is already posted at this head. Nothing was done.` The tool's own ledger (`{ledger}`, `<reviewer data dir>/ledgers/<project>/<repo>/PR_<n>/posted_<head9>.json`) is passed on every review post as a second guard. The Summary has its own: a dry run that carries the Summary at a head where a post of Cleave's landed it is refused before the confirm run, `The Summary already landed at #1712 at 26c4929c5: add "no summary". Nothing was done.` An event-only post (`request changes`, `approve`: no number) has nothing else to post then, so it answers `Nothing left to post on #1712 at 26c4929c5: what you named is already posted.` instead (after `approve`, with the `approve no summary` hint). A later review of the same head (**Review now** or `review again` after a post) shows `Already posted at this head: <n> comments` (`and the Summary`) under its Suggested line.

#### Posting re-check replies

`post replies 1 3` on a re-check message runs the replies tool (`reviewer.poster.replies_command`) by the same rules, one post at a time and while reviews are paused too:

1. **The job as it is now** — done or posted; your login; the numbers checked again.
2. **GitHub's head** — the PR open and at the re-check's head.
3. **The plan** — checked against Prepare's snapshot of the PR's threads, taken before the session (which cannot change it): each named reply must still answer an unresolved thread where it is your turn, or a review body not answered yet (`#3 cannot be posted: <why>. Nothing was done.`). Then each reply's text: the [body check](#the-body-check) (`#1: its text <problem>: nothing posted. A re-check reply cannot be edited here: answer that thread on GitHub yourself.`).
4. **A plan file** of exactly the named replies.
5. **The dry run** — each step must be the planned one (a reply, and a resolve when the plan resolves the thread, for a thread; a comment for a review body), with its planned text, aimed at its thread or review, passing the body check.
6. **Right before the confirm run** — GitHub's head again; the threads command's snapshot (when it fails, nothing is posted); each step still possible on GitHub. A reply the dry run leaves out counts as already posted only when GitHub shows it. When the tool plans nothing, the answer is `Nothing left to post on #1712 at 26c4929c5: what you named is already posted.`, or, when GitHub does not show it all, `Nothing posted on #1712: the replies tool has nothing to post, but GitHub does not show everything posted (<why>). Check the PR on GitHub: <url>`.
7. **The confirm run**, then **the post-condition** with the threads command, read up to 3 times: each reply new in its thread, by you, with its text; each resolved thread no longer listed as unresolved; each review-body answer answered. It runs whatever the tool's exit or output, after a timeout too, and records as landed only what the threads command shows; with the tool's report unknown, the answer is unverified and says to check the PR.

The result is `Posted replies on #1712:` with one line per reply (`1: replied <url>`, `3: answered <url>`, `2: already posted`); `Partly posted replies on #1712 — <why>.` with what landed, what only you can finish on GitHub, and `Reply "post replies 3" to post the rest.`; `Not posted on #1712: <why>.`; or one of the unverified answers above.

On a [live](#live-messages) message the result goes into the post's line of its log: a post GitHub shows in full is `replies 1 3 posted`, each number linking its reply, and any other result of one line of at most 200 characters goes in whole. A post whose answer says more (replies left out because GitHub resolved their threads after they were drafted, a tool that exited non-zero) and every longer result are replies as above, and the line gets its word.

#### The body check

Text Cleave posts — each named finding before the dry run, then every comment and the review body (the Summary too) after it, and each re-check reply — is refused when it:

- has an image (`has an image`);
- links anywhere but the repo owner's `https://github.com/<owner>/` and the project's tracker (the Jira URL's host, or `https://trello.com/`): relative links, `#anchors`, other schemes and links that leave those prefixes with `..` included (`links to <url>`);
- holds an e-mail address, bare (`user@host.tld`) or after `mailto:` or `xmpp:`: GitHub links each (`links to <address>`);
- refers to another owner's repo (`owner/repo#12`, `owner/repo@<sha>`);
- mentions someone (`mentions @name`).

The answer is `#2: its text <problem>: nothing posted. Fix it with "edit 2: …".` Code is skipped only where GitHub surely shows it as code: a fenced block that opens at column 0 (not a math block) and inline code spans; and when the text holds a `<` that may open an HTML tag anywhere outside those blocks, no code is skipped at all. The check fails closed, so it has known false refusals: a Kotlin or Java finding that mentions generics (`List<String>`) and has an annotation (`@Composable`) in its code block, indented code with an `@`, relative links into the repo, footnotes, an SSH remote (`git@github.com:…`) outside code. Fix each with `edit N: …`, asking to drop the link, the address, the annotation or the `<…>`.

#### Edit and draft jobs

`edit 2: …` answers `Editing 2: the new text comes in a few minutes; nothing is posted.` and `draft 7` answers `Drafting 7: the comment comes in a few minutes; nothing is posted.` Each runs a small Claude Code session on the host's claude.ai login (`reviewer.jobs.edit` and `reviewer.jobs.draft`, default `sonnet`, 5 minutes) that can only read the review job's copy, with no tool but Read, Grep and Glob; Cleave, not the model, writes the answer into its copy of the report and reads the report again. They run one at a time, next to the review jobs, while reviews are paused too, and wait until the review message is delivered. The result comes as a new message that belongs to the review: a reply to it works as a reply to the review message. An edit's:

```
[acme/app] #1712: new text (nothing posted)

#2 · app/src/main/SyncWorker.kt:41 (moves to 43)
**Retry without backoff**

<the new text>

Reply "post 2" to post it, or "edit 2: …" again.
```

A draft becomes finding 7 under Questions, keeping its number (the Dropped line stays): `[acme/app] #1712: drafted as a question (nothing posted)`, its text, then `Reply "post 7" to post it.` On the dashboard, the findings and the raw report show the report as edited. A job that fails answers `[acme/app] #1712: edit of 2 failed — <reason>` (`draft of 7`), for instance `usage limit reached`, `claude login failing`, `the review is outdated`, `draft unreadable` or `interrupted (daemon restarted)`; ask again. With the claude login failing, nothing starts: `claude is not logged in on the host: nothing was started.`

#### Fixing the findings of a self-review

A review of your own PR (**Self-review** or **Review now** on it, see the [Reviews board](dashboard.md#board)) in a repo with `reviewer.process.address_doc` ends its reply hint with `· "fix"` when its report has a confirmed finding (🔴 🟠 🟡). Reply `fix` to that message, or use **Fix findings…** in the PR's panel: Claude (`reviewer.jobs.findings`, default `opus` at `xhigh`, 90 minutes) follows the address document for each confirmed finding of the self-review at the PR's head, the way it answers a reviewer's thread: it weighs the finding, fixes it in the PR's worktree when it holds and says why when it does not. ❓ questions and 🟣 pre-existing issues are not given to it. Nothing is built or tested on the host (the repo's lint aside, see [linting a fix](#linting-a-fix)), and nothing is pushed until you reply `push`.

`fix` is refused, and nothing is queued, when:

| Answer | When |
|---|---|
| `Cannot fix the findings of #1712: <why>. Nothing was done.` | `no address_doc`, `not your PR`, `no finished self-review at this head` (the newest review at the PR's head is not done or posted) or `no confirmed findings` |
| `This is not the newest self-review of #1712 at its head. Nothing was done.` | A newer review of the same head exists: reply to its message |
| `A run on #1712 is already queued.` | A fix of the PR (of its threads or of its findings) is queued, running or deferred: one fix of a PR at a time. Fix now and `again` on a threads message refuse a findings fix the same way |
| `A push or a post of a fix of #1712 is under way; try again when it ends. Nothing was done.` | A `push` (or a post of replies) of a fix of the PR is under way |
| `#1712 is not on the board any more; nothing was done.` | The PR left the board |
| `claude is not logged in on the host: nothing was started.` | The claude login is failing |

The result is the findings message, numbered as in the self-review's message:

```
[acme/app] Self-review findings on your PR #108 "Fix cart sync"
head 8f01a2b3c · 4 findings · fix: 3 files, +24 −7 — lint passed, not built or tested here

2. FIXED · CartRepo.kt:88 · null list from the server now handled
3. WON'T FIX · CartView.kt:40 · the reload is intended
5. FOLLOW-UP · Sync.kt:12 · retry policy belongs to ACME-120
7. FIXED · CartRepo.kt:120 · renamed for clarity

Reply to this message: "push" · "diff" · "again: …"
https://github.com/acme/app/pull/108
```

Each line is the session's verdict line, else `<verdict> · <why>`. Without a patch the head line says `no code change` and only `"again: …"` is offered; a fix that touches protected files is named and offered as `push anyway` (and the **Push anyway…** button), and so is one that failed lint; `lint passed` in the head line, or a lint line under it, is the fix's [lint](#linting-a-fix). Replies: `push` commits the fix as `fix(<ticket>): self-review findings on #108` (`fix: self-review findings on #108` without a ticket key) with the same checks as a threads fix, and answers without a `post replies` hint; `diff` sends the patch; `again: <instruction>` re-runs with your words on the PR's self-review at its current head (`again: leave 3 as it is`). Any other command answers `This is a findings message: reply "push", "diff" or "again: …". Nothing was done.`; text the grammar does not know answers `Not understood; nothing was done. Reply like "push", "diff" or "again: …".` (no model fallback). The session fails the job when it writes no `verdicts.json` (`no verdicts written`), or one without exactly one verdict per finding (`report unreadable: <why>`); Prepare fails it when the self-review's report is no longer there or is of another head (`the self-review's report is gone`). After a push the PR's head moved: nothing runs by itself, and **Self-review** is offered again.

#### Linting a fix

A repo with a lint gate (`skill_flow.gates.lint`, else `linting.run_command` when `skill_flow.gates` is empty) and a non-empty `reviewer.process.lint_paths` lints the fix of a threads or findings job before its message offers Push. The job runs the lint command in the PR's worktree, cleaned to the PR's head plus the fix, inside the daemon's build slot, which skill runs' builds share, with the skill flow's build environment and no forge, tracker or Telegram secret. The message says how it went:

- **Passed**: the head line says `fix: 1 file, +1 −0 — lint passed, not built or tested here`, and Push is offered as usual.
- **Passed on its changes**: the lint exited with an error, but none of its findings is on a line the fix added or changed: each is in another file, or on a line of the fix's file that the fix left as it was (where the base branch fails the lint already, say). The head line says `fix: 1 file, +1 −0 — lint passed on its changes (2 findings elsewhere), not built or tested here`, with how many findings the output had (a finding printed again, by a chained lint say, counts once); under it, `Lint findings elsewhere:` and the first 5 of them, as the lint wrote them. Push is offered as usual. A finding is a line of the output that names a place in the code (`path:line`), unless it is a compiler warning (it starts with `w: `): warnings never fail a fix. It is on the fix's lines when it holds the path of a file of the fix (relative to the repo) right before `:` and the number of a line the fix added or changed (the new side of its diff against the PR's head), at the line's start or after a space, `/` or `(`. With line 3 of `app/src/A.kt` changed, `app/src/A.kt:3:1`, `/…/app/src/A.kt:3` and `e: file://…/app/src/A.kt:3:5` are on it; `app/src/A.kt:30:1`, `app/src/BA.kt:3` and `app/src/A.kt.bak:3` are not.
- **Failed**: the lint exited with an error and a finding is on a line the fix added or changed (`the lint found problems in the fix's files`: only those findings are shown), no line names a place in the code at all (`the lint found problems`), or the findings are all elsewhere but a line starts with `e: ` (`the lint run hit compile errors`: code that does not compile, a caller of something the fix renamed say, was not linted; its `e: ` lines are shown); or it rewrote a file of the fix (`the lint rewrote <path>`: what you would push is not what it checked). Under the head line, `Lint failed on the fix: <why>. Cleave pushes it only on "push anyway".`, then the first 5 of the output's lines that name a place in the code (else of its last lines), as the lint wrote them, paths relative to the worktree and never translated. The fix is held as one with protected files is: the message offers `push anyway` and **Push anyway…**, and `push` answers `The fix failed lint: Cleave pushes it only on "push anyway". Nothing was done.`
- **Not run**: `Lint not run on the fix: <why>`, with the output's lines when it has any, and a plain Push (`push anyway` when the fix touches protected files): Cleave could not lint the fix, which says nothing about the fix. `<why>` is `the fix touches protected files`, `the fix touches files outside reviewer.process.lint_paths: <path>`, `the fix stages a symlink: <path>`, `the PR's base is not a plain branch name`, `the job left a file outside the fix: <path>`, `build variable <name> is not set in the daemon's environment`, `the build slot stayed busy` (after 30 minutes), `the lint timed out` (after 30 minutes), `the lint could not run: <why>` (the build tool's words, `Task 'detekt' not found in root project 'app'.` say; so too when its findings are all elsewhere, since what that task would have looked at was not linted) or `internal error: <class>`.

```
[acme/app] Threads on your PR #412 "ACME-512: …"
head 1a2b3c4d5 · 2 drafted replies · fix: 1 file, +1 −0 — not built or tested here
Lint failed on the fix: the lint found problems in the fix's files. Cleave pushes it only on "push anyway".
app/src/main/kotlin/acme/CartRepo.kt:88:121: Exceeded max line length (120) [MaxLineLength]

1. fixed · …
2. …

Reply to this message: "push anyway" · "post replies 1 2" · "text 1" · "diff" · "again: …"
https://github.com/acme-org/acme-app/pull/412
[Push anyway + reply all…] [Diff]
```

**What to list in `lint_paths`.** The lint runs the repo's build on the host, outside any sandbox, and the fix comes from a session that reads untrusted PR comments: a fix is linted only when every path it touches matches one of these globs (any case). List the source sets the lint only reads (`app/src/*`, `feature/*/src/*`; a glob with a wildcard in its first segment, `*.kt` or `**`, is refused at load, since it can reach any module), never a module it compiles and loads: a custom detekt or Android Lint rule module, a lint-check module, an in-repo annotation processor, an included build, or build logic (`buildSrc`, `build-logic`). Empty, the default, means no fix is linted and its message is as before. With `lint_paths` set, Gradle's files count as protected too, in any case: `*.gradle` and `*.gradle.kts` files, `gradle.properties`, `buildSrc` and `build-logic` (at the root or in a module), and `gradlew`, `gradlew.bat` and `gradle/` at the root. A fix that touches one is never linted and is pushed only on `push anyway`.

#### Replies to the other lines

- The large-PR line (`… is large (57 files) — no automatic review …`) takes `review again` and `skip`; anything else answers `Only "review again" and "skip" work on this line; nothing was done.`
- A line about a job (`review failed`, `review deferred`, an edit, draft or posting answer) is that job's: a reply to it works as a reply to the job's message. On a failed or deferred job, only `review again` and `skip` run.
- Every other line (a turn, replies in threads, a failed poll or readiness command, the missing process document, the changed Prepare section, the login line) answers `This line takes no replies; nothing was done.`

#### After a restart

A post cut short by a shutdown cannot be known to have landed or not. At the next start, before any reply is read, Cleave marks it interrupted and sends, as a reply anchor to its job:

```
[acme/app] #1712: a post was interrupted by a restart. Check the PR, then reply "post …" again with "anyway": what landed is skipped.
```

An approve in it may have landed, so a new approve at that head needs `anyway`. An interrupted post of re-check replies takes no `anyway`: name again only the replies GitHub does not show.

```
[acme/app] #1712: a post of replies 1 3 was interrupted by a restart. Check the PR, then reply "post replies …" with the ones GitHub does not show.
```

Replies sent while the daemon was down reach it at the start; one older than 15 minutes by then runs nothing (`This reply is from …`): send it again.

### Reviewer mode on GitLab

Everything above holds for a GitLab repo (its section: [GitLab integration](features/gitlab-integration.md#reviewer-mode)), where GitHub reads GitLab. Its lines, messages and answers write the MR as `!1712` and name GitLab (`[acme/app] Review of PR !1712 "…"`, `GitLab could not be read for !1712 (<error>): nothing posted.`); the word PR stays, and in Ukrainian the note after a translated text reads `(На GitLab піде англійський текст.)`. The differences:

- **Comment and Approve only.** Cleave does not post Request changes on GitLab. A review message has the buttons **Comment** and **Approve**; a report that suggests `REQUEST_CHANGES` reads `Suggested: request changes (GitLab: posted as comments) — <reason>` and puts **Comment** first, with no confirmed finding too: Comment then posts the Summary as one note. `post … request changes` and `request changes` answer `Cleave does not post Request changes on GitLab: reply "post …" to comment.` and do nothing; a free-text reply the model reads as one gets the same answer at once, with no Yes / No.
- **Notes, not reviews.** A post runs Cleave's built-in GitLab poster, not a repo's tool, with the same checks in the same order ([posting a review](#posting-a-review)): its dry run plans exactly what you named, and nothing goes out before it passes. A review lands as notes, in this order: one note with the Summary and the findings outside the diff (under `### Findings without a diff anchor`), then one diff discussion per inline finding (a finding within 5 lines of the diff moves there and ends with `(anchor moves to line <L>)`), then, for approve, the approval at the reviewed head. The post-condition reads the MR's discussions and approvals: your notes whose ids GitLab did not list in the read right before the confirm run, each diff discussion matched by its new-side path and line and its text (spacing aside), the Summary note by its text, and you among the approvers. It compares no time and no note's head; that the MR is still at the reviewed head is a separate check, made before the confirm run. The answer counts notes: `Posted on !1712 at 26c4929c5 — APPROVE, 3 notes: <url> <url> <url>`, each URL a note (`…#note_<id>`), and names the findings outside the diff `in the body note`. A failed post lands the notes before the one GitLab refused: `Partly posted on !1712 at 26c4929c5: note 1, 2 of 3 landed (<urls>); landed 1 2; not landed 4 — <why>.`, and each landed note is in the per-head ledger, its findings by path, line and title, so posting again finishes the rest (a second review at the same head still posts its own findings, whatever their numbers). A diff note GitLab refuses for what it is (a 4xx other than 401, 403 and 429: a position it cannot place, say) would be refused again: the answer adds `GitLab refused the note of 4, so Cleave does not try it again: post it on GitLab yourself.`, and its retry leaves 4 out, also when that note was the post's first and nothing landed (`Not posted on !1712: <why>. GitLab refused the note of 4, …`, then `Reply "post 5 6 no summary" to post the rest.` when anything is left). A write GitLab does not answer (no answer, a 5xx) may still land: when GitLab shows nothing of the post, the answer is `Posting on !1712 ran, but GitLab does not show it as planned (<why>). Check the PR on GitLab before posting again: <url>`, never `Not posted`, for a review as for replies. After a partial post, a note GitLab did not answer and does not show is never in the retry: the answer adds `GitLab did not answer the note of 4, which may still land, so Cleave does not try it again: check the PR on GitLab before you post it yourself.`; a partial post of replies reads as unverified, with `Check the PR on GitLab before posting again: <url>`, and its retry reads the discussions first, so it leaves out a reply that landed. A post GitLab shows in full though Cleave's poster stopped (its ledger could not be written, say) adds `Cleave stopped on: <why>, but GitLab shows everything posted.` in place of GitHub's `The tool exited 1, …`. The approval comes after the last note, so a partial post of an approve sent none: its retry keeps it (`Reply "post 4 approve no summary" to post the rest.`), or is `approve no summary` when every note landed and GitLab refused only the approval. An approval GitLab does not answer (no answer, a 5xx) and does not show may still land: the post is unverified, alone (`Posting on !1712 ran, but GitLab does not show it as planned (…)`, as above) or after its notes (`Partly posted on !1712 …`, then `Check the PR on GitLab before posting again: <url>` and no retry), and the next approve at that head needs `anyway`. An approve whose notes the ledger already holds all still approves. A note you wrote on the MR after the review started counts as a review you submitted (step 3 asks for `anyway`).
- **Replies.** A re-check or address reply is a note in its discussion, and a resolve resolves the discussion; Cleave reads the discussions back as the threads command would. GitLab has no review bodies, so a drafted answer to one cannot occur, and a plan entry naming one is refused; a reviewer's requested changes with no discussion waiting on you bring no address job, only their turn line. A discussion resolved after its reply was drafted is left out as on GitHub (`Left out 2: their threads were resolved on GitLab after the replies were drafted.`), unless it holds your reply already. When Cleave plans nothing but GitLab does not show what it leaves out as posted, the answer is `Nothing posted on !1712: Cleave finds nothing to post, but GitLab does not show everything posted (<why>). Check the PR on GitLab: <url>`.
- **The body check** refuses, besides an image, an e-mail address and an `@` mention: a GitLab reference outside code, which notifies or cross-links (`!12`, `#12`, `&12`, `$12`, `group/project!12`, `group/project@<sha>`: `has a GitLab reference (!12)`), and any line GitLab may run as a quick action under your token, a line starting with `/` (`has a GitLab quick action (/approve)`). The scan skips only a ``` block that opens at the start of a line and runs to the next line that is exactly ```; a command in a `~~~` fence, in an indented fence, anywhere in a text holding a CR (`\r\n` line endings), or in any block after a line that starts with `<` or `>` or holds a backtick is refused too. `~label` and `%milestone` pass: they neither notify nor act. Links may go to the repo's GitLab group (`https://<host>/<group>/`) and the tracker; a reference inside such a link is not a reference, but a link to another issue, MR or epic is one, since GitLab adds "mentioned in" there (`…/-/issues/5`, `…/-/merge_requests/13`, `…/-/epics/3`, or without the `/-`: `has a GitLab reference (<url>)`); a link to the MR itself (a note, its diff) passes, and so do a file whose path holds `/issues/5` (`…/-/blob/main/docs/issues/5.md`) and a link on another host (a tracker's `https://tracker.example.com/issues/5`).

---

## Manual vs auto mode

Mode is global (set via `global.yaml` → `pipeline.mode`, or toggled live with `/auto` / `/manual` or the dashboard's mode pill). A [skill run](skill-flow.md#configuration) reads it when it is prepared for its first turn:

- **auto** — the skill runs unattended: Cleave passes it its `unattended` argument, and it decides and records instead of stopping to ask. A question it still asks parks the run for you.
- **manual** — the skill stays interactive: it may ask, and Cleave's skills stop before code with their plan for your **Approve**; a reader reviews that plan first, unless `skill_flow.plan_review` is off ([Plan review](skill-flow.md#plan-review)).

The `/status` reply always shows the current mode in its header.

---

## Traffic log

Every exchange with Telegram is one `INFO` line of the daemon log (`<logging.dir>/cleave-daemon.log`), `TG <in|out> <kind> <JSON>`, with the text whole (a line break in it is `\n`):

```
… TG out send {"message_id": 1310, "chat_id": "123456", "buttons": {"Approve": "sk_ok:3f2a9c1b7d10", "Drop": "sk_drop:3f2a9c1b7d10"}, "text": "ACME-123 · skill run (fix-this) — …"}
… TG in callback {"message_id": 1310, "chat_id": "123456", "user": "octo", "data": "sk_ok:3f2a9c1b7d10"}
… TG in message {"message_id": 1311, "chat_id": "123456", "user": "octo", "reply_to": 1310, "sent": "2026-11-20T10:00:00+00:00", "text": "push"}
```

| Line | What it is |
|---|---|
| `TG out send` | A message Cleave sent, as Telegram got it (after translation): its id, the message it replies to, its buttons (label and action), and `"silent": true` when it went out in [quiet hours](#quiet-hours) |
| `TG out edit`, `TG out delete` | A message Cleave changed or removed; an edit with its new text and the buttons it leaves on the message (none: it has none) |
| `TG in message`, `TG in edited_message` | A text message: who wrote it, the message it replies to, and `sent`, Telegram's time of it (the line's own time is when Cleave got it; the two differ after a restart). Cleave acts on a message, never on an edit of one |
| `TG in callback` | A button press: `data` is the button's action, `message_id` the message it is on |
| `TG in update` | Anything else (a photo, a voice message, the bot added to a chat), as Telegram sent it. Cleave does nothing with these |

A call Telegram refused has an `error` field (`"error": "BadRequest: Message is too long"`) and, for a send, no `message_id`. The typing indicator and the acknowledgement of a button press are not logged, nor is the `Hello World` the dashboard's setup wizard sends to check a token.

```bash
grep ': TG ' ~/Library/Logs/cleave/cleave-daemon.log
# One JSON object per line, with the time, direction and kind, for jq:
sed -En 's/^(.{23}).*: TG (in|out) ([a-z_]+) \{/{"at":"\1","dir":"\2","kind":"\3",/p' ~/Library/Logs/cleave/cleave-daemon.log | jq -c .
```

---

## See also

- [docs/skill-flow.md](skill-flow.md#telegram) — a skill run's messages, replies and buttons
- [docs/labels.md](labels.md) — Jira labels (trigger, ignore, model, repo-routing)
- [docs/troubleshooting.md](troubleshooting.md) — what to do when notifications don't arrive
