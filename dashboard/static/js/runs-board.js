// runs-board.js — the Tickets view's model: which column a skill run is in and in what order, a card's lines, its
// buttons, the card and the panel as HTML. Pure functions of the /api/runs cards: no DOM and no fetch, so Node can
// test them (tests/js/runs-board.test.mjs). runs.js draws the board and answers every press on its card.
// Every value of a card came from a session, a ticket or a forge: it is escaped, and every attribute is double-quoted
// (esc does not escape ').

import { esc } from './helpers.js';
import { resultLineHtml } from './reviews-board.js';
import { nodeHash } from './tree.js';

export { resultLineHtml };

export const COLUMNS = [{ key: 'todo', title: 'Unsorted' }, { key: 'progress', title: 'In progress' },
  { key: 'done', title: 'Done' }];

const STEPS = { read: 'the reader reads the plan', answer: 'the author answers', relay: 'the stop is on its way' };
const BUTTONS = [['approve', 'Approve'], ['drop', 'Drop'], ['close', 'Close'], ['take', 'Take again'],
  ['unsort', 'Back to Unsorted']];
const KEY = /^[A-Z][A-Z0-9_]*-[0-9]+$/;  // a Jira key, as the take route checks it

const ms = iso => Date.parse(iso) || 0;
const pad = n => String(n).padStart(2, '0');

// Only a web address goes into an href: a URL from a tracker or a forge could be anything.
const webUrl = url => (/^https?:\/\//.test(String(url ?? '')) ? String(url) : '');

// In progress: the runs that wait for the operator first, the longest wait on top, then the others, the oldest first.
// Done: the newest first.
export function boardColumns(cards) {
  const cols = { progress: [], done: [] };
  for (const card of cards) cols[card.column === 'done' ? 'done' : 'progress'].push(card);
  const you = card => (card.waits_for === 'you' ? 0 : 1);
  cols.progress.sort((a, b) => you(a) - you(b) || ms(a.since) - ms(b.since));
  cols.done.sort((a, b) => ms(b.since) - ms(a.since));
  return cols;
}

function localClock(iso) {
  const d = new Date(iso);
  return isNaN(d) ? '' : `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// The card's one line of state.
export function stateLine(card, now) {
  if (card.sending) return 'its message is going out to Telegram';
  switch (card.state) {
    case 'queued': return 'queued';
    case 'running':
      if (card.phase === 'review') {
        return card.review_step ? `plan review: ${STEPS[card.review_step] || card.review_step}` : 'plan review';
      }
      return card.phase ? `working: ${card.phase}` : 'working';
    case 'gates': return 'gates';
    case 'deferred': return localClock(card.retry_at) ? `deferred until ${localClock(card.retry_at)}` : 'deferred';
    case 'waiting': return 'asked you';
    case 'stopped': return card.reason ? `stopped: ${card.reason}` : 'stopped by the skill';
    case 'interrupted': return 'interrupted by a restart';
    case 'no_change': return card.outcome ? `no change: ${card.outcome}` : 'no change';
    // The PR's number is on the link line.
    case 'pr_open': return 'PR open';
    case 'dropped': case 'failed':
      // A reason that says how the run ended (`dropped by the operator`, `closed by the operator`) is said alone.
      if (/^(dropped|closed)\b/.test(card.reason)) return card.reason;
      return card.reason ? `${card.state}: ${card.reason}` : card.state;
    default: return String(card.state ?? '');
  }
}

function duration(since, now) {
  const t = Date.parse(since);
  if (isNaN(t)) return '';
  const minutes = Math.max(0, Math.floor((now - t) / 60000));
  if (minutes < 60) return `${minutes} min`;
  return minutes < 48 * 60 ? `${Math.floor(minutes / 60)} h` : `${Math.floor(minutes / 1440)} d`;
}

// Whose move it is and since when; '' for a Done card.
export function moveText(card, now) {
  const who = { you: 'waiting for you', cleave: 'working' }[card.waits_for];
  if (!who) return '';
  const since = duration(card.since, now);
  return since ? `${who} · ${since}` : who;
}

// Drop's confirmation: it is asked before every Drop, whatever the list says the card offers. Back to Unsorted and
// Move ask too: both end the run and write to the ticket.
export const dropConfirm = ticket => `Drop ${ticket}? Nothing more is pushed.`;
export const unsortConfirm = ticket => `Send ${ticket} back to Unsorted? This run ends and the ticket goes back as it was before Cleave took it.`;
export const moveConfirm = (ticket, repo) => `Move ${ticket} to ${repo}? This run ends and a new run starts there.`;
const CONFIRMS = { drop: dropConfirm, unsort: unsortConfirm };

// The card's buttons, from what the server offers. A reply is the panel's box, not a button.
export function buttonsOf(card) {
  const offers = card.offers || [];
  return BUTTONS.filter(([action]) => offers.includes(action)).map(([action, label]) => (CONFIRMS[action]
    ? { action, label, confirm: CONFIRMS[action](card.ticket_id) } : { action, label }));
}

// The run's PR: the Reviews view at its repo when reviewer mode serves it, else the PR on the forge, else its number
// with no link (no web address); null without a PR.
export function prLink(card) {
  if (!card.pr_number) return null;
  if (card.pr_in_reviews) {
    const [org, repo] = card.scope.split('/');
    return { href: nodeHash('reviews', { org, repo }), text: `PR #${card.pr_number} → Reviews` };
  }
  return { href: webUrl(card.pr_url), text: `PR #${card.pr_number}` };
}

function linkHtml(cls, href, text, fk) {
  if (!href) return `<span class="${cls}">${esc(text)}</span>`;
  const external = href.startsWith('#') ? '' : ' target="_blank" rel="noopener noreferrer"';
  return `<a class="${cls}" href="${esc(href)}"${external} data-fk="${esc(fk)}">${esc(text)}</a>`;
}

// Move: one target is a plain button naming it; several are a select of them (the one chosen, `repo`, kept across
// redraws) and a Move button, disabled until a target is chosen. '' when the card does not offer a move.
function moveHtml(card, where, repo) {
  const targets = card.targets || [];
  if (!(card.offers || []).includes('move') || !targets.length) return '';
  const several = targets.length > 1;
  const to = several ? (targets.includes(repo) ? repo : '') : targets[0];
  const choice = several ? `<select class="runs-todo-repo" data-run-move-repo data-run-id="${esc(card.id)}"
    data-fk="${where}:move-repo:${esc(card.id)}" aria-label="Move to">
    <option value=""${to ? '' : ' selected'} disabled>repo…</option>${targets.map(t => `<option value="${esc(t)}"${
    t === to ? ' selected' : ''}>${esc(t)}</option>`).join('')}</select>` : '';
  return `${choice}<button class="reviews-btn" data-run-act="move" data-run-id="${esc(card.id)}"
    data-version="${esc(card.version)}" data-repo="${esc(to)}" data-ticket="${esc(card.ticket_id)}"${to ? '' : ' disabled'}
    data-fk="${where}:move:${esc(card.id)}">${several ? 'Move' : `Move to ${esc(to)}`}</button>`;
}

function buttonsHtml(card, where, repo) {
  return buttonsOf(card).map(b => `<button class="reviews-btn${b.action === 'approve' ? ' primary' : ''}"
    data-run-act="${b.action}" data-run-id="${esc(card.id)}" data-version="${esc(card.version)}"${
      b.confirm ? ` data-ticket="${esc(card.ticket_id)}"` : ''}
    data-fk="${where}:${b.action}:${esc(card.id)}">${esc(b.label)}</button>`).join('') + moveHtml(card, where, repo);
}

// The line's colour: whose move it is, or how the run ended.
function tone(card) {
  if (card.state === 'pr_open') return 'is-pr';
  if (card.state === 'failed' || card.state === 'dropped') return `is-${card.state}`;
  if (card.waits_for === 'you') return 'is-you';
  return card.state === 'queued' || card.state === 'deferred' ? `is-${card.state}` : 'is-running';
}

function linesHtml(card, now) {
  const pr = prLink(card);
  return `<div class="reviews-jobline runs-state ${tone(card)}"><span class="reviews-dot"></span><span>${
    esc(stateLine(card, now))}</span></div>${
    pr ? `<div class="runs-pr">${linkHtml('reviews-num', pr.href, pr.text, `pr:${card.id}`)}</div>` : ''}`;
}

// A result as its card shows it: the first line only (the panel shows it whole).
function cardResult(result) {
  const [first, ...rest] = String(result.text ?? '').split('\n');
  return { ...result, text: rest.some(line => line.trim()) ? `${first} …` : first };
}

function since(card, now) {
  const move = moveText(card, now);
  if (move) return move;
  const ago = duration(card.since, now);
  return ago ? `${ago} ago` : '';
}

// One card. `view`: {now, result (the last press's {state, text} on this card, or Working… while it waits), repo (the move
// target chosen on it)}.
export function cardHtml(card, view) {
  const url = webUrl(card.ticket_url);
  const buttons = buttonsHtml(card, 'card', view.repo);
  const result = view.result ? resultLineHtml(cardResult(view.result)) : '';
  return `<article class="reviews-card runs-card" tabindex="0" data-run-card="${esc(card.id)}" data-fk="row:${esc(card.id)}">
    <div class="reviews-card-head">${linkHtml('reviews-ticket', url, card.ticket_id, `tk:${card.id}`)}<span
      class="reviews-flag">${esc(card.skill)}</span></div>
    <div class="reviews-card-title">${linkHtml('runs-title', url, card.summary || card.ticket_id, `title:${card.id}`)}</div>
    ${linesHtml(card, view.now)}
    <div class="reviews-card-foot"><span class="reviews-move">${esc(since(card, view.now))}</span></div>
    ${result}${buttons ? `<div class="runs-actions">${buttons}</div>` : ''}
  </article>`;
}

function whenText(iso) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return String(iso ?? '');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${localClock(iso)}`;
}

function factsHtml(detail) {
  const facts = [
    ['Skill', detail.skill], ['Model', detail.model], ['Phase', detail.phase], ['Turns', detail.turns],
    ['Tokens', `${detail.tokens_in ?? 0} in · ${detail.tokens_out ?? 0} out`], ['Started', whenText(detail.started_at)],
    ['Repo', detail.scope], ['Notes', detail.notes_dir],
  ].filter(([, value]) => value !== '' && value != null);
  return `<dl class="runs-facts">${facts.map(([name, value]) => `<dt>${name}</dt><dd>${esc(value)}</dd>`).join('')}</dl>`;
}

// The reply box's draft, {text, version}: the version is the one the panel showed when its first character was typed,
// so a reply typed against one question is never sent as the answer to a newer one (the server refuses it as stale).
// An emptied box starts afresh.
export function nextDraft(draft, text, shown) {
  if (!text) return { text: '', version: '' };
  return { text, version: draft.text && draft.version ? draft.version : shown };
}

// The version a Send goes with: the draft's, or the one shown when the draft has none (after a refusal).
export const replyVersion = (draft, shown) => draft.version || shown;

// The draft after the reply's answer: taken, the box empties; refused (stale, or the run moved on), the text stays and
// the next Send goes with `version`, the refusal's card's (the run as the operator saw it with the refusal), or the
// version shown then when the refusal came without a card; a failed request keeps it as it was.
export function draftAfterAnswer(draft, state, version) {
  if (state === 'done') return { text: '', version: '' };
  return state === 'refused' ? { text: draft.text, version: version || '' } : draft;
}

// A focused box's caret, selection and scroll, {start, end, scrollTop}, put back after a redraw: within the text
// redrawn (`length`, its length), so a redraw never moves the place the operator types at.
export function caretAfter({ start, end, scrollTop, length }) {
  const within = n => Math.max(0, Math.min(n, length));
  return { start: within(start), end: within(Math.max(start, end)), scrollTop };
}

// The panel of one run, from its detail. `view`: {now, result (the last press's, all of it), repo (the move target chosen), draft (the reply box's
// {text, version}, kept across redraws)}.
export function panelHtml(detail, view) {
  const url = webUrl(detail.ticket_url);
  const buttons = buttonsHtml(detail, 'panel', view.repo);
  const message = detail.has_text && detail.text
    ? `<pre class="report-content">${esc(detail.text)}</pre>${detail.shown_at
      ? `<div class="reviews-sub">sent ${esc(whenText(detail.shown_at))}</div>` : ''}`
    : '<div class="reviews-empty">No copy is kept here: the message is in Telegram.</div>';
  const newer = detail.sending
    ? '<div class="reviews-sub">A newer message is going out to Telegram and is not shown here yet.</div>' : '';
  const reply = (detail.offers || []).includes('reply')
    ? `<div class="review-sec"><h4>Reply</h4><form class="runs-reply" data-run-reply="${esc(detail.id)}"
      data-version="${esc(detail.version)}">
      <textarea class="reviews-search" name="reply" rows="3" data-fk="reply:${esc(detail.id)}"
        aria-label="Reply to the session">${esc(view.draft?.text || '')}</textarea>
      <button class="reviews-btn primary" type="submit">Send</button></form></div>` : '';
  return `<div class="review-panel-head">
    <div class="review-panel-row"><button class="reviews-btn ghost" data-run-close data-fk="close">← Back</button>
      ${linkHtml('reviews-ticket', url, detail.ticket_id, `tk:panel:${detail.id}`)}<span class="reviews-flag">${
      esc(detail.skill)}</span></div>
    <h3 class="review-panel-title" id="run-panel-title">${esc(detail.summary || detail.ticket_id)}</h3>
    ${linesHtml(detail, view.now)}
    <div class="review-panel-row"><span class="review-panel-move">${esc(since(detail, view.now))}</span>
      <span class="review-spacer"></span>${buttons ? `<div class="runs-actions">${buttons}</div>` : ''}</div>
  </div>
  ${view.result ? `<div class="review-sec">${resultLineHtml(view.result)}</div>` : ''}
  <div class="review-sec"><h4>The newest message</h4>${newer}${message}</div>
  ${reply}
  <div class="review-sec"><h4>Facts</h4>${factsHtml(detail)}</div>`;
}

// The keys typed in the take field: split on commas, spaces and new lines, upper-cased, each once; junk dropped.
export function takeKeys(text) {
  const keys = String(text ?? '').split(/[\s,;]+/).map(key => key.toUpperCase()).filter(key => KEY.test(key));
  return [...new Set(keys)];
}

// The take route's answer under the field: the keys taken, then each refusal as the server worded it.
export function takeAnswerHtml(answer) {
  const taken = answer.taken || [];
  return (taken.length ? resultLineHtml({ state: 'taken', text: taken.join(', ') }) : '')
    + (answer.refused || []).map(line => resultLineHtml({ state: 'refused', text: line })).join('');
}

// ── the Unsorted column (`todo` inside): the operator's assigned tickets that Cleave does not take (/api/runs `todo`) ──

// When the project's list was read, or why the last read failed.
export function todoReadLine(project, now) {
  const ago = duration(project.read_at, now);
  const when = ago === '0 min' ? 'just now' : `${ago} ago`;
  if (project.error) return project.read_at ? `Jira not read: ${project.error} (list from ${when})` : `Jira not read: ${project.error}`;
  return ago ? `read ${when}` : '';
}

// One To do card. `view`: {result: the last press's {state, text}, or Working… while it waits; repo: the one chosen;
// node: the tree's selected node}. On a repo node a Take that goes into another repo names it beside the button: a
// card offering one repo has no picker to show it.
export function todoCardHtml(card, project, view) {
  const url = webUrl(card.url);
  const fk = `todo:${project}:${card.key}`;
  const facts = [card.status, card.priority, card.issue_type].filter(Boolean).join(' · ');
  const offers = card.offers || [];
  let action = '';
  const hide = card.answered ? '' : `<button class="reviews-btn ghost" data-todo-hide data-project="${esc(project)}"
    data-key="${esc(card.key)}" data-fk="${esc(fk)}:hide">Hide</button>`;
  if (card.answered) {
    action = '';   // its press was answered and it left the list: the answer stays until the list is read again
  } else if (card.blocked) {
    action = `<div class="reviews-card-line">${esc(`labelled for ${card.blocked}, which is not on the skill flow`)}</div>`;
    action += `<div class="runs-actions">${hide}</div>`;
  } else if (offers.length) {
    const several = offers.length > 1;
    const repo = several ? (offers.includes(view.repo) ? view.repo : '') : offers[0];
    const choice = several ? `<select class="runs-todo-repo" data-todo-repo data-fk="${esc(fk)}:repo" aria-label="Repo">
      <option value=""${repo ? '' : ' selected'} disabled>repo…</option>${offers.map(o => `<option value="${esc(o)}"${
      o === repo ? ' selected' : ''}>${esc(o)}</option>`).join('')}</select>` : '';
    const here = view.node?.repo && view.node.org === project ? view.node.repo : '';
    const into = here && repo && repo !== here ? repo : '';
    action = `<div class="runs-actions">${choice}<button class="reviews-btn primary" data-todo-take
      data-project="${esc(project)}" data-key="${esc(card.key)}" data-repo="${esc(repo)}"${repo ? '' : ' disabled'}${
      into ? ` aria-label="Take into ${esc(into)}"` : ''}
      data-fk="${esc(fk)}:take">Take</button>${
      into ? `<span class="runs-todo-into">into ${esc(into)}</span>` : ''}${hide}</div>`;
  } else {
    action = `<div class="runs-actions">${hide}</div>`;
  }
  const result = view.result ? resultLineHtml(cardResult(view.result)) : '';
  return `<article class="reviews-card runs-card runs-todo" data-todo-card="${esc(project)}:${esc(card.key)}">
    <div class="reviews-card-head">${linkHtml('reviews-ticket', url, card.key, `${fk}:key`)}</div>
    <div class="reviews-card-title">${linkHtml('runs-title', url, card.summary || card.key, `${fk}:title`)}</div>
    ${facts ? `<div class="reviews-card-line">${esc(facts)}</div>` : ''}
    ${result}${action}
  </article>`;
}

// The lists with the cards whose Take was answered but that left the list (claimed by the press): each is kept, after
// the listed ones, until its project's list is read again, so its answer stays readable. `kept`: by card id,
// {project, read_at (of the list it was pressed on), card}.
export function todoWithAnswered(projects, kept) {
  return projects.map(p => {
    const listed = new Set(p.cards.map(c => c.key));
    const extra = [...kept.values()]
      .filter(k => k.project === p.project && k.read_at === p.read_at && !listed.has(k.card.key))
      .map(k => ({ ...k.card, answered: true }));
    return extra.length ? { ...p, cards: [...p.cards, ...extra] } : p;
  });
}

// The results of To do cards (`reads`: by card id, {project, read_at of the list it was pressed on}) that a newer read
// of their project, or its absence, has made stale: the list says what is true now. Not a card whose press still waits
// for its answer (`pending`: ids): its entry is held by the list known when the answer arrives (asAnswered).
export function staleTodo(reads, lists, pending = new Set()) {
  const readAt = new Map(lists.map(p => [p.project, p.read_at]));
  return [...reads].filter(([id, r]) => !pending.has(id) && readAt.get(r.project) !== r.read_at).map(([id]) => id);
}

// An entry of a To do press ({project, read_at, …}) held by the read_at of its project's list known when the answer
// arrived ('' with no list), not the one pressed on: a read while the press waited would make its answer stale at once.
export function asAnswered(entry, lists) {
  return { ...entry, read_at: lists.find(p => p.project === entry.project)?.read_at ?? '' };
}

// The project's hidden tickets (`hidden`: absent in an older answer) with those unhidden since its list was read
// (`kept`: by card id, {project, read_at, card}), after them and marked answered, so the Unhide's answer stays readable
// until the list is read again.
export function hiddenWithAnswered(project, readAt, hidden, kept) {
  hidden = hidden || [];
  const listed = new Set(hidden.map(h => h.key));
  const extra = [...kept.values()]
    .filter(k => k.project === project && k.read_at === readAt && !listed.has(k.card.key))
    .map(k => ({ ...k.card, answered: true }));
  return [...hidden, ...extra];
}

// The Hidden section under an organization's Unsorted list: collapsed (`open` keeps it open across redraws), each
// hidden ticket with Unhide and the last press's answer (`results`: by card id, a Map of {state, text}); an unhidden one
// (answered) with its answer alone. '' for none. Hidden tickets are not counted anywhere but in the section's title.
export function hiddenHtml(project, hidden, open, results) {
  if (!hidden || !hidden.length) return '';
  const rows = hidden.map(h => {
    const res = results.get(`todo:${project}:${h.key}`);
    return `<div class="runs-hidden-row">
    <div class="reviews-card-head">${linkHtml('reviews-ticket', webUrl(h.url), h.key, `hid:${project}:${h.key}:key`)}<span
      class="reviews-card-title">${esc(h.summary || h.key)}</span></div>${
      res ? resultLineHtml(cardResult(res)) : ''}${h.answered ? '' : `
    <div class="runs-actions"><button class="reviews-btn" data-todo-unhide data-project="${esc(project)}"
      data-key="${esc(h.key)}" data-fk="hid:${esc(project)}:${esc(h.key)}:unhide">Unhide</button></div>`}</div>`;
  }).join('');
  return `<details class="runs-hidden" data-hidden-project="${esc(project)}"${open ? ' open' : ''}><summary>Hidden (${
    hidden.filter(h => !h.answered).length})</summary>${rows}</details>`;
}
