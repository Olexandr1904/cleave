// repo-settings.js — the Settings tab of a repo node (#/config/<org>/<repo>): every key of the repo's YAML with an
// editor, the companion files beside it, a preview of the change set and its save
// (docs/superpowers/specs/2026-12-18-repo-settings-design.md 5.6-5.10). What the rows hold and what a save sends come
// from repo-settings-model.js; this module draws them and talks to /api/repo-settings.

import { esc } from './helpers.js';
import { mountRestart } from './project-wizard.js';
import { routeOf, routedHash } from './routes.js';
import { changeSet, editText, isMasked, parseEdit, sectionsOf, shellJoin, unsavedSince } from './repo-settings-model.js';

const RESTART_TEXT = 'Saved. The daemon still runs the previous settings until it restarts.';
const DISABLE_WARNING = 'Turning the repo off: after the restart it leaves the dashboard, and only an edit of its YAML '
  + 'on the host turns it back on.';
const CONFIRM = 'I have checked the commands and hosts above';
const HIDDEN_CHANGE = 'The hidden part changes.';   // the diff's line says it too (repo_settings.py)
const BY_HAND = 'The daemon never reads a key written with a dot in its name, or one that is not text, as nested keys: '
  + 'edit this key in the file by hand.';

// The companion files beside the YAML: the key that names each, what reads it, and the section it is shown under.
const COMPANIONS = {
  review: { title: 'Review process document', ref: 'reviewer.process.doc_file', section: 'reviewer',
    reads: 'the reviewer reads it at each review' },
  address: { title: 'Thread answers document', ref: 'reviewer.process.address_doc_file', section: 'reviewer',
    reads: 'the reviewer reads it at each answer to review threads' },
  environment: { title: 'Skill session environment', ref: 'skill_flow.environment_file', section: 'skill_flow',
    reads: 'each skill run reads it' },
};

const SECTION_HELP = {
  unused: 'This version of Cleave loads these keys but never reads them: a change has no effect.',
  other: 'Keys this file sets that the daemon does not use from it: unknown keys, obsolete keys and keys the '
    + "organization's project.yaml decides. Each can only be removed, or only shown when it must be edited by hand.",
};

let page = null;     // the form shown: {node, payload, rows, root, edits, unsets, rowEls, companionEls, busy, modal,
                     // saving}
let renders = 0;     // a newer load makes an older one's answer stale

const apiUrl = node => `/api/repo-settings/${encodeURIComponent(node.org)}/${encodeURIComponent(node.repo)}`;

// Whether the dashboard still shows this repo's Settings: an answer that comes after the operator left draws nothing.
function onPage(node) {
  const { view, arg } = routeOf(routedHash());
  if (view !== 'config' || !arg) return false;
  try {
    const [org, repo, ...more] = arg.split('/').map(decodeURIComponent);
    return !more.length && org === node.org && repo === node.repo;
  } catch (e) {  // a malformed escape
    return false;
  }
}

const isCurrent = p => page === p && p.root.isConnected && onPage(p.node);

// {status, body}: status 0 when the dashboard did not answer, body null when the answer is not JSON.
async function call(url, method = 'GET', body) {
  const init = { method };
  if (body !== undefined) {
    init.headers = { 'Content-Type': 'application/json' };
    init.body = JSON.stringify(body);
  }
  try {
    const res = await fetch(url, init);
    return { status: res.status, body: await res.json().catch(() => null) };
  } catch (e) {
    return { status: 0, body: null };
  }
}

const failure = r => (r.status === 0 ? 'The dashboard did not answer.' : r.body?.error || `HTTP ${r.status}`);

// Whether the form shown holds edits not saved. app.js asks it before it routes away; an unload asks it too.
export function hasUnsavedEdits() {
  if (!page || !page.root.isConnected) return false;
  const { changes, errors } = currentChanges(page);
  return changes.length > 0 || errors.size > 0 || Object.keys(currentFiles(page)).length > 0;
}

window.addEventListener('beforeunload', e => {
  if (!hasUnsavedEdits()) return;
  e.preventDefault();
  e.returnValue = '';
});

export function renderRepoSettings(node) {
  return load(node, null);
}

// Read the payload and draw the form. `notice`, after a save: {saved: the PUT's answer, files: the companion keys
// sent}; the form being replaced stays until the new one is drawn, at the same scroll.
async function load(node, notice) {
  const seq = ++renders;
  const here = () => seq === renders && onPage(node);
  if (!here()) return;
  const content = document.getElementById('content');
  const top = content.scrollTop;
  if (!notice) content.innerHTML = '<div class="state-msg">Loading…</div>';
  const r = await call(apiUrl(node));
  if (!here()) return;
  if (r.status !== 200 || !r.body) {
    page = null;
    const text = r.status === 404 ? 'The running daemon has not loaded this repo.' : `Error: ${failure(r)}`;
    // After a save, what it did stays on screen beside the error of reading the page again.
    const saved = notice ? `<section class="rs-view"><div class="rs-notice ${notice.saved.restart_needed
      ? 'rs-notice-restart' : 'rs-notice-ok'}">${esc(savedText(notice))}${backupHtml(notice.saved)}</div>${
      droppedHtml(notice)}</section>` : '';
    content.innerHTML = `${saved}<div class="state-msg rs-load-error">${esc(notice
      ? `Reading the saved settings again failed: ${text}` : text)}</div>`;
    return;
  }
  page = build(node, r.body);
  content.replaceChildren(page.root);
  if (notice) content.scrollTop = top;
  drawNotices(page, notice);
  refresh(page);
}

// ── Drawing ──

function defaultOf(payload, spec) {
  const provider = payload.values?.['vcs.provider'] ?? payload.effective?.['vcs.provider'] ?? 'github';
  return Object.hasOwn(spec.forge_defaults || {}, provider) ? spec.forge_defaults[provider] : spec.default;
}

// A value as text: an argv as the command line it runs, a list one item per line.
function valueText(spec, value) {
  if (value === undefined || value === null) return '(not set)';
  if (isMasked(value)) return '(literal value hidden)';
  if (Array.isArray(value)) {
    if (!value.length) return '[]';
    return spec?.type === 'argv' ? shellJoin(value) : value.join('\n');
  }
  if (value === '') return '""';
  return String(value).replace(/\n$/, '');
}

// A value in a chip: its first line, cut short.
function short(spec, value) {
  const text = valueText(spec, value).replaceAll('\n', ', ');
  return text.length > 48 ? `${text.slice(0, 47)}…` : text;
}

// Where the value of a row comes from: set here, the organization's project.yaml (the server names each value it
// sets, `organization`), or else a default: the key's own, its forge's, or one the loader derives from another key of
// this file (tracker_label from jira_repo_label, say).
function chipText(payload, row) {
  const { spec, set, inherited } = row;
  if (set) return 'set here';
  if (spec.unused) return `default ${short(spec, spec.default)}`;
  const ref = payload.env_refs?.[spec.path];
  const derived = payload.derived_refs?.[spec.path];   // the loader derives it from a key read from the environment
  if (inherited === undefined && derived) return `default (reads \${${derived}})`;
  if (inherited === undefined) {
    return ref ? `from the organization (reads \${${ref}})` : `default ${short(spec, defaultOf(payload, spec))}`;
  }
  const where = payload.organization?.includes(spec.path) ? 'from the organization' : 'default';
  return `${where} ${short(spec, inherited)}`;
}

function badgesHtml(spec, unknown) {
  const badges = [];
  if (unknown) badges.push(['unknown key', 'rs-badge-warn', 'Not a key of a repo YAML: a typo or a removed key']);
  if (spec.secret) {
    badges.push(['secret', 'rs-badge-secret', 'Only a ${VAR} reference to the .env file; a change must be confirmed']);
  } else if (spec.privileged) {
    badges.push(['runs on the host', 'rs-badge-host',
      'Runs on the host or decides where code and credentials go: a change must be confirmed']);
  }
  if (spec.file_ref) badges.push(['file', '', 'Names a file beside this YAML']);
  if (spec.obsolete) badges.push(['obsolete', 'rs-badge-warn', 'No flow reads it any more: remove it when convenient']);
  if (spec.ignored) badges.push(['ignored here', 'rs-badge-warn', "The organization's project.yaml decides it"]);
  if (spec.unused) badges.push(['has no effect', '', 'This version loads it but never reads it']);
  return badges.map(([text, cls, title]) =>
    `<span class="rs-badge ${cls}" title="${esc(title)}">${esc(text)}</span>`).join('');
}

// A textarea's first newline is dropped by the HTML parser: one more keeps a text that starts with one.
const textareaHtml = (attrs, text) => `<textarea ${attrs}>\n${esc(text)}</textarea>`;
const rowsFor = text => Math.min(14, Math.max(2, text.split('\n').length + 1));

function editorHtml(payload, row, id) {
  const { spec, set, value, inherited } = row;
  const text = set ? editText(spec, value) : '';
  // An unused row's hint is its default, as its chip says: a value the daemon loads for it has no effect.
  const hint = spec.secret ? '${NAME}' : set ? '' : editText(spec, spec.unused ? spec.default : inherited);
  const attrs = `id="${id}" data-rs-path="${esc(spec.path)}"`;
  // A text that runs over lines (host notes) gets a textarea: a text input drops the line breaks.
  const multiline = spec.type === 'str' && [set ? value : inherited, defaultOf(payload, spec)]
    .some(v => typeof v === 'string' && v.includes('\n'));
  if (spec.type === 'bool' || spec.type === 'enum') {
    const choices = spec.type === 'bool' ? ['true', 'false'] : spec.choices.filter(c => c !== '');
    if (text !== '' && !choices.includes(text)) choices.push(text);  // a value as written that is no choice
    const notSet = set ? 'not set' : `not set (${chipText(payload, row)})`;
    return `<select class="rs-input" ${attrs}><option value="">${esc(notSet)}</option>${choices.map(c =>
      `<option value="${esc(c)}"${c === text ? ' selected' : ''}>${esc(c)}</option>`).join('')}</select>`;
  }
  if (spec.type === 'lines' || spec.type === 'argv' || spec.type === 'yaml' || multiline) {
    return textareaHtml(`class="rs-text" ${attrs} rows="${rowsFor(text || hint)}" spellcheck="false"`
      + ` placeholder="${esc(hint)}"`, text);
  }
  // int: a text field, so that what does not read as a whole number is shown as an error, not taken as empty
  return `<input class="rs-input" type="text"${spec.type === 'int' ? ' inputmode="numeric"' : ''} ${attrs}
    value="${esc(text)}" placeholder="${esc(hint)}" spellcheck="false" autocomplete="off">`;
}

function rowHtml(payload, row, id, other, known) {
  const { spec, set, value } = row;
  const masked = set && isMasked(value);
  const catalogued = known.has(spec.path) && !spec.by_hand;   // a key edited by hand may bear a catalogue path's name
  let label = `<label class="rs-label" for="${id}">${esc(spec.label)}</label>`;
  if (other) label = catalogued ? `<span class="rs-label">${esc(spec.label)}</span>` : '';
  const head = `<div class="rs-row-head">
      ${label}
      <code class="rs-path">${esc(spec.path)}</code>
      <span class="rs-chip${set ? ' rs-chip-set' : ''}">${esc(chipText(payload, row))}</span>
      ${badgesHtml(spec, !catalogued)}
      <span class="rs-mark"></span>
      ${set && !spec.by_hand ? `<button type="button" class="rs-link" data-rs-${other ? 'remove' : 'reset'}>${other ? 'Remove' : 'Reset'}</button>` : ''}
    </div>`;
  let body;
  if (other) {
    const shown = catalogued ? (masked ? '(literal value hidden)' : editText(spec, value)) : value;
    body = `<pre class="rs-value">\n${esc(shown)}</pre>`;
    if (spec.by_hand) body += `<div class="rs-note">${esc(BY_HAND)}</div>`;
  } else {
    body = editorHtml(payload, row, id);
    if (masked) body += '<div class="rs-note">literal value hidden — replace it with ${VAR}</div>';
    if (spec.type === 'argv') body += '<div class="rs-shell" hidden>runs: <code></code></div>';
    if (spec.path === 'repo.enabled') body += `<div class="rs-warn" data-rs-disable-warning hidden>${esc(DISABLE_WARNING)}</div>`;
    if (spec.help) body += `<div class="rs-help">${esc(spec.help)}</div>`;
    body += '<div class="rs-error" hidden></div>';
  }
  // A key edited by hand is no row of a change set, and its path may be a catalogue row's: it is not registered.
  const rowAttr = spec.by_hand ? '' : ` data-rs-row="${esc(spec.path)}"`;
  return `<div class="rs-row"${rowAttr}>${head}${body}<div class="rs-problem" hidden></div></div>`;
}

const fillNote = '<div class="rs-note">Replace every <code>&lt;&lt;FILL: …&gt;&gt;</code> mark with this repo\'s own '
  + 'text before saving: a save is refused while one is left.</div>';

// A companion's textarea: its id, and its title as its name.
const fileAttrs = key => `id="rs-file-${esc(key)}" data-rs-file="${esc(key)}" aria-label="${esc(COMPANIONS[key].title)}"`;

function companionBodyHtml(key, c) {
  if (c.refused) {
    return `<div class="rs-warn">${esc(c.name)}: ${esc(c.refused)}. It is never read or written from this page.</div>`;
  }
  if (c.exists) {
    return textareaHtml(`class="rs-text rs-doc" ${fileAttrs(key)} rows="${rowsFor(c.text)}" spellcheck="false"`, c.text);
  }
  return `<div class="rs-note">There is no such file yet.</div>
    <button type="button" data-rs-create>Create from template</button>`;
}

function companionHtml(payload, key) {
  const c = payload.companions[key];
  const info = COMPANIONS[key];
  const named = typeof payload.values[info.ref] === 'string' && payload.values[info.ref] !== '';
  // `live`: the running daemon uses this name, so a job reads the file as it is then.
  const help = !named ? `<code>${esc(info.ref)}</code> does not name it: ${esc(info.reads)} only once it does and the `
      + 'daemon has restarted.'
    : c.live
      ? `Named by <code>${esc(info.ref)}</code>: ${esc(info.reads)}, so an edit applies from the next job, without a restart.`
      : `Named by <code>${esc(info.ref)}</code>, but the running daemon does not use that name yet: ${esc(info.reads)} `
        + 'after a restart.';
  return `<div class="rs-companion" data-rs-companion="${esc(key)}">
    <div class="rs-row-head"><span class="rs-label">${esc(info.title)}</span><code class="rs-path">${esc(c.name)}</code>
      <span class="rs-badge">file</span><span class="rs-chip">${c.refused ? 'refused' : c.exists ? 'exists' : 'missing'}</span>
      <span class="rs-mark"></span></div>
    <div class="rs-companion-body">${companionBodyHtml(key, c)}</div>
    ${c.refused ? '' : `<div class="rs-help">${help}</div>`}
    <div class="rs-problem" hidden></div>
  </div>`;
}

function sectionHtml(payload, section, next, known) {
  const other = section.id === 'other';
  let prefix = section.id;
  const rows = section.rows.map(row => {
    // A heading where the rows of a sub-section start (reviewer.process, vcs.github, linting).
    const at = row.spec.path.split('.').slice(0, -1).join('.');
    const sub = !other && at && at !== prefix && at !== section.id ? `<div class="rs-sub">${esc(at)}</div>` : '';
    if (at) prefix = at;
    return sub + rowHtml(payload, row, `rs-f-${next()}`, other, known);
  }).join('');
  const companions = Object.keys(COMPANIONS).filter(key => COMPANIONS[key].section === section.id
    && payload.companions?.[key]).map(key => companionHtml(payload, key)).join('');
  const count = section.rows.filter(row => row.set).length;
  return `<details class="rs-section" data-rs-section="${esc(section.id)}"${section.id === 'unused' ? '' : ' open'}>
    <summary>${esc(section.title)}${count ? `<span class="rs-section-count">${count} set here</span>` : ''}</summary>
    ${SECTION_HELP[section.id] ? `<div class="rs-section-help">${esc(SECTION_HELP[section.id])}</div>` : ''}
    ${rows}${companions}
  </details>`;
}

function build(node, payload) {
  const sections = sectionsOf(payload);
  const known = new Set((payload.fields || []).map(f => f.path));
  let n = 0;
  const root = document.createElement('section');
  root.className = 'rs-view';
  root.innerHTML = `
    <div class="rs-file">Repo settings, saved into <code>${esc(payload.file)}</code></div>
    <div class="rs-notices"></div>
    <div class="rs-alert" hidden></div>
    ${sections.map(section => sectionHtml(payload, section, () => n++, known)).join('')}
    <div class="rs-footer">
      <span class="rs-count"></span>
      <span class="rs-footer-errors"></span>
      <button type="button" class="rs-primary" data-rs-preview disabled>Preview &amp; save</button>
    </div>`;
  // The rows a change set reads; a key edited by hand is only drawn (its path may be a catalogue row's).
  const rows = sections.flatMap(s => s.rows).filter(row => !row.spec.by_hand);
  const p = { node, payload, rows, root, edits: new Map(), unsets: new Set(),
    rowEls: new Map(), companionEls: new Map(), busy: false, modal: null, saving: false };
  root.querySelectorAll('[data-rs-row]').forEach(el => p.rowEls.set(el.dataset.rsRow, el));
  root.querySelectorAll('[data-rs-companion]').forEach(el => p.companionEls.set(el.dataset.rsCompanion, el));
  root.querySelectorAll('.rs-shell').forEach(shell =>
    showCommand(p, shell, shell.closest('[data-rs-row]').querySelector('[data-rs-path]')));
  root.addEventListener('input', e => onEdit(p, e.target));
  root.addEventListener('change', e => onEdit(p, e.target));
  root.addEventListener('click', e => onClick(p, e));
  return p;
}

// While a check runs, the preview is open or its save is under way, the form takes no input (everything but the
// preview is inert), so what Save sends is what the operator sees.
function lockForm(p) {
  const locked = p.busy || p.modal !== null;
  for (const el of p.root.children) el.inert = locked && el !== p.modal?.overlay;
}

// What a save did (`notice`, as `load` takes it): the YAML changed, so the daemon runs the older settings until it
// restarts, or what a save of the companion files alone changed.
function savedText(notice) {
  const saved = notice.saved;
  if (saved.restart_needed) return RESTART_TEXT;
  if (saved.live_now?.length) return 'Saved. Applies from the next job; no restart needed.';
  if (notice.files.length) {
    return 'Saved. No restart needed, but the running settings do not name the files saved: they are read once the '
      + 'YAML names them and the daemon has restarted.';
  }
  return 'Saved. Nothing the daemon reads changed.';
}

const backupHtml = saved => (saved?.backup
  ? ` <span class="rs-muted">The files as they were: <code>${esc(saved.backup)}</code></span>` : '');

const droppedHtml = notice => (notice?.dropped?.length ? `<div class="rs-notice rs-notice-error">Not saved: ${esc(
  notice.dropped.join(', '))} changed in the form after the preview. Enter ${notice.dropped.length === 1 ? 'it'
  : 'them'} again.</div>` : '');

// The banners at the top: the restart one while the daemon runs older settings than the file's (a save of the YAML,
// or an edit since the daemon started), and what a save of the companion files alone changed. After a save they are
// scrolled into view.
function drawNotices(p, notice) {
  const saved = notice?.saved;
  const restart = p.payload.changed_since_start || saved?.restart_needed;
  const text = saved && !saved.restart_needed ? savedText(notice) : '';
  const backup = backupHtml(saved);
  const el = p.root.querySelector('.rs-notices');
  el.innerHTML = (restart ? `<div class="rs-notice rs-notice-restart"><div>${esc(RESTART_TEXT)}${saved?.restart_needed
    ? backup : ''}</div><div class="rs-restart settings-restart"></div></div>` : '')
    + (text ? `<div class="rs-notice rs-notice-ok">${esc(text)}${backup}</div>` : '') + droppedHtml(notice);
  if (notice) el.scrollIntoView({ block: 'nearest' });
  const slot = el.querySelector('.rs-restart');
  if (slot) {
    mountRestart(slot, (started, out) => {
      if (!isCurrent(p)) return;
      if (hasUnsavedEdits()) out.textContent = 'The daemon is back: it runs the saved settings.';
      else load(p.node, null);
    });
  }
}

// A refusal at the top of the page: a stale version offers Reload, which discards the edits.
function showAlert(p, html) {
  const el = p.root.querySelector('.rs-alert');
  el.innerHTML = html;
  el.hidden = !html;
  if (html) el.scrollIntoView({ block: 'nearest' });
}

function showRefusal(p, r) {
  if (r.status === 409 && r.body?.stale === true) {
    showAlert(p, `<div class="rs-notice rs-notice-error">The file changed since this page loaded, so these edits cannot
      be saved over it. <button type="button" data-rs-reload>Reload</button> (discards your edits)</div>`);
  } else if (r.status === 500 && r.body?.partial === true) {
    // The server's text names the backup folder, when the save replaced a file.
    showAlert(p, `<div class="rs-notice rs-notice-error">Saved in part, so some files may already be written:
      ${esc(failure(r))}. <button type="button" data-rs-reload>Reload</button> shows the files as they are now
      (discards your edits).</div>`);
  } else {
    showAlert(p, `<div class="rs-notice rs-notice-error">Not saved: ${esc(failure(r))}</div>`);
  }
}

// ── State ──

// The change set and the edits that do not parse; a Reset or Remove is an unset whatever its editor holds.
function currentChanges(p) {
  const { changes, errors } = changeSet(p.rows.filter(row => !p.unsets.has(row.spec.path)), p.edits);
  return { changes: [...changes, ...[...p.unsets].map(path => ({ path, op: 'unset' }))], errors };
}

// The companion texts to write: an existing file's when edited, a created file's always.
function currentFiles(p) {
  const files = {};
  for (const [key, el] of p.companionEls) {
    const area = el.querySelector('[data-rs-file]');
    if (!area) continue;
    if (!p.payload.companions[key].exists || area.value !== area.defaultValue) files[key] = area.value;
  }
  return files;
}

// Every row's marks and errors, the repo-off warning and the footer, as the edits are now.
function refresh(p) {
  const { changes, errors } = currentChanges(p);
  const files = currentFiles(p);
  const byPath = new Map(changes.map(c => [c.path, c]));
  for (const [path, el] of p.rowEls) {
    const op = byPath.get(path)?.op;
    el.classList.toggle('rs-changed', op === 'set');
    el.classList.toggle('rs-removed', op === 'unset');
    el.querySelector('.rs-mark').textContent = op === 'set' ? 'changed' : op === 'unset' ? 'will be removed' : '';
    const error = el.querySelector('.rs-error');
    if (error) {
      error.textContent = errors.get(path) || '';
      error.hidden = !errors.has(path);
    }
  }
  for (const [key, el] of p.companionEls) {
    const changed = Object.hasOwn(files, key);
    el.classList.toggle('rs-changed', changed);
    el.querySelector('.rs-mark').textContent = !changed ? ''
      : p.payload.companions[key].exists ? 'changed' : 'will be created';
  }
  const off = byPath.get('repo.enabled');
  const warning = p.root.querySelector('[data-rs-disable-warning]');
  if (warning) warning.hidden = !(off?.op === 'set' && off.value === false);
  const n = changes.length + Object.keys(files).length;
  p.root.querySelector('.rs-count').textContent = n ? `${n} change${n === 1 ? '' : 's'}` : 'No changes';
  p.root.querySelector('.rs-footer-errors').textContent = errors.size
    ? `${errors.size} field${errors.size === 1 ? '' : 's'} to correct before a preview` : '';
  p.root.querySelector('[data-rs-preview]').disabled = p.busy || n === 0 || errors.size > 0;
}

// A check's problem at a row or a companion file, its section opened to show it; "" clears it.
function setProblem(el, text) {
  const slot = el?.querySelector(':scope > .rs-problem');
  if (!slot) return;
  slot.textContent = text;
  slot.hidden = !text;
  if (text) el.closest('details').open = true;
}

// A check's problems at their fields, or, for a problem of no field shown here, at the top. A companion's key names
// its file when the file is being saved.
function showProblems(p, problems, files) {
  for (const el of [...p.rowEls.values(), ...p.companionEls.values()]) setProblem(el, '');
  const top = [];
  for (const problem of problems) {
    const key = Object.keys(COMPANIONS).find(k => COMPANIONS[k].ref === problem.path && Object.hasOwn(files, k));
    const el = key ? p.companionEls.get(key) : problem.path && p.rowEls.get(problem.path);
    const slot = el?.querySelector(':scope > .rs-problem');
    if (slot) setProblem(el, slot.textContent ? `${slot.textContent}\n${problem.message}` : problem.message);
    else top.push(problem);
  }
  showAlert(p, top.length ? `<div class="rs-notice rs-notice-error">Not saved:${problemsHtml(top)}</div>` : '');
}

// A check's problems as a list, each after the path it is at.
const problemsHtml = problems => `<ul>${problems.map(problem =>
  `<li>${problem.path ? `<code>${esc(problem.path)}</code>: ` : ''}${esc(problem.message)}</li>`).join('')}</ul>`;

// ── Events ──

// An argv editor's command line, quoted as a shell would need it (read only: the command runs without a shell).
function showCommand(p, shell, editor) {
  const row = p.rows.find(r => r.spec.path === editor.dataset.rsPath);
  const argv = parseEdit(row.spec, editor.value, row.value).value || [];
  shell.hidden = !argv.length;
  shell.querySelector('code').textContent = shellJoin(argv);
}

function onEdit(p, target) {
  const path = target.dataset?.rsPath;
  const key = target.dataset?.rsFile;
  if (path !== undefined) {
    p.edits.set(path, target.value);
    const el = p.rowEls.get(path);
    setProblem(el, '');
    const shell = el.querySelector('.rs-shell');
    if (shell) showCommand(p, shell, target);
  } else if (key !== undefined) {
    setProblem(p.companionEls.get(key), '');
  } else {
    return;
  }
  refresh(p);
}

function onClick(p, e) {
  const button = e.target.closest('button');
  if (!button || !p.root.contains(button)) return;
  const row = button.closest('[data-rs-row]');
  const companion = button.closest('[data-rs-companion]');
  if (button.matches('[data-rs-reset], [data-rs-remove]')) toggleUnset(p, row, button);
  else if (button.matches('[data-rs-create]')) createCompanion(p, companion);
  else if (button.matches('[data-rs-uncreate]')) {
    companion.querySelector('.rs-companion-body').innerHTML = companionBodyHtml(companion.dataset.rsCompanion,
      p.payload.companions[companion.dataset.rsCompanion]);
    setProblem(companion, '');
    refresh(p);
  } else if (button.matches('[data-rs-preview]')) preview(p);
  else if (button.matches('[data-rs-cancel]')) closeModal(p);
  else if (button.matches('[data-rs-save]')) save(p);
  else if (button.matches('[data-rs-reload]')) load(p.node, null);
}

// Reset (a row the file sets) and Remove (a key of Other, asked first: everything under it goes): the key is unset,
// whatever its editor holds. Pressed again, it is undone.
function toggleUnset(p, row, button) {
  const path = row.dataset.rsRow;
  const editor = row.querySelector('[data-rs-path]');
  const remove = button.matches('[data-rs-remove]');
  if (p.unsets.delete(path)) {
    button.textContent = remove ? 'Remove' : 'Reset';
  } else {
    if (remove && !confirm(`Remove ${path} from ${p.payload.file}? Everything under it goes too.`)) return;
    p.unsets.add(path);
    button.textContent = 'Undo';
  }
  if (editor) editor.disabled = p.unsets.has(path);
  setProblem(row, '');
  refresh(p);
}

function createCompanion(p, el) {
  const key = el.dataset.rsCompanion;
  el.querySelector('.rs-companion-body').innerHTML = `${fillNote}
    <textarea class="rs-text rs-doc" ${fileAttrs(key)} rows="16" spellcheck="false"></textarea>
    <button type="button" class="rs-link" data-rs-uncreate>Do not create it</button>`;
  const area = el.querySelector('[data-rs-file]');
  area.value = p.payload.templates?.[key] || '';
  area.focus();
  refresh(p);
}

// ── Preview and save ──

function requestBody(p) {
  return { version: p.payload.version, changes: currentChanges(p).changes, files: currentFiles(p),
    confirm_privileged: false };
}

async function preview(p) {
  const body = requestBody(p);
  const button = p.root.querySelector('[data-rs-preview]');
  p.busy = true;
  button.textContent = 'Checking…';
  refresh(p);
  showAlert(p, '');
  lockForm(p);
  const r = await call(`${apiUrl(p.node)}/preview`, 'POST', body);
  if (!isCurrent(p)) return;
  p.busy = false;
  button.textContent = 'Preview & save';
  refresh(p);
  if (r.status === 200) {
    showProblems(p, [], body.files);
    openModal(p, body, r.body);
  } else if (r.status === 422) {
    showProblems(p, r.body.problems || [], body.files);
    openModal(p, body, r.body);
  } else {
    showRefusal(p, r);
  }
  lockForm(p);
}

export function diffHtml(diff) {
  if (!diff) return '<div class="rs-note">No line of the files changes.</div>';
  const lines = diff.replace(/\n$/, '').split('\n').map(line => {
    let cls = '';
    if (/^(\+\+\+|---) /.test(line)) cls = 'rs-d-file';
    else if (line.startsWith('@@')) cls = 'rs-d-hunk';
    else if (line.startsWith('+')) cls = 'rs-d-add';
    else if (line.startsWith('-')) cls = 'rs-d-del';
    else if (line.endsWith(': changed (content hidden)') || line.endsWith(`: ${HIDDEN_CHANGE}`)) cls = 'rs-d-note';
    return `<span class="${cls}">${esc(line)}</span>`;
  });
  return `<pre class="rs-diff">\n${lines.join('\n')}</pre>`;
}

export function privilegedHtml(p, list) {
  if (!list?.length) return '';
  const specs = new Map(p.rows.map(row => [row.spec.path, row.spec]));
  return `<div class="rs-privileged">
    <div class="rs-privileged-title">These run on the host or decide where code and credentials go</div>
    ${list.map(({ path, old, new: next, hidden_change: hidden }) => `<div class="rs-priv-row"><code class="rs-path">${esc(path)}</code>
      <div class="rs-priv-values"><pre class="rs-priv-old">\n${esc(valueText(specs.get(path), old))}</pre>
        <span class="rs-arrow">→</span><pre class="rs-priv-new">\n${esc(valueText(specs.get(path), next))}</pre></div>
      ${hidden ? `<div class="rs-note">${esc(HIDDEN_CHANGE)}</div>` : ''}
    </div>`).join('')}
    <label class="rs-confirm"><input type="checkbox" id="rs-confirm" data-rs-confirm aria-label="${esc(CONFIRM)}"> ${
  esc(CONFIRM)}</label>
  </div>`;
}

// Save is held while a privileged change is not confirmed.
function holdSave(p) {
  const save = p.modal?.overlay.querySelector('[data-rs-save]');
  const box = p.modal?.overlay.querySelector('[data-rs-confirm]');
  if (save) save.disabled = Boolean(box && !box.checked);
}

// The preview of `body` (what Save sends, as checked): its problems, or the privileged changes and the diff.
function openModal(p, body, answer) {
  closeModal(p);
  const problems = answer.problems || [];
  const off = body.changes.some(c => c.path === 'repo.enabled' && c.op === 'set' && c.value === false);
  const overlay = document.createElement('div');
  overlay.className = 'dialog-overlay rs-overlay';
  overlay.innerHTML = `<div class="dialog rs-modal" role="dialog" aria-modal="true" aria-labelledby="rs-modal-title">
    <div class="dialog-title" id="rs-modal-title">${problems.length ? 'Not saved: the check found problems'
      : 'Preview: check the changes, then save'}</div>
    ${problems.length ? `<div class="rs-notice rs-notice-error">${problemsHtml(problems)}</div>` : ''}
    ${off && !problems.length ? `<div class="rs-notice rs-notice-restart">${esc(DISABLE_WARNING)}</div>` : ''}
    <div class="rs-privileged-slot">${problems.length ? '' : privilegedHtml(p, answer.privileged)}</div>
    ${problems.length && !answer.diff ? '' : `<div class="rs-modal-label">The change to the files</div>
    ${diffHtml(answer.diff)}`}
    <div class="rs-error rs-modal-error" hidden></div>
    <div class="dialog-actions">
      <button type="button" data-rs-cancel>${problems.length ? 'Close' : 'Cancel'}</button>
      ${problems.length ? '' : '<button type="button" class="rs-primary" data-rs-save>Save</button>'}
    </div>
  </div>`;
  overlay.addEventListener('change', e => {
    if (e.target.matches('[data-rs-confirm]')) holdSave(p);
  });
  // Escape closes the preview wherever the focus is, except while its save is under way.
  const onKey = e => {
    if (!p.root.isConnected) document.removeEventListener('keydown', onKey);   // the page was replaced
    else if (e.key === 'Escape' && !p.saving) closeModal(p);
  };
  document.addEventListener('keydown', onKey);
  p.root.append(overlay);
  p.modal = { overlay, body, onKey };
  lockForm(p);
  holdSave(p);
  overlay.querySelector('[data-rs-cancel]').focus();
}

// The preview closed, and the focus back on Preview & save.
function closeModal(p) {
  if (!p.modal) return;
  document.removeEventListener('keydown', p.modal.onKey);
  p.modal.overlay.remove();
  p.modal = null;
  lockForm(p);
  p.root.querySelector('[data-rs-preview]').focus();
}

async function save(p) {
  const { overlay, body } = p.modal;
  const button = overlay.querySelector('[data-rs-save]');
  const box = overlay.querySelector('[data-rs-confirm]');
  const message = overlay.querySelector('.rs-modal-error');
  const cancel = overlay.querySelector('[data-rs-cancel]');
  // A save under way cannot be cancelled: Cancel and Escape wait for its answer (the form stays inert).
  p.saving = true;
  cancel.disabled = true;
  button.disabled = true;
  button.textContent = 'Saving…';
  message.hidden = true;
  const r = await call(apiUrl(p.node), 'PUT', { ...body, confirm_privileged: Boolean(box?.checked) });
  if (!isCurrent(p)) return;
  if (r.status === 200) {
    // The form is reloaded from the saved file. Anything it holds that the save did not write is named, not lost
    // silently (the form was inert, so this is a backstop).
    const { paths, files } = unsavedSince(body, requestBody(p));
    const dropped = [...paths, ...files.map(key => p.payload.companions[key].name)];
    page = null;   // saved: the form, inert, stays until the new one is drawn
    await load(p.node, { saved: r.body, files: Object.keys(body.files), dropped });
    return;
  }
  p.saving = false;
  cancel.disabled = false;
  button.textContent = 'Save';
  if (r.status === 409 && Array.isArray(r.body?.privileged)) {
    // The save found privileged changes the preview did not show: they are confirmed first.
    overlay.querySelector('.rs-privileged-slot').innerHTML = privilegedHtml(p, r.body.privileged);
    message.textContent = 'Check the changes above and confirm them, then save again.';
    message.hidden = false;
    holdSave(p);
    return;
  }
  closeModal(p);
  if (r.status === 422) {
    showProblems(p, r.body.problems || [], body.files);
    openModal(p, body, r.body);
  } else {
    showRefusal(p, r);
  }
}
