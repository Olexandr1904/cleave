// The Tickets view's model (dashboard/static/js/runs-board.js): columns, a card's lines and buttons, the panel.
// Run: node --test 'tests/js/*.test.mjs'
process.env.TZ = 'UTC';

import { test } from 'node:test';
import assert from 'node:assert/strict';

const B = await import('../../dashboard/static/js/runs-board.js');

const NOW = Date.parse('2026-12-05T12:00:00Z');
const ago = minutes => new Date(NOW - minutes * 60e3).toISOString();

function card(fields = {}) {
  return {
    id: 'a1b2c3d4e5f6', scope: 'acme/app', ticket_id: 'ACME-1', summary: 'Login loops',
    ticket_url: 'https://tracker.example.com/browse/ACME-1', skill: 'fix-this', state: 'waiting', phase: 'work',
    column: 'progress', waits_for: 'you', since: ago(14), version: ago(14), reason: '', outcome: '', retry_at: '',
    review_step: '', sending: false, pr_number: null, pr_url: '',
    pr_in_reviews: false, offers: [], has_text: true, ...fields,
  };
}

const HOSTILE = ['<script>alert(1)</script>', '"><img src=x onerror=alert(1)>'];

test('COLUMNS: Unsorted, In progress, then Done', () => {
  assert.deepEqual(B.COLUMNS, [{ key: 'todo', title: 'Unsorted' }, { key: 'progress', title: 'In progress' },
    { key: 'done', title: 'Done' }]);
});

test('boardColumns: the runs that wait for you first, longest wait on top, then the others oldest first; Done newest first', () => {
  const cards = [
    card({ id: 'work-new', state: 'running', waits_for: 'cleave', since: ago(5) }),
    card({ id: 'you-new', state: 'waiting', waits_for: 'you', since: ago(10) }),
    card({ id: 'work-old', state: 'queued', waits_for: 'cleave', since: ago(60) }),
    card({ id: 'you-old', state: 'stopped', waits_for: 'you', since: ago(30) }),
    card({ id: 'done-old', state: 'dropped', column: 'done', waits_for: '', since: ago(600) }),
    card({ id: 'done-new', state: 'pr_open', column: 'done', waits_for: '', since: ago(120) }),
  ];
  const cols = B.boardColumns(cards);
  assert.deepEqual(cols.progress.map(c => c.id), ['you-old', 'you-new', 'work-old', 'work-new']);
  assert.deepEqual(cols.done.map(c => c.id), ['done-new', 'done-old']);
  assert.deepEqual(B.boardColumns([]), { progress: [], done: [] });
});

test('stateLine: one line per state', () => {
  const line = fields => B.stateLine(card(fields), NOW);
  assert.equal(line({ sending: true, state: 'waiting' }), 'its message is going out to Telegram');
  assert.equal(line({ state: 'queued' }), 'queued');
  assert.equal(line({ state: 'running', phase: 'work' }), 'working: work');
  assert.equal(line({ state: 'running', phase: 'gates' }), 'working: gates');
  assert.equal(line({ state: 'running', phase: 'review', review_step: 'read' }), 'plan review: the reader reads the plan');
  assert.equal(line({ state: 'running', phase: 'review', review_step: 'answer' }), 'plan review: the author answers');
  assert.equal(line({ state: 'running', phase: 'review', review_step: 'relay' }), 'plan review: the stop is on its way');
  assert.equal(line({ state: 'gates' }), 'gates');
  assert.equal(line({ state: 'deferred', retry_at: '2026-12-05T13:05:00+00:00' }), 'deferred until 13:05');
  assert.equal(line({ state: 'waiting' }), 'asked you');
  assert.equal(line({ state: 'stopped', reason: 'tests fail' }), 'stopped: tests fail');
  assert.equal(line({ state: 'stopped' }), 'stopped by the skill');
  assert.equal(line({ state: 'interrupted' }), 'interrupted by a restart');
  assert.equal(line({ state: 'no_change', outcome: 'not an app bug' }), 'no change: not an app bug');
  // A Done card names its PR once: the number is on the link line.
  assert.equal(line({ state: 'pr_open', pr_number: 214 }), 'PR open');
  // A reason that already says how the run ended is said alone.
  assert.equal(line({ state: 'dropped', reason: 'dropped by the operator' }), 'dropped by the operator');
  assert.equal(line({ state: 'dropped', reason: 'closed by the operator' }), 'closed by the operator');
  assert.equal(line({ state: 'dropped', reason: 'droppedness' }), 'dropped: droppedness');  // not the word
  assert.equal(line({ state: 'dropped', reason: 'the ticket was closed' }), 'dropped: the ticket was closed');
  assert.equal(line({ state: 'dropped' }), 'dropped');
  assert.equal(line({ state: 'failed', reason: 'push refused' }), 'failed: push refused');
});

test('no compare line is drawn and no comparison export is left', () => {
  assert.equal(B.compareLine, undefined);
  assert.doesNotMatch(B.cardHtml(card({ state: 'pr_open', pr_number: 7 }), { now: NOW }), /runs-compare/);
});

test('moveText: whose move and since when', () => {
  assert.equal(B.moveText(card({ waits_for: 'you', since: ago(14) }), NOW), 'waiting for you · 14 min');
  assert.equal(B.moveText(card({ waits_for: 'cleave', since: ago(12) }), NOW), 'working · 12 min');
  assert.equal(B.moveText(card({ waits_for: 'cleave', since: ago(150) }), NOW), 'working · 2 h');
  assert.equal(B.moveText(card({ column: 'done', waits_for: '' }), NOW), '');
});

test('buttonsOf: the offers in a fixed order, Drop asks first, reply is the panel\'s box', () => {
  const buttons = B.buttonsOf(card({ ticket_id: 'ACME-12', offers: ['take', 'reply', 'close', 'drop', 'approve'] }));
  assert.deepEqual(buttons.map(b => b.action), ['approve', 'drop', 'close', 'take']);
  assert.deepEqual(buttons.map(b => b.label), ['Approve', 'Drop', 'Close', 'Take again']);
  assert.equal(buttons[1].confirm, 'Drop ACME-12? Nothing more is pushed.');
  assert.equal(buttons[0].confirm, undefined);
  assert.equal(buttons[2].confirm, undefined);
  assert.equal(buttons[3].confirm, undefined);
  assert.deepEqual(B.buttonsOf(card({ offers: ['reply'] })), []);
});

test('prLink: the Reviews view when reviewer mode serves the repo, else the forge, else the number alone', () => {
  assert.deepEqual(B.prLink(card({ pr_number: 214, pr_url: 'https://forge.example.com/pr/214', pr_in_reviews: true })),
    { href: '#/reviews/acme/app', text: 'PR #214 → Reviews' });
  assert.deepEqual(B.prLink(card({ pr_number: 214, pr_url: 'https://forge.example.com/pr/214' })),
    { href: 'https://forge.example.com/pr/214', text: 'PR #214' });
  assert.equal(B.prLink(card({ pr_number: null, pr_in_reviews: true })), null);  // a repo in Reviews, no PR yet
  // No web address: the number as text, never the address.
  assert.deepEqual(B.prLink(card({ pr_number: 214, pr_url: 'javascript:alert(1)' })), { href: '', text: 'PR #214' });
  assert.equal(B.prLink(card({ pr_number: null })), null);
});

test('prLink: the Reviews link encodes the ids as the tree\'s hashes do, so a space or a % reaches the repo', () => {
  assert.equal(B.prLink(card({ scope: 'my org/a%zz', pr_number: 7, pr_in_reviews: true })).href,
    '#/reviews/my%20org/a%25zz');
});

test('cardHtml: the key and title link to the tracker, the lines, the buttons with the version, the last answer', () => {
  const html = B.cardHtml(card({ offers: ['approve', 'drop', 'reply'] }), { now: NOW, result: null });
  assert.match(html, /data-run-card="a1b2c3d4e5f6"/);
  assert.equal((html.match(/href="https:\/\/tracker\.example\.com\/browse\/ACME-1"/g) || []).length, 2);
  for (const part of ['Login loops', 'fix-this', 'asked you', 'waiting for you · 14 min']) assert.ok(html.includes(part), part);
  assert.match(html, /data-run-act="approve" data-run-id="a1b2c3d4e5f6" data-version="[^"]+"[^>]*>Approve</);
  assert.match(html, /data-run-act="drop"[^>]*>Drop</);
  assert.doesNotMatch(html, /data-run-act="reply"/);
  const answered = B.cardHtml(card(), { now: NOW, result: { state: 'refused', text: 'First line.\nSecond line.' } });
  assert.match(answered, /class="review-result is-refused" role="status"><b>refused<\/b>\s*<span>First line\. …<\/span>/);
  assert.doesNotMatch(answered, /Second line/);
  const working = B.cardHtml(card(), { now: NOW, result: { state: 'running', text: 'Working…' } });
  assert.match(working, /is-running[^>]*><b>running<\/b>\s*<span>Working…<\/span>/);
  const pr = B.cardHtml(card({ column: 'done', state: 'pr_open', pr_number: 7, pr_in_reviews: true }), { now: NOW });
  assert.match(pr, /href="#\/reviews\/acme\/app"[^>]*>PR #7 → Reviews</);
  assert.equal((pr.match(/#7/g) || []).length, 1);   // named once
  assert.ok(pr.includes('<span>PR open</span>'));
  const bare = B.cardHtml(card({ column: 'done', state: 'pr_open', pr_number: 7, pr_url: '' }), { now: NOW });
  assert.match(bare, /<span class="reviews-num">PR #7<\/span>/);
});

test('cardHtml: a tracker link that is no web address is no link', () => {
  const html = B.cardHtml(card({ ticket_url: 'javascript:alert(1)' }), { now: NOW });
  assert.doesNotMatch(html, /href=/);
  assert.doesNotMatch(html, /javascript/);
  assert.ok(html.includes('ACME-1') && html.includes('Login loops'));
});

test('cardHtml and panelHtml: hostile text from a session, a ticket or a forge shows as text', () => {
  for (const evil of HOSTILE) {
    const hostile = card({
      summary: evil, reason: evil, outcome: evil, ticket_id: evil, skill: evil, phase: evil, review_step: evil,
      state: 'stopped', offers: ['approve', 'drop', 'reply'], pr_number: evil, pr_url: `https://x.example.com/${evil}`,
      text: evil, model: evil, notes_dir: evil, started_at: evil, shown_at: evil,
    });
    const result = { state: evil, text: evil };
    const html = B.cardHtml(hostile, { now: NOW, result }) + B.panelHtml(hostile, { now: NOW, result, draft: { text: evil, version: '' } })
      + B.cardHtml({ ...hostile, state: 'no_change' }, { now: NOW }) + B.cardHtml({ ...hostile, state: 'running', phase: 'review' }, { now: NOW });
    assert.doesNotMatch(html, /<script/i, evil);
    assert.doesNotMatch(html, /<img/i, evil);
    assert.doesNotMatch(html, /"><img/, evil);
    assert.ok(html.includes(evil.startsWith('<') ? '&lt;script&gt;alert(1)&lt;/script&gt;' : '&quot;&gt;&lt;img src=x onerror=alert(1)&gt;'), evil);
  }
});

test('panelHtml: the message in full, the buttons, the reply box only when a reply is offered, the facts', () => {
  const detail = card({
    offers: ['approve', 'drop', 'reply'], text: 'Plan:\n1. fix the loop\n2. test it', shown_at: ago(14),
    model: 'opus', turns: 12, tokens_in: 3400, tokens_out: 900, started_at: ago(40), notes_dir: '/srv/notes/run',
  });
  const html = B.panelHtml(detail, { now: NOW, result: null, draft: '' });
  assert.match(html, /<pre class="report-content">Plan:\n1\. fix the loop\n2\. test it<\/pre>/);
  assert.match(html, /data-run-act="approve"/);
  assert.match(html, /<form[^>]*data-run-reply="a1b2c3d4e5f6"\s+data-version="[^"]+"/);  // the reply sends the version
  assert.match(html, /data-run-close/);
  for (const part of ['opus', '12', '3400', '900', '/srv/notes/run']) assert.ok(html.includes(part), part);
  const noReply = B.panelHtml({ ...detail, offers: ['approve'] }, { now: NOW });
  assert.doesNotMatch(noReply, /data-run-reply/);
  const noText = B.panelHtml({ ...detail, has_text: false, text: '' }, { now: NOW });
  assert.match(noText, /the message is in Telegram/i);
  assert.doesNotMatch(noText, /<pre/);
  const answered = B.panelHtml(detail, { now: NOW, result: { state: 'done', text: 'Approved.\nThe session goes on.' } });
  assert.match(answered, /<span>Approved\.\nThe session goes on\.<\/span>/);  // all of it, not the first line
});

test('resultLineHtml: the state as a word and the text, escaped', () => {
  assert.match(B.resultLineHtml({ state: 'done', text: 'a <b>' }),
    /class="review-result is-done" role="status"><b>done<\/b>\s*<span>a &lt;b&gt;<\/span>/);
});

test('takeKeys: commas, spaces, new lines, case and duplicates; junk dropped', () => {
  assert.deepEqual(B.takeKeys('acme-1, ACME-2 acme-1'), ['ACME-1', 'ACME-2']);
  assert.deepEqual(B.takeKeys('ACME-3\nacme-4,,  ACME-3;x ACME- -5 12 <b>-1 app_x-9'), ['ACME-3', 'ACME-4', 'APP_X-9']);
  assert.deepEqual(B.takeKeys(''), []);
  assert.deepEqual(B.takeKeys(undefined), []);
});

test('takeAnswerHtml: the taken keys and each refusal line, escaped', () => {
  const html = B.takeAnswerHtml({ taken: ['ACME-1'], refused: ['ACME-2: not found, or its repo is not on the skill flow',
    '<script>alert(1)</script>'] });
  assert.match(html, /<b>taken<\/b>\s*<span>ACME-1<\/span>/);
  assert.match(html, /<b>refused<\/b>\s*<span>ACME-2: not found, or its repo is not on the skill flow<\/span>/);
  assert.doesNotMatch(html, /<script/);
  assert.ok(html.includes('&lt;script&gt;'));
  assert.doesNotMatch(B.takeAnswerHtml({ taken: [], refused: ['ACME-9: x'] }), /taken/);
});

test('every Drop button carries its ticket for the confirmation, escaped, on the card and in the panel', () => {
  for (const ticket of ['ACME-12', ...HOSTILE]) {
    const run = card({ ticket_id: ticket, offers: ['approve', 'drop', 'reply'] });
    for (const html of [B.cardHtml(run, { now: NOW }), B.panelHtml(run, { now: NOW })]) {
      const drops = html.match(/<button[^>]*data-run-act="drop"[^>]*>/g) || [];
      assert.equal(drops.length, 1, html);
      const attr = drops[0].match(/data-ticket="([^"]*)"/);
      assert.ok(attr, drops[0]);
      assert.equal(attr[1], ticket.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
        .replaceAll('"', '&quot;'));
      assert.doesNotMatch(html, /<script|<img/);
    }
  }
  assert.equal(B.dropConfirm('ACME-12'), 'Drop ACME-12? Nothing more is pushed.');
  assert.equal(B.buttonsOf(card({ ticket_id: 'ACME-12', offers: ['drop'] }))[0].confirm, B.dropConfirm('ACME-12'));
});

test('a reply goes with the version it was typed against', () => {
  const empty = { text: '', version: '' };
  // The first character is typed while the panel shows version A: the draft keeps A as the detail moves to B.
  let draft = B.nextDraft(empty, 'y', 'A');
  draft = B.nextDraft(draft, 'yes, go', 'B');
  assert.deepEqual(draft, { text: 'yes, go', version: 'A' });
  assert.equal(B.replyVersion(draft, 'B'), 'A');
  // A refused reply keeps the text and is pinned to the run as the refusal showed it (its card's version): a newer
  // message shown later does not move it.
  const refused = B.draftAfterAnswer(draft, 'refused', 'B');
  assert.deepEqual(refused, { text: 'yes, go', version: 'B' });
  assert.equal(B.replyVersion(refused, 'C'), 'B');
  assert.equal(B.replyVersion(B.nextDraft(refused, 'yes, go on', 'C'), 'C'), 'B');
  // A refusal without a card (the run not known, or its card not built): the version shown at the next Send.
  const cardless = B.draftAfterAnswer(draft, 'refused', undefined);
  assert.deepEqual(cardless, { text: 'yes, go', version: '' });
  assert.equal(B.replyVersion(cardless, 'C'), 'C');
  // A failed request (network, 500) keeps the draft and its version.
  assert.deepEqual(B.draftAfterAnswer(draft, 'failed', undefined), draft);
  // A reply taken empties the box; an emptied box starts afresh at the version shown.
  assert.deepEqual(B.draftAfterAnswer(draft, 'done', 'B'), empty);
  const cleared = B.nextDraft(draft, '', 'B');
  assert.deepEqual(cleared, empty);
  assert.equal(B.nextDraft(cleared, 'n', 'C').version, 'C');
});

test('panelHtml: the reply box shows the draft\'s text', () => {
  const html = B.panelHtml(card({ offers: ['reply'] }), { now: NOW, draft: { text: 'half typed', version: 'A' } });
  assert.match(html, /<textarea[^>]*>half typed<\/textarea>/);
});

test('panelHtml: a newer message going out is said above the message', () => {
  const notice = 'A newer message is going out to Telegram and is not shown here yet.';
  const sending = B.panelHtml(card({ sending: true, text: 'Which login?' }), { now: NOW });
  assert.match(sending, new RegExp(`<h4>The newest message</h4><div class="reviews-sub">${notice}</div><pre`));
  assert.ok(!B.panelHtml(card({ text: 'Which login?' }), { now: NOW }).includes(notice));
});

test('caretAfter: the caret, the selection and the scroll of a box kept over a redraw, within the text', () => {
  assert.deepEqual(B.caretAfter({ start: 5, end: 9, scrollTop: 40, length: 20 }), { start: 5, end: 9, scrollTop: 40 });
  assert.deepEqual(B.caretAfter({ start: 12, end: 12, scrollTop: 0, length: 12 }), { start: 12, end: 12, scrollTop: 0 });
  // The text grew shorter meanwhile: the caret at its end.
  assert.deepEqual(B.caretAfter({ start: 8, end: 15, scrollTop: 40, length: 6 }), { start: 6, end: 6, scrollTop: 40 });
  assert.deepEqual(B.caretAfter({ start: 3, end: 15, scrollTop: 0, length: 6 }), { start: 3, end: 6, scrollTop: 0 });
  assert.deepEqual(B.caretAfter({ start: 0, end: 0, scrollTop: 0, length: 0 }), { start: 0, end: 0, scrollTop: 0 });
});

// ── the To do column ──

const READ = '2026-12-05T11:57:00Z';   // three minutes before NOW
const todoCard = extra => ({ key: 'ACME-1', url: 'https://acme.example/browse/ACME-1', summary: 'Fix login',
  status: 'Open', priority: 'High', issue_type: 'Bug', offers: ['app'], blocked: '', ...extra });

test('To do is the first column', () => {
  assert.deepEqual(B.COLUMNS.map(c => c.key), ['todo', 'progress', 'done']);
  assert.equal(B.COLUMNS[0].title, 'Unsorted');
});

test('todo read line says how long ago', () => {
  assert.equal(B.todoReadLine({ read_at: READ, error: '' }, NOW), 'read 3 min ago');
  assert.equal(B.todoReadLine({ read_at: '2026-12-05T11:59:40Z', error: '' }, NOW), 'read just now');
});

test('todo read line says why Jira was not read', () => {
  assert.equal(B.todoReadLine({ read_at: READ, error: 'ConnectTimeout' }, NOW),
    'Jira not read: ConnectTimeout (list from 3 min ago)');
  assert.equal(B.todoReadLine({ read_at: '', error: 'HTTPStatusError 401' }, NOW), 'Jira not read: HTTPStatusError 401');
});

test('todo card escapes the summary', () => {
  const html = B.todoCardHtml(todoCard({ summary: '<img src=x onerror=alert(1)>' }), 'acme', {});
  assert.ok(!html.includes('<img'));
  assert.ok(html.includes('&lt;img'));
});

test('todo card without a web url has no link', () => {
  const html = B.todoCardHtml(todoCard({ url: 'javascript:alert(1)' }), 'acme', {});
  assert.ok(!html.includes('href'));
  assert.ok(html.includes('ACME-1'));
});

test('todo card shows status, priority and type', () => {
  assert.ok(B.todoCardHtml(todoCard(), 'acme', {}).includes('Open · High · Bug'));
});

test('todo card with one offer has a Take button', () => {
  const html = B.todoCardHtml(todoCard(), 'acme', {});
  assert.match(html, /<button[^>]*data-todo-take[^>]*data-project="acme"[^>]*data-key="ACME-1"[^>]*data-repo="app"/);
  assert.ok(!html.includes('<select'));
});

test('todo card with several offers asks for the repo', () => {
  const html = B.todoCardHtml(todoCard({ offers: ['app', 'web'] }), 'acme', {});
  assert.ok(html.includes('<select'));
  assert.ok(html.includes('<option value="app">app</option>') && html.includes('<option value="web">web</option>'));
  assert.match(html, /<button[^>]*data-todo-take[^>]*disabled/);
});

test('todo card blocked names the repo and has no Take button', () => {
  const html = B.todoCardHtml(todoCard({ offers: [], blocked: 'web' }), 'acme', {});
  assert.ok(html.includes('labelled for web, which is not on the skill flow'));
  assert.ok(!html.includes('data-todo-take'));
});

test('todo card shows its press answer', () => {
  const html = B.todoCardHtml(todoCard(), 'acme', { result: { state: 'refused', text: 'Not labelled: X. Nothing was taken.' } });
  assert.ok(html.includes('Not labelled: X. Nothing was taken.'));
});

test('todo card keeps the repo chosen across a redraw', () => {
  const html = B.todoCardHtml(todoCard({ offers: ['app', 'web'] }), 'acme', { repo: 'web' });
  assert.ok(html.includes('<option value="web" selected>web</option>'));
  assert.match(html, /<button[^>]*data-todo-take[^>]*data-repo="web"/);
  assert.doesNotMatch(html, /<button[^>]*data-todo-take[^>]*disabled/);
});

test('a To do card that was answered stays, without its button, until the list is read again', () => {
  const projects = [{ project: 'acme', read_at: READ, error: '', cards: [todoCard({ key: 'ACME-2' })] }];
  const kept = new Map([['todo:acme:ACME-1', { project: 'acme', read_at: READ, card: todoCard() }]]);
  const [acme] = B.todoWithAnswered(projects, kept);
  assert.deepEqual(acme.cards.map(c => c.key), ['ACME-2', 'ACME-1']);
  assert.equal(acme.cards[1].answered, true);
  assert.ok(!B.todoCardHtml(acme.cards[1], 'acme', { result: { state: 'refused', text: 'x' } }).includes('<button'));
  // Read again: the list says what is true now.
  const later = [{ ...projects[0], read_at: '2026-12-05T11:59:00Z' }];
  assert.deepEqual(B.todoWithAnswered(later, kept)[0].cards.map(c => c.key), ['ACME-2']);
  // Still listed: shown once, as listed.
  const still = [{ ...projects[0], cards: [todoCard()] }];
  assert.deepEqual(B.todoWithAnswered(still, kept)[0].cards.map(c => c.key), ['ACME-1']);
});

// ── Unsorted, Move and Hide ──

test('a card offering unsort and move has Back to Unsorted and one Move to <repo> button', () => {
  const html = B.cardHtml(card({ offers: ['unsort', 'move'], targets: ['parent'] }), { now: NOW });
  assert.match(html, /<button[^>]*data-run-act="unsort"[^>]*>Back to Unsorted<\/button>/);
  assert.match(html, /<button[^>]*data-run-act="move"[^>]*data-repo="parent"[^>]*>Move to parent<\/button>/);
  assert.doesNotMatch(html, /<select/);
});

test('a card with several targets has a select of them and a disabled Move until one is chosen', () => {
  const c = card({ offers: ['move'], targets: ['parent', 'child'] });
  const html = B.cardHtml(c, { now: NOW });
  assert.match(html, /<select[^>]*data-run-move-repo[\s\S]*value="parent"[\s\S]*value="child"[\s\S]*<\/select>/);
  assert.match(html, /<button[^>]*data-run-act="move"[^>]*disabled[^>]*>Move<\/button>/);
  const chosen = B.cardHtml(c, { now: NOW, repo: 'child' });
  assert.match(chosen, /<button[^>]*data-run-act="move"[^>]*data-repo="child"(?![^>]*disabled)[^>]*>Move<\/button>/);
});

test('a move target is escaped; no targets means no Move', () => {
  const html = B.cardHtml(card({ offers: ['move'], targets: [HOSTILE[1]] }), { now: NOW });
  assert.ok(!html.includes(HOSTILE[1]) && !html.includes('<img'));
  assert.doesNotMatch(B.cardHtml(card({ offers: ['move'], targets: [] }), { now: NOW }), /data-run-act="move"/);
});

test('a todo card has a Hide button, also when blocked', () => {
  assert.match(B.todoCardHtml(todoCard(), 'acme', {}), /<button[^>]*data-todo-hide[^>]*data-project="acme"[^>]*data-key="ACME-1"/);
  assert.match(B.todoCardHtml(todoCard({ offers: [], blocked: 'web' }), 'acme', {}), /data-todo-hide/);
});

test('the hidden section is collapsed, counts n and has n Unhide buttons', () => {
  const hidden = [{ key: 'ACME-2', url: '', summary: 'One', status: 'Open' }, { key: 'ACME-3', url: '', summary: '<b>Two</b>', status: 'Open' }];
  const html = B.hiddenHtml('acme', hidden, false, new Map());
  assert.match(html, /<details(?![^>]*\bopen\b)[^>]*>\s*<summary>Hidden \(2\)<\/summary>/);
  assert.equal((html.match(/data-todo-unhide/g) || []).length, 2);
  assert.ok(!html.includes('<b>Two</b>'));
  assert.match(B.hiddenHtml('acme', hidden, true, new Map()), /<details[^>]*\bopen\b/);
  assert.equal(B.hiddenHtml('acme', [], false, new Map()), '');
});

test('Back to Unsorted and Move ask first, by the pressed button\'s ticket', () => {
  // Worded for a label-free organization too, which has no repo label to remove.
  assert.equal(B.unsortConfirm('ACME-12'), 'Send ACME-12 back to Unsorted? This run ends and the ticket goes back as it was before Cleave took it.');
  assert.equal(B.moveConfirm('ACME-12', 'parent'), 'Move ACME-12 to parent? This run ends and a new run starts there.');
  const c = card({ ticket_id: 'ACME-12', offers: ['unsort', 'move'], targets: ['parent'] });
  assert.equal(B.buttonsOf(c).find(b => b.action === 'unsort').confirm, B.unsortConfirm('ACME-12'));
  for (const html of [B.cardHtml(c, { now: NOW }), B.panelHtml(c, { now: NOW })]) {
    assert.match(html, /<button[^>]*data-run-act="unsort"[^>]*data-ticket="ACME-12"/);
    assert.match(html, /<button[^>]*data-run-act="move"[^>]*data-ticket="ACME-12"/);
  }
});

test('a todo result goes stale once its project is read again', () => {
  const lists = [{ project: 'acme', read_at: READ, cards: [] }, { project: 'beta', read_at: '2026-12-05T12:00:00Z', cards: [] }];
  const reads = new Map([
    ['todo:acme:ACME-1', { project: 'acme', read_at: READ }],
    ['todo:beta:BETA-1', { project: 'beta', read_at: READ }],
    ['todo:gone:GONE-1', { project: 'gone', read_at: READ }],
  ]);
  assert.deepEqual(B.staleTodo(reads, lists), ['todo:beta:BETA-1', 'todo:gone:GONE-1']);
});

test('a todo press still waiting for its answer is never stale', () => {
  // Its entry is held by the list known when the answer arrives (asAnswered): dropped now, its answer would stay for good.
  const lists = [{ project: 'acme', read_at: '2026-12-05T12:00:00Z', cards: [] }];
  const reads = new Map([
    ['todo:acme:ACME-1', { project: 'acme', read_at: READ }],
    ['todo:acme:ACME-2', { project: 'acme', read_at: READ }],
  ]);
  assert.deepEqual(B.staleTodo(reads, lists, new Set(['todo:acme:ACME-1'])), ['todo:acme:ACME-2']);
});

test('an unhidden ticket stays in Hidden with its answer, without Unhide, until the list is read again', () => {
  const hidden = [{ key: 'ACME-2', url: '', summary: 'Two', status: 'Open' }];
  const kept = new Map([['todo:acme:ACME-3', { project: 'acme', read_at: READ, card: { key: 'ACME-3', url: '', summary: 'Three' } }]]);
  const rows = B.hiddenWithAnswered('acme', READ, hidden, kept);
  assert.deepEqual(rows.map(h => [h.key, Boolean(h.answered)]), [['ACME-2', false], ['ACME-3', true]]);
  const html = B.hiddenHtml('acme', rows, true, new Map([['todo:acme:ACME-3', { state: 'done', text: 'Back in Unsorted after the next read.' }]]));
  assert.ok(html.includes('Back in Unsorted after the next read.'));
  assert.equal((html.match(/data-todo-unhide/g) || []).length, 1);
  assert.match(html, /<summary>Hidden \(1\)<\/summary>/);
  assert.deepEqual(B.hiddenWithAnswered('acme', '2026-12-05T12:00:00Z', hidden, kept).map(h => h.key), ['ACME-2']);
  assert.deepEqual(B.hiddenWithAnswered('beta', READ, [], kept), []);
});

test('a todo project without hidden tickets in its answer has none', () => {
  assert.deepEqual(B.hiddenWithAnswered('acme', READ, undefined, new Map()), []);
  assert.equal(B.hiddenHtml('acme', B.hiddenWithAnswered('acme', READ, undefined, new Map()), false, new Map()), '');
});

test('a todo press is held by the list known when its answer arrives, not the one it was pressed on', () => {
  // A read while the press waited would otherwise make its answer stale at once.
  const lists = [{ project: 'acme', read_at: '2026-12-05T12:00:00Z', cards: [] }];
  const entry = { project: 'acme', read_at: READ, card: { key: 'ACME-3' } };
  assert.deepEqual(B.asAnswered(entry, lists), { project: 'acme', read_at: '2026-12-05T12:00:00Z', card: { key: 'ACME-3' } });
  assert.deepEqual(B.staleTodo(new Map([['todo:acme:ACME-3', B.asAnswered(entry, lists)]]), lists), []);
  assert.equal(B.asAnswered(entry, []).read_at, '');
});
