// reviews.js — Reviews tab: one board of the repos with reviews in the tree's selected node, in four columns (To
// review · To fix · With others · To merge) under a status line per repo, four tiles and a search; a card opens the PR
// in a side panel (report, replies, verdicts, posts, jobs). Review now, Skip, Fix now, Fix findings…, the reviews
// switches, and in the panel push, post and reply (also by a typed command), the same actions as Telegram's. The
// board's model (columns, tiles, cards, buttons) is reviews-board.js, the panel's actions are review-actions.js.

import {
  fixFindings, fixNow, loadReviewDetail, loadReviews, mergeOptions, prMove, reviewAction, reviewCandidates,
  reviewConfirm, reviewNow, skipReview,
} from './api.js';
import { showConfirmDialog } from './actions.js';
import { clearSwitchPanel, renderSwitchPanel } from './switches.js';
import { inNode } from './tree.js';
import { reviewsOf } from './tree-view.js';
import { eventsFor, mainCommand, offeredEvent, prActions, resolveCommand, suggestedText } from './review-actions.js';
import { esc, fmtIso, timeAgo } from './helpers.js';
import {
  COLUMNS, againConfirm, avatarsHtml, boardColumns, boardTiles, buttonsHtml, candidatesHtml, cardHtml, cardTitle,
  columnOf, findingsScale, jobLineHtml, lintHtml, mainButtonHtml, mergeHtml, moveText, notInvolved, panelParts,
  pickedReviewers, postLinkHtml, resultLineHtml, searchPlaceholder, ticketLinkHtml, verdictsHtml,
} from './reviews-board.js';

// The board's names for the report's finding kinds (orchestrator/reviewer/service.py's _FINDING_KINDS).
const KIND_OF = {
  red: 'critical', orange: 'major', yellow: 'minor', question: 'question', preexisting: 'preexisting',
};
const KIND_NAME = {
  critical: 'Critical', major: 'Major', minor: 'Minor', question: 'Question', preexisting: 'Pre-existing',
};
const FINDING_GROUPS = [
  ['Confirmed', ['red', 'orange', 'yellow']], ['Questions', ['question']], ['Pre-existing', ['preexisting']],
];
const EVENT_CLASS = { REQUEST_CHANGES: 'event-changes', APPROVE: 'event-approve' };
// A finding's or a reply's state (service.py's detail): its badge shows the word, its tooltip what it means on the
// repo's forge.
const NUMBER_STATE = {
  posted: forge => `Landed on ${forge}`, ticked: () => 'Named in a post that did not land: see Posts',
  open: () => 'Not posted',
};
const TILES = [
  ['needYou', 'Need you'], ['critical', 'Critical in your PRs'], ['waiting', 'Waiting on others'],
  ['longest', 'Longest wait'],
];
// What each card or panel button calls; the "…again" ones and Fix findings… ask first (againConfirm).
const CALLS = {
  'review-now': reviewNow, 'review-again': reviewNow, 'self-review': reviewNow, 'self-review-again': reviewNow,
  'fix-now': fixNow, 'fix-again': fixNow, 'fix-findings': fixFindings, 'fix-findings-again': fixFindings,
  skip: skipReview,
};

const VIEW_HTML = `<div class="reviews-view">
  <div class="reviews-main">
    <div id="switch-panel-container"></div>
    <div class="reviews-top" hidden>
      <div class="reviews-status-lines"></div>
      <input class="reviews-search" name="reviews-search" type="search" placeholder="Search #, title, ticket" aria-label="Search PRs">
    </div>
    <div class="reviews-tiles"></div>
    <div class="reviews-list"><div class="state-msg">Loading…</div></div>
    <div class="reviews-hint"><kbd>j</kbd> <kbd>k</kbd> move · <kbd>Enter</kbd> open · <kbd>Esc</kbd> close ·
      <kbd>/</kbd> search</div>
  </div>
  <div class="review-panel" hidden></div>
  <div class="reviews-status" role="status" aria-live="polite"></div>
</div>`;
// The view's root: the Tickets view's root has the class reviews-view too (it borrows the board's styles), so a switch
// from the Tickets tab must not take it for this view's.
const OWN_VIEW = '.reviews-view:not(.runs-view)';
// At this width the panel covers the screen: a modal dialog rather than a side panel.
const PHONE = window.matchMedia('(max-width: 760px)');

let repos = [];         // the last /api/reviews answer
let readFailed = false; // the last /api/reviews read failed: a local repaint keeps its error, a good read clears it
let node = { org: null, repo: null };  // the tree's selected node, from the router: its repos are shown
let onRead = () => {};  // app.js's: told each /api/reviews answer the board is drawn from
let openPr = null;      // {scope, number} of the PR in the side panel; null while it is closed
let focusKey = null;    // the card the j/k focus is on, as rowKey()
let panelOpen = {};     // the open PR's <details> as the operator left them, by data-key
let listLoads = 0;      // a newer load makes an older one's answer stale
let panelLoads = 0;
let statusTimer = null;
let ticked = { finding: new Set(), reply: new Set() };  // the open PR's ticked rows, by number
let postEvent = 'COMMENT';  // the review event a post carries (panelEvent: Comment where the forge has no such one)
let cmdText = '';           // the command field's text, kept across the panel's redraws
const results = new Map();  // by rowKey: {key, state, text, card}, what the last push, post, command or move on that
                            // PR did, shown in its panel; a main button's (card) on its card too
const running = new Set();  // the rowKeys of the PRs whose push, post, command or move waits for its answer: their
                            // main buttons and panel wait, every other PR's act meanwhile (the server posts in turn)
let panelDetail = null;     // the open panel's detail, for the click that resolves a button

const rowKey = (scope, number) => `${scope}#${number}`;
const openKey = () => (openPr ? rowKey(openPr.scope, openPr.number) : null);

// A repo's forge and the sign before a PR's number there (/api/reviews' forge and pr_sign); GitHub's for a repo the
// last answer does not hold.
function forgeOf(scope) {
  const repo = repos.find(r => r.scope === scope);
  return { forge: repo?.forge || 'GitHub', sign: repo?.pr_sign || '#' };
}
const prRef = (scope, number) => `${forgeOf(scope).sign}${number}`;
// The event a post from the open panel carries: the one picked, unless the panel's forge offers none such (a request
// for changes picked on a GitHub PR, then a GitLab one opened).
const panelEvent = () => offeredEvent(postEvent, forgeOf(openPr.scope).forge);

// What a card and its panel show while the PR's action waits for its answer.
const workingResult = key => ({ key, state: 'running', text: 'Working…', card: true });
const shownResult = key => (running.has(key) ? workingResult(key) : results.get(key));

// The tree's selected node, from the router (#/reviews/<org>/<repo>): the board shows its repos. A PR open in the side
// panel closes unless its repo is in the node.
export function setReviewsNode(next) {
  node = next;
  if (openPr && !inNode(openPr.scope, next)) openPr = null;
}

// Each answer the board is drawn from, on every load (an action reloads it too). A failed read is not handed over: the
// counts keep the last answer. app.js counts the Reviews tab from it.
export function onReviewsRead(fn) {
  onRead = fn;
}

function localTime(iso) {
  const d = new Date(iso);
  return isNaN(d) ? '' : d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', hour12: false });
}

// ── Board ──

const prsOf = repo => [...repo.my_turn, ...repo.waiting];

function matches(pr, query, sign) {
  return `${sign}${pr.number} ${pr.title} ${pr.ticket_key}`.toLowerCase().includes(query);
}

function stateDot(state, label) {
  return `<span class="reviews-state is-${esc(state)}"><span class="reviews-dot"></span>${esc(label)}</span>`;
}

// "1 critical, 2 questions, …": what the report's meter says, for its label.
function findingsText(counts) {
  return Object.keys(KIND_NAME).filter(kind => counts[kind]).map(kind => `${counts[kind]} ${
    kind === 'question' && counts[kind] !== 1 ? 'questions' : KIND_NAME[kind].toLowerCase()}`).join(', ')
    || 'no findings';
}

// One line per repo: its state, when it was last read, its jobs; a reason under it when it is not ok.
function statusLineHtml(repo) {
  const prs = prsOf(repo);
  const runningJobs = prs.filter(pr => pr.job?.state === 'running').length;
  const queued = prs.filter(pr => pr.job?.state === 'queued').length;
  const jobs = runningJobs || queued
    ? [runningJobs && `${runningJobs} running`, queued && `${queued} queued`].filter(Boolean).join(' · ')
    : 'no jobs running';
  const parts = [esc(repo.scope), repo.status === 'ok' ? '' : esc(repo.status),
    repo.last_poll_at ? `synced ${esc(timeAgo(repo.last_poll_at))}` : '', jobs].filter(Boolean).join(' · ');
  const reason = repo.status === 'ok' || !repo.reason ? ''
    : repo.status === 'doc_missing' ? `reviews are off: ${repo.reason}` : repo.reason;
  return `<div class="reviews-repo-line"><span class="reviews-dot status-${esc(repo.status)}"></span><span>${parts}</span></div>
    ${reason ? `<div class="reviews-reason">${esc(reason)}</div>` : ''}`;
}

function tilesHtml(tiles) {
  return TILES.map(([key, label]) => {
    const t = tiles[key];
    return `<div class="reviews-tile${t.alert ? ' is-alert' : ''}"><div class="reviews-tile-label">${label}</div>
      <div class="reviews-tile-value">${esc(t.value)}</div><div class="reviews-tile-sub">${esc(t.sub) || '&nbsp;'}</div></div>`;
  }).join('');
}

// The four columns of the shown repos' PRs; search hides the cards that do not match.
function boardHtml(shown, query, now) {
  const repoOf = new Map();
  for (const repo of shown) for (const pr of prsOf(repo)) repoOf.set(pr, repo);
  const all = [...repoOf.keys()];
  const cols = boardColumns(query ? all.filter(pr => matches(pr, query, repoOf.get(pr).pr_sign)) : all);
  const scale = findingsScale(all);
  const card = pr => {
    const repo = repoOf.get(pr);
    return cardHtml(repo.scope, pr, {
      me: repo.me, jiraUrl: repo.jira_url, repoLabel: repos.length > 1 ? repo.scope.split('/').pop() : '', scale, now,
      result: shownResult(rowKey(repo.scope, pr.number)), forge: repo.forge, prSign: repo.pr_sign,
    });
  };
  return `<div class="reviews-board">${COLUMNS.map(c => `<section class="reviews-col is-${c.key}" aria-label="${c.title}">
    <header class="reviews-col-head"><span class="reviews-col-dot"></span><h3>${c.title}</h3>
      <span class="reviews-col-count">${cols[c.key].length}</span></header>
    <div class="reviews-col-hint">${c.hint}</div>
    ${cols[c.key].length ? cols[c.key].map(card).join('')
    : `<div class="reviews-col-empty">${esc(query ? 'No PR matches' : c.empty)}</div>`}
  </section>`).join('')}</div>`;
}

// The open card and the j/k card as classes; a card that left the board keeps neither.
function markRows(view) {
  const open = openPr && rowKey(openPr.scope, openPr.number);
  view.querySelectorAll('[data-review-row]').forEach(row => {
    row.classList.toggle('open', row.dataset.reviewRow === open);
    row.classList.toggle('focus', row.dataset.reviewRow === focusKey);
  });
}

// Replace `el`'s content, keeping its scroll and the keyboard focus on an element that is redrawn.
function redraw(el, html) {
  const fk = el.contains(document.activeElement) ? document.activeElement.dataset.fk : null;
  const top = el.scrollTop;
  el.innerHTML = html;
  el.scrollTop = top;
  if (fk) el.querySelector(`[data-fk="${CSS.escape(fk)}"]`)?.focus({ preventScroll: true });
}

function paintList(view) {
  if (readFailed) return;   // the error stays: the last good board, its tiles and top bar are not drawn back over it
  const { shown, empty } = reviewsOf(repos, node);
  view.querySelector('.reviews-top').hidden = !shown.length;
  redraw(view.querySelector('.reviews-status-lines'), shown.map(statusLineHtml).join(''));
  const now = Date.now();
  const signs = new Map(shown.flatMap(repo => prsOf(repo).map(pr => [pr, repo.pr_sign])));
  view.querySelector('.reviews-tiles').innerHTML = shown.length
    ? tilesHtml(boardTiles(shown.flatMap(prsOf), now, pr => signs.get(pr))) : '';
  const search = view.querySelector('.reviews-search');
  search.placeholder = searchPlaceholder(shown.map(repo => repo.pr_sign));
  const query = search.value.trim().toLowerCase();
  redraw(view.querySelector('.reviews-list'), shown.length
    ? boardHtml(shown, query, now)
    : `<div class="state-msg">${esc(empty)}</div>`);
  markRows(view);
  // A PR's main button stays disabled, an Auto refresh too, while its push, post or move waits for its answer.
  view.querySelectorAll('[data-main-move]').forEach(btn => {
    if (running.has(rowKey(btn.dataset.scope, Number(btn.dataset.number)))) btn.disabled = true;
  });
}

// ── Side panel ──

function findPr(target) {
  const repo = repos.find(r => r.scope === target.scope);
  return repo && [...repo.my_turn, ...repo.waiting].find(pr => pr.number === target.number);
}

function panelHeadHtml(target, pr) {
  const back = '<button class="reviews-btn ghost" data-review-close data-fk="close">← Back</button>';
  if (!pr) {
    return `<div class="review-panel-head"><div class="review-panel-row">${back}
      <span class="reviews-sub" id="review-panel-title">${esc(target.scope)} ${esc(prRef(target.scope, target.number))} · not on the board</span>
    </div></div>`;
  }
  // The card's language: the moves in words and the job line, never a turn code or a green "Report ready".
  const repo = repos.find(r => r.scope === target.scope);
  const move = moveText(pr, columnOf(pr), repo?.me);
  const { forge } = forgeOf(target.scope);
  const ref = prRef(target.scope, pr.number);
  const flags = [notInvolved(pr) && 'not involved', pr.large && 'large', pr.draft && 'draft']
    .filter(Boolean).map(flag => `<span class="reviews-flag">${flag}</span>`).join('');
  return `<div class="review-panel-head">
    <div class="review-panel-row">${back}
      <a class="reviews-num" href="${esc(pr.url)}" target="_blank" rel="noopener"
        data-fk="num:panel:${esc(rowKey(target.scope, pr.number))}" aria-label="Open ${esc(ref)} on ${esc(forge)}">${esc(ref)}</a>
      ${ticketLinkHtml(pr.ticket_key, repo?.jira_url, 'panel', rowKey(target.scope, pr.number))}
      <span class="reviews-sub">${esc(pr.changed_files)} files</span>${flags}
    </div>
    <h3 class="review-panel-title" id="review-panel-title">${esc(cardTitle(pr.title, pr.ticket_key))}</h3>
    <div class="review-panel-row">${avatarsHtml(move.logins, pr.url, pr.avatars)}<span class="review-panel-move">${esc(move.text)}</span>
      ${jobLineHtml(pr, Date.now())}<span class="review-spacer"></span>
      <div class="reviews-actions">${mainButtonHtml(target.scope, pr, columnOf(pr), 'panel')}${
        buttonsHtml(target.scope, pr, 'panel')}</div></div>
  </div>`;
}

function section(title, count, body) {
  const n = count == null ? '' : ` <span>${count}</span>`;
  return `<div class="review-sec">${title ? `<h4>${title}${n}</h4>` : ''}${body}</div>`;
}

function details(key, defaultOpen, summary, body, cls) {
  const open = key in panelOpen ? panelOpen[key] : defaultOpen;
  return `<details class="${cls}" data-key="${esc(key)}"${open ? ' open' : ''}>
    <summary data-fk="sum:${esc(key)}">${summary}</summary>${body}</details>`;
}

// The body without its first **File:** line: the summary already names the path.
function itemBody(body) {
  const lines = body.split('\n');
  const file = lines.findIndex(line => line.startsWith('**File:**'));
  if (file >= 0) lines.splice(file, 1);
  return lines.join('\n').trim();
}

// posted / ticked / open as a word, never by its color alone; a number with no state is open. Drawn in the open panel.
function numberBadge(states, n) {
  const state = states && Object.hasOwn(NUMBER_STATE, states[n]) ? states[n] : 'open';
  const title = NUMBER_STATE[state](forgeOf(openPr.scope).forge);
  return `<span class="review-badge is-${state}" title="${esc(title)}"><span class="reviews-sr">Post state: </span>${
    state}</span>`;
}

const lockAttr = () => (running.has(openKey()) ? ' disabled' : '');

// A checkbox on a row that is not posted yet; the ticked ones are what "… checked" sends.
function tickHtml(kind, states, n) {
  if (states && states[n] === 'posted') return '';
  return `<input type="checkbox" class="review-tick" data-tick="${kind}" value="${esc(n)}" data-fk="tick:${kind}:${esc(n)}"
    aria-label="Select ${esc(n)}"${ticked[kind].has(Number(n)) ? ' checked' : ''}${lockAttr()}>`;
}

// A bar of the panel's push / post / reply buttons; `group` and the index find the button again at the click.
function actionBarHtml(group, buttons) {
  if (!buttons.length) return '';
  return `<div class="review-pr-actions">${buttons.map((b, i) => `<button class="reviews-btn primary"
    data-pr-btn="${group}:${i}" data-fk="pr:${group}:${i}"${lockAttr()}>${esc(b.label)}</button>`).join('')}</div>`;
}

// The open panel's "Post as" pick: the events its forge offers (no request for changes on GitLab).
function eventHtml() {
  const checked = panelEvent();
  return `<fieldset class="review-event-pick"><legend class="reviews-sub">Post as</legend>${
    eventsFor(forgeOf(openPr.scope).forge).map(([value, name]) =>
    `<label><input type="radio" name="review-event" value="${value}" data-fk="event:${value}"${
      value === checked ? ' checked' : ''}${lockAttr()}> ${name}</label>`).join('')}</fieldset>`;
}

// What the last action on the open PR did (resultLineHtml), or that it still runs.
function resultHtml(target) {
  const shown = shownResult(rowKey(target.scope, target.number));
  return shown ? resultLineHtml(shown) : '';
}

// The command field: free text for the newest job the operator could reply to, as in Telegram.
function commandHtml(detail) {
  if (!prActions(detail).commandJob) return '';
  return section('Command', null, `<form class="review-cmd" data-pr-cmd>
    <input type="text" class="reviews-search" name="text" value="${esc(cmdText)}" data-fk="cmd"
      placeholder='e.g. "push", "post replies 1 2", "again: …"' aria-label="Command"${lockAttr()}>
    <button class="reviews-btn primary" type="submit"${lockAttr()}>Send</button></form>`);
}

function findingHtml(detail, item) {
  const kind = KIND_OF[item.kind];
  const where = item.path ? `${item.path}${item.line == null ? '' : `:${item.line}`}` : '';
  const meta = [where, item.note].filter(Boolean).map(esc).join(' · ');
  const body = itemBody(item.body);
  return details(`${detail.report_job}:${item.number}`, item.kind === 'red',
    `<span class="review-sq kind-${kind}" title="${KIND_NAME[kind]}"></span>
      <span class="review-n">${tickHtml('finding', detail.number_states, item.number)}${esc(item.number)}.</span><span class="review-t">${esc(item.title)}</span>
      ${numberBadge(detail.number_states, item.number)}${meta ? `<span class="review-where">${meta}</span>` : ''}`,
    body ? `<div class="review-body">${esc(body)}</div>` : '', 'review-finding');
}

// Delivery only: the run's other notes (a worktree left behind, …) are in the jobs table.
function telegramText(job) {
  if (job.message_sent) {
    const parts = job.message_ids.length;
    return `sent in ${parts} part${parts === 1 ? '' : 's'}`;
  }
  if (job.state !== 'done' && job.state !== 'posted') return `not sent: the job ended ${job.state}`;  // its PR moved on
  const note = job.notes.find(n => n.startsWith('message not delivered'));
  return note ? `not delivered yet · ${note}` : 'not delivered yet';
}

function reportHtml(detail) {
  const report = detail.report;
  if (!report) {
    return section('', null, '<div class="reviews-reason">The report could not be read; the raw report is below.</div>');
  }
  const job = detail.jobs.find(j => j.id === detail.report_job);
  const actions = prActions(detail);
  const kinds = report.items.map(item => KIND_OF[item.kind]);
  const counts = Object.fromEntries(Object.keys(KIND_NAME).map(kind => [kind, kinds.filter(k => k === kind).length]));
  const legend = Object.keys(KIND_NAME).map(kind => counts[kind]
    ? `<span><i class="kind-${kind}"></i>${KIND_NAME[kind]} <b>${counts[kind]}</b></span>` : '',
  ).join('') + `<span>Dropped <b>${report.dropped.length}</b></span>`;
  const meter = kinds.map(k => `<i class="kind-${k}" title="${KIND_NAME[k]}"></i>`).join('');
  const verdict = `<div class="review-verdict">
      <div><span class="review-event ${EVENT_CLASS[report.event] || ''}">${esc(report.event)}</span>
        <span class="reviews-sub">suggested · ${esc(report.event_reason)}</span></div>
      ${report.summary ? `<p>${esc(report.summary)}</p>` : ''}
    </div>
    ${kinds.length ? `<div class="review-meter" role="img" aria-label="${findingsText(counts)}">${meter}</div>` : ''}
    <div class="review-legend">${legend}</div>
    ${job ? `<div class="reviews-sub">Telegram: ${esc(telegramText(job))}</div>` : ''}
    ${actions.report.length ? eventHtml() + actionBarHtml('report', actions.report) : ''}`;
  const groups = FINDING_GROUPS.map(([title, group]) => {
    const items = report.items.filter(item => group.includes(item.kind));
    return items.length ? section(title, items.length, items.map(i => findingHtml(detail, i)).join('')) : '';
  }).join('');
  const dropped = report.dropped.length ? section('Dropped (never posted)', report.dropped.length,
    `<ul class="review-dropped">${report.dropped.map(d =>
      `<li>${esc(d.number)}. ${esc(d.text)} — ${esc(d.why)}</li>`).join('')}</ul>`) : '';
  return section('', null, verdict) + (groups || section('', null, '<div class="reviews-empty">No findings.</div>'))
    + dropped;
}

function replyTarget(entry) {
  if (entry.thread_id != null) return `thread ${entry.thread_id}`;
  if (entry.review_id != null) return `review ${entry.review_id}`;
  return '';
}

function repliesHtml(detail) {
  const title = `Replies <span>${detail.replies.length}</span> · job ${esc(detail.replies_job)}`;
  if (!detail.replies.length) return section(title, null, '<div class="reviews-empty">No replies drafted.</div>');
  const rows = detail.replies.map(entry => `<tr>
    <td>${tickHtml('reply', detail.reply_states, entry.n)}${esc(entry.n)}</td><td>${numberBadge(detail.reply_states, entry.n)}</td><td>${esc(replyTarget(entry))}</td>
    <td class="review-body">${esc(entry.body)}</td>
  </tr>`).join('');
  return section(title, null, `<div class="reviews-table-wrap"><table class="review-jobs">
    <thead><tr><th>N</th><th>State</th><th>Target</th><th>Body</th></tr></thead><tbody>${rows}</tbody></table></div>
    ${actionBarHtml('replies', prActions(detail).replies)}`);
}

// A findings job's verdicts, shown under the report they fix (panelParts).
function verdictsSectionHtml(detail) {
  return section(`Fix of the findings <span>${detail.verdicts.length}</span> · job ${esc(detail.verdicts_job)}`, null,
    verdictsHtml(detail.verdicts));
}

// A fix job's fix (address or findings): its files, the protected ones, its lint, whether it was pushed, and the
// patch. Pushing is done here or by replying "push" in Telegram.
function fixHtml(detail) {
  const fix = detail.fix;
  if (!fix) return '';
  const rows = fix.files.map(f => `<tr><td><code>${esc(f.path)}</code></td><td>+${esc(f.added)}</td>
    <td>−${esc(f.deleted)}</td></tr>`).join('');
  const pushed = detail.pushed_sha
    ? `Pushed <code>${esc(detail.pushed_sha.slice(0, 9))}</code>` : 'Not pushed yet: push here or in Telegram.';
  const guarded = fix.protected.length
    ? `<div class="review-body">Protected files, pushed only on "push anyway": ${esc(fix.protected.join(', '))}</div>` : '';
  const patch = detail.fix_patch == null ? '' : details('patch', false, 'Patch',
    `<pre class="report-content">${esc(detail.fix_patch)}</pre>`, 'review-raw');
  const linted = !fix.lint || fix.lint.result !== 'passed' ? ''
    : fix.lint.elsewhere ? 'lint passed on its changes, ' : 'lint passed, ';
  const checked = `${linted}not built or tested by Cleave`;
  return section('Fix', fix.files.length, `<div class="reviews-sub">${pushed} · ${checked}</div>
    ${guarded}${lintHtml(fix.lint)}${actionBarHtml('fix', prActions(detail).fix)}
    <div class="reviews-table-wrap"><table class="review-jobs">
    <thead><tr><th>File</th><th>Added</th><th>Deleted</th></tr></thead><tbody>${rows}</tbody></table></div>${patch}`);
}

// One post: its state, then kind · event · numbers · comments · head · time, its links (postLinkHtml: to the forge
// of the PR at `prUrl` only) and its error.
function postHtml(post, prUrl, forge) {
  const n = post.numbers.length;
  // fmtIso escapes a stamp it cannot parse.
  const meta = [
    esc(post.kind), esc(post.event),
    n ? `${n === 1 ? 'number' : 'numbers'} ${esc(post.numbers.join(', '))}` : '',
    `${esc(post.comments)} comment${post.comments === 1 ? '' : 's'}`,
    `at <code>${esc(post.head)}</code>`,
    `<time datetime="${esc(post.created_at)}" title="${fmtIso(post.created_at)}">${esc(timeAgo(post.created_at))}</time>`,
  ].filter(Boolean).join(' · ');
  const links = post.urls.map((url, i) => postLinkHtml(post, url, i, prUrl, forge)).join('');
  return `<li class="review-post">
    <div class="review-post-line">${stateDot(post.state, post.state)}<span class="reviews-sub">${meta}</span></div>
    ${links ? `<div class="review-post-links">${links}</div>` : ''}
    ${post.error ? `<div class="review-body">${esc(post.error)}</div>` : ''}
  </li>`;
}

// What Cleave posted, from Telegram or here, newest first; links to the forge of the PR at `prUrl`.
function postsHtml(posts, prUrl, forge) {
  if (!posts.length) {
    return section('Posts', null,
      '<div class="reviews-empty">Nothing posted yet. Post here or by replying to the review in Telegram.</div>');
  }
  return section('Posts', posts.length,
    `<ul class="review-posts">${posts.map(post => postHtml(post, prUrl, forge)).join('')}</ul>`);
}

// Why a PR has no report yet, from its newest job.
function noReportText(pr, jobs) {
  const job = jobs[0];
  if (!job) {
    if (pr && pr.large) return `No report: ${pr.changed_files} files, so no automatic review.`;
    return pr && pr.skipped ? 'No report: this head is skipped.' : 'No report yet.';
  }
  const what = { recheck: 're-check', address: 'run on your threads', findings: 'fix of the findings' }[job.kind]
    || 'review';
  if (job.state === 'queued') return `No report yet: the ${what} is queued.`;
  if (job.state === 'running') return `No report yet: the ${what} is running.`;
  if (job.state === 'deferred') return `No report yet: deferred until ${localTime(job.retry_at)}.`;
  if (job.state === 'failed') return `No report: failed: ${job.reason}`;
  return `No report: the ${what} ended ${job.state}.`;
}

function durationText(seconds) {
  if (seconds == null) return '';
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
}

function jobRowHtml(job) {
  // fmtIso escapes a stamp it cannot parse.
  const nextTry = job.state === 'deferred' && job.retry_at ? ` next try ${fmtIso(job.retry_at)}` : '';
  const reason = [job.reason, ...job.notes].filter(Boolean).map(esc).join('<br>');
  const cost = job.finished_at ? `$${Number(job.cost_usd).toFixed(2)}` : '';
  return `<tr>
    <td>${esc(job.kind)}</td>
    <td>${stateDot(job.state, job.state)}${nextTry}</td>
    <td>${reason}</td>
    <td><code>${esc(job.head)}</code></td>
    <td>${esc(timeAgo(job.started_at))}</td>
    <td>${esc(durationText(job.duration_s))}</td>
    <td>${esc(cost)}</td>
    <td>${esc(job.message_ids.join(', '))}</td>
  </tr>`;
}

function jobsHtml(jobs) {
  if (!jobs.length) return section('Jobs', null, '<div class="reviews-empty">No jobs.</div>');
  return section('Jobs', jobs.length, `<div class="reviews-table-wrap"><table class="review-jobs">
    <thead><tr>
      <th>Kind</th><th>State</th><th>Reason</th><th>Head</th><th>Started</th><th>Duration</th>
      <th>Cost (API-equivalent)</th><th>Telegram messages</th>
    </tr></thead>
    <tbody>${jobs.map(jobRowHtml).join('')}</tbody>
  </table></div>`);
}

function panelBodyHtml(pr, detail) {
  // A re-check (or an address job, with its fix) newer than the report shows its replies instead of the findings;
  // a findings job's verdicts and fix go under the report they fix (panelParts).
  const parts = panelParts(detail);
  const fix = parts.fix ? fixHtml(detail) : '';
  const main = parts.view === 'replies' ? repliesHtml(detail) + fix
    : parts.view === 'report' ? reportHtml(detail) + (parts.verdicts ? verdictsSectionHtml(detail) : '') + fix
      : section('', null, `<div class="review-empty">${esc(noReportText(pr, detail.jobs))}</div>`);
  const raw = detail.report_text == null ? '' : section('', null, details('raw', false,
    `Raw report · job ${esc(detail.report_job)}`, `<pre class="report-content">${esc(detail.report_text)}</pre>`,
    'review-raw'));
  panelDetail = detail;
  // The PR's URL from the board, else from its stored row: a post links to that PR's forge only.
  const prUrl = (pr || detail.row || {}).url || '';
  return resultHtml(openPr) + commandHtml(detail) + main + postsHtml(detail.posts, prUrl, forgeOf(openPr.scope).forge)
    + jobsHtml(detail.jobs) + raw;
}

// A side panel beside the list; a modal dialog where it covers the screen.
function setPanelRole(panel, target) {
  if (PHONE.matches) {
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-modal', 'true');
    panel.setAttribute('aria-labelledby', 'review-panel-title');
    panel.removeAttribute('aria-label');
  } else {
    panel.setAttribute('role', 'complementary');
    panel.setAttribute('aria-label', `Pull request ${prRef(target.scope, target.number)}`);
    panel.removeAttribute('aria-modal');
    panel.removeAttribute('aria-labelledby');
  }
}

async function paintPanel(view) {
  const panel = view.querySelector('.review-panel');
  const target = openPr;
  const seq = ++panelLoads;
  view.classList.toggle('has-panel', Boolean(target));
  if (!target) {
    panel.hidden = true;
    panel.innerHTML = '';
    delete panel.dataset.pr;  // a PR opened again is drawn afresh
    return;
  }
  const key = rowKey(target.scope, target.number);
  if (panel.dataset.pr !== key) {  // another PR: its header at once, its body once loaded
    panel.dataset.pr = key;
    panel.hidden = false;
    panel.innerHTML = panelHeadHtml(target, findPr(target))
      + section('', null, '<div class="reviews-empty">Loading…</div>');
    panel.scrollTop = 0;
  }
  setPanelRole(panel, target);
  let detail, error;
  try {
    detail = await loadReviewDetail(target.scope, target.number);
  } catch (e) {
    error = e;
  }
  if (seq !== panelLoads || !view.isConnected) return;  // closed, another PR opened or a newer load meanwhile
  panel.querySelectorAll('details[data-key]').forEach(d => { panelOpen[d.dataset.key] = d.open; });
  const pr = findPr(target);
  redraw(panel, panelHeadHtml(target, pr) + (error
    ? section('', null, `<div class="reviews-error">Error: ${esc(String(error))}</div>`)
    : panelBodyHtml(pr, detail)));
  if (running.has(rowKey(target.scope, target.number))) lockPanel(panel);
}

// Opening moves the focus to the panel's Back; closing returns it to the row.
function openRow(view, row) {
  openPr = { scope: row.dataset.scope, number: Number(row.dataset.number) };
  focusKey = row.dataset.reviewRow;
  panelOpen = {};
  ticked = { finding: new Set(), reply: new Set() };
  for (const [key, shown] of results) if (key !== focusKey && !shown.card) results.delete(key);
  cmdText = '';
  markRows(view);
  paintPanel(view);  // its header is drawn before it awaits the detail
  view.querySelector('.review-panel [data-review-close]').focus();
}

function closePanel(view) {
  const key = openKey();  // none: a node change closed the PR and the panel is not redrawn yet
  openPr = null;
  delete view.querySelector('.review-panel').dataset.pr;
  markRows(view);
  paintPanel(view);
  if (key) view.querySelector(`[data-review-row="${CSS.escape(key)}"]`)?.focus();
}

// ── Events ──

// A line in the view's status region: what an action did, or why it failed.
function showStatus(view, text, failed) {
  const status = view.querySelector('.reviews-status');
  status.textContent = text;
  status.classList.toggle('is-error', failed);
  clearTimeout(statusTimer);
  statusTimer = setTimeout(() => { status.textContent = ''; }, failed ? 10000 : 6000);
}

// What a button queued: "a review", "a self-review", "a fix" or "a fix of the findings".
const queuedWhat = action => (action.startsWith('fix-findings') ? 'a fix of the findings'
  : action.startsWith('fix') ? 'a fix' : action.startsWith('self') ? 'a self-review' : 'a review');

// `inPanel` is asked at the click: a refresh while a confirmation is open replaces the button.
async function runAction(view, btn, inPanel) {
  const { reviewAction, scope, number } = btn.dataset;
  const skip = reviewAction === 'skip';
  const name = btn.textContent.trim().replace(/…$/, '');
  const pr = findPr({ scope, number: Number(number) });
  const ref = prRef(scope, number);
  btn.disabled = true;
  btn.textContent = skip ? 'Skipping…' : 'Queuing…';
  let text, failed = false;
  try {
    const answer = await CALLS[reviewAction](scope, Number(number));
    text = skip ? `Skipped this head of ${ref}${pr ? ` (${pr.head})` : ''}`
      : `Queued ${queuedWhat(reviewAction)} of ${ref} at ${answer.job.head}`;
  } catch (err) {
    text = `${name} of ${ref} failed: ${err.message}`;
    failed = true;
  }
  if (!view.isConnected) return;  // the operator left the Reviews view meanwhile: nothing to show it in
  showStatus(view, text, failed);
  // The card shows it too: the status line is at the top of the page and goes after a few seconds.
  const key = rowKey(scope, Number(number));
  results.set(key, { key, state: failed ? 'failed' : skip ? 'skipped' : 'queued', text, card: true });
  await renderReviews();
  // The clicked button lost the focus (disabled, then redrawn as Queued or gone): the panel's Back for a
  // button in the panel, else the PR's row.
  if (!view.contains(document.activeElement)) {
    const back = inPanel && openPr && view.querySelector('.review-panel [data-review-close]');
    (back || view.querySelector(`[data-review-row="${CSS.escape(rowKey(scope, Number(number)))}"]`))?.focus();
  }
}

// The panel's buttons and fields wait while a request runs (the panel's Back stays).
function lockPanel(panel) {
  panel.querySelectorAll('button:not([data-review-close]), input').forEach(el => { el.disabled = true; });
}

// A free-text answer the model understood: the operator says Yes or No to its question. It may come while another PR's
// panel is open, so it names its PR, and it takes the focus (Enter must not press a button behind it).
function askConfirmation(answer, target) {
  const repo = repos.length > 1 ? `${target.scope.split('/').pop()} ` : '';
  return new Promise((resolve, reject) => {
    const send = yes => reviewConfirm(answer.confirmation, yes).then(resolve, reject);
    showConfirmDialog(`Confirm on ${repo}${prRef(target.scope, target.number)}`, esc(answer.question), 'Yes',
      () => send(true), () => send(false));
    [...document.querySelectorAll('.dialog-overlay')].pop()?.querySelector('#dlg-cancel')?.focus();
  });
}

// One push, post or typed command on a job of `target`. It can push to the forge or post a public review, so that PR's
// main button and panel wait for the answer, its card saying so; every other PR's act meanwhile. Then the board reloads.
// `card`: a main button's, whose result its card shows.
async function runCommand(view, target, jobId, body, card = false) {
  const key = rowKey(target.scope, target.number);
  if (!start(view, target)) return;
  let shown;
  try {
    let answer = await reviewAction(target.scope, target.number, jobId, body);
    if (answer.state === 'confirm') answer = await askConfirmation(answer, target);
    shown = { key, state: answer.state, text: (answer.texts || []).join('\n'), card };
    // The panel may show another PR by now: its ticks and command text are that PR's.
    if (openKey() === key && answer.state !== 'refused') ticked = { finding: new Set(), reply: new Set() };
    if (openKey() === key && body.text != null) cmdText = '';
  } catch (err) {
    shown = { key, state: 'failed', text: String(err.message || err), card };
  }
  await finish(key, shown);
}

// An action on `target` starts: false (said on its card) while one on that PR waits for its answer. Its card and, when
// open, its panel show that it works.
function start(view, target) {
  const key = rowKey(target.scope, target.number);
  if (running.has(key)) {
    busy(target);
    return false;
  }
  running.add(key);
  try {  // painting only: the action runs and finish() clears `running` whatever it throws
    paintList(view);
    if (openKey() === key) {
      lockPanel(view.querySelector('.review-panel'));
      paintPanel(view);  // its result line says it works
    }
  } catch (err) {
    console.error(err);
  }
  return true;
}

// The action on `key` answered: its result, then the board reloads. A panel action whose panel shows another PR by now
// answers on its card. The Reviews view showing now is repainted, a new one too if the operator left and came back
// meanwhile; none is mounted over another view.
async function finish(key, shown) {
  running.delete(key);
  results.set(key, openKey() === key || shown.card ? shown : { ...shown, card: true });
  if (document.getElementById('content')?.querySelector(OWN_VIEW)) await renderReviews();
}

async function runPanelCommand(view, jobId, body) {
  if (openPr) await runCommand(view, openPr, jobId, body);
}

// The question before Post review… on `forge`: the event the post carries, of those the forge offers (Comment
// checked, as in the panel; also for a suggested request for changes on GitLab, as Telegram does), and the report's
// suggestion.
function eventPickHtml(detail, forge) {
  const report = detail.report || {};
  const suggested = report.event ? `<div class="reviews-sub">Suggested: ${esc(suggestedText(report.event, forge))}${
    report.event_reason ? ` · ${esc(report.event_reason)}` : ''}</div>` : '';
  const events = eventsFor(forge);
  return `<p>Posts every confirmed finding and question of the review to ${esc(forge)} as:</p>
    <fieldset class="review-event-pick">${events.map(([value, name]) => `<label><input type="radio" name="main-event"
      value="${value}"${value === 'COMMENT' ? ' checked' : ''}> ${name}</label>`).join('')}</fieldset>${suggested}`;
}

// The main buttons of a move on the forge (reviews-board.js turnMove), which go to /api/reviews/pr-move.
const FORGE_MOVES = ['rerequest', 'request', 'ready', 'merge', 'rerun'];

// A press on a PR whose push, post or move waits for its answer: its card already says it works; the status line
// says this press did nothing, never dropped in silence.
function busy(target) {
  const view = document.querySelector(OWN_VIEW);
  if (view) {
    showStatus(view, `${prRef(target.scope, target.number)} is still working: wait for its answer, then try again.`, true);
  }
}

// One move on the forge on `target`: that PR's main button and panel wait for the answer, which its card shows; then the
// board reloads (the server polls the repo soon after a move, so the card's line follows within a minute).
async function runMove(view, target, body) {
  const key = rowKey(target.scope, target.number);
  if (!start(view, target)) return;
  let shown;
  try {
    const answer = await prMove(target.scope, target.number, body);
    shown = { key, state: answer.state, text: answer.text, card: true };
  } catch (err) {
    shown = { key, state: 'failed', text: String(err.message || err), card: true };
  }
  await finish(key, shown);
}

// A forge move's button: Re-request, Ready for review and Re-run CI run at once; Request review… and Merge… ask
// first, in a dialog whose data (who to ask, the merge methods) is read at the click. The PR, its reviewers and its
// head are taken at the click: a refresh while the dialog is open changes nothing that is sent.
async function onPrMove(view, btn) {
  const target = { scope: btn.dataset.scope, number: Number(btn.dataset.number) };
  const key = rowKey(target.scope, target.number);
  const kind = btn.dataset.mainMove;
  const pr = findPr(target);
  const { forge, sign } = forgeOf(target.scope);
  if (kind === 'rerequest') {
    runMove(view, target, { move: 'request_review', reviewers: (pr && pr.rerequest) || [] });
    return;
  }
  if (kind === 'ready') {
    runMove(view, target, { move: 'ready' });
    return;
  }
  if (kind === 'rerun') {  // at the head the card shows: a push since, and nothing is pushed
    runMove(view, target, { move: 'rerun_ci', head: pr ? pr.head : '' });
    return;
  }
  const label = btn.textContent.trim().replace(/…$/, '');
  const head = pr ? pr.head : '';
  btn.disabled = true;
  let data = null;
  try {
    data = kind === 'request' ? await reviewCandidates(target.scope, target.number) : await mergeOptions(target.scope);
  } catch (err) {
    results.set(key, { key, state: 'failed', text: String(err.message || err), card: true });
  }
  if (!view.isConnected) return;
  if (data && kind === 'merge' && !data.methods.length) {
    results.set(key, { key, state: 'refused', text: `${forge} allows no merge method in this repo.`, card: true });
    data = null;
  }
  if (!data) {
    await renderReviews();
    return;
  }
  btn.disabled = running.has(key);
  let dialog;
  const bodyHtml = kind === 'request' ? candidatesHtml(data.candidates, forge)
    : mergeHtml(target.number, data, forge, sign);
  showConfirmDialog(label, bodyHtml, label, () => {
    if (kind === 'request') {
      const checked = [...dialog.querySelectorAll('input[name="reviewer"]:checked')].map(input => input.value);
      const other = dialog.querySelector('input[name="reviewer-other"]').value;
      return runMove(view, target, { move: 'request_review', reviewers: pickedReviewers(checked, other) });
    }
    const method = dialog.querySelector('input[name="merge-method"]:checked');
    return runMove(view, target, { move: 'merge', method: method ? method.value : '', head });
  });
  dialog = [...document.querySelectorAll('.dialog-overlay')].pop();
  dialog.querySelector('#dlg-cancel')?.focus();  // Enter on the button behind it would open a second one
}

// A card's or the panel header's main button: a move on the forge (onPrMove), or Cleave's: the PR's detail, read at
// the click, gives its command (mainCommand). A push anyway (protected files or a failed lint) and a post of the
// review ask first.
async function onMainButton(view, btn) {
  if (running.has(rowKey(btn.dataset.scope, Number(btn.dataset.number)))) {
    busy({ scope: btn.dataset.scope, number: Number(btn.dataset.number) });
    return;
  }
  if (FORGE_MOVES.includes(btn.dataset.mainMove)) {
    onPrMove(view, btn);
    return;
  }
  const target = { scope: btn.dataset.scope, number: Number(btn.dataset.number) };
  const key = rowKey(target.scope, target.number);
  const label = btn.textContent.trim().replace(/…$/, '');
  btn.disabled = true;
  let detail;
  try {
    detail = await loadReviewDetail(target.scope, target.number);
  } catch (err) {
    results.set(key, { key, state: 'failed', text: String(err.message || err), card: true });
  }
  if (!view.isConnected) return;
  const main = detail ? mainCommand(btn.dataset.mainMove, detail) : null;
  if (typeof main === 'string') results.set(key, { key, state: 'refused', text: main, card: true });
  if (!main || typeof main === 'string') {
    await renderReviews();
    return;
  }
  btn.disabled = running.has(key);
  const send = command => runCommand(view, target, main.jobId, { command }, true);
  if (!main.pickEvent && !main.confirm) {
    send(main.command);
    return;
  }
  let dialog;
  const question = main.pickEvent ? eventPickHtml(detail, forgeOf(target.scope).forge) : esc(main.confirm);
  showConfirmDialog(label, question, label, () => {
    const picked = dialog.querySelector('input[name="main-event"]:checked');
    return send(main.pickEvent ? { ...main.command, event: picked ? picked.value : 'COMMENT' } : main.command);
  });
  dialog = [...document.querySelectorAll('.dialog-overlay')].pop();
  dialog.querySelector('#dlg-cancel')?.focus();  // Enter on the button behind it would open a second one
}

// A panel button: its command with the ticked rows and the event filled in.
function onPanelButton(view, btn) {
  const [group, index] = btn.dataset.prBtn.split(':');
  const actions = prActions(panelDetail);
  const button = actions[group][Number(index)];
  const jobId = panelDetail[group === 'report' ? 'report_job' : group === 'replies' ? 'replies_job' : 'fix_job'];
  const send = () => {
    const command = resolveCommand(button.command, {
      numbers: [...ticked[group === 'report' ? 'finding' : 'reply']], event: panelEvent(),
    });
    if (!command) {
      results.set(openKey(), { key: openKey(), state: 'refused', text: 'Tick at least one row first.' });
      paintPanel(view);
      return;
    }
    runPanelCommand(view, jobId, { command });
  };
  if (button.confirm) {
    showConfirmDialog(button.label.replace(/…$/, ''), esc(button.confirm), button.label.replace(/…$/, ''), send);
    document.querySelector('.dialog-overlay #dlg-cancel')?.focus();
  } else {
    send();
  }
}

function onChange(e) {
  const tick = e.target.closest('[data-tick]');
  if (tick) {
    ticked[tick.dataset.tick][tick.checked ? 'add' : 'delete'](Number(tick.value));
  } else if (e.target.name === 'review-event') {
    postEvent = e.target.value;
  }
}

function onSubmit(view, e) {
  const form = e.target.closest('[data-pr-cmd]');
  if (!form) return;
  e.preventDefault();
  const text = form.elements.text.value.trim();
  const jobId = prActions(panelDetail).commandJob;
  if (text && jobId) runPanelCommand(view, jobId, { text });
}

function onClick(view, e) {
  const prBtn = e.target.closest('[data-pr-btn]');
  if (prBtn) {
    onPanelButton(view, prBtn);
    return;
  }
  const mainBtn = e.target.closest('[data-main-move]');
  if (mainBtn) {
    onMainButton(view, mainBtn);
    return;
  }
  const action = e.target.closest('[data-review-action]');
  if (action) {
    const kind = action.dataset.reviewAction;
    const inPanel = action.closest('.review-panel') !== null;
    const pr = findPr({ scope: action.dataset.scope, number: Number(action.dataset.number) });
    // It replaces a report or a fix of the same commit, or starts a Claude fix: ask first.
    if ((kind.endsWith('-again') || kind === 'fix-findings') && pr) {
      const ask = againConfirm(pr, kind, forgeOf(action.dataset.scope).sign);
      showConfirmDialog(ask.title, ask.bodyHtml, ask.label, () => runAction(view, action, inPanel));
      // The dialog takes the focus: Enter on the button behind it would open a second one.
      document.querySelector('.dialog-overlay #dlg-cancel')?.focus();
    } else {
      runAction(view, action, inPanel);  // a PR that left the board: the server answers why
    }
    return;
  }
  if (e.target.closest('[data-review-close]')) {
    closePanel(view);
    return;
  }
  if (e.target.closest('a, button, input, summary')) return;
  const row = e.target.closest('[data-review-row]');
  if (row) openRow(view, row);
}

function moveFocus(view, step) {
  const rows = [...view.querySelectorAll('[data-review-row]')];
  if (!rows.length) return;
  const at = rows.findIndex(row => row.dataset.reviewRow === focusKey);
  const row = rows[at < 0 ? 0 : Math.min(Math.max(at + step, 0), rows.length - 1)];
  focusKey = row.dataset.reviewRow;
  markRows(view);
  row.focus();
}

// While the panel covers the screen, Tab cycles through its controls only.
function keepTabInPanel(view, e) {
  const panel = view.querySelector('.review-panel');
  const items = [...panel.querySelectorAll('a[href], button:not([disabled]), summary')];
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  const at = document.activeElement;
  if (!panel.contains(at) || at === (e.shiftKey ? first : last)) {
    e.preventDefault();
    (e.shiftKey ? last : first).focus();
  }
}

function onKey(e) {
  const view = document.querySelector(OWN_VIEW);
  if (!view || document.querySelector('.dialog-overlay, .modal:not(.hidden)')) return;
  const modal = openPr && PHONE.matches;
  if (e.key === 'Tab' && modal) {
    keepTabInPanel(view, e);
    return;
  }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.target.closest('input, textarea, select, [contenteditable]')) return;
  if (modal && e.key !== 'Escape') return;  // the list is behind the panel
  if (e.key === 'j' || e.key === 'k') {
    moveFocus(view, e.key === 'j' ? 1 : -1);
  } else if (e.key === 'Enter' && (e.target === document.body || e.target.matches('[data-review-row]'))) {
    e.preventDefault();  // else the key reaches Back, focused by openRow, and clicks it
    const row = view.querySelector(`[data-review-row="${CSS.escape(focusKey || '')}"]`);
    if (row) openRow(view, row);
  } else if (e.key === 'Escape' && openPr) {
    closePanel(view);
  } else if (e.key === '/') {
    e.preventDefault();
    view.querySelector('.reviews-search').focus();
  }
}

let keysBound = false;

function mount(content) {
  content.innerHTML = VIEW_HTML;
  const view = content.querySelector('.reviews-view');
  repos = [];
  openPr = null;
  focusKey = null;
  panelOpen = {};
  view.addEventListener('click', e => onClick(view, e));
  view.addEventListener('change', onChange);
  view.addEventListener('submit', e => onSubmit(view, e));
  view.addEventListener('input', e => { if (e.target.name === 'text') cmdText = e.target.value; });
  // An avatar's picture that does not load leaves its initials (an error does not bubble: capture it).
  view.addEventListener('error', e => {
    if (e.target instanceof HTMLImageElement && e.target.closest('.reviews-avatar')) e.target.remove();
  }, true);
  view.addEventListener('focusin', e => {
    const row = e.target.closest('[data-review-row]');
    if (row && row.dataset.reviewRow !== focusKey) {
      focusKey = row.dataset.reviewRow;
      markRows(view);
    }
  });
  view.querySelector('.reviews-search').addEventListener('input', () => paintList(view));
  if (!keysBound) {
    document.addEventListener('keydown', onKey);
    PHONE.addEventListener('change', () => {
      const panel = document.querySelector(`${OWN_VIEW} .review-panel`);
      if (panel && openPr) setPanelRole(panel, openPr);
    });
    keysBound = true;
  }
  return view;
}

export async function renderReviews() {
  const content = document.getElementById('content');
  // Auto-refresh and Refresh redraw the view in place: the open panel, its expanded findings, the
  // search text and the row focus stay. Once another view has replaced it, it starts afresh.
  const view = content.querySelector(OWN_VIEW) || mount(content);
  const seq = ++listLoads;
  let data, error;
  try {
    data = await loadReviews();
  } catch (e) {
    error = e;
  }
  if (seq !== listLoads || !view.isConnected) return;
  readFailed = Boolean(error);
  if (error) {
    // Nothing of the last answer stays beside the error (after a node change it would be another node's), and the
    // counts keep the last answer: no onRead.
    view.querySelector('.reviews-top').hidden = true;
    view.querySelector('.reviews-status-lines').innerHTML = '';
    view.querySelector('.reviews-tiles').innerHTML = '';
    clearSwitchPanel(view.querySelector('#switch-panel-container'));
    view.querySelector('.reviews-list').innerHTML =
      `<div class="state-msg reviews-error">Error: ${esc(error.message || String(error))}</div>`;
    // The panel still loads its own detail: after a command, it unlocks and shows the command's result.
    await paintPanel(view);
    return;
  }
  onRead(data);
  repos = data.repos;
  renderSwitchPanel(view.querySelector('#switch-panel-container'), 'reviews', node);
  paintList(view);
  await paintPanel(view);
}
