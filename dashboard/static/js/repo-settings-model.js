// repo-settings-model.js — what the Settings tab shows and sends, as pure functions of the GET payload
// (dashboard/repo_settings.py RepoSettings.read): the sections with their rows, the editor text of a value, what an
// edited text parses to, and the change set a save sends. No DOM and no fetch, so Node can test them
// (tests/js/repo-settings-model.test.mjs).

export const SECTION_ORDER = ['repo', 'reviewer', 'skill_flow', 'vcs', 'ci', 'git', 'checks', 'helpers', 'parallelism',
  'defaults', 'architecture', 'general', 'unused', 'other'];

const TITLES = { repo: 'Repo', reviewer: 'Reviewer', skill_flow: 'Skill flow', vcs: 'VCS', ci: 'CI', git: 'Git',
  checks: 'Checks', helpers: 'Helpers', parallelism: 'Parallelism', defaults: 'Defaults',
  architecture: 'Architecture', general: 'General', unused: 'Unused here', other: 'Other keys' };

const GROUP = { linting: 'checks', testing: 'checks', build: 'checks' };

// Whether a value is what the server sends in place of a literal secret: {masked: true}.
export const isMasked = value => value !== null && typeof value === 'object' && value.masked === true;

// An unknown key as a yaml row, so it is shown and removed like any other. `by_hand`: a key no dotted path names (one
// written with a dot, or not text), shown only, to be edited in the file by hand.
const unknownSpec = (path, byHand) => ({ path, section: 'other', type: 'yaml', default: null, choices: [],
  forge_defaults: {}, secret: false, env_ref: false, privileged: false, file_ref: false, obsolete: false,
  ignored: false, unused: false, by_hand: Boolean(byHand), label: path, help: '' });

// The sections in SECTION_ORDER, empty ones left out, each with its rows: {spec, set, value, inherited}. `value` is
// what the file holds (set rows); `inherited` is the running value of a row the file leaves out, when the server sent
// one. Unused specs go to `unused`; unknown keys, obsolete specs and ignored specs go to `other`, the last two only
// when the file holds them.
export function sectionsOf(payload) {
  const values = payload.values || {};
  const effective = payload.effective || {};
  const byId = new Map(SECTION_ORDER.map(id => [id, []]));
  for (const spec of payload.fields || []) {
    const set = Object.hasOwn(values, spec.path);
    let id;
    if (spec.ignored || spec.obsolete) {
      if (!set) continue;
      id = 'other';
    } else if (spec.unused) id = 'unused';
    else {
      id = GROUP[spec.section] || spec.section;
      if (!byId.has(id)) id = 'other';
    }
    byId.get(id).push({ spec, set, value: set ? values[spec.path] : undefined, inherited: set ? undefined : effective[spec.path] });
  }
  for (const { path, text, by_hand: byHand } of payload.unknown || []) {
    byId.get('other').push({ spec: unknownSpec(path, byHand), set: true, value: text, inherited: undefined });
  }
  return SECTION_ORDER.filter(id => byId.get(id).length)
    .map(id => ({ id, title: TITLES[id], rows: byId.get(id) }));
}

// The text a row's editor starts with. A masked secret and a value that is not set start empty.
export function editText(spec, value) {
  if (value === undefined || value === null || isMasked(value)) return '';
  if ((spec.type === 'lines' || spec.type === 'argv') && Array.isArray(value)) return value.join('\n');
  return String(value);
}

// A command's operands, one a line, each kept as typed, an empty or a blank one too. A newline typed after the last
// one adds none, unless the file's command (`loaded`) ends with an empty operand, whose line that is.
function argvOf(text, loaded) {
  const was = Array.isArray(loaded) ? loaded : [];
  if (was.length && text === editText({ type: 'argv' }, was)) return { ok: true, value: was };
  if (was.some(arg => /[\r\n]/.test(arg))) {
    return { ok: false, error: 'An operand of this command runs over lines: edit it in the file by hand.' };
  }
  const operands = was.at(-1) === '' ? text : text.replace(/\n+$/, '');
  return { ok: true, value: operands === '' ? [] : operands.split('\n') };
}

// What an editor's text means: {ok: true, value}, where an undefined value is "not set", or {ok: false, error}.
// `loaded` is the value the file holds, which an argv's text is read against.
export function parseEdit(spec, text, loaded) {
  switch (spec.type) {
    case 'lines':
      return { ok: true, value: text.split('\n').map(line => line.trim()).filter(Boolean) };
    case 'argv':
      return argvOf(text, loaded);
    case 'yaml':
      return { ok: true, value: text };
    case 'int':
      if (text === '') return { ok: true, value: undefined };
      return /^-?\d+$/.test(text) ? { ok: true, value: Number(text) } : { ok: false, error: 'Enter a whole number.' };
    case 'bool':
      if (text === '') return { ok: true, value: undefined };
      if (text === 'true' || text === 'false') return { ok: true, value: text === 'true' };
      return { ok: false, error: 'Choose true, false or not set.' };
    default: // str, enum
      return { ok: true, value: text === '' ? undefined : text };
  }
}

// The save's changes and the edits that cannot be saved: {changes, errors}. `changes` has one per row whose edit
// differs from what the file holds; `errors` maps path -> parseEdit's error for every edit that does not parse (the
// page blocks Preview and Save while it is not empty). `edits` maps path -> editor
// text; a row without an edit is untouched. An empty edit on a set row unsets it, except a masked secret, whose empty
// editor means "no change". A row holding a wrong-shaped value (sent as YAML text) is
// unchanged while its editor still shows that text.
export function changeSet(rows, edits) {
  const changes = [];
  const errors = new Map();
  for (const { spec, set, value } of rows) {
    // A key edited by hand has no editor: an edit at its path is the catalogue row's of the same path.
    if (spec.by_hand || !edits.has(spec.path)) continue;
    const text = edits.get(spec.path);
    const masked = set && isMasked(value);
    if (set && spec.type === 'argv' && value?.length && text === editText(spec, value)) continue;   // [''] reads as ''
    if (text === '') {
      if (set && !masked) changes.push({ path: spec.path, op: 'unset' });
      continue;
    }
    if (set && !masked && text === editText(spec, value)) continue;
    const parsed = parseEdit(spec, text, set ? value : undefined);
    if (!parsed.ok) {
      errors.set(spec.path, parsed.error);
      continue;
    }
    if (parsed.value === undefined) {
      if (set && !masked) changes.push({ path: spec.path, op: 'unset' });
    } else if (masked || !set || JSON.stringify(parsed.value) !== JSON.stringify(value)) {
      changes.push({ path: spec.path, op: 'set', value: parsed.value });
    }
  }
  return { changes, errors };
}

// What the form's request body `now` holds that the saved body `sent` did not write (both {changes, files}): the
// paths whose change differs, is new or was taken back, and the companion keys whose text differs.
export function unsavedSince(sent, now) {
  const key = c => JSON.stringify([c.path, c.op, c.value]);
  const inSent = new Set(sent.changes.map(key));
  const inNow = new Set(now.changes.map(key));
  const paths = [...sent.changes.filter(c => !inNow.has(key(c))), ...now.changes.filter(c => !inSent.has(key(c)))]
    .map(c => c.path);
  const files = [...new Set([...Object.keys(sent.files), ...Object.keys(now.files)])]
    .filter(k => sent.files[k] !== now.files[k]);
  return { paths: [...new Set(paths)], files };
}

// An argv as one shell command line, POSIX single-quoted where an argument needs it (shown read-only).
export const shellJoin = argv => (!Array.isArray(argv) ? String(argv ?? '') : argv.map(arg => (/^[A-Za-z0-9_\/:=.,@%+-]+$/.test(arg) ? arg
  : `'${arg.replaceAll("'", `'"'"'`)}'`)).join(' '));
