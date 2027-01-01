// settings.js — Settings view (model picker, Telegram language, quiet hours, commit attribution, daemon restart)

import { esc } from './helpers.js';
import { mountRestart } from './project-wizard.js';
import { routeOf } from './routes.js';

let baseline = null;
let renders = 0;   // a newer render makes an older one's answer stale

export async function renderSettings() {
  // An answer that comes after the operator left Settings (or opened it again) draws nothing, and neither does this
  // module when it loads after that: a repo's form may be shown by now.
  const seq = ++renders;
  const here = () => seq === renders && routeOf(location.hash).view === 'settings';
  if (!here()) return;
  const content = document.getElementById('content');
  content.innerHTML = '<div class="state-msg">Loading…</div>';

  try {
    const r = await fetch('/api/settings/model');
    if (!r.ok) throw new Error(`GET failed: ${r.status}`);
    const { model, options } = await r.json();
    if (!here()) return;
    baseline = model;

    const opts = options.map(m =>
      `<option value="${esc(m)}"${m === model ? ' selected' : ''}>${esc(m)}</option>`
    ).join('');

    content.innerHTML = `
      <section class="settings-view">
        <h2 class="settings-section-title">Claude Model</h2>
        <p class="settings-help">Used by the agent dispatcher. Changes apply to the next agent dispatch — running tickets keep their starting model for the current step.</p>
        <div class="settings-row">
          <label class="settings-label" for="settings-model">Model</label>
          <select id="settings-model" class="settings-spinner">${opts}</select>
          <button id="settings-save" class="btn-primary" disabled>Save</button>
          <span id="settings-status" class="settings-pill pill-idle"></span>
        </div>
        <div id="settings-language" class="settings-language"></div>
        <div id="settings-quiet" class="settings-quiet"></div>
        <div id="settings-attribution" class="settings-attribution"></div>
        <div id="settings-daemon" class="settings-daemon"></div>
      </section>
    `;
    renderLanguage(document.getElementById('settings-language'));
    renderQuietHours(document.getElementById('settings-quiet'));
    renderAttribution(document.getElementById('settings-attribution'));
    renderDaemon(document.getElementById('settings-daemon'));

    const select = document.getElementById('settings-model');
    const save = document.getElementById('settings-save');
    const pill = document.getElementById('settings-status');

    select.addEventListener('change', () => {
      save.disabled = select.value === baseline;
      setPill(pill, '', 'pill-idle');
    });

    save.addEventListener('click', async () => {
      save.disabled = true;
      setPill(pill, 'Saving…', 'pill-saving');
      try {
        const resp = await fetch('/api/settings/model', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ model: select.value }),
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.error || `HTTP ${resp.status}`);
        }
        const { model: saved } = await resp.json();
        baseline = saved;
        setPill(pill, 'Saved ✓', 'pill-saved');
        setTimeout(() => setPill(pill, '', 'pill-idle'), 1500);
      } catch (e) {
        setPill(pill, `Error: ${e.message}`, 'pill-error');
        save.disabled = select.value === baseline;
      }
    });
  } catch (e) {
    if (here()) content.innerHTML = `<div class="state-msg" style="color:#f85149;">Error: ${esc(String(e))}</div>`;
  }
}

const LANGUAGE_NAMES = { en: 'English', uk: 'Українська' };

// The language the bot writes in Telegram: global.yaml's (messages tied to no project) and each project's.
// A save writes telegram.language into that YAML file and applies at once.
async function renderLanguage(el) {
  try {
    const r = await fetch('/api/settings/telegram-language');
    if (!r.ok) throw new Error(`GET failed: ${r.status}`);
    const { options, global, projects } = await r.json();
    const rows = [{ id: null, label: 'Global (no project)', value: global },
      ...projects.map(p => ({ id: p.id, label: `${p.name} (${p.id})`, value: p.effective, inherits: !p.language }))];
    el.innerHTML = `
      <h2 class="settings-section-title">Telegram language</h2>
      <p class="settings-help">The language the bot writes in Telegram for each project, including what models wrote (translated when it is sent). GitHub and the dashboard stay in English; reply commands stay as they are. A project without its own setting follows the global one. Saved into the project's <code>project.yaml</code> (<code>global.yaml</code> for the global one); applies to the next message.</p>
      ${rows.map((row, i) => `
        <div class="settings-row">
          <label class="settings-label settings-label-wide" for="tg-lang-${i}">${esc(row.label)}${row.inherits
            ? ' <small class="settings-help">(follows global)</small>' : ''}</label>
          <select id="tg-lang-${i}" class="settings-spinner">${options.map(o =>
            `<option value="${esc(o)}"${o === row.value ? ' selected' : ''}>${esc(LANGUAGE_NAMES[o] || o)}</option>`).join('')}</select>
          <button id="tg-lang-save-${i}" class="btn-primary" disabled>Save</button>
          <span id="tg-lang-status-${i}" class="settings-pill pill-idle"></span>
        </div>`).join('')}
    `;
    rows.forEach((row, i) => {
      const select = document.getElementById(`tg-lang-${i}`);
      const save = document.getElementById(`tg-lang-save-${i}`);
      const pill = document.getElementById(`tg-lang-status-${i}`);
      let baseline = row.value;
      select.addEventListener('change', () => {
        save.disabled = select.value === baseline;
        setPill(pill, '', 'pill-idle');
      });
      save.addEventListener('click', async () => {
        save.disabled = true;
        setPill(pill, 'Saving…', 'pill-saving');
        try {
          const resp = await fetch('/api/settings/telegram-language', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ project_id: row.id, language: select.value }),
          });
          if (!resp.ok) {
            const err = await resp.json().catch(() => ({}));
            throw new Error(err.error || `HTTP ${resp.status}`);
          }
          baseline = (await resp.json()).language;
          setPill(pill, 'Saved ✓', 'pill-saved');
          setTimeout(() => setPill(pill, '', 'pill-idle'), 1500);
          // Projects without their own setting follow the global one: show what they use now.
          if (row.id === null) renderLanguage(el);
        } catch (e) {
          setPill(pill, `Error: ${e.message}`, 'pill-error');
          save.disabled = select.value === baseline;
        }
      });
    });
  } catch (e) {
    el.innerHTML = `<div class="state-msg" style="color:#f85149;">Telegram language: ${esc(String(e))}</div>`;
  }
}

// The nightly window in which the bot's messages arrive silent. A save stores it and applies to the next message.
async function renderQuietHours(el) {
  try {
    const r = await fetch('/api/settings/quiet-hours');
    if (!r.ok) throw new Error(`GET failed: ${r.status}`);
    let baseline = await r.json();
    el.innerHTML = `
      <h2 class="settings-section-title">Quiet hours</h2>
      <p class="settings-help">Inside this window the bot's messages arrive without sound or vibration (Telegram's silent messages); nothing is held back. Host local time; a window that starts later than it ends runs past midnight. Applies to the next message.</p>
      <div class="settings-row">
        <label class="settings-label"><input type="checkbox" id="quiet-on"${baseline.enabled ? ' checked' : ''}> On</label>
        <label class="settings-label" for="quiet-start">From</label>
        <input type="time" id="quiet-start" class="settings-spinner settings-time" value="${esc(baseline.start)}" required>
        <label class="settings-label" for="quiet-end">To</label>
        <input type="time" id="quiet-end" class="settings-spinner settings-time" value="${esc(baseline.end)}" required>
        <button id="quiet-save" class="btn-primary" disabled>Save</button>
        <span id="quiet-status" class="settings-pill pill-idle"></span>
      </div>
    `;
    const on = document.getElementById('quiet-on');
    const start = document.getElementById('quiet-start');
    const end = document.getElementById('quiet-end');
    const save = document.getElementById('quiet-save');
    const pill = document.getElementById('quiet-status');
    const current = () => ({ enabled: on.checked, start: start.value, end: end.value });
    const changed = () => JSON.stringify(current()) !== JSON.stringify(baseline);
    [on, start, end].forEach(input => input.addEventListener('input', () => {
      save.disabled = !changed();
      setPill(pill, '', 'pill-idle');
    }));
    save.addEventListener('click', async () => {
      save.disabled = true;
      setPill(pill, 'Saving…', 'pill-saving');
      try {
        const resp = await fetch('/api/settings/quiet-hours', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(current()),
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.error || `HTTP ${resp.status}`);
        }
        baseline = await resp.json();
        setPill(pill, 'Saved ✓', 'pill-saved');
        setTimeout(() => setPill(pill, '', 'pill-idle'), 1500);
      } catch (e) {
        setPill(pill, `Error: ${e.message}`, 'pill-error');
        save.disabled = !changed();
      }
    });
  } catch (e) {
    el.innerHTML = `<div class="state-msg" style="color:#f85149;">Quiet hours: ${esc(String(e))}</div>`;
  }
}

// The daemon-wide default of git.cleave_attribution, in global.yaml. Repos take it when the config loads: a save
// applies once the daemon restarts.
async function renderAttribution(el) {
  try {
    const r = await fetch('/api/settings/commit-attribution');
    if (!r.ok) throw new Error(`GET failed: ${r.status}`);
    let baseline = (await r.json()).enabled;
    el.innerHTML = `
      <h2 class="settings-section-title">Commit attribution</h2>
      <p class="settings-help">Unchecked, the commits Cleave makes carry the host's own git identity (its <code>user.name</code> and <code>user.email</code>) and no Co-Authored-By line. Saved as <code>git.cleave_attribution</code> in <code>global.yaml</code>, the default of every repo; an organization's <code>project.yaml</code> or a repo's YAML that sets it keeps its own. Applies once the daemon restarts (Daemon, below).</p>
      <div class="settings-row">
        <label class="settings-label"><input type="checkbox" id="attribution-on"${baseline ? ' checked' : ''}> Cleave signs its commits (author Cleave Bot and the Co-Authored-By line)</label>
        <button id="attribution-save" class="btn-primary" disabled>Save</button>
        <span id="attribution-status" class="settings-pill pill-idle"></span>
      </div>
    `;
    const on = el.querySelector('#attribution-on');
    const save = el.querySelector('#attribution-save');
    const pill = el.querySelector('#attribution-status');
    on.addEventListener('change', () => {
      save.disabled = on.checked === baseline;
      setPill(pill, '', 'pill-idle');
    });
    save.addEventListener('click', async () => {
      save.disabled = true;
      setPill(pill, 'Saving…', 'pill-saving');
      try {
        const resp = await fetch('/api/settings/commit-attribution', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled: on.checked }),
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          throw new Error(err.error || `HTTP ${resp.status}`);
        }
        baseline = (await resp.json()).enabled;
        save.disabled = on.checked === baseline;  // the box may have been changed while the save was on its way
        setPill(pill, 'Saved ✓ — restart the daemon to apply', 'pill-saved');
      } catch (e) {
        setPill(pill, `Error: ${e.message}`, 'pill-error');
        save.disabled = on.checked === baseline;
      }
    });
  } catch (e) {
    el.innerHTML = `<div class="state-msg" style="color:#f85149;">Commit attribution: ${esc(String(e))}</div>`;
  }
}

// Restart daemon: the same call, refusals and waiting lines as the wizard's Done screen.
function renderDaemon(el) {
  el.innerHTML = `
    <h2 class="settings-section-title">Daemon</h2>
    <p class="settings-help">Starts the daemon again, so that a repo set up since its start is served. Refused while anything is live, while the config would not load, or when nothing would start the daemon again.</p>
  `;
  const row = document.createElement('div');
  row.className = 'settings-restart';
  el.append(row);
  mountRestart(row, (started, out) => {
    out.textContent = 'The daemon is back.';
  });
}

function setPill(el, text, cls) {
  el.textContent = text;
  el.className = `settings-pill ${cls}`;
}
