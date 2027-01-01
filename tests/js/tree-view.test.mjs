// What the selected node of the tree shows (dashboard/static/js/tree-view.js): the run cards, To do lists, review
// repos and switch pills in it, the repo a To do card starts with, the tabs with their counts, the organizations left
// collapsed.
// Run: node --test 'tests/js/*.test.mjs'
import { test } from 'node:test';
import assert from 'node:assert/strict';

const V = await import('../../dashboard/static/js/tree-view.js');
const { todoCardHtml } = await import('../../dashboard/static/js/runs-board.js');

const ALL = { org: null, repo: null };
const INITECH = { org: 'initech', repo: null };
const POS = { org: 'initech', repo: 'pos' };

// The tab link to `href` in the tabs' HTML, opening tag and content; '' when there is none.
function tab(html, href) {
  const at = html.indexOf(`href="${href}"`);
  if (at < 0) return '';
  return html.slice(html.lastIndexOf('<a ', at), html.indexOf('</a>', at) + 4);
}

test('scopedIn: All keeps every card, repo or switch; an organization its repos\'; a repo its own', () => {
  const items = [
    { scope: 'initech/pos', state: 'running' }, { scope: 'initech/kds' }, { scope: 'personal/cleave' },
    { scope: 'initechx/pos' },
  ];
  assert.deepEqual(V.scopedIn(items, ALL), items);
  assert.deepEqual(V.scopedIn(items, INITECH).map(i => i.scope), ['initech/pos', 'initech/kds']);
  assert.deepEqual(V.scopedIn(items, POS), [items[0]]);
  assert.deepEqual(V.scopedIn(items, { org: 'empty', repo: null }), []);
});

test('todoIn: every list on All; on an organization or one of its repos, that organization\'s list only', () => {
  const todo = [{ project: 'initech', cards: [] }, { project: 'personal', cards: [] }];
  assert.deepEqual(V.todoIn(todo, ALL), todo);
  assert.deepEqual(V.todoIn(todo, INITECH), [todo[0]]);
  assert.deepEqual(V.todoIn(todo, POS), [todo[0]]);
  assert.deepEqual(V.todoIn(todo, { org: 'empty', repo: null }), []);
});

test('todoPick: on a repo node its organization\'s cards start with that repo; a repo picked on the card wins', () => {
  assert.equal(V.todoPick('initech', undefined, POS), 'pos');
  assert.equal(V.todoPick('initech', 'kds', POS), 'kds');
  assert.equal(V.todoPick('initech', undefined, INITECH), '');
  assert.equal(V.todoPick('initech', 'kds', INITECH), 'kds');
  assert.equal(V.todoPick('initech', undefined, ALL), '');
  assert.equal(V.todoPick('personal', undefined, POS), '', 'another organization\'s card');
});

// A To do card of initech, drawn as runs.js draws it on `node`, with `picked` the repo picked on it.
const todoOn = (offers, node, picked = undefined) => todoCardHtml(
  { key: 'SHOP-1', url: '', summary: 'A ticket', offers, blocked: '' }, 'initech',
  { result: null, repo: V.todoPick('initech', picked, node), node });

test('todoCardHtml: on a repo node, a Take that goes into another repo names that repo beside the button', () => {
  const one = todoOn(['kds'], POS);
  assert.match(one, /data-repo="kds"/);
  assert.match(one, /aria-label="Take into kds"/);
  assert.match(one, />Take<\/button><span class="runs-todo-into">into kds<\/span>/);
  const picked = todoOn(['kds', 'pos'], POS, 'kds');
  assert.match(picked, /<option value="kds" selected>/);
  assert.match(picked, /<span class="runs-todo-into">into kds<\/span>/);
  const hostile = todoOn(['<b>x</b>'], POS);
  assert.ok(!hostile.includes('<b>x</b>'));
  assert.match(hostile, /<span class="runs-todo-into">into &lt;b&gt;x&lt;\/b&gt;<\/span>/);
  assert.match(hostile, /aria-label="Take into &lt;b&gt;x&lt;\/b&gt;"/);
});

test('todoCardHtml: everywhere else the card looks as today', () => {
  const today = (offers, picked = '') => todoCardHtml({ key: 'SHOP-1', url: '', summary: 'A ticket', offers, blocked: '' },
    'initech', { result: null, repo: picked });
  for (const node of [ALL, INITECH]) {
    assert.equal(todoOn(['kds'], node), today(['kds']), 'All or an organization');
    assert.equal(todoOn(['kds', 'pos'], node, 'kds'), today(['kds', 'pos'], 'kds'));
  }
  assert.equal(todoOn(['pos'], POS), today(['pos']), 'into the node\'s own repo');
  assert.equal(todoOn(['kds', 'pos'], POS), today(['kds', 'pos'], 'pos'), 'the node\'s repo chosen');
  assert.equal(todoOn(['kds', 'web'], POS), today(['kds', 'web']), 'nothing chosen: no Take to name');
  for (const html of [todoOn(['kds'], ALL), todoOn(['pos'], POS)]) assert.doesNotMatch(html, /runs-todo-into|Take into/);
});

test('todoPick: on a repo node the card\'s picker has that repo chosen when the card offers it', () => {
  const card = { key: 'SHOP-1', url: '', summary: 'A ticket', offers: ['kds', 'pos'], blocked: '' };
  const html = todoCardHtml(card, 'initech', { result: null, repo: V.todoPick('initech', undefined, POS) });
  assert.match(html, /<option value="pos" selected>/);
  assert.match(html, /data-repo="pos"(?! disabled)/);
  const other = todoCardHtml({ ...card, offers: ['kds', 'web'] }, 'initech',
    { result: null, repo: V.todoPick('initech', undefined, POS) });
  assert.match(other, /data-repo="" disabled/, 'not offered: nothing chosen, Take waits for a pick');
});

test('reviewsOf: the review repos in the node; a repo node without reviews says they are off', () => {
  const repos = [{ scope: 'initech/pos' }, { scope: 'personal/cleave' }];
  assert.deepEqual(V.reviewsOf(repos, ALL), { shown: repos, empty: '' });
  assert.deepEqual(V.reviewsOf(repos, INITECH), { shown: [repos[0]], empty: '' });
  assert.deepEqual(V.reviewsOf(repos, POS), { shown: [repos[0]], empty: '' });
  assert.deepEqual(V.reviewsOf(repos, { org: 'initech', repo: 'kds' }),
    { shown: [], empty: 'Reviews are off for this repo.' });
  assert.deepEqual(V.reviewsOf(repos, { org: 'empty', repo: null }),
    { shown: [], empty: 'No repo has reviews enabled.' });
  assert.deepEqual(V.reviewsOf([], ALL), { shown: [], empty: 'No repo has reviews enabled.' });
});

test('tabsHtml: Tickets and Reviews lead to the node in each tab, with the node\'s count unless 0', () => {
  const counts = { tickets: new Map([['', 4], ['initech', 3], ['initech/pos', 1]]), reviews: new Map([['initech', 0]]) };
  const html = V.tabsHtml(INITECH, 'tickets', counts);
  const tickets = tab(html, '#/tickets/initech');
  const reviews = tab(html, '#/reviews/initech');
  assert.match(tickets, /aria-current="page"/);
  assert.match(tickets, />Tickets <span class="tab-count">3<\/span><\/a>$/);
  assert.match(reviews, /aria-current="false"/);
  assert.match(reviews, />Reviews<\/a>$/, 'no number for 0');
  assert.ok(html.indexOf('#/tickets/initech') < html.indexOf('#/reviews/initech'), 'Tickets first');
  const onRepo = V.tabsHtml(POS, 'reviews', counts);
  assert.match(tab(onRepo, '#/tickets/initech/pos'), /aria-current="false"[^]*>Tickets <span class="tab-count">1</);
  assert.match(tab(onRepo, '#/reviews/initech/pos'), /aria-current="page"[^]*>Reviews<\/a>$/);
  assert.match(tab(V.tabsHtml(ALL, 'tickets', counts), '#/tickets'), /<span class="tab-count">4</);
  assert.match(tab(V.tabsHtml(ALL, 'tickets', { tickets: new Map(), reviews: new Map() }), '#/tickets'),
    />Tickets<\/a>$/, 'no counts read yet');
});

test('tabsHtml: the node\'s ids are escaped in the links', () => {
  const html = V.tabsHtml({ org: '"><img src=x onerror=alert(1)>', repo: null }, 'tickets',
    { tickets: new Map(), reviews: new Map() });
  assert.ok(!html.includes('<img'));
  // Percent-encoded in the hash (nodeHash), so no quote or bracket is left to escape.
  assert.match(html, /href="#\/tickets\/%22%3E%3Cimg%20src%3Dx%20onerror%3Dalert\(1\)%3E"/);
});

test('collapsedFor: a repo node opens its organization; any other node leaves the set as it is', () => {
  const collapsed = new Set(['initech', 'personal']);
  assert.deepEqual([...V.collapsedFor(collapsed, POS)], ['personal']);
  assert.deepEqual([...collapsed], ['initech', 'personal'], 'not changed in place');
  assert.equal(V.collapsedFor(collapsed, INITECH), collapsed);
  assert.equal(V.collapsedFor(collapsed, ALL), collapsed);
  const open = new Set(['personal']);
  assert.equal(V.collapsedFor(open, POS), open, 'already open');
});

test('Settings tab only on a repo node, without a count', () => {
  const counts = { tickets: new Map(), reviews: new Map() };
  const repoTabs = V.tabsHtml({ org: 'o', repo: 'r' }, 'tickets', counts);
  assert.match(repoTabs, /href="#\/config\/o\/r"[^>]*>Settings<\/a>/);
  assert.doesNotMatch(V.tabsHtml({ org: 'o', repo: null }, 'tickets', counts), /Settings/);
  assert.doesNotMatch(V.tabsHtml(ALL, 'tickets', counts), /Settings/);
});
