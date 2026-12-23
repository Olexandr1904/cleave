// review-actions.js — the PR panel's push, post and command controls, as a pure model (no DOM): which buttons a
// panel's detail offers and the command each one sends to POST /api/reviews/action. It mirrors fix_buttons in
// orchestrator/reviewer/messages.py (the Telegram message's buttons), with `pushed` taken from `pushed_sha`.
// A button's `numbers: 'checked'` is filled with the ticked rows by resolveCommand at the click.

export const EVENTS = [
  ['COMMENT', 'Comment'], ['APPROVE', 'Approve'], ['REQUEST_CHANGES', 'Request changes'],
];

// The events a post may carry on `forge`: GitLab has no request-changes review (messages.py review_buttons offers
// none there either).
export const eventsFor = forge => (forge === 'GitLab'
  ? EVENTS.filter(([value]) => value !== 'REQUEST_CHANGES') : EVENTS);

// The event a picker checks: `wanted` when `forge` offers it, else Comment.
export const offeredEvent = (wanted, forge) => (eventsFor(forge).some(([value]) => value === wanted)
  ? wanted : 'COMMENT');

// The report's suggested event as a picker names it: on GitLab a request for changes is posted as comments (as the
// Telegram message says).
export const suggestedText = (event, forge) => (forge === 'GitLab' && event === 'REQUEST_CHANGES'
  ? `${event} (GitLab: posted as comments)` : event);

const isOpen = (states, n) => !states || states[n] !== 'posted';

// Whether the detail has a drafted reply not posted yet that is not a findings fix's (its verdicts job has none to
// post): beside a fix, pushing and replying is then one move.
function repliesOpen(detail) {
  const findings = Boolean(detail.fix_job) && detail.fix_job === detail.verdicts_job;
  return !findings && (detail.replies || []).some(entry => isOpen(detail.reply_states, entry.n));
}

// The question before pushing a fix that touches protected files (the panel's Push anyway… and the main button's).
export function protectedConfirm(files) {
  return `The fix touches protected files: ${files.join(', ')}. Push it anyway?`;
}

// The question before pushing a fix that failed lint and touches no protected file.
export function lintConfirm() {
  return 'The fix failed lint. Push it anyway?';
}

// The question before a fix's "push anyway", or null for a plain push. The detail carries run.fix whole, without
// the board's needs_anyway: the same rule as needs_anyway in orchestrator/reviewer/fix.py, protected files first.
function anywayConfirm(fix) {
  const files = fix.protected || [];
  if (files.length) return protectedConfirm(files);
  return fix.lint && fix.lint.result === 'failed' ? lintConfirm() : null;
}

function fixButtons(detail, withReplies) {
  const fix = detail.fix;
  if (!fix) return [];
  if (detail.pushed_sha) return withReplies ? [{ label: 'Reply all', command: { action: 'post_replies', all_replies: true } }] : [];
  const confirm = anywayConfirm(fix);
  if (confirm) {
    return [{
      label: withReplies ? 'Push anyway + reply all…' : 'Push anyway…',
      command: { action: withReplies ? 'push_post' : 'push', anyway: true },
      confirm,
    }];
  }
  return withReplies
    ? [{ label: 'Push + reply all', command: { action: 'push_post' } }]
    : [{ label: 'Push', command: { action: 'push' } }];
}

export function prActions(detail) {
  const withReplies = repliesOpen(detail);
  const fix = fixButtons(detail, withReplies);
  const replyBar = [];
  if (withReplies) {
    if (!detail.fix) replyBar.push({ label: 'Reply all', command: { action: 'post_replies', all_replies: true } });
    replyBar.push({ label: 'Reply to checked', command: { action: 'post_replies', numbers: 'checked' } });
  }
  const states = detail.number_states || {};
  const numbers = detail.report ? detail.report.items.map(item => item.number) : Object.keys(states);
  const report = detail.report_job && numbers.some(n => isOpen(states, n)) ? [
    { label: 'Post confirmed + questions', command: { action: 'post', all_confirmed: true, questions: true } },
    { label: 'Post checked', command: { action: 'post', numbers: 'checked' } },
  ] : [];
  const replyable = new Set([detail.report_job, detail.replies_job, detail.verdicts_job, detail.fix_job]);
  replyable.delete(null);
  replyable.delete(undefined);
  const newest = (detail.jobs || []).find(job => replyable.has(job.id));
  return { fix, replies: replyBar, report, commandJob: newest ? newest.id : null };
}

// The command to send: 'checked' becomes the ticked numbers (null when none is ticked), and a post carries the
// chosen review event.
export function resolveCommand(command, { numbers, event }) {
  const out = { ...command };
  if (out.numbers === 'checked') {
    if (!numbers.length) return null;
    out.numbers = [...numbers].sort((a, b) => a - b);
  }
  if (out.action === 'post') out.event = event;
  return out;
}

// The command of a card's main move (reviews-board.js cleaveMove) against the PR's detail: its job, the command,
// the question to ask first and whether to pick the review event; or why there is nothing to send. The push move
// sends what the panel's push button does: push and reply all beside replies to post, else the push alone. Whatever
// else stops it (pushed already, nothing left to post) is the layer's answer.
export function mainCommand(kind, detail) {
  if (kind === 'push') {
    if (!detail.fix_job || !detail.fix) return 'No fix to push.';
    const action = repliesOpen(detail) ? 'push_post' : 'push';
    const confirm = anywayConfirm(detail.fix);
    return confirm
      ? { jobId: detail.fix_job, command: { action, anyway: true }, confirm, pickEvent: false }
      : { jobId: detail.fix_job, command: { action }, confirm: null, pickEvent: false };
  }
  if (kind === 'replies') {
    if (!detail.replies_job) return 'No replies drafted.';
    return { jobId: detail.replies_job, command: { action: 'post_replies', all_replies: true }, confirm: null, pickEvent: false };
  }
  if (!detail.report_job) return 'No report to post.';
  return { jobId: detail.report_job, command: { action: 'post', all_confirmed: true, questions: true }, confirm: null, pickEvent: true };
}
