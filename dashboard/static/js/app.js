// app.js — state management, routing, the sidebar's tree, the tabs, auto-refresh. Tickets is the home view.

import { loadEvents, loadDaemonStatus, loadReviews, loadRuns, loadTree } from './api.js';
import { esc, htmlChanged } from './helpers.js';
import { routeOf, setRoutedHash } from './routes.js';
import { renderEventsHtml } from './events.js';
import { onReviewsRead, renderReviews, setReviewsNode } from './reviews.js';
import { onRunsRead, renderRuns, setTicketsNode, setTicketsTree } from './runs.js';
import { setMode, showConfirmDialog } from './actions.js';
import { nodeHash, nodeKey, nodeOf, nodeTitle, reviewCounts, ticketCounts, treeHtml } from './tree.js';
import { collapsedFor, tabsHtml } from './tree-view.js';

const COLLAPSED_KEY = 'dashboard.tree.collapsed';

const state = {
  view: 'tickets',
  tab: 'tickets',          // the last of Tickets and Reviews shown: where a row of the tree leads
  node: { org: null, repo: null },  // the tree's selected node, kept across the tabs
  tree: null,              // the last /api/tree answer; null until one is read
  answers: { runs: null, reviews: null },  // the last /api/runs and /api/reviews answers the counts are of; null: none
                                           // yet, or (runs) the daemon has no skill flow
  counts: { tickets: new Map(), reviews: new Map() },  // by node (tree.js nodeKey)
  collapsed: readCollapsed(),  // the ids of the organizations whose repos are hidden
  filterType: '',
  timer: null,
};
let navLoads = 0;          // a newer read of the tree and the counts makes an older one's answer stale
let unsavedEdits = () => false;  // a repo's Settings, once its module is loaded: whether its form holds unsaved edits
// The number of the history entry shown, kept in each entry's state ({seq}): one more than the entry before it, so
// that a Back or Forward the operator cancels can return by the difference.
let entrySeq = 0;

// ── Navigation ──

// Number the history entry shown when it has no number yet (a new one), as the one after the entry it followed.
function numberEntry() {
  if (typeof history.state?.seq !== 'number') history.replaceState({ ...history.state, seq: entrySeq + 1 }, '');
  entrySeq = history.state.seq;
}

function setHash(h) {
  state._suppressHashChange = true;
  setRoutedHash(h);
  if (location.hash !== h) {
    location.hash = h;
    numberEntry();
  }
  setTimeout(() => { state._suppressHashChange = false; }, 0);
}

// Tickets or Reviews of a node of the tree: the header names the node, the tabs lead to it in each view, its row is
// marked. A repo's organization opens, so the marked row is seen.
function showNodeView(view, node, fromHash) {
  state.view = view;
  state.tab = view;
  state.node = node;
  saveCollapsed(collapsedFor(state.collapsed, node));
  document.getElementById('toolbar-eventlog-controls').style.display = 'none';
  updateActiveNav(null);
  paintNav();
  scheduleAutoRefresh();
  if (view === 'reviews') setReviewsNode(node);
  else setTicketsNode(node);
  loadView();
  if (!fromHash) setHash(nodeHash(view, node));
}

function showEventLog(fromHash) {
  state.view = 'eventlog';
  document.getElementById('view-title').textContent = 'Event Log';
  document.getElementById('toolbar-eventlog-controls').style.display = 'flex';
  updateActiveNav('nav-eventlog');
  paintNav();
  scheduleAutoRefresh();
  loadView();
  if (!fromHash) setHash('#/eventlog');
}

function showSettings(fromHash) {
  state.view = 'settings';
  document.getElementById('view-title').textContent = 'Settings';
  document.getElementById('toolbar-eventlog-controls').style.display = 'none';
  updateActiveNav('nav-settings');
  paintNav();
  stopAutoRefresh();
  loadView();
  import('./settings.js').then(({ renderSettings }) => renderSettings());
  if (!fromHash) setHash('#/settings');
}

// Settings of a repo node: the node stays selected and the tabs show, as on Tickets and Reviews. Auto-refresh is off
// while it is shown, so the form is never redrawn under the operator's edits.
function showRepoSettings(node, fromHash) {
  state.view = 'config';
  state.node = node;
  saveCollapsed(collapsedFor(state.collapsed, node));
  document.getElementById('toolbar-eventlog-controls').style.display = 'none';
  updateActiveNav(null);
  paintNav();
  stopAutoRefresh();
  loadView();
  import('./repo-settings.js').then(({ renderRepoSettings, hasUnsavedEdits }) => {
    unsavedEdits = hasUnsavedEdits;
    renderRepoSettings(node);
  });
  if (!fromHash) setHash(nodeHash('config', node));
}

// Leaving a repo's Settings with unsaved edits asks first. True: go on.
function mayLeave() {
  return state.view !== 'config' || !unsavedEdits() || confirm('Discard unsaved changes?');
}

// Load the current view, with the tree and both tabs' counts; "Updated hh:mm:ss" beside Auto (30s) says when it last
// loaded. Settings, global and a repo's, has no data to reload but the tree's: no time.
async function loadView() {
  const updated = document.getElementById('last-updated');
  let view;
  if (state.view === 'reviews') view = renderReviews();
  else if (state.view === 'tickets') view = renderRuns();
  else if (state.view === 'eventlog') view = doRenderEventLog();
  else { updated.textContent = ''; await loadNav(); return; }
  await Promise.all([view, loadNav()]);
  updated.textContent = `Updated ${new Date().toLocaleTimeString('en-GB', { hour12: false })}`;
}

// The view and the node the hash names: #/tickets[/<org>[/<repo>]], #/reviews[/<org>[/<repo>]], a repo's Settings
// #/config/<org>/<repo>, #/eventlog, #/settings. A node the tree does not have is All; a hash of no view opens Tickets
// of All and is replaced by #/tickets. A #/config hash of no repo opens Tickets of its node, under a #/tickets hash once
// the tree is read (until then the hash is kept, for loadNav to route again).
function routeFromHash() {
  setRoutedHash(location.hash);
  const { view, arg } = routeOf(location.hash);
  if (view === 'eventlog') showEventLog(true);
  else if (view === 'settings') showSettings(true);
  else if (view === 'config') {
    const node = nodeOf(arg, state.tree);
    if (node.repo) showRepoSettings(node, true);
    // Not a repo node: Tickets of it, and the hash says so. While the tree is unread the hash is kept, for loadNav
    // to route again once the tree arrives.
    else showNodeView('tickets', node, !state.tree);
  }
  else showNodeView(view, nodeOf(arg, state.tree), new RegExp(`^#/${view}(/|$)`).test(location.hash));
}

function updateActiveNav(id) {
  document.querySelectorAll('.nav-link').forEach(el => el.classList.remove('active'));
  const el = id && document.getElementById(id);
  if (el) el.classList.add('active');
}

// ── The tree, the header and the tabs ──

function readCollapsed() {
  try {
    return new Set(JSON.parse(localStorage.getItem(COLLAPSED_KEY) || '[]'));
  } catch (e) {
    return new Set();
  }
}

function saveCollapsed(collapsed) {
  if (collapsed === state.collapsed) return;
  state.collapsed = collapsed;
  try { localStorage.setItem(COLLAPSED_KEY, JSON.stringify([...collapsed])); } catch (e) {}
}

// Replace `el`'s content, keeping the keyboard focus on an element that is redrawn. The same HTML is not written again:
// every board read repaints the nav, and a row replaced between mousedown and mouseup would lose its click.
function redraw(el, html) {
  if (!htmlChanged(el, html)) return;
  const fk = el.contains(document.activeElement) ? document.activeElement.dataset.fk : null;
  el.innerHTML = html;
  if (fk) el.querySelector(`[data-fk="${CSS.escape(fk)}"]`)?.focus({ preventScroll: true });
}

// The header, the tabs and the tree as the view, the node and the counts are now. The rows lead to the last tab;
// Event Log and Settings name themselves, show no tabs and mark no row; a repo's Settings is on its node.
function paintNav() {
  const onNode = state.view === 'tickets' || state.view === 'reviews' || state.view === 'config';
  if (onNode) document.getElementById('view-title').textContent = nodeTitle(state.tree, state.node);
  const tabs = document.getElementById('view-tabs');
  tabs.hidden = !onNode;
  redraw(tabs, onNode ? tabsHtml(state.node, state.view, state.counts) : '');
  redraw(document.getElementById('tree'), treeHtml(state.tree, {
    node: onNode ? state.node : null, tab: state.tab, counts: state.counts[state.tab], collapsed: state.collapsed,
  }));
}

function setTree(tree) {
  state.tree = tree;
  setTicketsTree(tree);
}

// Both tabs' counts from the last answers, painted.
function recount() {
  const { runs, reviews } = state.answers;
  state.counts = {
    tickets: ticketCounts(state.tree, runs?.runs, runs?.todo), reviews: reviewCounts(state.tree, reviews?.repos),
  };
  paintNav();
}

// The tree and both tabs' counts, read afresh: a read that fails keeps the last answer (0 before any), and a tree that
// could not be read is kept as it was. Tickets and Reviews read their own endpoint and hand the answer over
// (onRunsRead, onReviewsRead), so a board and its count come from one answer; only the other endpoint is read here.
async function loadNav() {
  const seq = ++navLoads;
  const own = { tickets: 'runs', reviews: 'reviews' }[state.view];
  // undefined: not read here (the view's own endpoint) or the read failed.
  const read = (name, load) => (own === name ? undefined : load().catch(() => undefined));
  const [tree, runs, reviews] = await Promise.all(
    [loadTree().catch(() => null), read('runs', loadRuns), read('reviews', loadReviews)]);
  if (seq !== navLoads) return;
  const first = tree && !state.tree;
  if (tree) setTree(tree);
  // The first tree read after a failed one: the hash may name a node only now found.
  const route = routeOf(location.hash);
  const configPending = route.view === 'config' && state.view !== 'config';
  if (first && own && (configPending || nodeKey(nodeOf(route.arg, tree)) !== nodeKey(state.node))) {
    routeFromHash();
    return;
  }
  if (runs !== undefined) state.answers.runs = runs;
  if (reviews !== undefined) state.answers.reviews = reviews;
  recount();
}

function openWizardWith(opts) {
  import('./project-wizard.js').then(({ openWizard }) => openWizard(opts));
}

// The tree's buttons; its rows are links, which the router follows.
function onTreeClick(e) {
  const toggle = e.target.closest('[data-toggle-org]');
  const addRepo = e.target.closest('[data-add-repo]');
  if (toggle) {
    const collapsed = new Set(state.collapsed);
    if (!collapsed.delete(toggle.dataset.toggleOrg)) collapsed.add(toggle.dataset.toggleOrg);
    saveCollapsed(collapsed);
    paintNav();
  } else if (addRepo) {
    openWizardWith({ mode: 'add_repo', projectId: addRepo.dataset.addRepo });
  } else if (e.target.closest('[data-new-org]')) {
    openWizardWith({ mode: 'new_project' });
  }
}

// ── Event Log ──
async function doRenderEventLog() {
  const content = document.getElementById('content');
  let html;
  try {
    let events = await loadEvents();
    if (state.filterType) {
      events = events.filter(e => e.event_type === state.filterType);
    }
    html = `<div class="event-list">${renderEventsHtml(events, false)}</div>`;
  } catch (e) {
    html = `<div class="state-msg" style="color:#f85149;">Error: ${esc(String(e))}</div>`;
  }
  // An answer that comes after the operator left the Event Log (a tree row away) must not replace the view now shown.
  if (state.view === 'eventlog') content.innerHTML = html;
}

// ── Daemon status in sidebar ──
async function updateDaemonStatus() {
  try {
    const data = await loadDaemonStatus();
    const el = document.getElementById('daemon-status');
    if (el) {
      el.innerHTML = `
        <div class="daemon-status"><span class="status-dot online"></span>Mode: <span style="color:#e3b341;">${esc(data.mode)}</span></div>
        <div class="daemon-status" style="color:#6e7681;">Active: ${data.active} &middot; Blocked: ${data.blocked}</div>`;
    }
    renderModeIndicator(data.mode);
  } catch (e) {
    const el = document.getElementById('daemon-status');
    if (el) el.innerHTML = '<div class="daemon-status"><span class="status-dot offline"></span>Offline</div>';
    renderModeIndicator(null);
  }
}

// ── Mode indicator in toolbar ──
function renderModeIndicator(mode) {
  const container = document.getElementById('mode-indicator');
  if (!container) return;

  if (!mode) {
    container.innerHTML = '<span class="mode-pill mode-offline">Offline</span>';
    return;
  }

  const isAuto = mode === 'auto';
  const pillClass = isAuto ? 'mode-auto' : 'mode-manual';
  const label = isAuto ? 'Auto' : 'Manual';
  const targetMode = isAuto ? 'manual' : 'auto';
  const targetLabel = isAuto ? 'Manual' : 'Auto';

  container.innerHTML = `
    <span class="mode-pill ${pillClass}" id="mode-toggle" title="Click to switch mode">
      <span class="mode-dot"></span>
      ${esc(label)}
    </span>
    <span class="mode-hint" id="mode-hint">
      <span class="mode-hint-icon">?</span>
      <span class="mode-hint-tooltip">
        <strong>Auto mode</strong><br>
        Each skill run is unattended: the skill decides on its own instead of stopping to ask you.<br><br>
        <strong>Manual mode</strong><br>
        A skill may stop and ask you; you answer on its card or in Telegram. The tickets switch on the Tickets tab
        pauses new runs in either mode.
      </span>
    </span>`;

  container.querySelector('#mode-toggle').addEventListener('click', () => {
    const warn = isAuto
      ? 'Switching to <strong>Manual</strong>: the skill runs that start from now may stop and ask you.'
      : 'Switching to <strong>Auto</strong>: the skill runs that start from now are unattended.';

    showConfirmDialog(
      `Switch to ${targetLabel} mode?`,
      `<div style="font-size:12px;color:#c9d1d9;line-height:1.5;">${warn}</div>`,
      `Switch to ${targetLabel}`,
      async () => {
        try {
          await setMode(targetMode);
          await updateDaemonStatus();
        } catch (err) {
          alert('Failed to change mode: ' + err.message);
        }
      }
    );
  });
}

// ── Auto-refresh ──
function stopAutoRefresh() {
  if (state.timer) { clearInterval(state.timer); state.timer = null; }
}

// Auto-refresh resumes unless the view is a form: the global Settings and a repo's, which it would redraw under edits.
function resumeAutoRefresh() {
  if (state.view !== 'settings' && state.view !== 'config') scheduleAutoRefresh();
}

function scheduleAutoRefresh() {
  stopAutoRefresh();
  const cb = document.getElementById('auto-refresh-cb');
  if (cb && cb.checked) {
    state.timer = setInterval(() => {
      loadView();
      updateDaemonStatus();
    }, 30000);
  }
}

// ── Init ──
async function init() {
  // The entry shown is numbered first, before any click or hash change can add one (a reload keeps its number).
  entrySeq = typeof history.state?.seq === 'number' ? history.state.seq : 0;
  numberEntry();
  // Bind nav
  document.getElementById('nav-eventlog').addEventListener('click', () => mayLeave() && showEventLog());
  document.getElementById('nav-settings').addEventListener('click', () => mayLeave() && showSettings());
  document.getElementById('tree').addEventListener('click', onTreeClick);

  // Bind filter
  document.getElementById('filter-type').addEventListener('change', () => {
    state.filterType = document.getElementById('filter-type').value;
    doRenderEventLog();
  });

  // Bind refresh. The button says "Refreshing…" until the view has reloaded, and for at least half a
  // second: the APIs answer in milliseconds, so a redraw alone shows nothing happened.
  const refreshBtn = document.getElementById('toolbar-refresh-btn');
  refreshBtn.addEventListener('click', async () => {
    refreshBtn.disabled = true;
    refreshBtn.textContent = 'Refreshing…';
    const shown = new Promise(resolve => setTimeout(resolve, 500));
    try {
      await loadView();
    } finally {
      await shown;
      refreshBtn.disabled = false;
      refreshBtn.textContent = 'Refresh';
    }
  });

  // Bind auto-refresh toggle
  document.getElementById('auto-refresh-cb').addEventListener('change', () => {
    resumeAutoRefresh();
  });

  // Hash routing — survives page refresh
  window.addEventListener('hashchange', e => {
    if (state._suppressHashChange) return;
    const seq = history.state?.seq;
    if (seq === entrySeq) return;  // back on the form's entry, after a cancelled Back or Forward
    if (!mayLeave()) {  // the form stays, with its edits, and so does the history
      if (typeof seq === 'number') {
        history.go(entrySeq - seq);  // a Back or Forward: return to the form's entry
      } else {  // a new entry (a link, a typed hash): it shows the form's hash, and its number, instead
        history.replaceState({ ...history.state, seq: entrySeq }, '', new URL(e.oldURL).hash);
      }
      return;
    }
    numberEntry();
    routeFromHash();
  });

  // A board's answer, on every load of it (a press reloads it too), is its tab's count.
  onRunsRead(runs => { state.answers.runs = runs; recount(); });
  onReviewsRead(reviews => { state.answers.reviews = reviews; recount(); });
  // The wizard wrote an organization or a repo: the tree is read again at once, not at the next Auto tick (a new
  // organization is in it once the daemon's project rescan has loaded it).
  window.addEventListener('cleave:projects-changed', () => loadNav());

  // Initial load: the view the hash names, else Tickets; the tree first, since the hash names one of its nodes.
  setTree(await loadTree().catch(() => null));
  routeFromHash();
  await updateDaemonStatus();
  resumeAutoRefresh();
}

init();
