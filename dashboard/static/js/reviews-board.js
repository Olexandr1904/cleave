// reviews-board.js — the Reviews board's model: which column a PR is in, the four tiles, a card, its buttons and
// the confirmation before re-running a review or a fix. Pure functions of the /api/reviews rows: no DOM, so Node
// can test them (tests/js/reviews-board.test.mjs). reviews.js draws the board and handles its events.

import { esc } from './helpers.js';

// Left to right. A PR is in one column: my review or re-check, or a PR I have no role on (it is open for review),
// else any other move of mine but merge or a fix ready to push (the push is my move), else my merge; no move of
// mine, With others.
export const COLUMNS = [
  { key: 'review', title: 'To review', hint: 'your review or re-check; PRs you are not on', empty: 'Nothing to review' },
  { key: 'fix', title: 'To fix', hint: 'your move on your PR', empty: 'Nothing to fix' },
  { key: 'others', title: 'With others', hint: 'no move of yours', empty: "Nobody else's move" },
  { key: 'merge', title: 'To merge', hint: 'your merge', empty: 'Nothing to merge' },
];

const WORDS = {
  review: 'review', recheck: 're-check', merge: 'merge', resolve_conflicts: 'resolve conflicts',
  request_review: 'request review', answer_threads: 'answer threads', resolve_threads: 'resolve threads',
  address_review: 'address review', finish_draft: 'finish draft', fix_checks: 'fix checks',
};
const PENDING = ['queued', 'running', 'deferred'];
const REPORTED = ['done', 'posted', 'stale'];  // a report of its head exists: Review now would supersede it
const SHOWN = ['done', 'posted', 'stale'];  // a report the board shows; a stale one (my turn left) dimmed
// The finding kinds the card counts, in severity order: [key, class, word for 1, word for more].
const KINDS = [
  ['critical', 'c', 'critical', 'critical'], ['major', 'mj', 'major', 'major'],
  ['minor', 'mn', 'minor', 'minor'], ['question', 'q', 'question', 'questions'],
];
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

export const actionWords = action => WORDS[action] ?? String(action).replaceAll('_', ' ');

export const isMine = pr => pr.roles.includes('author');
// Not its author, an assignee or a reviewer: the board lists it because the repo's status command lists every PR.
export const notInvolved = pr => !pr.roles.length;

// The PR's newest fix (of either kind) is done, made a patch and is not pushed: pushing it (here or in Telegram) is my move.
const readyFix = pr => Boolean(pr.fix && pr.fix.state === 'done' && pr.fix.fix && !pr.fix.pushed);

export function columnOf(pr) {
  const turns = pr.my_turns;
  if (turns.some(a => a === 'review' || a === 'recheck') || notInvolved(pr)) return 'review';
  if (turns.some(a => a !== 'merge') || readyFix(pr)) return 'fix';
  return turns.length ? 'merge' : 'others';
}

// The PR needs me: a move of mine or my fix ready to push (To review, To fix or To merge), unless I am not on it. The
// Need you tile and the tree's Reviews counts (tree.js reviewCounts) count these.
export const needsYou = pr => !notInvolved(pr) && columnOf(pr) !== 'others';

const ms = iso => Date.parse(iso);

// Each column's PRs, the longest unchanged first.
export function boardColumns(prs) {
  const cols = Object.fromEntries(COLUMNS.map(c => [c.key, []]));
  for (const pr of prs) cols[columnOf(pr)].push(pr);
  for (const key of Object.keys(cols)) cols[key].sort((a, b) => (ms(a.last_change) || 0) - (ms(b.last_change) || 0));
  return cols;
}

// The title as the PR has it, without a leading ticket key: the card's header shows the key.
export function cardTitle(title, ticketKey) {
  const text = String(title ?? '');
  if (!ticketKey || !text.startsWith(ticketKey)) return text;
  const rest = text.slice(ticketKey.length);
  if (rest && !/^[\s:\-–]/.test(rest)) return text;  // ACME-123 is not ACME-12
  return rest.replace(/^\s*[:\-–]?\s*/, '') || text;
}

export function reportAtHead(pr) {
  return Boolean(pr.review) && pr.review.head === pr.head && REPORTED.includes(pr.review.state);
}

// The pending state of a review of the current head, or ''.
export function reviewPending(pr) {
  const r = pr.review;
  return r && r.head === pr.head && PENDING.includes(r.state) ? r.state : '';
}

// From the PR's newest fix job of either kind (pr.fix), whatever job is newer: a self-review after a fix must not hide
// it. Posting and pending hold both buttons (one fix of a PR at a time); "again" is the button's own `kind` only: Fix
// now does not replace a findings fix, nor Fix findings… a threads fix. A pushed findings fix is done with: nothing
// unpushed is replaced, so the next run is a plain Fix findings….
export function fixState(pr, kind = 'address') {
  const fix = pr.fix;
  if (!fix) return 'none';
  if (fix.posting) return 'posting';  // a push or a post of its replies is under way: the server refuses a new fix
  if (PENDING.includes(fix.state)) return 'pending';
  if (kind === 'findings' && fix.pushed) return 'none';
  return REPORTED.includes(fix.state) && (fix.kind || 'address') === kind ? 'again' : 'none';
}

export function shortAge(iso, now) {
  const t = ms(iso);
  if (isNaN(t)) return { text: '', old: false };
  const hours = Math.max(0, now - t) / 3600e3;
  const text = hours < 1 ? `${Math.floor(hours * 60)}m` : hours < 24 ? `${Math.floor(hours)}h` : `${Math.floor(hours / 24)}d`;
  return { text, old: hours >= 48 };
}

const pad = n => String(n).padStart(2, '0');

export function fmtClock(iso) {
  const d = new Date(iso);
  return isNaN(d) ? '' : `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export function fmtWhen(iso) {
  const d = new Date(iso);
  return isNaN(d) ? '' : `${d.getDate()} ${MONTHS[d.getMonth()]} ${fmtClock(iso)}`;
}

export function fmtDuration(seconds) {
  if (seconds == null) return '';
  if (seconds >= 3600) return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m`;
  return seconds >= 60 ? `${Math.floor(seconds / 60)}m` : `${seconds}s`;
}

const shownReview = pr => pr.review && SHOWN.includes(pr.review.state) && pr.review.findings ? pr.review : null;
const counted = f => f.critical + f.major + f.minor + f.question;

// The largest number of counted findings on the board: the bars share this scale.
export function findingsScale(prs) {
  return Math.max(1, ...prs.map(shownReview).filter(Boolean).map(r => counted(r.findings)));
}

// `signOf(pr)`: the sign before its number on its repo's forge (/api/reviews' pr_sign): '#' on GitHub, '!' on GitLab.
export function boardTiles(prs, now, signOf = () => '#') {
  const cols = boardColumns(prs);
  // Need you: the PRs where the move is mine. A PR I am not on sits in To review, but nothing on it waits for me.
  const need = Object.fromEntries(['review', 'fix', 'merge'].map(k => [k, cols[k].filter(needsYou).length]));
  const mineCount = need.review + need.fix + need.merge;
  const needSub = [['review', 'to review'], ['fix', 'to fix'], ['merge', 'to merge']]
    .filter(([k]) => need[k]).map(([k, w]) => `${need[k]} ${w}`).join(' · ');

  const selfReviews = prs.filter(pr => isMine(pr) && shownReview(pr) && pr.review.head === pr.head);
  const critical = selfReviews.map(pr => [pr, pr.review.findings.critical]).filter(([, c]) => c > 0)
    .sort((a, b) => b[1] - a[1]);
  const total = critical.reduce((n, [, c]) => n + c, 0);
  const listed = critical.slice(0, 2).map(([pr, c]) => `${c} in ${signOf(pr)}${pr.number}`).join(' · ')
    + (critical.length > 2 ? ' · …' : '');
  const critSub = !selfReviews.length ? 'no self-reviews' : critical.length ? `self-reviews: ${listed}` : 'none in self-reviews';

  const waiting = cols.others;
  const tally = new Map();
  for (const pr of waiting) for (const login of new Set(pr.other_turns.map(t => t.login))) tally.set(login, (tally.get(login) || 0) + 1);
  const holders = [...tally].sort((a, b) => b[1] - a[1]);
  const waitSub = holders.length === 1 && holders[0][1] === waiting.length ? `all on ${holders[0][0]}`
    : holders.map(([login, n]) => `${login} ${n}`).join(' · ');

  const oldest = waiting[0];  // boardColumns sorts the longest unchanged first
  const longest = oldest
    ? { value: shortAge(oldest.last_change, now).text,
      sub: [`${signOf(oldest)}${oldest.number}`, ...oldest.other_turns.slice(0, 1).map(t => actionWords(t.action))]
        .join(' · ') }
    : { value: '—', sub: '' };
  return {
    needYou: { value: mineCount, sub: needSub, alert: false },
    critical: { value: total, sub: critSub, alert: total > 0 },
    waiting: { value: waiting.length, sub: waitSub, alert: false },
    longest: { ...longest, alert: false },
  };
}

// The move Cleave can make on my card, as the card's line names it: push its fix, post its replies or post its review
// (the card's and the panel's main button, mainButtonHtml); null when the line names none.
export function cleaveMove(pr, column) {
  if (notInvolved(pr)) return null;
  const job = pr.job;
  const fix = pr.fix;
  // Posting is done here or from the Telegram message: only once it was delivered. The card's line is a single line,
  // so it names no channel.
  if (column === 'review' && job && job.kind === 'recheck' && job.state === 'done' && job.message_sent) {
    return { kind: 'replies', text: 'post the replies' };
  }
  if (column === 'review' && pr.review && pr.review.state === 'done' && pr.review.head === pr.head
    && pr.review.message_sent) {
    return { kind: 'review', text: 'post the review' };
  }
  if (column === 'fix' && fix && fix.state === 'done' && fix.kind === 'findings') {
    return readyFix(pr) ? { kind: 'push', text: 'fix ready: push' } : null;  // pushed or no patch: nothing left to do
  }
  if (column === 'fix' && fix && fix.state === 'done') {
    // A threads fix: pushing it posts its replies too (one move).
    if (fix.pushed) return { kind: 'replies', text: 'fix pushed: post the replies' };
    return fix.fix ? { kind: 'push', text: 'fix ready: push and reply' }
      : { kind: 'replies', text: 'replies ready: post' };
  }
  return null;
}

// The turn of mine Re-run CI answers while the row's no_checks holds, '' otherwise: on GitLab my fix checks (the head
// pipeline failed or none ran; the server sets no_checks only beside that turn), on GitHub my merge, which GitHub
// blocks while no check ran on the head.
const rerunTurn = pr => (!pr.no_checks ? '' : pr.my_turns.includes('fix_checks') ? 'fix_checks' : 'merge');
const RERUN_WORDS = { merge: 'merge: no checks ran, re-run CI', fix_checks: 'fix checks: re-run CI' };

// What the card's bottom line says and whose avatars it shows.
export function moveText(pr, column, me) {
  if (column === 'others' || notInvolved(pr)) {  // a PR I am not on: whose move it really is
    const logins = [...new Set(pr.other_turns.map(t => t.login))];
    if (!logins.length) return { logins, text: "nobody's turn" };
    const of = login => [...new Set(pr.other_turns.filter(t => t.login === login).map(t => actionWords(t.action)))];
    return { logins, text: logins.map(login => `${login}: ${of(login).join(', ')}`).join('; ') };
  }
  const move = cleaveMove(pr, column);
  // The turn Re-run CI answers says so: Re-run CI is the move (turnMove).
  const words = action => (action === rerunTurn(pr) ? RERUN_WORDS[action] : actionWords(action));
  const text = move ? move.text : [...new Set(pr.my_turns.map(words))].join(', ');
  return { logins: me ? [me] : [], text };
}

function hue(login) {
  let h = 0;
  for (const ch of login) h = (h * 31 + ch.codePointAt(0)) % 360;
  return h;
}

// A login's picture: the https:// one its forge gave (the PR's `avatars`), else on a GitHub PR its GitHub picture; ''
// for none.
function avatarUrl(login, prUrl, avatars) {
  const given = avatars && Object.hasOwn(avatars, login) ? String(avatars[login]) : '';
  if (given.startsWith('https://')) return given;
  return String(prUrl ?? '').startsWith('https://github.com/')
    ? `https://github.com/${encodeURIComponent(login)}.png?size=40` : '';
}

// At most two avatars, then +N. A picture (avatarUrl) covers the initials; reviews.js removes one that fails.
export function avatarsHtml(logins, prUrl, avatars = {}) {
  const shown = logins.slice(0, 2).map(login => {
    const src = avatarUrl(login, prUrl, avatars);
    return `<span class="reviews-avatar" title="${esc(login)}"
    style="--av-hue:${hue(login)}">${esc(login.slice(0, 2).toUpperCase())}${src
    ? `<img src="${esc(src)}" alt="" loading="lazy">` : ''}</span>`;
  });
  const more = logins.length > 2 ? `<span class="reviews-avatar-more">+${logins.length - 2}</span>` : '';
  return `<span class="reviews-avatars">${shown.join('')}${more}</span>`;
}

const hostOf = url => {
  try {
    return new URL(url).host;
  } catch {
    return '';
  }
};

// A link a post stored: an href only to the PR's forge (an https:// URL on the host of the PR's URL; github.com for a
// GitHub PR the board no longer shows), anything else as text; named by its anchor (pullrequestreview-…,
// discussion_r…, note_…).
export function postLinkHtml(post, url, i, prUrl, forge = 'GitHub') {
  const text = String(url);
  const host = hostOf(prUrl) || (forge === 'GitHub' ? 'github.com' : '');
  if (!host || !text.startsWith('https://') || hostOf(text) !== host) {
    return `<code class="review-url">${esc(text)}</code>`;
  }
  const name = text.split('#')[1] || text.split('/').filter(Boolean).pop();
  return `<a class="reviews-num" href="${esc(text)}" target="_blank" rel="noopener noreferrer"
    data-fk="post:${esc(post.id)}:${i}" aria-label="Open ${esc(name)} on ${esc(forge)}">${esc(name)} ↗</a>`;
}

// `id` names the PR in the focus key: the two PRs of a skill-flow comparison share a ticket.
export function ticketLinkHtml(key, jiraUrl, where = 'row', id = key) {
  if (!key) return '';
  if (!jiraUrl) return `<span class="reviews-ticket">${esc(key)}</span>`;
  return `<a class="reviews-ticket" href="${esc(jiraUrl)}/browse/${esc(encodeURIComponent(key))}" target="_blank"
    rel="noopener" data-fk="tk:${esc(where)}:${esc(id)}">${esc(key)}</a>`;
}

export function findingsHtml(pr, scale) {
  const r = shownReview(pr);
  if (!r) return '';
  const f = r.findings;
  const total = counted(f);
  const older = r.head !== pr.head;
  const kinds = KINDS.filter(([key]) => f[key]);
  const words = kinds.map(([key, cls, one, many]) => `<span class="sev-${cls}">${f[key]} ${f[key] === 1 ? one : many}</span>`);
  const label = kinds.map(([key, , one, many]) => `${f[key]} ${f[key] === 1 ? one : many}`).join(', ') || 'no findings';
  const bar = total ? `<div class="reviews-sbar" role="img" aria-label="${esc(label)}" style="width:${
    Math.max(4, Math.round(total / scale * 100))}%">${kinds.map(([key, cls]) => `<i class="sev-${cls}" style="flex:${f[key]}"></i>`).join('')}</div>` : '';
  const when = fmtWhen(r.started_at);
  const source = isMine(pr) ? `<div class="reviews-src">self-review${when ? ` · ${esc(when)}` : ''}</div>` : '';
  // A stale report (the PR is on the board, so my turn left it) is not postable any more, here or in Telegram.
  const stale = r.state === 'stale';
  const state = r.state === 'posted' ? 'posted' : stale ? 'turn gone' : r.message_sent ? 'report in Telegram' : 'not delivered yet';
  return `<div class="reviews-findings${older ? ' is-older' : ''}${stale ? ' is-stale' : ''}">${source}${bar}<div class="reviews-sev">${
    words.join('') || '<span>no findings</span>'}<span class="reviews-sev-x">· ${state}${older ? ' · on an older commit' : ''}</span></div></div>`;
}

// What the PR panel's body shows, from its detail: the replies of the newest re-check or address job when they are
// newer than the report and than the verdicts shown, else the report ('none' without either); a findings job's
// verdicts only under the report they fix; the fix (its files, patch, pushed commit) only beside the job it belongs
// to — the replies' job, or the findings job whose verdicts show.
export function panelParts(detail) {
  const at = id => detail.jobs.findIndex(j => j.id === id);
  const newer = (a, b) => Boolean(a) && (!b || at(a) < at(b));
  const verdicts = Boolean(detail.report_job && detail.verdicts_job && detail.verdicts.length
    && detail.verdicts_review === detail.report_job);
  const replies = newer(detail.replies_job, detail.report_job)
    && !(verdicts && newer(detail.verdicts_job, detail.replies_job));
  const view = replies ? 'replies' : detail.report_job ? 'report' : 'none';
  const owner = replies ? detail.replies_job : view === 'report' && verdicts ? detail.verdicts_job : null;
  return { view, verdicts: view === 'report' && verdicts, fix: Boolean(owner) && detail.fix_job === owner };
}

// A findings fix's verdicts in the PR panel: `n. VERDICT — why` each (model text, escaped); '' without any.
export function verdictsHtml(verdicts) {
  if (!verdicts.length) return '';
  // The Dropped list's look: a number, then the text.
  return `<ul class="review-dropped">${verdicts.map(v => `<li>${esc(v.n)}. ${esc(v.verdict)} — ${esc(v.why)}</li>`)
    .join('')}</ul>`;
}

// A fix's lint that failed or did not run (run.fix["lint"]), for the panel's Fix block: Cleave's reason, then every
// line of the output the job kept, as the lint wrote it; one that passed on the fix's changes with findings elsewhere
// (in other files or on lines it did not change): how many, then their lines; '' when it passed with no finding (the
// Fix block says so) or there was none.
export function lintHtml(lint) {
  if (!lint || (lint.result === 'passed' && !lint.elsewhere)) return '';
  const n = lint.elsewhere;
  const head = lint.result === 'passed'
    ? `Lint passed on the fix's changes; ${esc(n)} finding${n === 1 ? '' : 's'} elsewhere:`
    : `${lint.result === 'failed' ? 'Lint failed' : 'Lint not run'}: ${esc(lint.reason)}`;
  const output = lint.lines.length ? `<pre class="report-content">${esc(lint.lines.join('\n'))}</pre>` : '';
  return `<div class="review-body">${head}</div>${output}`;
}

const JOB_NAME = { review: 'Cleave review', recheck: 'Cleave re-check', address: 'Claude fix' };

const jobLine = (state, text) => `<div class="reviews-jobline is-${state}"><span class="reviews-dot"></span>${esc(text)}</div>`;

// One job's line while it is queued, running, deferred or failed; '' otherwise.
function oneJobLine(job, now) {
  if (!job || ![...PENDING, 'failed'].includes(job.state)) return '';
  const name = JOB_NAME[job.kind] || job.kind;
  if (job.state === 'running') {
    const t = ms(job.started_at);
    const min = isNaN(t) ? '' : ` · ${Math.max(0, Math.floor((now - t) / 60000))} min`;
    return jobLine('running', `${job.kind === 'address' ? 'Claude fixing' : `${name} running`}${min}`);
  }
  if (job.state === 'deferred') {
    return jobLine('deferred', `${name} deferred${job.retry_at ? ` · next try ${fmtClock(job.retry_at)}` : ''}`);
  }
  if (job.state === 'failed') return jobLine('failed', `${name} failed${job.reason ? `: ${job.reason}` : ''}`);
  return jobLine('queued', `${name} queued`);
}

// The job lines: the row's job, and the newest fix when it is pending under a newer job; else skipped or nothing.
export function jobLineHtml(pr, now) {
  const fix = pr.fix && PENDING.includes(pr.fix.state) && pr.fix.id !== pr.job?.id ? { ...pr.fix, kind: 'address' } : null;
  const lines = oneJobLine(pr.job, now) + oneJobLine(fix, now);
  return lines || (pr.skipped ? jobLine('skipped', 'skipped') : '');
}

const PENDING_LABEL = { review: { queued: 'Queued', running: 'Running', deferred: 'Deferred' },
  fix: { queued: 'Queued', running: 'Fixing', deferred: 'Deferred' },
  findings: { queued: 'Queued', running: 'Running', deferred: 'Deferred' } };

const MAIN_LABEL = {
  push: 'Push', replies: 'Reply all', review: 'Post review…',
  request: 'Request review…', ready: 'Ready for review', merge: 'Merge…', rerun: 'Re-run CI',
};
// My turns an address job takes (board.py ADDRESS_ACTIONS): Fix now's.
const FIX_TURNS = ['answer_threads', 'resolve_threads', 'address_review'];

// The move my turn names when Cleave's own (cleaveMove) names none: Review now or Fix now (the card's own buttons,
// which buttonsHtml marks main), or a move on the forge: re-request the reviewers who asked for changes, request a
// review, mark the draft ready, merge, Re-run CI on the turn it answers (rerunTurn: instead of the merge on GitHub,
// for fix checks on GitLab). The first of my turns that has one; null for none (a re-check, whose job runs on its own;
// resolve conflicts; fix checks without no_checks).
export function turnMove(pr, column) {
  if (notInvolved(pr) || cleaveMove(pr, column)) return null;
  for (const action of pr.my_turns) {
    if (action === 'review') return { kind: 'review-now' };
    if (FIX_TURNS.includes(action) && isMine(pr) && pr.can_fix) return { kind: 'fix' };
    if (action === 'request_review') {
      const logins = pr.rerequest || [];
      return logins.length ? { kind: 'rerequest', logins } : { kind: 'request' };
    }
    if (action === 'finish_draft') return { kind: 'ready' };
    // At either turn, whichever comes first: a merge waits for the checks Re-run CI starts.
    if ((action === 'merge' || action === 'fix_checks') && rerunTurn(pr)) return { kind: 'rerun' };
    if (action === 'merge') return { kind: 'merge' };
  }
  return null;
}

// The push move's label: a threads fix posts its replies with the push (review-actions.js mainCommand), a findings
// fix has none; Push anyway… for a fix pushed only on "push anyway" (protected files or a failed lint).
function pushLabel(fix) {
  const replies = fix.kind !== 'findings';
  if (fix.needs_anyway) return replies ? 'Push anyway + reply all…' : 'Push anyway…';
  return replies ? 'Push + reply all' : MAIN_LABEL.push;
}

// The main button of a card ('card') or of the panel header ('panel'): the move its line names, Cleave's own
// (cleaveMove: none while a post of its fix is under way, buttonsHtml shows Posting) or one on the forge (turnMove).
// reviews.js sends it. Review now and Fix now have none here: the card's own button is the main one.
export function mainButtonHtml(scope, pr, column, where) {
  const own = cleaveMove(pr, column);
  if (own && pr.fix && pr.fix.posting) return '';
  const move = own || turnMove(pr, column);
  if (!move || move.kind === 'review-now' || move.kind === 'fix') return '';
  const label = move.kind === 'push' ? pushLabel(pr.fix)
    : move.kind === 'rerequest' ? `Re-request ${move.logins.join(', ')}` : MAIN_LABEL[move.kind];
  return `<button class="reviews-btn primary is-main" data-main-move="${move.kind}" data-scope="${esc(scope)}" data-number="${
    esc(pr.number)}" data-fk="${where}:main:${esc(`${scope}#${pr.number}`)}">${esc(label)}</button>`;
}

// The Request review… dialog's body on `forge`: who the forge suggests and who reviewed the author's recent PRs, as
// checkboxes (none ticked), and a field for other logins. On GitLab, how a reviewer is asked again (forge_gitlab.py
// request_reviewers).
export function candidatesHtml(candidates, forge = 'GitHub') {
  const rows = candidates.map(c => `<label><input type="checkbox" name="reviewer" value="${esc(c.login)}"> ${
    esc(c.login)} <span class="reviews-sub">${esc(c.reason)}</span></label>`).join('');
  const again = forge === 'GitLab'
    ? '<p>One who is a reviewer already is removed and added back on GitLab, which asks them again.</p>' : '';
  return `<p>${candidates.length ? `Asks the ticked people to review it on ${esc(forge)}.`
    : `${esc(forge)} suggests nobody: type the logins to ask.`}</p>${again}
    <fieldset class="review-event-pick">${rows}</fieldset>
    <label class="review-other">Others: <input class="reviews-search" type="text" name="reviewer-other"
      placeholder="logins, comma-separated" autocomplete="off"></label>`;
}

// The logins a Request review… dialog picked: the ticked ones, then the typed ones (split on commas and spaces, a
// leading @ dropped), each once whatever its case (logins ignore case). The server checks each is a login.
export function pickedReviewers(checked, other) {
  const typed = String(other ?? '').split(/[\s,]+/).map(login => login.replace(/^@/, '')).filter(Boolean);
  const seen = new Set();
  return [...checked, ...typed].filter(login => !seen.has(login.toLowerCase()) && seen.add(login.toLowerCase()));
}

// Each forge's names of its merge methods: a GitLab merge follows the project's own method (a merge commit, or a
// fast-forward), so it is named Merge.
const MERGE_NAMES = {
  GitHub: { merge: 'Create a merge commit', squash: 'Squash and merge', rebase: 'Rebase and merge' },
  GitLab: { merge: 'Merge', squash: 'Squash and merge' },
};

// The Merge… dialog's body on `forge`, the PR written with `sign`: the methods the repo allows, its default checked.
export function mergeHtml(number, options, forge = 'GitHub', sign = '#') {
  const names = MERGE_NAMES[forge] || MERGE_NAMES.GitHub;
  const radios = options.methods.map(m => `<label><input type="radio" name="merge-method" value="${esc(m)}"${
    m === options.default ? ' checked' : ''}> ${esc(names[m] || m)}</label>`).join('');
  return `<p>Merges ${esc(sign)}${esc(number)} on ${esc(forge)} at the head the board shows. A merge cannot be undone.</p>
    <fieldset class="review-event-pick">${radios}</fieldset>`;
}

// The search field's placeholder for the shown repos' PR signs: the sign they share, else a word for a number.
export function searchPlaceholder(signs) {
  const shared = [...new Set(signs)];
  return `Search ${shared.length > 1 ? 'number' : shared[0] || '#'}, title, ticket`;
}

// What the last command on a PR did, coloured by its state (a word as well: the state is the first thing it says).
export function resultLineHtml(result) {
  return `<div class="review-result is-${esc(result.state)}" role="status"><b>${esc(result.state)}</b>
    <span>${esc(result.text)}</span></div>`;
}

// The buttons of a card ('card') or of the panel header ('panel'). Nothing here opens the forge: the PR's number does.
export function buttonsHtml(scope, pr, where) {
  const key = `${scope}#${pr.number}`;
  const target = `data-scope="${esc(scope)}" data-number="${esc(pr.number)}"`;
  // The move the card's line names, when it is Review now or Fix now: that button is the card's main one (is-main).
  const main = turnMove(pr, columnOf(pr))?.kind;
  let mainOf = '';
  const cls = primary => `reviews-btn${primary ? ' primary' : ''}${mainOf === main ? ' is-main' : ''}`;
  const button = (action, label, primary = false) => `<button class="${cls(primary)}"
    data-review-action="${action}" ${target} data-fk="${where}:${action}:${esc(key)}">${esc(label)}</button>`;
  const disabled = (label, title) => `<button class="${cls(false)}" disabled title="${esc(title)}">${esc(label)}</button>`;
  const mine = isMine(pr);
  const out = [];
  mainOf = 'review-now';
  if (!mine || where === 'panel') {
    const pending = reviewPending(pr);
    if (pending) {
      const retry = pr.job && pr.job.id === pr.review.id && pr.job.retry_at;
      const title = pending !== 'deferred' ? `A review of this head is ${pending}`
        : retry ? `Deferred; retries at ${fmtClock(retry)}` : 'Deferred; retries automatically';
      out.push(disabled(PENDING_LABEL.review[pending], title));
    } else if (reportAtHead(pr)) {
      mainOf = '';  // a paid re-run of a review: never the always-shown button
      out.push(mine ? button('self-review-again', 'Self-review again…') : button('review-again', 'Review again…'));
    } else {
      out.push(mine ? button('self-review', 'Self-review', true)
        : button('review-now', pr.large ? 'Review anyway' : 'Review now', true));
    }
  }
  mainOf = 'fix';
  if (mine && pr.can_fix) {
    const state = fixState(pr);
    if (state === 'posting') out.push(disabled('Posting', 'A push or a post of this fix is under way'));
    else if (state === 'pending') out.push(disabled(PENDING_LABEL.fix[pr.fix.state], `A fix of this PR is ${pr.fix.state}`));
    else if (state === 'again') out.push(button('fix-again', 'Fix again…'));
    else out.push(button('fix-now', 'Fix now', true));
  }
  mainOf = '';
  if (mine && where === 'panel' && pr.can_fix_findings) {
    const state = fixState(pr, 'findings');
    const held = state === 'posting' || state === 'pending';
    // A posting or pending fix holds both buttons: its disabled button is shown once, by Fix now when it is there.
    if (held && !pr.can_fix) {
      out.push(state === 'posting' ? disabled('Posting', 'A push or a post of a fix of this PR is under way')
        : disabled(PENDING_LABEL.findings[pr.fix.state], `A fix of this PR is ${pr.fix.state}`));
    } else if (state === 'again') out.push(button('fix-findings-again', 'Fix findings again…'));
    else if (!held) out.push(button('fix-findings', 'Fix findings…'));
  }
  // Skip drops a queued or deferred review of this head too (Review now after a skip).
  const pending = reviewPending(pr);
  if (!mine && pr.my_turns.includes('review') && (!pr.skipped || pending === 'queued' || pending === 'deferred')) {
    out.push(button('skip', 'Skip'));
  }
  return out.join('');
}

function andList(parts) {
  return parts.length > 1 ? `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}` : parts.join('');
}

// The confirmation before a run that replaces a report or a fix of the same commit, and before Fix findings…; `sign`
// before the PR's number, as its repo's forge writes it.
export function againConfirm(pr, action, sign = '#') {
  if (action === 'fix-findings' || action === 'fix-findings-again') {
    const r = pr.review || {};
    const f = r.findings || {};
    const n = (f.critical || 0) + (f.major || 0) + (f.minor || 0);
    const what = n === 1
      ? `weighs the 1 confirmed finding of the self-review at ${r.head}, fixes it if it holds and says why if not.`
      : `weighs each of the ${n} confirmed findings of the self-review at ${r.head}, fixes those that hold and says why for the rest.`;
    let body = `Claude (Opus) ${what} Nothing is pushed until you push it, here or in Telegram.`;
    if (action === 'fix-findings-again') {
      const when = fmtWhen((pr.fix || {}).started_at);
      body += ` ${when ? `The fix from ${when}` : 'The current fix'} is replaced; it was not pushed.`;
    }
    return { title: 'Fix the findings of the self-review?', label: 'Fix findings', bodyHtml: esc(body) };
  }
  if (action === 'fix-again') {
    const fix = pr.fix || {};
    const what = fmtWhen(fix.started_at) ? `The fix from ${fmtWhen(fix.started_at)}` : 'The current fix';
    return { title: `Run the fix of ${sign}${pr.number} again?`, label: 'Run again',
      bodyHtml: esc(fix.pushed
        ? `${what} was pushed; a new run replaces its drafted replies, so post them first (here or in Telegram) if you want them.`
        : `${what} is replaced; push it first (here or in Telegram) if you want it.`) };
  }
  const self = action === 'self-review-again';
  const r = pr.review || {};
  const parts = [
    r.finished_at && fmtWhen(r.finished_at) && `finished ${fmtWhen(r.finished_at)}`,
    r.duration_s != null && `took ${fmtDuration(r.duration_s)}`,
    r.cost_usd != null && `cost $${Number(r.cost_usd).toFixed(2)} (API-equivalent)`,
  ].filter(Boolean);
  const body = parts.length ? `The last one ${andList(parts)}. The new report replaces it.`
    : 'The new report replaces the current one.';
  return {
    title: self ? `Run a self-review of ${sign}${pr.number} again at the same commit?`
      : `Review ${sign}${pr.number} again at the same commit?`,
    bodyHtml: esc(body), label: self ? 'Run self-review' : 'Review again',
  };
}

// A main button's result as its card shows it: the first line only (the panel shows it whole).
function cardResult(result) {
  const [first, ...rest] = String(result.text).split('\n');
  return { ...result, text: rest.some(line => line.trim()) ? `${first} …` : first };
}

// One card. `view`: {me, jiraUrl, repoLabel (the repo's name with several repos, else ''), scale, now, result (the
// last command's {key, state, text, card}: a main button's (card) shows on its PR's card), forge and prSign (the
// repo's, /api/reviews' forge and pr_sign; GitHub's when left out)}.
export function cardHtml(scope, pr, view) {
  const key = `${scope}#${pr.number}`;
  const column = columnOf(pr);
  const move = moveText(pr, column, view.me);
  const ref = `${view.prSign || '#'}${pr.number}`;
  const age = shortAge(pr.last_change, view.now);
  const flags = [pr.large && 'large', pr.draft && 'draft'].filter(Boolean)
    .map(flag => `<span class="reviews-flag">${flag}</span>`).join('');
  const title = cardTitle(pr.title, pr.ticket_key);
  const buttons = mainButtonHtml(scope, pr, column, 'card') + buttonsHtml(scope, pr, 'card');
  const result = view.result && view.result.card && view.result.key === key ? resultLineHtml(cardResult(view.result)) : '';
  const tag = isMine(pr) ? '<span class="reviews-tag is-mine">Your PR</span>'
    : notInvolved(pr) ? '<span class="reviews-tag is-not-involved" title="You are not its author, an assignee or a reviewer">Not involved</span>'
      : '<span class="reviews-tag">Reviewing</span>';
  return `<article class="reviews-card${notInvolved(pr) ? ' is-not-involved' : ''}" tabindex="0" data-review-row="${esc(key)}" data-fk="row:${esc(key)}"
      data-scope="${esc(scope)}" data-number="${esc(pr.number)}">
    <div class="reviews-card-head">${tag}
      <a class="reviews-num" href="${esc(pr.url)}" target="_blank" rel="noopener" data-fk="num:row:${esc(key)}"
        aria-label="Open ${esc(ref)} on ${esc(view.forge || 'GitHub')}">${esc(ref)}</a>${ticketLinkHtml(pr.ticket_key, view.jiraUrl, 'row', key)}${flags}${
      view.repoLabel ? `<span class="reviews-repo-label">${esc(view.repoLabel)}</span>` : ''}</div>
    <div class="reviews-card-title" title="${esc(pr.title)}">${esc(title)}</div>
    ${findingsHtml(pr, view.scale)}${jobLineHtml(pr, view.now)}
    <div class="reviews-card-foot">${avatarsHtml(move.logins, pr.url, pr.avatars)}<span class="reviews-move">${esc(move.text)}</span>
      <span class="reviews-age${age.old ? ' is-old' : ''}">${esc(age.text)}</span></div>
    ${result}${buttons ? `<div class="reviews-actions">${buttons}</div>` : ''}
  </article>`;
}
