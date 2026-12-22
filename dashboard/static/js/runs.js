// runs.js — Tickets tab: the skill runs in two columns (In progress · Done); a card opens its run in a side panel (the
// newest message in full, the buttons, the reply box, the facts). Approve, Drop, Close, a reply and Take again are the
// run's Telegram actions; every press is answered on its card. The field under the board takes tickets by key. The
// board's model (columns, lines, buttons, the card and panel HTML) is runs-board.js. Above the board, the tickets
// switch panel and the credentials that need attention, as the Board had them. The board shows the tree's selected
// node (tree-view.js): its run cards and its organization's To do lists.

import { hideAssigned, loadRun, loadRuns, runAct, takeAssigned, takeTickets, unhideAssigned } from './api.js';
import { showConfirmDialog } from './actions.js';
import { esc } from './helpers.js';
import { renderHealthStrip } from './health-strip.js';
import { renderSwitchPanel } from './switches.js';
import { inNode, nodeKey, nodeTitle } from './tree.js';
import { scopedIn, todoIn, todoPick } from './tree-view.js';
import {
  COLUMNS, asAnswered, boardColumns, cardHtml, caretAfter, draftAfterAnswer, dropConfirm, hiddenHtml, hiddenWithAnswered,
  moveConfirm,
  nextDraft, panelHtml, replyVersion, resultLineHtml, staleTodo, takeAnswerHtml, takeKeys, todoCardHtml, todoReadLine,
  todoWithAnswered, unsortConfirm,
} from './runs-board.js';

const VIEW_HTML = `<div class="reviews-view runs-view">
  <div class="reviews-main">
    <div id="switch-panel-container"></div><div id="health-strip-container"></div>
    <div class="runs-top"><label class="runs-older"><input type="checkbox" data-run-older> show older</label></div>
    <div class="reviews-list"><div class="state-msg">Loading…</div></div>
    <div class="runs-take" hidden>
      <form class="runs-take-form" data-run-take>
        <label for="runs-take-keys">Take a ticket:</label>
        <input class="reviews-search" id="runs-take-keys" name="keys" type="text" placeholder="ACME-1, ACME-2"
          autocomplete="off">
        <button class="reviews-btn primary" type="submit">Take</button>
      </form>
      <div class="runs-take-result" role="status"></div>
    </div>
  </div>
  <div class="review-panel" hidden></div>
</div>`;
const PHONE = window.matchMedia('(max-width: 760px)');
const EMPTY = { progress: 'Nothing in progress', done: 'Nothing done in the last seven days', older: 'Nothing done' };
const BUSY = 'A press on this card still waits for its answer: this one was not sent.';

let node = { org: null, repo: null };  // the tree's selected node, from the router
let tree = null;         // the last /api/tree answer, from the router: the To do headings name its organizations
let onRead = () => {};   // app.js's: told each /api/runs answer the board is drawn from
let cards = [];          // the last /api/runs answer's cards
let todo = [];           // its To do lists, per project; none: the daemon has no To do column
const todoRepos = new Map();  // by To do card id: the repo chosen on it, kept across redraws
const moveRepos = new Map();  // by run id: the move target chosen on its card, kept across redraws
const hiddenOpen = new Set();  // the projects whose Hidden section is open
const todoAnswered = new Map();  // by To do card id: a pressed card, kept with its answer (todoWithAnswered)
const hiddenAnswered = new Map();  // by To do card id: an unhidden ticket, kept in Hidden with its answer
const todoReads = new Map();  // by To do card id: {project, read_at} of the list its press was made on (staleTodo)
let available = true;    // false when the daemon has no skill flow (a 404)
let takeOn = false;      // the overview's `take`: the field under the board is drawn
let readFailed = false;  // the last /api/runs read failed: a local repaint keeps its error, a good read clears it
let older = false;       // "show older": the newest 200 Done cards instead of the last seven days
let openId = null;       // the run in the side panel; null while it is closed
const NO_DRAFT = { text: '', version: '' };
let draft = NO_DRAFT;    // the reply box's {text, version typed against}, kept across the panel's redraws
let listLoads = 0;       // a newer load makes an older one's answer stale
let panelLoads = 0;
let taking = false;
const results = new Map();   // by run id: {state, text}, what the last press on that card answered
const running = new Set();   // the ids of the cards whose press waits for its answer
const refusedBusy = new Set();  // the ids of those cards on which a second press came meanwhile

// What a card and its panel show while its press waits for its answer, or what the last one answered.
function shownResult(id) {
  if (running.has(id)) return { state: 'running', text: refusedBusy.has(id) ? `Working… ${BUSY}` : 'Working…' };
  return results.get(id) || null;
}

// Replace `el`'s content, keeping its scroll and the keyboard focus on an element that is redrawn. A reply being typed
// keeps its caret, its selection and its scroll (the text is the draft's): a refresh never moves where the operator
// types.
function redraw(el, html) {
  const active = el.contains(document.activeElement) ? document.activeElement : null;
  const fk = active?.dataset.fk;
  const caret = active?.tagName === 'TEXTAREA' ? {
    start: active.selectionStart, end: active.selectionEnd, scrollTop: active.scrollTop,
    direction: active.selectionDirection,
  } : null;
  const top = el.scrollTop;
  el.innerHTML = html;
  el.scrollTop = top;
  if (!fk) return;
  const again = el.querySelector(`[data-fk="${CSS.escape(fk)}"]`);
  again?.focus({ preventScroll: true });
  if (caret && again?.tagName === 'TEXTAREA') {
    const at = caretAfter({ ...caret, length: again.value.length });
    again.setSelectionRange(at.start, at.end, caret.direction);
    again.scrollTop = at.scrollTop;
  }
}

// The tree's selected node: the board shows its cards and its organization's To do lists. A repo picked on a To do card
// is forgotten on another node, where the card starts with that node's repo; a run open in the side panel closes
// there unless its card is in that node.
export function setTicketsNode(next) {
  if (nodeKey(next) !== nodeKey(node)) {
    todoRepos.clear();
    const open = cards.find(c => c.id === openId);
    if (openId && !(open && inNode(open.scope, next))) {
      openId = null;
      draft = NO_DRAFT;
    }
  }
  node = next;
}

export function setTicketsTree(next) {
  tree = next;
}

// Each answer the board is drawn from, on every load (a press reloads it too): null when the daemon has no skill flow.
// A failed read is not handed over: the counts keep the last answer. app.js counts the Tickets tab from it.
export function onRunsRead(fn) {
  onRead = fn;
}

// ── Board ──

const todoId = (project, key) => `todo:${project}:${key}`;

// The To do column's body: each project's read line and cards, under the organization's name in the tree (else its
// id) when there are several. On a repo node a card starts with that repo chosen.
function todoHtml(lists, now) {
  const several = lists.length > 1;
  return todoWithAnswered(lists, todoAnswered).map(p => {
    const line = todoReadLine(p, now);
    const cardsHtml = p.cards.map(c => todoCardHtml(c, p.project, {
      result: shownResult(todoId(p.project, c.key)),
      repo: todoPick(p.project, todoRepos.get(todoId(p.project, c.key)), node),
      node,
    })).join('');
    return `${several ? `<h4 class="runs-todo-project">${esc(nodeTitle(tree, { org: p.project, repo: null }))}</h4>` : ''}${
      line ? `<div class="reviews-col-empty runs-todo-read">${esc(line)}</div>` : ''}${
      cardsHtml || '<div class="reviews-col-empty">Nothing assigned to you</div>'}${
      hiddenHtml(p.project, hiddenWithAnswered(p.project, p.read_at, p.hidden || [], hiddenAnswered), hiddenOpen.has(p.project),
        results)}`;
  }).join('');
}

function boardHtml(now) {
  const cols = boardColumns(scopedIn(cards, node));
  const card = c => cardHtml(c, { now, result: shownResult(c.id), repo: moveRepos.get(c.id) });
  const lists = todoIn(todo, node);
  const todoCount = lists.reduce((n, p) => n + p.cards.length, 0);   // the listed ones, not the answered
  // The To do column shows only on a daemon that reads it (a served repo on skill), for a node with a list.
  return `<div class="reviews-board runs-board${lists.length ? ' has-todo' : ''}">${COLUMNS.filter(c => c.key !== 'todo' || lists.length).map(c => `<section class="reviews-col is-${c.key}" aria-label="${c.title}">
    <header class="reviews-col-head"><span class="reviews-col-dot"></span><h3>${c.title}</h3>
      <span class="reviews-col-count">${c.key === 'todo' ? todoCount : cols[c.key].length}</span></header>
    ${c.key === 'todo' ? todoHtml(lists, now) : cols[c.key].length ? cols[c.key].map(card).join('') : `<div class="reviews-col-empty">${
      EMPTY[c.key === 'done' && older ? 'older' : c.key]}</div>`}
  </section>`).join('')}</div>`;
}

// The buttons of a card whose press waits stay disabled, the panel's too.
function lockRunning(el) {
  el.querySelectorAll('[data-run-act]').forEach(btn => { if (running.has(btn.dataset.runId)) btn.disabled = true; });
  el.querySelectorAll('[data-todo-take], [data-todo-hide], [data-todo-unhide]').forEach(btn => {
    if (running.has(todoId(btn.dataset.project, btn.dataset.key))) btn.disabled = true;
  });
  if (running.has(openId)) el.querySelectorAll('[data-run-reply] textarea, [data-run-reply] button').forEach(x => { x.disabled = true; });
}

function paintList(view) {
  if (readFailed) return;   // the error stays: the last good board is not drawn back over it
  const list = view.querySelector('.reviews-list');
  view.querySelector('.runs-take').hidden = !available || !takeOn;
  if (!available) {
    redraw(list, `<div class="empty-state">
      <div class="empty-state-icon">📋</div>
      <h2>No repo is served</h2>
      <p>This daemon runs no skill flow: add an organization, or a skill_flow section to a repo, and restart it.</p>
      <button class="btn-primary" data-new-project>+ New organization</button>
    </div>${boardHtml(Date.now())}`);
    return;
  }
  redraw(list, boardHtml(Date.now()));
  list.querySelectorAll('[data-run-card]').forEach(row => row.classList.toggle('open', row.dataset.runCard === openId));
  lockRunning(list);
}

// ── Side panel ──

function setPanelRole(panel) {
  if (PHONE.matches) {
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-modal', 'true');
    panel.setAttribute('aria-labelledby', 'run-panel-title');
    panel.removeAttribute('aria-label');
  } else {
    panel.setAttribute('role', 'complementary');
    panel.setAttribute('aria-label', 'Skill run');
    panel.removeAttribute('aria-modal');
    panel.removeAttribute('aria-labelledby');
  }
}

const BACK = '<div class="review-panel-head"><div class="review-panel-row"><button class="reviews-btn ghost" data-run-close data-fk="close">← Back</button></div></div>';

// The open run's panel, its detail loaded afresh: on opening, after every press and on every refresh.
async function paintPanel(view) {
  const panel = view.querySelector('.review-panel');
  const id = openId;
  const seq = ++panelLoads;
  view.classList.toggle('has-panel', Boolean(id));
  if (!id) {
    panel.hidden = true;
    panel.innerHTML = '';
    delete panel.dataset.run;
    return;
  }
  if (panel.dataset.run !== id) {  // another run: Back at once, the rest once loaded
    panel.dataset.run = id;
    panel.hidden = false;
    panel.innerHTML = `${BACK}<div class="review-sec"><div class="reviews-empty">Loading…</div></div>`;
    panel.scrollTop = 0;
  }
  setPanelRole(panel);
  let detail, error;
  try {
    detail = await loadRun(id);
  } catch (e) {
    error = e;
  }
  if (seq !== panelLoads || !view.isConnected) return;  // closed, another run opened or a newer load meanwhile
  const result = shownResult(id);
  redraw(panel, error
    ? `${BACK}${result ? `<div class="review-sec">${resultLineHtml(result)}</div>` : ''}<div class="review-sec"><div
      class="reviews-error">Error: ${esc(error.message || String(error))}</div></div>`
    : panelHtml(detail, { now: Date.now(), result, draft, repo: moveRepos.get(id) }));
  lockRunning(panel);
}

function openRun(view, row) {
  if (openId !== row.dataset.runCard) draft = NO_DRAFT;
  openId = row.dataset.runCard;
  paintList(view);
  paintPanel(view);  // Back is drawn before it awaits the detail
  view.querySelector('.review-panel [data-run-close]')?.focus();
}

function closePanel(view) {
  const id = openId;
  openId = null;
  draft = NO_DRAFT;
  paintList(view);
  paintPanel(view);
  view.querySelector(`[data-run-card="${CSS.escape(id || '')}"]`)?.focus();
}

// ── Presses ──

// Paint what changed on the card (and the open panel) without waiting for the board's reload. The open panel's
// buttons and reply box are locked at once, before its detail loads: nothing typed while a Send waits can be lost.
function paintNow(view, id) {
  paintList(view);
  if (openId === id) {
    paintPanel(view);
    lockRunning(view.querySelector('.review-panel'));
  }
}

// A press starts: false, said on the card, while another press on that card waits for its answer.
function start(view, id) {
  if (running.has(id)) {
    refusedBusy.add(id);
    paintNow(view, id);
    return false;
  }
  running.add(id);
  refusedBusy.delete(id);
  paintNow(view, id);
  return true;
}

// The press on `id` answered: its result on the card (the first line) and in the panel (all of it); then the board
// reloads. A Tickets view showing now is repainted, a new one too if the operator left and came back meanwhile. A To
// do press is held from now by the list known now (asAnswered).
async function finish(id, shown) {
  running.delete(id);
  refusedBusy.delete(id);
  results.set(id, shown);
  for (const kept of [todoReads, todoAnswered, hiddenAnswered]) {
    if (kept.has(id)) kept.set(id, asAnswered(kept.get(id), todo));
  }
  const view = document.getElementById('content')?.querySelector('.runs-view');
  if (!view) return;
  paintNow(view, id);
  await renderRuns();
}

// Approve, Drop, Close, Back to Unsorted, Move or a reply, with the version of the card that was pressed. `extra`: the
// reply's `text`, or the move's `repo`.
async function press(view, id, what, version, extra = {}) {
  if (!start(view, id)) return;
  let shown, cardVersion;
  try {
    const answer = await runAct({ id, what, version, ...extra });
    shown = { state: answer.state, text: answer.text };
    cardVersion = answer.card?.version;
    // The run as it is now: a refused press redraws its card at once (the reload follows).
    if (answer.card) cards = cards.map(c => (c.id === id ? answer.card : c));
  } catch (err) {
    shown = { state: 'failed', text: String(err.message || err) };
  }
  if (what === 'reply' && openId === id) draft = draftAfterAnswer(draft, shown.state, cardVersion);
  await finish(id, shown);
}

// Take again: the take route with the card's ticket and its scope (a label-free organization's take goes into that
// repo; a labelled project's goes by key).
async function takeAgain(view, id, ticket, scope) {
  if (!start(view, id)) return;
  let shown;
  try {
    const answer = await takeTickets([ticket], scope);
    shown = answer.taken.length ? { state: 'done', text: `Taken: ${answer.taken.join(', ')}` }
      : { state: 'refused', text: answer.refused.join('\n') || 'Not taken.' };
  } catch (err) {
    shown = { state: 'failed', text: String(err.message || err) };
  }
  await finish(id, shown);
}

function onAct(view, btn) {
  const id = btn.dataset.runId;
  const what = btn.dataset.runAct;
  if (what === 'take') {
    const card = cards.find(c => c.id === id);
    if (card) takeAgain(view, id, card.ticket_id, card.scope);
    else {
      results.set(id, { state: 'refused', text: 'This card left the board: nothing was sent.' });
      paintNow(view, id);
    }
    return;
  }
  const version = btn.dataset.version;
  const { ticket, repo } = btn.dataset;
  // Drop, Back to Unsorted and Move ask first, from the pressed button alone: the list's copy of the card may be older
  // than the panel's.
  const asks = {
    drop: [dropConfirm(ticket), 'Drop', {}],
    unsort: [unsortConfirm(ticket), 'Back to Unsorted', {}],
    move: [moveConfirm(ticket, repo), 'Move', { repo }],
  }[what];
  if (asks) {
    const [title, label, extra] = asks;
    showConfirmDialog(title, '', label, () => press(view, id, what, version, extra));
    // The dialog takes the focus: Enter on the button behind it would open a second one.
    document.querySelector('.dialog-overlay #dlg-cancel')?.focus();
  } else {
    press(view, id, what, version);  // a card that left the board meanwhile: the server answers why
  }
}

// The panel's Send: the reply, with the version it was typed against (replyVersion): a newer question shown since makes
// the server refuse it as stale, the text staying in the box.
function onReply(view, form) {
  const id = form.dataset.runReply;
  const text = form.elements.reply.value;
  if (!text.trim()) {
    results.set(id, { state: 'refused', text: 'A reply needs a text: nothing was sent.' });
    paintNow(view, id);
    return;
  }
  press(view, id, 'reply', replyVersion(draft, form.dataset.version), { text });
}

// The field under the board: the keys typed, taken; the taken keys and each refusal under it.
async function onTake(view, form) {
  const out = view.querySelector('.runs-take-result');
  if (taking) {
    out.innerHTML = resultLineHtml({ state: 'running', text: `Working… The last take still waits for its answer: this one was not sent.` });
    return;
  }
  const keys = takeKeys(form.elements.keys.value);
  if (!keys.length) {
    out.innerHTML = resultLineHtml({ state: 'refused', text: 'No ticket key in the field (as ACME-1): nothing was sent.' });
    return;
  }
  taking = true;
  out.innerHTML = resultLineHtml({ state: 'running', text: 'Working…' });
  let html;
  try {
    const answer = await takeTickets(keys);
    html = takeAnswerHtml(answer);
    if (answer.taken.length) form.elements.keys.value = '';
  } catch (err) {
    html = resultLineHtml({ state: 'failed', text: String(err.message || err) });
  }
  taking = false;
  const now = document.querySelector('.runs-view .runs-take-result');
  if (now) now.innerHTML = html;
  if (document.querySelector('.runs-view')) await renderRuns();
}

// Take on a To do card: the ticket labelled for the card's repo (in a label-free organization, not), then taken; the
// answer on the card.
async function takeTodo(view, btn) {
  const { project, key, repo } = btn.dataset;
  const id = todoId(project, key);
  if (!repo || !start(view, id)) return;
  const listed = todo.find(p => p.project === project);
  const card = listed?.cards.find(c => c.key === key);
  if (card) todoAnswered.set(id, { project, read_at: listed.read_at, card });
  todoReads.set(id, { project, read_at: listed?.read_at ?? '' });
  let shown;
  try {
    shown = await takeAssigned(project, key, repo);
  } catch (err) {
    shown = { state: 'failed', text: String(err.message || err) };
  }
  if (shown.state === 'done') {   // its run's card is In progress: nothing to keep here
    todoRepos.delete(id);
    todoAnswered.delete(id);
  }
  await finish(id, shown);
}

// Hide or Unhide on an Unsorted ticket: the route's answer on its card (a hidden ticket's row in the Hidden section).
async function hideTodo(view, btn, hide) {
  const { project, key } = btn.dataset;
  const id = todoId(project, key);
  if (!start(view, id)) return;
  const listed = todo.find(p => p.project === project);
  const card = listed?.cards.find(c => c.key === key);
  if (hide && card) todoAnswered.set(id, { project, read_at: listed.read_at, card });
  // An unhidden ticket leaves Hidden and is listed again only at the next read: its row stays in Hidden with the
  // answer until then, and the answer is dropped with that read (staleTodo), never shown on the relisted card.
  const row = listed?.hidden?.find(h => h.key === key);
  if (!hide && row) hiddenAnswered.set(id, { project, read_at: listed.read_at, card: row });
  todoReads.set(id, { project, read_at: listed?.read_at ?? '' });
  let shown;
  try {
    shown = await (hide ? hideAssigned : unhideAssigned)(project, key);
  } catch (err) {
    shown = { state: 'failed', text: String(err.message || err) };
  }
  if (shown.state === 'done') todoAnswered.delete(id);   // it moved to Hidden (or back): the answer is on that row
  await finish(id, shown);
}

// ── Events ──

function onClick(view, e) {
  const act = e.target.closest('[data-run-act]');
  if (act) {
    onAct(view, act);
    return;
  }
  const todoTake = e.target.closest('[data-todo-take]');
  if (todoTake) {
    takeTodo(view, todoTake);
    return;
  }
  const hide = e.target.closest('[data-todo-hide]');
  const unhide = e.target.closest('[data-todo-unhide]');
  if (hide || unhide) {
    hideTodo(view, hide || unhide, Boolean(hide));
    return;
  }
  if (e.target.closest('[data-run-close]')) {
    closePanel(view);
    return;
  }
  if (e.target.closest('a, button, input, select, textarea, label, form')) return;
  const row = e.target.closest('[data-run-card]');
  if (row) openRun(view, row);
}

function onSubmit(view, e) {
  const reply = e.target.closest('[data-run-reply]');
  const take = e.target.closest('[data-run-take]');
  if (!reply && !take) return;
  e.preventDefault();
  if (reply) onReply(view, reply);
  else onTake(view, take);
}

function onChange(view, e) {
  if (e.target.matches('[data-run-move-repo]')) {
    moveRepos.set(e.target.dataset.runId, e.target.value);
    paintNow(view, e.target.dataset.runId);
    return;
  }
  if (e.target.matches('[data-todo-repo]')) {
    const btn = e.target.closest('.runs-actions').querySelector('[data-todo-take]');
    todoRepos.set(todoId(btn.dataset.project, btn.dataset.key), e.target.value);
    paintList(view);
    return;
  }
  if (!e.target.matches('[data-run-older]')) return;
  older = e.target.checked;
  renderRuns();
}

function onKey(e) {
  const view = document.querySelector('.runs-view');
  if (!view || document.querySelector('.dialog-overlay, .modal:not(.hidden)')) return;
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.target.closest?.('input, textarea, select, [contenteditable]')) return;  // Escape keeps a reply's draft
  if (e.key === 'Escape' && openId) {
    closePanel(view);
  } else if (e.key === 'Enter' && e.target.matches?.('[data-run-card]')) {
    e.preventDefault();  // else the key reaches Back, focused by openRun, and clicks it
    openRun(view, e.target);
  } else if (e.key === '/') {
    const take = view.querySelector('.runs-take:not([hidden]) input');
    if (take) {
      e.preventDefault();
      take.focus();
    }
  }
}

let keysBound = false;

function mount(content) {
  content.innerHTML = VIEW_HTML;
  const view = content.querySelector('.runs-view');
  cards = [];
  openId = null;
  draft = NO_DRAFT;
  view.querySelector('[data-run-older]').checked = older;
  view.addEventListener('click', e => {
    if (e.target.closest('[data-new-project]')) {
      import('./project-wizard.js').then(({ openWizard }) => openWizard({ mode: 'new_project' }));
      return;
    }
    onClick(view, e);
  });
  view.addEventListener('toggle', e => {   // toggle does not bubble: caught on the way down
    const project = e.target.dataset?.hiddenProject;
    if (project !== undefined) e.target.open ? hiddenOpen.add(project) : hiddenOpen.delete(project);
  }, true);
  view.addEventListener('submit', e => onSubmit(view, e));
  view.addEventListener('change', e => onChange(view, e));
  view.addEventListener('input', e => {
    if (e.target.name === 'reply') draft = nextDraft(draft, e.target.value, e.target.form.dataset.version);
  });
  if (!keysBound) {
    document.addEventListener('keydown', onKey);
    PHONE.addEventListener('change', () => {
      const panel = document.querySelector('.runs-view .review-panel');
      if (panel && openId) setPanelRole(panel);
    });
    keysBound = true;
  }
  return view;
}

export async function renderRuns() {
  const content = document.getElementById('content');
  // Auto-refresh and Refresh redraw the view in place: the open panel, the reply's draft and the take field stay.
  // Once another view has replaced it, it starts afresh.
  const view = content.querySelector('.runs-view') || mount(content);
  renderSwitchPanel(view.querySelector('#switch-panel-container'), 'tickets', node);
  renderHealthStrip(view.querySelector('#health-strip-container'));
  const seq = ++listLoads;
  let data, error;
  try {
    data = await loadRuns(older);
  } catch (e) {
    error = e;
  }
  if (seq !== listLoads || !view.isConnected) return;
  readFailed = Boolean(error);
  if (error) {  // the counts keep the last answer read: no onRead
    view.querySelector('.reviews-list').innerHTML =
      `<div class="state-msg reviews-error">Error: ${esc(error.message || String(error))}</div>`;
    await paintPanel(view);  // the panel loads its own detail: after a press it shows the press's answer
    return;
  }
  onRead(data);
  available = data !== null;
  cards = data ? data.runs : [];
  todo = (data && data.todo) || [];
  for (const id of staleTodo(todoReads, todo, running)) {  // read again since the press: the list says what is true now
    results.delete(id);
    todoReads.delete(id);
    hiddenAnswered.delete(id);
  }
  takeOn = Boolean(data && data.take);
  paintList(view);
  await paintPanel(view);
}
