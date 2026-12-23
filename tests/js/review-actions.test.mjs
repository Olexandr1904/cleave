// The PR panel's actions (dashboard/static/js/review-actions.js): which buttons, which commands.
// Run: node --test 'tests/js/*.test.mjs'
import { test } from 'node:test';
import assert from 'node:assert/strict';

const {
  EVENTS, eventsFor, offeredEvent, prActions, resolveCommand, mainCommand, suggestedText,
} = await import('../../dashboard/static/js/review-actions.js');

const r = n => ({ n, body: `reply ${n}` });
const detail = fields => ({
  report_job: null, replies_job: null, verdicts_job: null, fix_job: null, fix: null, pushed_sha: null,
  replies: [], reply_states: {}, number_states: {}, report: null, jobs: [], ...fields,
});
const labels = buttons => buttons.map(b => b.label);

test('a protected fix offers only push anyway, with a confirm', () => {
  const a = prActions(detail({ fix_job: 'f', fix: { protected: ['.github/x.yml'] }, replies: [r(1)] }));
  assert.deepEqual(labels(a.fix), ['Push anyway + reply all…']);
  assert.equal(a.fix[0].confirm.includes('.github/x.yml'), true);
  assert.deepEqual(a.fix[0].command, { action: 'push_post', anyway: true });
  const bare = prActions(detail({ fix_job: 'f', fix: { protected: ['a'] } }));
  assert.deepEqual(labels(bare.fix), ['Push anyway…']);
  assert.deepEqual(bare.fix[0].command, { action: 'push', anyway: true });
});

test('a fix that failed lint offers only push anyway, asking about the lint; protected files ask first', () => {
  const failed = { result: 'failed', reason: 'the lint found problems', lines: ['A.kt:1:1: x'] };
  const a = prActions(detail({ fix_job: 'f', fix: { protected: [], lint: failed }, replies: [r(1)] }));
  assert.deepEqual(labels(a.fix), ['Push anyway + reply all…']);
  assert.deepEqual(a.fix[0].command, { action: 'push_post', anyway: true });
  assert.equal(a.fix[0].confirm, 'The fix failed lint. Push it anyway?');
  const bare = prActions(detail({ fix_job: 'f', fix: { protected: [], lint: failed } }));
  assert.deepEqual(labels(bare.fix), ['Push anyway…']);
  assert.deepEqual(bare.fix[0].command, { action: 'push', anyway: true });
  assert.equal(bare.fix[0].confirm, 'The fix failed lint. Push it anyway?');
  const both = prActions(detail({ fix_job: 'f', fix: { protected: ['a.yml'], lint: failed } }));
  assert.equal(both.fix[0].confirm, 'The fix touches protected files: a.yml. Push it anyway?');
});

test('a fix whose lint passed or did not run offers the plain push', () => {
  for (const lint of [{ result: 'passed' }, { result: 'not run', reason: 'the lint timed out', lines: [] }]) {
    const [button] = prActions(detail({ fix_job: 'f', fix: { protected: [], lint } })).fix;
    assert.deepEqual(button, { label: 'Push', command: { action: 'push' } });
  }
});

test('an unprotected fix offers push + reply all beside replies (one move); without replies only push', () => {
  const a = prActions(detail({ fix_job: 'f', fix: {}, replies: [r(1)] }));
  assert.deepEqual(labels(a.fix), ['Push + reply all']);
  assert.deepEqual(a.fix.map(b => b.command), [{ action: 'push_post' }]);
  assert.deepEqual(labels(prActions(detail({ fix_job: 'f', fix: {} })).fix), ['Push']);
});

test('after the push: reply to open replies only', () => {
  const a = prActions(detail({ fix_job: 'f', fix: {}, pushed_sha: 'abc', replies: [r(1), r(2)], reply_states: { 1: 'posted', 2: 'open' } }));
  assert.deepEqual([...a.fix, ...a.replies].map(b => b.label), ['Reply all', 'Reply to checked']);
  const done = prActions(detail({ fix_job: 'f', fix: {}, pushed_sha: 'abc', replies: [r(1)], reply_states: { 1: 'posted' } }));
  assert.deepEqual([...done.fix, ...done.replies], []);
});

test('replies without a fix: reply all and reply to checked', () => {
  const a = prActions(detail({ replies_job: 'a', replies: [r(1), r(3)] }));
  assert.deepEqual(a.fix, []);
  assert.deepEqual(a.replies.map(b => b.command),
    [{ action: 'post_replies', all_replies: true }, { action: 'post_replies', numbers: 'checked' }]);
});

test('a findings fix has no replies to post', () => {
  const a = prActions(detail({ fix_job: 'v', verdicts_job: 'v', fix: {}, replies: [r(1)] }));
  assert.deepEqual([...a.fix, ...a.replies].map(b => b.label), ['Push']);
});

test('a report offers post confirmed + questions and post checked with the three events', () => {
  const report = prActions(detail({ report_job: 'r', number_states: { 1: 'open' } })).report;
  assert.deepEqual(report.map(b => b.label), ['Post confirmed + questions', 'Post checked']);
  assert.deepEqual(report.map(b => b.command),
    [{ action: 'post', all_confirmed: true, questions: true }, { action: 'post', numbers: 'checked' }]);
  assert.deepEqual(prActions(detail({ report_job: 'r', number_states: { 1: 'posted' } })).report, []);
});

test('resolveCommand fills the ticked numbers and the event', () => {
  const post = { action: 'post', numbers: 'checked' };
  assert.deepEqual(resolveCommand(post, { numbers: [3, 1], event: 'APPROVE' }),
    { action: 'post', numbers: [1, 3], event: 'APPROVE' });
  assert.equal(resolveCommand(post, { numbers: [], event: 'COMMENT' }), null);  // nothing ticked: nothing to send
  assert.deepEqual(resolveCommand({ action: 'post', all_confirmed: true }, { numbers: [], event: 'COMMENT' }),
    { action: 'post', all_confirmed: true, event: 'COMMENT' });
  assert.deepEqual(resolveCommand({ action: 'push' }, { numbers: [1], event: 'APPROVE' }), { action: 'push' });
});

test('the command field addresses the newest job the operator could reply to', () => {
  const jobs = ['x', 'f', 'r', 'old'].map(id => ({ id }));
  assert.equal(prActions(detail({ jobs, report_job: 'r', fix_job: 'f' })).commandJob, 'f');
  assert.equal(prActions(detail({ jobs, report_job: 'r' })).commandJob, 'r');
  assert.equal(prActions(detail({ jobs })).commandJob, null);
});

test('mainCommand: push and reply all beside replies, else push, with the panel text when protected; reply all; '
  + 'post review with an event pick', () => {
  assert.deepEqual(mainCommand('push', detail({ fix_job: 'f', fix: { protected: [] }, replies: [r(1)] })),
    { jobId: 'f', command: { action: 'push_post' }, confirm: null, pickEvent: false });
  assert.deepEqual(mainCommand('push', detail({ fix_job: 'f', fix: { protected: ['a.yml'] }, replies: [r(1)] })),
    { jobId: 'f', command: { action: 'push_post', anyway: true },
      confirm: 'The fix touches protected files: a.yml. Push it anyway?', pickEvent: false });
  // Every reply posted already, or a findings fix (no replies of its own): the push alone.
  const allPosted = detail({ fix_job: 'f', fix: {}, replies: [r(1)], reply_states: { 1: 'posted' } });
  assert.deepEqual(mainCommand('push', allPosted).command, { action: 'push' });
  assert.deepEqual(mainCommand('push', detail({ fix_job: 'v', verdicts_job: 'v', fix: {}, replies: [r(1)] })).command,
    { action: 'push' });
  assert.deepEqual(mainCommand('push', detail({ fix_job: 'f', fix: { protected: ['a.yml', 'b.gradle'] } })),
    { jobId: 'f', command: { action: 'push', anyway: true },
      confirm: 'The fix touches protected files: a.yml, b.gradle. Push it anyway?', pickEvent: false });
  const failed = { result: 'failed', reason: 'the lint found problems', lines: [] };
  assert.deepEqual(mainCommand('push', detail({ fix_job: 'f', fix: { protected: [], lint: failed } })),
    { jobId: 'f', command: { action: 'push', anyway: true }, confirm: 'The fix failed lint. Push it anyway?',
      pickEvent: false });
  assert.deepEqual(mainCommand('push', detail({ fix_job: 'f', fix: { protected: [], lint: { result: 'passed' } } })),
    { jobId: 'f', command: { action: 'push' }, confirm: null, pickEvent: false });
  assert.deepEqual(mainCommand('replies', detail({ replies_job: 'a', replies: [r(1)] })),
    { jobId: 'a', command: { action: 'post_replies', all_replies: true }, confirm: null, pickEvent: false });
  assert.deepEqual(mainCommand('review', detail({ report_job: 'v' })),
    { jobId: 'v', command: { action: 'post', all_confirmed: true, questions: true }, confirm: null, pickEvent: true });
});

test('mainCommand: a refusal when the PR has no job for the move', () => {
  assert.equal(mainCommand('push', detail({})), 'No fix to push.');
  assert.equal(mainCommand('replies', detail({})), 'No replies drafted.');
  assert.equal(mainCommand('review', detail({})), 'No report to post.');
});

test('the panel and the main button send the same command and ask the same question before pushing', () => {
  const failed = { result: 'failed', reason: 'the lint found problems', lines: [] };
  for (const d of [detail({ fix_job: 'f', fix: { protected: ['a.yml'] } }),
    detail({ fix_job: 'f', fix: { protected: ['a.yml'] }, replies: [r(1)] }),
    detail({ fix_job: 'f', fix: { protected: [], lint: failed } }),
    detail({ fix_job: 'f', fix: { protected: [], lint: failed }, replies: [r(1)] }),
    detail({ fix_job: 'f', fix: {}, replies: [r(1)] }), detail({ fix_job: 'f', fix: {} })]) {
    const [panel] = prActions(d).fix;
    const main = mainCommand('push', d);
    assert.deepEqual([main.command, main.confirm], [panel.command, panel.confirm || null]);
  }
});

test('GitLab offers no request-changes event: Comment and Approve only, a remembered one falls back to Comment', () => {
  assert.deepEqual(eventsFor('GitHub'), EVENTS);
  assert.deepEqual(eventsFor('GitLab').map(([value]) => value), ['COMMENT', 'APPROVE']);
  assert.equal(offeredEvent('REQUEST_CHANGES', 'GitHub'), 'REQUEST_CHANGES');
  assert.equal(offeredEvent('REQUEST_CHANGES', 'GitLab'), 'COMMENT');
  assert.equal(offeredEvent('APPROVE', 'GitLab'), 'APPROVE');
  // A suggested request for changes says how GitLab posts it, as the Telegram message does.
  assert.equal(suggestedText('REQUEST_CHANGES', 'GitLab'), 'REQUEST_CHANGES (GitLab: posted as comments)');
  assert.equal(suggestedText('REQUEST_CHANGES', 'GitHub'), 'REQUEST_CHANGES');
  assert.equal(suggestedText('APPROVE', 'GitLab'), 'APPROVE');
});
