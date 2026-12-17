// project-wizard.js — the "New Project" wizard on the skill flow: the form (steps 1–4), Clone and draft, the draft
// screen, Done and the restart. The model (project-wizard-model.js) holds the logic; this module draws it and answers
// every press beside its button. Values from the server and the operator reach the page as text nodes or through esc.

import { esc } from './helpers.js';
import {
  validateStep, loadSetup, startSetup, retrySetup, redraftSetup, saveSetupFields, uploadSetupFile,
  loadSetupPreview, writeSetup, discardSetup, closeSetup, restartDaemon, loadDaemonStarted,
} from './api.js';
import * as M from './project-wizard-model.js';

const POLL_MS = 3000;
const SAVE_MS = 600;
const NOT_REACHED = 'The dashboard could not reach the daemon.';
const REDRAFT_ASK = 'Draft again? The edits on this screen are dropped.';
const DISCARD_ASK = 'Discard this setup? The clone and the tokens written for it are removed.';
const TIMEOUT_LINE = 'The daemon has not answered for two minutes. Look at cleave-error.log on the host.';
const NO_LABELS = 'No labels: Cleave writes none to your tickets and takes them only from Unsorted.';

const freshChecks = () => ({ tracker: false, repo: false, telegram: false });

const state = {
  form: M.emptyForm(),
  step: 'project',
  errors: {},              // the form's field errors: {path: text}
  refusal: '',             // the line above the footer's button
  checked: freshChecks(),
  repoCheck: null,         // {ok, text, hint} of the forge check
  skillCheck: null,        // the skills step's answer
  labelNote: null,         // {label, text}: the tracker label's note, shown once before Next goes on
  jiraNote: null,          // {url, key, text}: the Jira check's note, for the URL and key it checked
  projectIdTyped: false,
  projects: [],
  globals: null,           // telegram-globals
  globalLanguage: 'en',
  globalAttribution: true,  // git.cleave_attribution in global.yaml (the Settings view's), read at each opening
  setup: null,
  fields: null,            // the draft's fields as edited on the screen
  savePending: false,
  preview: null,           // {environment, files} | {error}
  buildValues: {},
  writeErrors: {},         // a refused write's fields, by the model's keys
  topLine: '',             // the draft screen's refusal line
  uploadNotes: {},         // path -> the answer to its last upload
  doneLine: '',
  closed: false,           // the Done screen's close was sent
  served: null,            // Done: the served line, once the daemon was asked
};

let els;
let pollTimer = null;
let pollChain = 0;         // a tick of an older chain (stopped while its request was out) ends there
let saveTimer = null;

// --- small DOM helpers: strings become text nodes ---

export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === 'class') node.className = v;
    else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (k in node && k !== 'list') node[k] = v;
    else node.setAttribute(k, v === true ? '' : v);
  }
  return put(node, ...children);
}

// Appends the children that are something: a null, undefined or false child (an optional node left out) renders
// nothing, where the DOM's own append would write "null".
export function put(parent, ...children) {
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    parent.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return parent;
}

const line = (cls, text) => el('div', { class: cls }, text);
const refusal = r => (r.status === 0 ? NOT_REACHED : M.refusalText(r.status, r.body));
const scopeOf = setup => `${setup.project_id}/${setup.repo_id}`;

// A button whose press is under way is disabled, so a second press sends nothing.
async function pressing(button, work) {
  if (button.disabled) return;
  button.disabled = true;
  try {
    await work();
  } finally {
    button.disabled = false;
  }
}

// --- opening, closing, drawing ---

// `opts`: {mode: 'new_project'} opens the form on a new organization, {mode: 'add_repo', projectId} on a repo added to
// that organization, when no setup is under way (M.preselection), or says it cannot read one it did not list
// (M.openRefusal); none resumes the form as it is.
export async function openWizard(opts = {}) {
  els = {
    modal: document.getElementById('project-wizard-modal'),
    title: document.getElementById('wizard-title'),
    steps: document.getElementById('wizard-steps'),
    body: document.getElementById('wizard-body'),
    back: document.getElementById('wizard-back'),
    next: document.getElementById('wizard-next'),
    close: document.getElementById('wizard-close'),
  };
  els.modal.classList.remove('hidden');
  els.back.onclick = onBack;
  els.next.onclick = () => pressing(els.next, onNext);
  els.close.onclick = closeWizard;
  els.steps.textContent = '';
  els.back.style.display = 'none';
  els.next.style.display = 'none';
  els.body.replaceChildren(line('state-msg', 'Loading…'));
  const r = await loadSetup();
  if (r.status !== 200) {
    els.body.replaceChildren(line('check-fail', refusal(r)));
    return;
  }
  // "+ repo" on an organization the wizard could not read: no form, and the one it has is left as it is.
  const unreadable = M.openRefusal(r.body.projects || [], r.body.setup, opts);
  if (unreadable) {
    els.title.textContent = `Add a repo to ${opts.projectId}`;
    els.body.replaceChildren(line('check-fail', unreadable));
    return;
  }
  state.projects = r.body.projects || [];
  state.closed = false;
  state.doneLine = '';
  state.served = null;
  state.globals = null;          // global.yaml may have changed since
  try {
    state.globalAttribution = (await (await fetch('/api/settings/commit-attribution')).json()).enabled !== false;
  } catch { /* the default: on */ }
  // A value kept from an earlier opening that now equals the default is no longer a difference to write.
  if (state.form.git.cleave_attribution === state.globalAttribution) state.form.git.cleave_attribution = null;
  if (r.body.setup) {
    setSetup(r.body.setup);
    state.step = M.stepOf(r.body.setup);
  } else if (state.setup) {
    resetForm();          // the setup this page knew ended elsewhere
  } else if (['draft', 'done'].includes(state.step)) {
    state.step = 'project';
  }
  const chosen = M.preselection(state.form, state.projects, r.body.setup, opts);
  if (chosen) {
    chooseMode(chosen.mode, chosen.projectId);
    state.step = 'project';
    state.refusal = '';
  }
  render();
}

function closeWizard() {
  stopPoll();
  if (state.savePending) flushSave();
  if (state.step === 'done' && state.setup && !state.closed) closeSetup();   // closing Done closes the setup
  els.modal.classList.add('hidden');
}

function resetForm() {
  stopPoll();
  Object.assign(state, {
    form: M.emptyForm(), step: 'project', errors: {}, refusal: '', checked: freshChecks(), repoCheck: null,
    skillCheck: null, labelNote: null, projectIdTyped: false, setup: null, fields: null, savePending: false,
    preview: null, buildValues: {}, writeErrors: {}, topLine: '', uploadNotes: {}, doneLine: '', closed: false,
    served: null, jiraNote: null,
  });
}

function shownSteps() {
  if (state.setup) return M.stepsFor(state.setup.mode).filter(s => s.id === 'draft' || s.id === 'done');
  return M.stepsFor(state.form.mode);
}

// The title names the mode, and the organization a repo is added to; text, never markup.
function showTitle() {
  els.title.textContent = M.wizardTitle(state.form, state.projects, state.setup);
}

function render() {
  const steps = shownSteps();
  const at = steps.findIndex(s => s.id === state.step);
  els.steps.replaceChildren(...steps.map((s, i) =>
    el('span', { class: 'step' + (i === at ? ' active' : i < at ? ' done' : '') }, `${i + 1}. ${s.title}`)));
  els.body.replaceChildren();
  fileRows = [];
  const form = !['draft', 'done'].includes(state.step);
  els.back.style.display = form ? '' : 'none';
  els.back.disabled = at <= 0;
  els.next.style.display = form || state.step === 'done' ? '' : 'none';
  els.next.disabled = false;
  if (form) {
    els.next.textContent = state.step === M.lastFormStep(state.form.mode) ? 'Clone and draft' : 'Next';
    RENDER[state.step](els.body);
    shownErrorsLeft(els.body);
    if (state.refusal) put(els.body, line('check-gate-msg', state.refusal));
    enterMovesOn();
  } else if (state.step === 'draft') {
    renderDraft(els.body);
  } else {
    els.next.textContent = 'Close';
    renderDone(els.body);
  }
  showTitle();    // after the step, which may choose the organization
}

// Enter: the next field, or Next on the last one (as before).
function enterMovesOn() {
  const inputs = [...els.body.querySelectorAll('input:not([type=checkbox]):not([type=radio]), select')];
  inputs.forEach((input, i) => input.addEventListener('keydown', ev => {
    if (ev.key !== 'Enter') return;
    ev.preventDefault();
    if (i < inputs.length - 1) inputs[i + 1].focus();
    else els.next.click();
  }));
}

// A field error the step drew under no field is still shown, at the step's end.
function shownErrorsLeft(body) {
  const drawn = new Set([...body.querySelectorAll('[data-error-path]')].map(n => n.dataset.errorPath));
  const left = Object.entries(state.errors).filter(([path]) => M.fieldErrors({ fields: { [path]: '' } })[state.step]
    && !drawn.has(path));
  for (const [path, text] of left) put(body, line('check-fail', `${path}: ${text}`));
}

function errorSpan(path) {
  return state.errors[path] ? el('span', { class: 'error', 'data-error-path': path }, state.errors[path]) : null;
}

// One labelled field of the form, its hint and its error under it.
function field(label, input, path, hint) {
  return el('div', { class: 'form-field' }, el('label', {}, label), input,
    hint ? el('small', { class: 'hint' }, hint) : null, path ? errorSpan(path) : null);
}

function textInput(value, onInput, attrs = {}) {
  return el('input', { value: value || '', oninput: ev => onInput(ev.target.value), ...attrs });
}

function onBack() {
  const steps = shownSteps();
  const at = steps.findIndex(s => s.id === state.step);
  if (at > 0) {
    state.step = steps[at - 1].id;
    state.refusal = '';
    render();
  }
}

function goNext() {
  const steps = shownSteps();
  state.step = steps[steps.findIndex(s => s.id === state.step) + 1].id;
  state.refusal = '';
  render();
}

async function onNext() {
  if (state.step === 'done') return closeDone();
  state.refusal = '';
  const passed = await STEP_CHECKS[state.step]();
  if (!passed) return render();
  if (state.step === M.lastFormStep(state.form.mode)) return cloneAndDraft();
  goNext();
}

// --- Project ---

const slugify = s => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 63);

// A new organization, or a repo added to `projectId` (the first one listed unless named).
function chooseMode(mode, projectId = state.projects[0]?.id || '') {
  const f = state.form;
  f.mode = mode;
  f.identity.project_id = mode === 'add_repo' ? projectId : '';
  if (mode === 'add_repo') {
    M.setProvider(f, M.startingProvider(state.projects, projectId, f.vcs.provider), state.errors);
  }
  f.identity.display_name = '';
  state.projectIdTyped = false;
  f.vcs.token_from_repo = '';
  state.checked = freshChecks();
  state.repoCheck = state.skillCheck = null;
  state.errors = {};
}

function renderProject(body) {
  const f = state.form;
  const id = f.identity;
  const modeRadio = (value, text, disabled) => el('label', { class: 'wizard-choice' },
    el('input', { type: 'radio', name: 'wizard-mode', value, checked: f.mode === value, disabled,
      onchange: () => {
        chooseMode(value);
        render();
      } }), ` ${text}`);
  put(body, el('h3', {}, 'Organization'),
    el('div', { class: 'form-field' }, modeRadio('new_project', 'A new organization'),
      modeRadio('add_repo', 'A repo in an organization that exists', !state.projects.length), errorSpan('mode')));
  if (f.mode === 'new_project') {
    const idInput = textInput(id.project_id, v => { id.project_id = v; state.projectIdTyped = true; },
      { placeholder: 'acme' });
    put(body,
      field('Organization name', textInput(id.display_name, v => {
        id.display_name = v;
        if (!state.projectIdTyped) idInput.value = id.project_id = slugify(v);
      }, { placeholder: 'e.g. Acme Corp' }), 'identity.display_name'),
      field('Organization id', idInput, 'identity.project_id', 'Lower case letters, digits and dashes'),
      el('div', { class: 'form-field' },
        el('label', { class: 'wizard-choice' },
          el('input', { type: 'checkbox', checked: M.attributionChecked(f, state.globalAttribution),
            onchange: ev => {
              f.git.cleave_attribution = M.attributionValue(ev.target.checked, state.globalAttribution);
            } }),
          ' Cleave signs its commits (author Cleave Bot and the Co-Authored-By line)'),
        el('small', { class: 'hint' }, 'Unchecked, the commits carry the host\'s own git identity (its user.name and '
          + 'user.email) and no Co-Authored-By line. Left as it is, the organization follows the setting in Settings. '
          + 'Changeable later in project.yaml (git.cleave_attribution).'),
        errorSpan('git.cleave_attribution')));
  } else {
    if (!id.project_id && state.projects.length) id.project_id = state.projects[0].id;
    const select = el('select', { onchange: ev => {
      id.project_id = ev.target.value;
      M.setProvider(f, M.startingProvider(state.projects, id.project_id, f.vcs.provider), state.errors);
      f.vcs.token_from_repo = '';
      state.checked.repo = false;
      showTitle();
    } }, state.projects.map(p => el('option', { value: p.id, selected: p.id === id.project_id },
      `${p.name} (${p.id})`)));
    put(body, field('Organization', select, 'identity.project_id'));
  }
}

async function checkProject() {
  const r = await validateStep('identity', M.buildPayload(state.form, state.projects));
  state.errors = r.errors || {};
  if (!r.ok && !r.errors) state.refusal = r.error || 'The check failed.';
  return Boolean(r.ok);
}

// --- Tracker (the fields and the live check as before) ---

function failLine(r, fallback) {
  const c = (r.checks || [])[0] || {};
  return `<span class="check-fail">${esc(c.reason || r.error || fallback)}</span>`
    + (c.fix_hint ? `<br><small class="hint">${esc(c.fix_hint)}</small>` : '');
}

function errorsUnder(prefix) {
  return Object.fromEntries(Object.entries(state.errors).filter(([p]) => p.startsWith(prefix))
    .map(([p, text]) => [p.slice(prefix.length), text]));
}

const errHtml = (e, key, prefix) =>
  (e[key] ? `<span class="error" data-error-path="${esc(prefix + key)}">${esc(e[key])}</span>` : '');

function renderJiraFields(container, d) {
  const e = errorsUnder('tracker.jira.');
  const p = 'tracker.jira.';
  const urlClean = (v) => { const m = v.match(/^(https?:\/\/[^/]+)/); return m ? m[1] : v; };
  container.innerHTML = `
    <h4>Jira</h4>
    <div class="form-field">
      <label>Jira URL</label>
      <input id="f-jira-url" value="${esc(d.url)}" placeholder="https://yourteam.atlassian.net" />
      <small class="hint">Just the base URL — board/project path is stripped automatically</small>
      ${errHtml(e, 'url', p)}
    </div>
    <div class="form-field"><label>Project key</label><input id="f-jira-key" value="${esc(d.project_key)}" placeholder="e.g. PROJ, ACME" />${errHtml(e, 'project_key', p)}<small class="wizard-note" id="f-jira-key-note"></small></div>
    <div class="form-field"><label>Email</label><input id="f-jira-email" value="${esc(d.email)}" placeholder="your-bot@company.com" />${errHtml(e, 'email', p)}</div>
    <div class="form-field"><label>API token</label><input type="password" id="f-jira-token" value="${esc(d.token)}" placeholder="From id.atlassian.com/manage/api-tokens" />${errHtml(e, 'token', p)}</div>
    <div class="form-field">
      <label>Trigger labels <small class="hint">comma-separated — ticket must have ALL of these</small></label>
      <input id="f-jira-labels" value="${esc((d.trigger_labels || []).join(', '))}" placeholder="e.g. ai-pipeline" />
      <small class="hint" id="f-jira-labels-none"${(d.trigger_labels || []).length ? ' hidden' : ''}>${NO_LABELS}</small>
      ${errHtml(e, 'trigger_labels', p)}
    </div>
    <div class="form-field">
      <label>Ignore labels <small class="hint">comma-separated — tickets with any of these are skipped</small></label>
      <input id="f-jira-ignore" value="${esc((d.ignore_labels || []).join(', '))}" placeholder="on-hold, manual-only" />
    </div>
    <div class="form-field">
      <button id="f-jira-check" class="btn-check" type="button">Check Jira connection</button>
      <div id="f-jira-check-result"></div>
    </div>
  `;
  container.querySelector('#f-jira-url').oninput = (ev) => d.url = urlClean(ev.target.value);
  container.querySelector('#f-jira-url').onblur = (ev) => { d.url = urlClean(ev.target.value); ev.target.value = d.url; };
  container.querySelector('#f-jira-key').oninput = (ev) => d.project_key = ev.target.value.toUpperCase();
  container.querySelector('#f-jira-email').oninput = (ev) => d.email = ev.target.value;
  container.querySelector('#f-jira-token').oninput = (ev) => d.token = ev.target.value;
  container.querySelector('#f-jira-labels').oninput = (ev) => {
    d.trigger_labels = ev.target.value.split(',').map(s => s.trim()).filter(Boolean);
    container.querySelector('#f-jira-labels-none').hidden = d.trigger_labels.length > 0;
  };
  container.querySelector('#f-jira-ignore').oninput = (ev) => d.ignore_labels = ev.target.value.split(',').map(s => s.trim()).filter(Boolean);
  for (const id of ['#f-jira-url', '#f-jira-key', '#f-jira-email', '#f-jira-token']) {
    container.querySelector(id).addEventListener('input', () => { state.checked.tracker = false; });
  }
  // The check's note that another organization reads this Jira project: a note, never a gate on Next. Shown with
  // style.display: .wizard-note's display would win over `hidden`.
  const keyNote = container.querySelector('#f-jira-key-note');
  const showKeyNote = () => {
    keyNote.textContent = M.jiraNote(state.jiraNote, d);
    keyNote.style.display = keyNote.textContent ? '' : 'none';
  };
  for (const id of ['#f-jira-url', '#f-jira-key']) container.querySelector(id).addEventListener('input', showKeyNote);
  showKeyNote();
  const btn = container.querySelector('#f-jira-check');
  btn.onclick = () => pressing(btn, async () => {
    const resEl = container.querySelector('#f-jira-check-result');
    btn.textContent = 'Checking…';
    resEl.innerHTML = '';
    const checked = { url: d.url, key: d.project_key };
    const r = await validateStep('jira', { url: d.url, email: d.email, token: d.token, project_key: d.project_key });
    btn.textContent = 'Check Jira connection';
    state.jiraNote = { ...checked, text: r.note || '' };
    showKeyNote();
    state.checked.tracker = Boolean(r.ok);
    resEl.innerHTML = r.ok ? '<span class="check-pass">Connected — credentials valid</span>' : failLine(r, 'Check failed');
  });
}

function renderTrelloFields(container, d) {
  const e = errorsUnder('tracker.trello.');
  const p = 'tracker.trello.';
  const renderColumnPicker = () => {
    if (!d._detected_lists.length) return '';
    const opt = (id, name, selected) => `<option value="${esc(id)}" ${selected === id ? 'selected' : ''}>${esc(name)}</option>`;
    const blank = `<option value="">— pick —</option>`;
    const renderOne = (statusKey, label) => `
      <div class="form-field">
        <label>${label}</label>
        <select id="f-trello-list-${statusKey}">
          ${blank}
          ${d._detected_lists.map(l => opt(l.id, l.name, d.lists[statusKey])).join('')}
        </select>
        ${d.lists[statusKey] ? '<small class="check-pass">auto-detected</small>' : '<small class="hint">please pick</small>'}
        ${errHtml(e, `lists.${statusKey}`, p)}
      </div>
    `;
    return `
      <h4>Columns → Cleave statuses</h4>
      ${renderOne('todo', 'Todo')}
      ${renderOne('in_progress', 'In Progress')}
      ${renderOne('in_review', 'In Review')}
      ${renderOne('done', 'Done')}
    `;
  };

  container.innerHTML = `
    <h4>Trello</h4>
    <div class="form-field">
      <label>API key</label>
      <input id="f-trello-key" type="password" value="${esc(d.api_key)}" placeholder="From trello.com/app-key" />
      <small class="hint"><a href="https://trello.com/app-key" target="_blank" rel="noopener">Get your API key</a></small>
      ${errHtml(e, 'api_key', p)}
    </div>
    <div class="form-field">
      <label>Token</label>
      <input id="f-trello-token" type="password" value="${esc(d.token)}" placeholder="Generated from the API key page" />
      ${errHtml(e, 'token', p)}
    </div>
    <div class="form-field">
      <label>Board URL or short ID</label>
      <input id="f-trello-board" value="${esc(d.board_id)}" placeholder="https://trello.com/b/abc123/my-board" />
      <small class="hint">URL or just the short ID (after /b/)</small>
      ${errHtml(e, 'board_id', p)}
    </div>
    <div class="form-field">
      <label>Trigger labels <small class="hint">comma-separated</small></label>
      <input id="f-trello-labels" value="${esc((d.trigger_labels || []).join(', '))}" placeholder="ai-pipeline" />
      ${errHtml(e, 'trigger_labels', p)}
    </div>
    <div class="form-field">
      <label>Ignore labels <small class="hint">comma-separated, optional</small></label>
      <input id="f-trello-ignore" value="${esc((d.ignore_labels || []).join(', '))}" placeholder="wip, blocked" />
    </div>
    <div class="form-field">
      <button id="f-trello-check" class="btn-check" type="button">Validate & fetch columns</button>
      <div id="f-trello-check-result"></div>
    </div>
    <div id="f-trello-cols">${renderColumnPicker()}</div>
  `;

  const invalidate = () => {
    state.checked.tracker = false;
    d._detected_lists = [];
    d.lists = { todo: '', in_progress: '', in_review: '', done: '' };
    container.querySelector('#f-trello-cols').innerHTML = '';
  };
  container.querySelector('#f-trello-key').oninput = (ev) => { d.api_key = ev.target.value; invalidate(); };
  container.querySelector('#f-trello-token').oninput = (ev) => { d.token = ev.target.value; invalidate(); };
  container.querySelector('#f-trello-board').oninput = (ev) => {
    let v = ev.target.value.trim();
    const m = v.match(/trello\.com\/b\/([A-Za-z0-9]+)/);
    if (m) v = m[1];
    d.board_id = v;
    invalidate();
  };
  container.querySelector('#f-trello-labels').oninput = (ev) => d.trigger_labels = ev.target.value.split(',').map(s => s.trim()).filter(Boolean);
  container.querySelector('#f-trello-ignore').oninput = (ev) => d.ignore_labels = ev.target.value.split(',').map(s => s.trim()).filter(Boolean);
  for (const k of ['todo', 'in_progress', 'in_review', 'done']) {
    const sel = container.querySelector(`#f-trello-list-${k}`);
    if (sel) sel.onchange = (ev) => { d.lists[k] = ev.target.value; render(); };
  }

  const btn = container.querySelector('#f-trello-check');
  btn.onclick = () => pressing(btn, async () => {
    const resEl = container.querySelector('#f-trello-check-result');
    btn.textContent = 'Checking…';
    resEl.innerHTML = '';
    const r = await validateStep('trello', { api_key: d.api_key, token: d.token, board_id: d.board_id });
    btn.textContent = 'Validate & fetch columns';
    if (r.ok) {
      state.checked.tracker = true;
      d._detected_lists = r.lists || [];
      const { autodetectStatusMapping } = await import('./trello-autodetect.js');
      const mapping = autodetectStatusMapping(d._detected_lists);
      d.lists = {
        todo: mapping.todo || '', in_progress: mapping.in_progress || '',
        in_review: mapping.in_review || '', done: mapping.done || '',
      };
      render();
      els.body.querySelector('#f-trello-check-result').innerHTML = `<span class="check-pass">Connected — ${d._detected_lists.length} lists fetched, ${Object.values(d.lists).filter(Boolean).length} auto-detected</span>`;
    } else {
      state.checked.tracker = false;
      resEl.innerHTML = failLine(r, 'Check failed');
    }
  });
}

function renderTracker(body) {
  const d = state.form.tracker;
  const radio = (value, text) => el('label', { class: 'wizard-choice' },
    el('input', { type: 'radio', name: 'tracker-provider', value, checked: d.provider === value, onchange: () => {
      d.provider = value;
      state.checked.tracker = false;
      render();
    } }), ` ${text}`);
  const fields = el('div', { id: 'tracker-fields' });
  put(body, el('h3', {}, 'Tracker'), el('div', { class: 'form-field' }, el('label', {}, 'Provider'),
    el('div', {}, radio('jira', 'Jira'), radio('trello', 'Trello'))), fields);
  if (d.provider === 'jira') renderJiraFields(fields, d.jira);
  else renderTrelloFields(fields, d.trello);
}

async function checkTracker() {
  const d = state.form.tracker;
  if (!state.checked.tracker) {
    state.refusal = d.provider === 'jira' ? 'Click "Check Jira connection" and fix any errors before going on.'
      : 'Click "Validate & fetch columns" and fix any errors before going on.';
    return false;
  }
  if (d.provider === 'trello' && Object.values(d.trello.lists).some(v => !v)) {
    state.refusal = 'Pick a Trello list for each status before going on.';
    return false;
  }
  return true;
}

// --- Repository ---

function invalidateRepo() {
  state.checked.repo = false;
  state.repoCheck = null;
  state.skillCheck = null;
  const result = els.body.querySelector('#f-vcs-check-result');
  if (result) result.replaceChildren();
}

// A tracker label left empty is the repo id: its placeholder follows the repo id as it is typed or filled.
function showLabelDefault() {
  const label = els.body.querySelector('#f-vcs-label');
  if (label) label.placeholder = state.form.identity.repo_id || 'the repo id';
}

// The project's repos whose token an added repo may borrow: the same forge.
function lenders() {
  const f = state.form;
  if (f.mode !== 'add_repo') return [];
  const project = state.projects.find(p => p.id === f.identity.project_id);
  return (project?.repos || []).filter(r => r.provider === f.vcs.provider);
}

// The organization's shared forge, while the repo is on it, gives GitLab's URL (the form keeps its own).
function forgeData() {
  const v = state.form.vcs;
  const shared = M.sharedForge(state.form, state.projects);
  const where = v.provider === 'gitlab'
    ? { url: shared ? shared.url : v.gitlab.url, project_path: v.gitlab.project_path }
    : { owner: v.github.owner, repo: v.github.repo };
  return { provider: v.provider, ...where, ...M.vcsCheckToken(state.form, state.projects) };
}

function renderRepo(body) {
  const f = state.form;
  const v = f.vcs;
  // The organization's shared forge, while the repo is on it (preselected), gives GitLab's URL and asks for no token;
  // a repo on the other forge brings its own, as in an organization without one.
  const shared = M.sharedForge(f, state.projects);
  const changed = setter => value => { setter(value); invalidateRepo(); };
  const providerRadio = (value, text) => el('label', { class: 'wizard-choice' },
    el('input', { type: 'radio', name: 'vcs-provider', value, checked: v.provider === value, onchange: () => {
      M.setProvider(f, value, state.errors);
      v.token_from_repo = '';
      invalidateRepo();
      render();
    } }), ` ${text}`);
  const forge = el('div', {}, providerRadio('github', 'GitHub'), providerRadio('gitlab', 'GitLab'));
  put(body, el('h3', {}, 'Repository'), el('div', { class: 'form-field' }, el('label', {}, 'Forge'), forge,
    shared ? line('wizard-line', M.sharedForgeLine(f, state.projects)) : null, errorSpan('vcs.provider')));
  // The repo id and name are not asked: the path's last part gives them. Their errors (an id another repo has)
  // show under the path, naming the id.
  const fromPath = path => {
    Object.assign(f.identity, M.repoFromPath(path));
    showLabelDefault();
  };
  // An empty path has its own error: nothing more is said under it.
  const pathGiven = M.lastSegment(v.provider === 'gitlab' ? v.gitlab.project_path : v.github.repo) !== '';
  const repoErrors = ['identity.repo_id', 'identity.repo_display_name'].map(path => (pathGiven && state.errors[path]
    ? el('span', { class: 'error', 'data-error-path': path },
      f.identity.repo_id ? `Repo id '${f.identity.repo_id}': ${state.errors[path]}`
        : 'Its last part gives no repo id: it needs a Latin letter') : null));
  if (v.provider === 'gitlab') {
    put(body,
      shared ? null : field('GitLab URL', textInput(v.gitlab.url, changed(x => { v.gitlab.url = x; }),
        { placeholder: 'https://gitlab.com' }), 'vcs.gitlab.url'),
      field('Project path', textInput(v.gitlab.project_path, changed(x => {
        v.gitlab.project_path = x;
        fromPath(x);
      }), { placeholder: 'acme/app' }), 'vcs.gitlab.project_path', 'Its last part names the repo in Cleave'),
      ...repoErrors);
  } else {
    put(body,
      field('Owner', textInput(v.github.owner, changed(x => { v.github.owner = x; }), { placeholder: 'acme' }),
        'vcs.github.owner'),
      field('Repo', textInput(v.github.repo, changed(x => {
        v.github.repo = x;
        fromPath(x);
      }), { placeholder: 'app' }), 'vcs.github.repo', 'Also the repo\'s name in Cleave'),
      ...repoErrors);
  }
  const tokenInput = textInput(v.token, changed(x => { v.token = x; }),
    { type: 'password', placeholder: v.provider === 'github' ? 'ghp_…' : 'glpat-…', autocomplete: 'off' });
  const borrowable = shared ? [] : lenders();
  if (borrowable.length) {
    const choice = (value, text) => el('label', { class: 'wizard-choice wizard-choice-row' },
      el('input', { type: 'radio', name: 'vcs-token', value, checked: v.token_from_repo === value, onchange: () => {
        v.token_from_repo = value;
        invalidateRepo();
        render();
      } }), ' ', text);
    put(body, el('div', { class: 'form-field' }, el('label', {}, 'Token'),
      choice('', 'A new token'),
      borrowable.map(r => choice(r.id, el('span', {}, 'the token of repo ', el('code', {}, r.id),
        r.token_var ? el('small', { class: 'hint' }, ` (${r.token_var})`) : null))),
      v.token_from_repo ? null : tokenInput, errorSpan('vcs.token'), errorSpan('vcs.token_from_repo')));
  } else if (!shared) {
    put(body, field('Token', tokenInput, 'vcs.token'));
  }
  const branchInput = textInput(v.default_branch, changed(x => { v.default_branch = x; }), { id: 'f-vcs-branch',
    placeholder: 'main' });
  put(body, field('Default branch', branchInput, 'vcs.default_branch',
    'Filled from the forge by the check when it is empty'));
  const checkBtn = el('button', { class: 'btn-check', type: 'button' }, 'Check repository access');
  checkBtn.onclick = () => pressing(checkBtn, async () => {
    checkBtn.textContent = 'Checking…';
    await checkForge();
    checkBtn.textContent = 'Check repository access';
    render();
  });
  put(body, el('div', { class: 'form-field' }, checkBtn, el('div', { id: 'f-vcs-check-result' }, repoCheckLines())));
  if (M.isLabelFree(f, state.projects)) return;    // its repos take no label
  const label = textInput(v.tracker_label, x => { v.tracker_label = x; },
    { id: 'f-vcs-label', placeholder: f.identity.repo_id || 'the repo id' });
  const note = state.labelNote && state.labelNote.label === (v.tracker_label || f.identity.repo_id)
    ? el('small', { class: 'wizard-note' }, state.labelNote.text) : null;
  put(body, el('div', { class: 'form-field' }, el('label', {}, 'Tracker label'), label,
    el('small', { class: 'hint' }, 'The label that routes a ticket to this repo. Default: the repo id.'),
    errorSpan('vcs.tracker_label'), note));
}

function repoCheckLines() {
  const out = [];
  const c = state.repoCheck;
  if (c) {
    out.push(line(c.ok ? 'check-pass' : 'check-fail', c.text));
    if (c.hint) out.push(el('small', { class: 'hint' }, c.hint));
  }
  const s = state.skillCheck;
  if (s) {
    out.push(line('wizard-line', s.line));
    if (s.outcome === 'some' || s.outcome === 'failed') {
      const sk = state.form.skills;
      out.push(line('wizard-note', s.contract),
        field('Skill for bugs', textInput(sk.bug_skill, x => { sk.bug_skill = x; }), 'skills.bug_skill'),
        field('Skill for tasks', textInput(sk.task_skill, x => { sk.task_skill = x; }), 'skills.task_skill'));
    }
  }
  return out;
}

// The forge's check, then the look for the repo's own skills.
const GITLAB_BRANCH = 'Give the default branch: GitLab\'s check does not return it.';

async function checkForge() {
  const v = state.form.vcs;
  const data = forgeData();
  state.skillCheck = null;
  delete state.errors['vcs.default_branch'];
  if (data.provider === 'gitlab' && !v.default_branch.trim()) {
    state.checked.repo = false;
    state.repoCheck = null;
    state.errors['vcs.default_branch'] = GITLAB_BRANCH;
    return;
  }
  const r = await validateStep('vcs', data);
  if (!r.ok) {
    const c = (r.checks || [])[0] || {};
    state.checked.repo = false;
    state.repoCheck = { ok: false, text: c.reason || r.error || 'Check failed', hint: c.fix_hint || '' };
    return;
  }
  if (r.default_branch && !v.default_branch) v.default_branch = r.default_branch;
  state.repoCheck = { ok: true, text: 'Repository accessible — credentials valid' };
  const s = await validateStep('skills', { ...data, default_branch: v.default_branch });
  if (!s.outcome) {
    state.checked.repo = false;
    state.repoCheck = { ok: false, text: s.error || 'Could not look for the repo\'s own skills.' };
    return;
  }
  if (s.outcome === 'none') Object.assign(state.form.skills, M.emptyForm().skills);
  state.skillCheck = s;
  state.checked.repo = true;
}

async function checkRepo() {
  if (!state.checked.repo) {
    state.refusal = 'Click "Check repository access" and fix any errors before going on.';
    return false;
  }
  const f = state.form;
  // The repo id and name are checked here, also in a label-free organization (whose repos send no label). A label
  // left empty is the repo id, which this step fills: it goes into the form only once the check passes, so a repo
  // id changed after a refusal still gives it.
  const label = f.vcs.tracker_label || f.identity.repo_id;
  const r = await validateStep('repo_label',
    M.buildPayload({ ...f, vcs: { ...f.vcs, tracker_label: label } }, state.projects));
  state.errors = r.errors || {};
  if (!r.ok) {
    if (!r.errors) state.refusal = r.error || 'The check failed.';
    return false;
  }
  // The note does not block, but the operator sees it once before the wizard goes on.
  if (r.note && !(state.labelNote && state.labelNote.label === label && state.labelNote.text === r.note)) {
    state.labelNote = { label, text: r.note };
    return false;
  }
  if (!M.isLabelFree(f, state.projects)) f.vcs.tracker_label = label;
  return true;
}

// --- Notifications (the fields and the test as before; the globals decide what is optional) ---

async function renderTelegram(body) {
  const d = state.form.telegram;
  if (!state.globals) {
    put(body, line('state-msg', 'Loading…'));
    const answer = await fetch('/api/projects/telegram-globals').then(r => r.json()).catch(() => null);
    state.globals = answer || { has_bot: false, has_chat: false, has_global: false };
    try {
      state.globalLanguage = (await (await fetch('/api/settings/telegram-language')).json()).global || 'en';
    } catch { /* English */ }
    if (state.step === 'telegram') render();
    return;
  }
  const g = state.globals;
  const language = d.language || state.globalLanguage;
  const optional = '<small class="hint">optional</small>';
  const hint = g.has_bot && g.has_chat ? 'Global Telegram bot and chat configured — leave blank to use them.'
    : g.has_bot ? 'Global Telegram bot configured; no global chat: enter a chat ID.'
      : g.has_chat ? 'Global Telegram chat configured; no global bot: enter a bot token.'
        : 'No global Telegram config. Enter bot token and chat ID.';
  const box = el('div');
  box.innerHTML = `
    <h3>Notifications</h3>
    <p class="hint">${esc(hint)}</p>
    <div class="form-field">
      <label>Telegram bot token ${g.has_bot ? optional : ''}</label>
      <input type="password" id="f-ex-tg-token" value="${esc(d.bot_token)}" placeholder="From @BotFather" />
      ${errHtml(state.errors, 'telegram.bot_token', '')}
    </div>
    <div class="form-field">
      <label>Telegram chat ID ${g.has_chat ? optional : ''}</label>
      <input id="f-ex-tg-chat" value="${esc(d.chat_id)}" placeholder="From @userinfobot" />
      ${errHtml(state.errors, 'telegram.chat_id', '')}
    </div>
    <div class="form-field">
      <label>Telegram language</label>
      <select id="f-ex-tg-language">
        <option value="en"${language === 'en' ? ' selected' : ''}>English</option>
        <option value="uk"${language === 'uk' ? ' selected' : ''}>Українська</option>
      </select>
      <small class="hint">The language the bot writes in Telegram for this organization; left as it is, the organization follows the global setting. GitHub stays in English. Changeable later in Settings.</small>
      ${errHtml(state.errors, 'telegram.language', '')}
    </div>
    <div class="form-field">
      <button id="f-tg-check" class="btn-check" type="button">Test Telegram</button>
      <div id="f-tg-check-result"></div>
    </div>
  `;
  put(body, ...box.childNodes);
  body.querySelector('#f-ex-tg-token').oninput = (ev) => { d.bot_token = ev.target.value; state.checked.telegram = false; };
  body.querySelector('#f-ex-tg-chat').oninput = (ev) => { d.chat_id = ev.target.value; state.checked.telegram = false; };
  body.querySelector('#f-ex-tg-language').onchange = (ev) => {
    d.language = ev.target.value === state.globalLanguage ? '' : ev.target.value;
  };
  const btn = body.querySelector('#f-tg-check');
  btn.onclick = () => pressing(btn, async () => {
    const resEl = body.querySelector('#f-tg-check-result');
    btn.textContent = 'Sending…';
    resEl.innerHTML = '';
    const r = await validateStep('telegram', { token: d.bot_token || '', chat_id: d.chat_id || '' });
    btn.textContent = 'Test Telegram';
    state.checked.telegram = Boolean(r.ok);
    resEl.innerHTML = r.ok ? '<span class="check-pass">Message sent — check your Telegram</span>' : failLine(r, 'Failed');
  });
}

async function checkTelegram() {
  const d = state.form.telegram;
  const g = state.globals || {};
  state.errors = {};
  if (!g.has_bot && !d.bot_token) state.errors['telegram.bot_token'] = 'required — no global Telegram bot';
  if (!g.has_chat && !d.chat_id) state.errors['telegram.chat_id'] = 'required — no global Telegram chat';
  if (Object.keys(state.errors).length) return false;
  if (!state.checked.telegram) {
    state.refusal = 'Click "Test Telegram" before going on.';
    return false;
  }
  return true;
}

const RENDER = { project: renderProject, tracker: renderTracker, repo: renderRepo, telegram: renderTelegram };
const STEP_CHECKS = { project: checkProject, tracker: checkTracker, repo: checkRepo, telegram: checkTelegram };

// --- Clone and draft ---

async function cloneAndDraft() {
  const r = await startSetup(M.buildPayload(state.form, state.projects));
  if (r.status === 202) {
    resetForm();                 // the tokens leave the page's memory
    setSetup(r.body.setup);
    state.step = 'draft';
    return render();
  }
  state.refusal = refusal(r);
  if (r.body?.error === 'validation_failed') {
    const byStep = M.fieldErrors(r.body);
    state.errors = Object.assign({}, ...Object.values(byStep));
    const first = M.stepsFor(state.form.mode).find(s => byStep[s.id]);
    if (first && !['draft', 'done'].includes(first.id)) state.step = first.id;
  }
  render();
}

// --- the setup as the page knows it, and the poll ---

function setSetup(setup) {
  const before = state.setup?.state;
  state.setup = setup;
  if (!setup) return stopPoll();
  if (setup.state === 'review' && (before !== 'review' || !state.fields)) {
    state.fields = structuredClone(setup.fields || {});
    state.writeErrors = {};
    state.preview = null;
    loadPreview();
  }
  if (setup.state === 'cloning' || setup.state === 'drafting') startPoll();
  else stopPoll();
}

// One chain of ticks at a time: stopPoll ends the chain, also a tick whose request is out.
function startPoll() {
  if (pollTimer) return;
  const chain = pollChain;
  pollTimer = setTimeout(() => pollOnce(chain), POLL_MS);
}

function stopPoll() {
  clearTimeout(pollTimer);
  pollTimer = null;
  pollChain += 1;
}

async function pollOnce(chain) {
  const r = await loadSetup();
  if (chain !== pollChain) return;
  pollTimer = null;
  if (els.modal.classList.contains('hidden')) return;
  if (r.status !== 200) return startPoll();        // not reached: try again at the next tick
  const before = state.setup?.state;
  if (!r.body.setup) {          // discarded in another tab
    resetForm();
    return render();
  }
  setSetup(r.body.setup);
  if (r.body.setup.state !== before) {
    state.step = M.stepOf(r.body.setup);
    render();
  }
}

const NO_ENVIRONMENT = 'No environment file: both skills are the repo\'s own.';

// --- Draft ---

// The view with the screen's edits: rows added on the screen are files not yet in the checkout.
function localView() {
  const s = state.setup;
  const f = state.fields || {};
  const files = (f.required_files || []).map(item =>
    ({ path: item.path, why: item.why, ...M.fileStatus(s, item.path) }));
  const variables = (f.build_env || []).map(name =>
    ({ name, set: Boolean((s.variables || []).find(x => x.name === name)?.set) }));
  return { ...s, fields: f, files, variables };
}

function scheduleSave() {
  state.savePending = true;
  clearTimeout(saveTimer);
  saveTimer = setTimeout(flushSave, SAVE_MS);
  updateDraftControls();
}

// Saves the edits now; false when the server refused them (the line says why). Saves run one after another, so the
// last edit is the one the server keeps.
let saving = Promise.resolve(true);
function flushSave() {
  clearTimeout(saveTimer);
  saving = saving.then(saveNow);
  return saving;
}

async function saveNow() {
  if (!state.savePending || !state.fields) return true;
  state.savePending = false;
  const r = await saveSetupFields(state.fields);
  if (r.status !== 200) {
    state.savePending = true;
    showTopLine(`Not saved: ${refusal(r)}`);
    return false;
  }
  state.setup = r.body.setup;
  showTopLine('');
  updateDraftControls();
  loadPreview();
  return true;
}

async function loadPreview() {
  const r = await loadSetupPreview();
  state.preview = r.status === 200 ? r.body : { error: refusal(r) };
  const box = els?.body.querySelector('#wizard-preview');
  if (box) {
    box.replaceChildren();
    put(box, previewNodes());
  }
}

function previewNodes() {
  const p = state.preview;
  if (!p) return [line('hint', 'Loading the preview…')];
  if (p.error) return [line('check-fail', p.error)];
  return [
    p.environment ? el('pre', { class: 'wizard-preview' }, p.environment) : line('hint', NO_ENVIRONMENT),
    el('div', { class: 'wizard-label' }, 'The files the write makes'),
    el('ul', { class: 'wizard-list' }, (p.files || []).map(name => el('li', {}, el('code', {}, name)))),
  ];
}

function showTopLine(text) {
  state.topLine = text;
  const node = els.body.querySelector('#wizard-top-line');
  if (node) {
    node.textContent = text;
    node.hidden = !text;
  }
}

function updateDraftControls() {
  const write = els.body.querySelector('#wizard-write');
  if (write && !write.dataset.busy) write.disabled = !M.canWrite(localView());
  const missing = els.body.querySelector('#wizard-missing');
  if (missing) {
    missing.replaceChildren();
    put(missing, missingLine(localView()));
  }
  const unset = els.body.querySelector('#wizard-unset-vars');
  if (unset) unset.textContent = M.unsetVariablesLine(localView(), state.buildValues);
  for (const refresh of fileRows) refresh();
}

// Each file row of the draft screen redraws its status from the view by the path it has now.
let fileRows = [];

function missingLine(view) {
  const n = view.files.filter(f => !f.present).length;
  return n ? `${n} file(s) a build needs are not in the checkout yet: a run stops on a missing file.` : null;
}

function writeError(key) {
  return state.writeErrors[key] ? el('span', { class: 'error' }, state.writeErrors[key]) : null;
}

const sourceLine = source => (source ? el('small', { class: 'hint wizard-source' }, source) : null);

// A press answered beside its button: [button, its line].
function action(text, cls, work) {
  const out = el('span', { class: 'wizard-answer wizard-refused' });
  const button = el('button', { class: cls, type: 'button' }, text);
  button.onclick = () => pressing(button, async () => {
    out.textContent = '';
    const answer = await work();
    if (answer) out.textContent = answer;
  });
  return [button, out];
}

function renderDraft(body) {
  const s = state.setup;
  if (s.state !== 'review') {
    put(body, el('h3', {}, 'Draft'));
    const failed = s.state === 'clone_failed' || s.state === 'draft_failed';
    put(body, line(failed ? 'check-fail' : 'wizard-progress', M.progressLine(s)));
    if (!failed) put(body, line('hint', 'The clone of a large repo and the session that reads it take minutes.'));
    const buttons = el('div', { class: 'wizard-actions' });
    if (failed) put(buttons, ...action('Try again', 'btn-primary', tryAgain));
    put(buttons, ...action('Discard', 'btn-secondary', discard));
    put(body, buttons);
    return;
  }
  const view = localView();
  const top = el('div', { id: 'wizard-top-line', class: 'check-gate-msg' }, state.topLine);
  top.hidden = !state.topLine;
  // A write that failed, or one a restart cut, says so at the top; a refused press of this screen under it.
  put(body, el('h3', {}, `Draft — ${scopeOf(s)}`),
    M.progressLine(s) ? line('check-gate-msg', M.progressLine(s)) : null, top);
  const keyed = new Set();
  for (const group of M.draftGroups(view)) {
    const section = el('section', { class: 'wizard-group' }, el('h4', {}, group.title),
      group.note ? el('p', { class: 'hint' }, group.note) : null);
    for (const row of group.rows) {
      keyed.add(row.key);
      put(section, renderRow(row, keyed, group.title));
    }
    put(body, section);
  }
  const left = Object.entries(state.writeErrors).filter(([key]) => !keyed.has(key));
  for (const [key, text] of left) put(body, line('check-fail', `${key}: ${text}`));
  put(body, el('section', { class: 'wizard-group' }, el('h4', {}, 'Preview'),
    el('div', { id: 'wizard-preview' }, previewNodes())));
  const [writeBtn, writeOut] = action('Write config', 'btn-primary', writeConfig);
  writeBtn.id = 'wizard-write';
  writeBtn.disabled = !M.canWrite(view);
  put(body, el('div', { id: 'wizard-missing', class: 'wizard-note' }, missingLine(view)),
    el('div', { class: 'wizard-actions' }, ...action('Draft again', 'btn-secondary', draftAgain),
      ...action('Discard', 'btn-secondary', discard), writeBtn, writeOut));
}

// A row whose label is its group's title (the files, the variables) draws it once, as the group's.
function renderRow(row, keyed, groupTitle) {
  const f = state.fields;
  const box = el('div', { class: 'form-field wizard-row' },
    row.label === groupTitle ? null : el('label', {}, row.label));
  if (row.kind === 'text' || row.kind === 'area') {
    const attrs = { value: row.value, oninput: ev => { f[row.key] = ev.target.value; scheduleSave(); } };
    put(box, row.kind === 'area' ? el('textarea', { rows: 3, ...attrs }) : el('input', attrs));
  } else if (row.key === 'open') {
    put(box, row.value.length ? el('ul', { class: 'wizard-list' }, row.value.map(item => el('li', {}, item.value)))
      : line('hint', 'Nothing.'));
  } else if (row.kind === 'list') {
    row.value.forEach((item, i) => {
      keyed.add(item.key);
      put(box, el('div', { class: 'wizard-item' },
        el('div', { class: 'wizard-item-line' },
          el('input', { value: item.value, oninput: ev => { f[row.key][i] = ev.target.value; scheduleSave(); } }),
          removeButton(row.key, i)),
        sourceLine(item.source), writeError(item.key)));
    });
    put(box, addButton('+ Add', () => { (f[row.key] ||= []).push(''); }));
  } else if (row.kind === 'files') {
    row.value.forEach((item, i) => { keyed.add(item.key); put(box, fileItem(item, i)); });
    put(box, addButton('+ Add a file', () => { (f.required_files ||= []).push({ path: '', why: '' }); }));
  } else if (row.kind === 'variables') {
    row.value.forEach((item, i) => { keyed.add(item.key); put(box, variableItem(item, i)); });
    put(box, addButton('+ Add a variable', () => { (f.build_env ||= []).push(''); }),
      el('div', { id: 'wizard-unset-vars', class: 'wizard-note' }, M.unsetVariablesLine(localView(), state.buildValues)));
  }
  put(box, sourceLine(row.source), writeError(row.key));
  return box;
}

// A row added or removed is saved at once and the screen drawn again.
function structural(change) {
  change();
  state.savePending = true;
  flushSave();
  render();
}

function addButton(text, change) {
  return el('button', { class: 'btn-secondary wizard-add', type: 'button', onclick: () => structural(change) }, text);
}

function removeButton(key, index) {
  return el('button', { class: 'icon-btn', type: 'button', title: 'Remove', 'aria-label': 'Remove',
    onclick: () => structural(() => { state.fields[key].splice(index, 1); }) }, '×');
}

// A file row: its upload and its status follow the path as it is now, not as it was drawn.
function fileItem(item, i) {
  const entry = state.fields.required_files[i];
  const status = el('div', { class: 'wizard-item-line' });
  const upload = uploadControl(() => entry.path);
  const refresh = () => {
    const now = M.fileStatus(state.setup, entry.path);
    status.replaceChildren();
    put(status, el('span', { class: now.present ? 'check-pass' : 'check-fail' },
      now.present ? 'in the checkout' : 'not in the checkout'),
    now.uploaded ? el('small', { class: 'hint' }, ` uploaded, ${now.uploaded.size} bytes`) : null);
    upload.input.disabled = !entry.path || upload.busy();
  };
  refresh();
  fileRows.push(refresh);
  return el('div', { class: 'wizard-item' },
    el('div', { class: 'wizard-item-line' },
      el('input', { value: item.path, placeholder: 'path in the repo', oninput: ev => {
        entry.path = ev.target.value;
        refresh();
        scheduleSave();
      } }),
      removeButton('required_files', i)),
    el('input', { value: item.why, placeholder: 'why a build needs it', oninput: ev => {
      entry.why = ev.target.value; scheduleSave();
    } }),
    status, upload.node, sourceLine(item.source), writeError(item.key));
}

function variableItem(item, i) {
  const list = state.fields.build_env;
  return el('div', { class: 'wizard-item' },
    el('div', { class: 'wizard-item-line' },
      el('input', { value: item.name, placeholder: 'NAME', oninput: ev => { list[i] = ev.target.value; scheduleSave(); } }),
      removeButton('build_env', i)),
    item.set ? el('small', { class: 'check-pass' }, 'set in the daemon\'s environment')
      : el('input', { type: 'password', autocomplete: 'off', placeholder: 'its value, written to .env',
        value: state.buildValues[item.name] || '',
        oninput: ev => { state.buildValues[list[i]] = ev.target.value; updateDraftControls(); } }),
    sourceLine(item.source), writeError(item.key));
}

// A file input for a listed path, read when the file is chosen (`pathOf()`); the answer stays on the row, red only
// for a refusal. Answers {node, input, busy()}.
function uploadControl(pathOf) {
  const noted = state.uploadNotes[pathOf()];
  const note = el('span', { class: noted?.refused ? 'wizard-answer wizard-refused' : 'wizard-answer' }, noted?.text);
  const say = (text, refused = false) => {
    note.textContent = text;
    note.className = refused ? 'wizard-answer wizard-refused' : 'wizard-answer';
  };
  let busy = false;
  const input = el('input', { type: 'file', disabled: !pathOf() });
  input.onchange = async () => {
    const file = input.files[0];
    if (!file || busy) return;
    busy = true;
    input.disabled = true;
    say('Uploading…');
    try {
      if (state.step === 'draft' && !(await flushSave())) {
        return say('Not uploaded: the edits could not be saved first.', true);
      }
      const path = pathOf();
      const r = await uploadSetupFile(path, file);
      if (r.status === 200) {
        state.uploadNotes[path] = { text: `Uploaded ${file.name}.` };
        state.setup = r.body.setup;
        return render();
      }
      state.uploadNotes[path] = { text: refusal(r), refused: true };
      say(refusal(r), true);
      input.value = '';
    } finally {
      busy = false;
      input.disabled = !pathOf();
    }
  };
  return { node: el('div', { class: 'wizard-item-line' }, input, note), input, busy: () => busy };
}

async function tryAgain() {
  const r = await retrySetup();
  if (r.status !== 202) return refusal(r);
  setSetup(r.body.setup);
  render();
}

async function draftAgain() {
  if (!window.confirm(REDRAFT_ASK)) return '';
  if (!(await flushSave())) return 'The edits could not be saved: see the line at the top.';
  const r = await redraftSetup();
  if (r.status !== 202) return refusal(r);
  state.fields = null;
  state.topLine = '';
  setSetup(r.body.setup);
  render();
}

async function discard() {
  if (!window.confirm(DISCARD_ASK)) return '';
  await flushSave();
  const r = await discardSetup();
  if (r.status !== 200) return refusal(r);
  resetForm();
  render();
}

async function writeConfig() {
  const write = els.body.querySelector('#wizard-write');
  write.dataset.busy = '1';
  try {
    if (!(await flushSave())) return 'The edits could not be saved: see the line at the top.';
    const values = Object.fromEntries(M.buildValuesNeeded(localView())
      .filter(name => state.buildValues[name]).map(name => [name, state.buildValues[name]]));
    const r = await writeSetup(values);
    if (r.status === 200) {
      state.buildValues = {};
      state.writeErrors = {};
      state.topLine = '';
      state.uploadNotes = {};        // Done lists what the write's view says is missing, and its own uploads
      state.served = null;
      setSetup(r.body.setup);
      state.step = 'done';
      render();
      window.dispatchEvent(new CustomEvent('cleave:projects-changed'));
      return '';
    }
    state.topLine = refusal(r);
    state.writeErrors = r.body?.fields || {};
    render();
    return '';
  } finally {
    delete write.dataset.busy;
  }
}

// --- Done ---

function renderDone(body) {
  const s = state.setup;
  const list = items => el('ul', { class: 'wizard-list' }, items.map(x => el('li', {}, el('code', {}, x))));
  // From the write's view; a file uploaded on this screen stays listed with its answer.
  const missing = (s.files || []).filter(f => !f.present || state.uploadNotes[f.path]);
  put(body, el('h3', { class: 'check-pass' }, `Written — ${scopeOf(s)}`),
    el('div', { class: 'wizard-label' }, 'Files written'), list(s.files_written || []),
    el('div', { class: 'wizard-label' }, 'Variables added to .env'),
    (s.env_added || []).length ? list(s.env_added) : line('hint', 'None.'),
    el('div', { class: 'wizard-label' }, 'The checkout'), el('div', {}, el('code', {}, s.checkout)));
  if (missing.length && !state.closed) {
    put(body, el('div', { class: 'wizard-label' }, 'Files a build needs, not in the checkout yet'),
      ...missing.map(f => el('div', { class: 'wizard-item' }, el('code', {}, f.path),
        f.why ? el('small', { class: 'hint' }, ` ${f.why}`) : null, uploadControl(() => f.path).node)));
  }
  put(body, el('div', { class: 'wizard-label' }, 'Left on the host'),
    el('ul', { class: 'wizard-list' }, (s.left_on_host || []).map(x => el('li', {}, x))));
  const served = el('div', { id: 'wizard-served' }, servedNodes());
  const restart = el('div', { class: 'wizard-restart' });
  mountRestart(restart, async (started, out) => {
    out.replaceChildren();
    await showServed(started, s);
  });
  put(body, served, restart);
  if (state.served === null) lookServed(s);
  if (state.doneLine) put(body, line('check-gate-msg', state.doneLine));
}

function servedNodes() {
  if (!state.served) return [];
  return [line(state.served.served ? 'check-pass' : 'check-fail', state.served.text),
    state.served.refusal ? line('check-fail', state.served.refusal) : null];
}

// Done asks the daemon once whether it serves the repo already (it may have been restarted by hand).
async function lookServed(setup) {
  state.served = false;          // asked; nothing to show yet
  const r = await loadDaemonStarted();
  if (r.status === 200 && r.body.served?.[scopeOf(setup)]) await showServed(r.body, setup);
}

// The served line; a written setup is done (close) only when the daemon serves its repo.
// close takes no scope: it is sent only while the modal still shows Done of this same written setup, never late, after
// the operator closed it and another setup may have started.
function stillOpenOn(setup) {
  const now = state.setup;
  return !els.modal.classList.contains('hidden') && state.step === 'done' && now?.state === 'written'
    && now.project_id === setup.project_id && now.repo_id === setup.repo_id;
}

async function showServed(started, setup) {
  const scope = scopeOf(setup);
  state.served = { text: M.servedLine(started, scope), served: M.isServed(started, scope) };
  if (state.served.served && !state.closed && stillOpenOn(setup)) {
    const r = await closeSetup();
    if (r.status === 200) state.closed = true;
    else state.served.refusal = refusal(r);
  }
  const box = els.body.querySelector('#wizard-served');
  if (box && state.step === 'done') {
    box.replaceChildren();
    put(box, servedNodes());
  }
}

async function closeDone() {
  if (!state.closed) {
    const r = await closeSetup();
    if (r.status !== 200 && r.body?.error !== 'no_setup') {
      state.doneLine = refusal(r);
      return render();
    }
  }
  resetForm();
  els.modal.classList.add('hidden');
}

// --- the restart: on the Done screen and in Settings ---

// A Restart daemon button with its line under it. After a 202 the page asks GET /api/daemon/started every 3 s
// (a failed request is "not back yet") until a later start time answers, then hands it to `onBack(started, out)`.
export function mountRestart(container, onBack) {
  const button = el('button', { class: 'btn-primary', type: 'button' }, 'Restart daemon');
  const out = el('div', { class: 'wizard-restart-out' });
  button.onclick = () => pressing(button, async () => {
    out.replaceChildren();
    const before = await loadDaemonStarted();
    if (before.status !== 200) return out.replaceChildren(line('check-fail', refusal(before)));
    const r = await restartDaemon();
    if (r.status !== 202) {
      if (r.body?.error === 'live') {
        return out.replaceChildren(line('check-fail', 'Not restarted: still live:'),
          el('ul', { class: 'wizard-list' }, (r.body.live || []).map(x => el('li', {}, x))));
      }
      return out.replaceChildren(line('check-fail', refusal(r)));
    }
    out.replaceChildren(line('wizard-progress', 'Restarting: waiting for the daemon to answer again…'));
    const startedAt = before.body.started_at;
    const t0 = Date.now();
    for (;;) {
      await new Promise(resolve => setTimeout(resolve, POLL_MS));
      const s = await loadDaemonStarted();
      const outcome = M.restartOutcome(startedAt, s.status === 200 ? s.body : null, Date.now() - t0);
      if (outcome === 'back') return onBack(s.body, out);
      if (outcome === 'timeout') return out.replaceChildren(line('check-fail', TIMEOUT_LINE));
    }
  });
  put(container, button, out);
}
