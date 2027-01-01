// The Settings tab's client model (dashboard/static/js/repo-settings-model.js).
// Run: node --test 'tests/js/*.test.mjs'
import test from 'node:test';
import assert from 'node:assert/strict';
import { sectionsOf, parseEdit, changeSet, editText, isMasked, shellJoin, unsavedSince, SECTION_ORDER } from
  '../../dashboard/static/js/repo-settings-model.js';

const spec = (path, type, extra = {}) => ({ path, type, section: path.split('.')[0], default: null, choices: [],
  secret: false, env_ref: false, privileged: false, file_ref: false, obsolete: false, ignored: false, unused: false,
  label: path, help: '', forge_defaults: {}, ...extra });

test('rows split set from inherited, unused and unknown go last', () => {
  const p = { fields: [spec('reviewer.enabled', 'bool'), spec('reviewer.quiet_minutes', 'int'),
                       spec('git.depth', 'int', { unused: true })],
              values: { 'reviewer.enabled': true }, effective: { 'reviewer.quiet_minutes': 30, 'git.depth': 0 },
              unknown: [{ path: 'jira', text: 'jira: {}' }] };
  const s = sectionsOf(p);
  const reviewer = s.find(x => x.id === 'reviewer');
  assert.deepEqual(reviewer.rows.map(r => [r.spec.path, r.set]), [['reviewer.enabled', true], ['reviewer.quiet_minutes', false]]);
  assert.deepEqual(s.slice(-2).map(x => x.id), ['unused', 'other']);
  assert.equal(reviewer.rows[1].inherited, 30);
  assert.equal(reviewer.rows[0].value, true);
});

test('section order, checks group, ignored and obsolete', () => {
  const p = { fields: [spec('linting.run_command', 'argv'), spec('build.check_command', 'argv'),
                       spec('testing.run_command', 'argv'),
                       spec('tracker.provider', 'str', { ignored: true }),
                       spec('telegram.language', 'str', { ignored: true }),
                       spec('ticket_flow', 'yaml', { obsolete: true, section: 'other' }),
                       spec('repo.name', 'str')],
              values: { 'telegram.language': 'en' }, effective: {}, unknown: [] };
  const s = sectionsOf(p);
  assert.deepEqual(s.map(x => x.id), ['repo', 'checks', 'other']);
  assert.deepEqual(s[1].rows.map(r => r.spec.path), ['linting.run_command', 'build.check_command', 'testing.run_command']);
  assert.deepEqual(s[2].rows.map(r => r.spec.path), ['telegram.language']);
  assert.ok(SECTION_ORDER.indexOf('checks') < SECTION_ORDER.indexOf('helpers'));
});

test('unknown keys become yaml rows in other; masked secrets show as set', () => {
  const p = { fields: [spec('vcs.github.token', 'str', { secret: true })],
              values: { 'vcs.github.token': { masked: true } }, effective: {},
              unknown: [{ path: 'jira', text: 'jira: {}' }] };
  const s = sectionsOf(p);
  const token = s.find(x => x.id === 'vcs').rows[0];
  assert.equal(token.set, true);
  assert.equal(editText(token.spec, token.value), '');
  const other = s.find(x => x.id === 'other').rows[0];
  assert.deepEqual([other.spec.path, other.spec.type, other.set, other.value], ['jira', 'yaml', true, 'jira: {}']);
});

test('parseEdit', () => {
  assert.deepEqual(parseEdit(spec('a', 'int'), '45'), { ok: true, value: 45 });
  assert.equal(parseEdit(spec('a', 'int'), '4.5').ok, false);
  assert.deepEqual(parseEdit(spec('a', 'lines'), ' Bug \n\nDefect\n'), { ok: true, value: ['Bug', 'Defect'] });
  assert.deepEqual(parseEdit(spec('a', 'argv'), 'python3\n{pr}\n'), { ok: true, value: ['python3', '{pr}'] });
  assert.deepEqual(parseEdit(spec('a', 'bool'), ''), { ok: true, value: undefined });
  assert.deepEqual(parseEdit(spec('a', 'bool'), 'false'), { ok: true, value: false });
  assert.deepEqual(parseEdit(spec('a', 'yaml'), 'a: 1\n'), { ok: true, value: 'a: 1\n' });
});

test('changeSet: unchanged is no change, emptied is unset', () => {
  const rows = [{ spec: spec('a', 'int'), set: true, value: 30 }, { spec: spec('b', 'str'), set: true, value: 'x' }];
  assert.deepEqual(changeSet(rows, new Map([['a', '30'], ['b', '']])).changes, [{ path: 'b', op: 'unset' }]);
  assert.deepEqual(changeSet(rows, new Map([['a', '45']])).changes, [{ path: 'a', op: 'set', value: 45 }]);
});

test('changeSet: unset rows, bool not set, invalid edits', () => {
  const rows = [{ spec: spec('a', 'bool'), set: false }, { spec: spec('b', 'bool'), set: true, value: true },
                { spec: spec('c', 'int'), set: false }, { spec: spec('d', 'lines'), set: true, value: ['x', 'y'] }];
  assert.deepEqual(changeSet(rows, new Map([['a', ''], ['b', ''], ['c', 'nope'], ['d', 'x\ny\n']])).changes,
    [{ path: 'b', op: 'unset' }]);
  assert.deepEqual(changeSet(rows, new Map([['a', 'false'], ['c', '3']])).changes,
    [{ path: 'a', op: 'set', value: false }, { path: 'c', op: 'set', value: 3 }]);
});

test('changeSet: a masked secret changes only when something is typed', () => {
  const rows = [{ spec: spec('vcs.github.token', 'str', { secret: true }), set: true, value: { masked: true } }];
  assert.deepEqual(changeSet(rows, new Map([['vcs.github.token', '']])).changes, []);
  assert.deepEqual(changeSet(rows, new Map()).changes, []);
  assert.deepEqual(changeSet(rows, new Map([['vcs.github.token', '${GITHUB_TOKEN}']])).changes,
    [{ path: 'vcs.github.token', op: 'set', value: '${GITHUB_TOKEN}' }]);
});

test('shellJoin quotes what needs it', () => {
  assert.equal(shellJoin(['python3', 'a b.py', "it's"]), `python3 'a b.py' 'it'"'"'s'`);
  assert.equal(shellJoin(['x', '']), "x ''");
});

test('editText', () => {
  assert.equal(editText(spec('a', 'argv'), ['x', 'y']), 'x\ny');
  assert.equal(editText(spec('a', 'bool'), undefined), '');
  assert.equal(editText(spec('a', 'bool'), false), 'false');
  assert.equal(editText(spec('a', 'int'), 7), '7');
  assert.equal(editText(spec('a', 'str'), undefined), '');
  assert.equal(editText(spec('a', 'yaml'), 'a: 1'), 'a: 1');
});

test('changeSet: an edit that does not parse is an error, the valid one still saves', () => {
  const rows = [{ spec: spec('a', 'int'), set: true, value: 30 }, { spec: spec('b', 'int'), set: false }];
  const { changes, errors } = changeSet(rows, new Map([['a', '4.5'], ['b', '7']]));
  assert.deepEqual(changes, [{ path: 'b', op: 'set', value: 7 }]);
  assert.deepEqual([...errors.keys()], ['a']);
  assert.equal(typeof errors.get('a'), 'string');
});

test('a wrong-shaped lines/argv value arrives as text and does not break', () => {
  for (const type of ['lines', 'argv']) {
    const s = spec('a', type);
    assert.equal(editText(s, '- {x: 1}'), '- {x: 1}');
    const rows = [{ spec: s, set: true, value: '- {x: 1}' }];
    assert.deepEqual(changeSet(rows, new Map([['a', '- {x: 1}']])), { changes: [], errors: new Map() });
    assert.deepEqual(changeSet(rows, new Map([['a', 'x\ny']])).changes, [{ path: 'a', op: 'set', value: ['x', 'y'] }]);
  }
  assert.equal(shellJoin('- {x: 1}'), '- {x: 1}');
});

test('unsavedSince: what the form holds that the save did not write', () => {
  const sent = { changes: [{ path: 'a', op: 'set', value: 1 }, { path: 'b', op: 'unset' }], files: { review: 'x' } };
  assert.deepEqual(unsavedSince(sent, { changes: [...sent.changes], files: { review: 'x' } }), { paths: [], files: [] });
  // an edit made after the preview, a value changed since, a change taken back, a file edited, a file created
  const now = { changes: [{ path: 'a', op: 'set', value: 2 }, { path: 'c', op: 'set', value: 'y' }],
    files: { review: 'x2', environment: 'e' } };
  assert.deepEqual(unsavedSince(sent, now), { paths: ['a', 'b', 'c'], files: ['review', 'environment'] });
  assert.deepEqual(unsavedSince({ changes: [], files: { address: 'z' } }, { changes: [], files: {} }),
    { paths: [], files: ['address'] });
});

test('a key edited by hand is a row of other, apart from the catalogue key of the same name', () => {
  const p = { fields: [spec('reviewer.enabled', 'bool')], values: {}, effective: { 'reviewer.enabled': false },
              unknown: [{ path: 'reviewer.enabled', text: 'reviewer.enabled: true\n', by_hand: true },
                        { path: 'jira', text: 'jira: {}' }] };
  const s = sectionsOf(p);
  assert.deepEqual(s.find(x => x.id === 'reviewer').rows.map(r => [r.spec.path, r.set]),
    [['reviewer.enabled', false]]);
  const other = s.find(x => x.id === 'other').rows;
  assert.deepEqual(other.map(r => [r.spec.path, r.spec.by_hand, r.set, r.value]),
    [['reviewer.enabled', true, true, 'reviewer.enabled: true\n'], ['jira', false, true, 'jira: {}']]);
});

test('changeSet: an edit of a catalogue row is not read for a key edited by hand at the same path', () => {
  const p = { fields: [spec('reviewer.enabled', 'bool')], values: {}, effective: { 'reviewer.enabled': false },
              unknown: [{ path: 'reviewer.enabled', text: 'reviewer.enabled: true\n', by_hand: true }] };
  const rows = sectionsOf(p).flatMap(s => s.rows);
  assert.deepEqual(changeSet(rows, new Map([['reviewer.enabled', 'true']])),
    { changes: [{ path: 'reviewer.enabled', op: 'set', value: true }], errors: new Map() });
  assert.deepEqual(changeSet(rows, new Map([['reviewer.enabled', '']])), { changes: [], errors: new Map() });
});

test('isMasked: only the {masked: true} the server sends is a masked secret', () => {
  assert.equal(isMasked({ masked: true }), true);
  for (const value of [null, undefined, '', 'x', { masked: 'yes' }, {}, ['masked']]) assert.equal(isMasked(value), false);
});

const argvRow = value => [{ spec: spec('poster.review_command', 'argv'), set: true, value }];
const argvChange = (value, text) => changeSet(argvRow(value), new Map([['poster.review_command', text]]));

test('an argv round-trips every operand, the empty and the blank ones too', () => {
  for (const value of [['x', ''], ['', 'x'], ['x', '', 'y'], ['x', '  ', 'y '], ['', ''], [''], ['a\nb', 'c']]) {
    const text = editText(argvRow(value)[0].spec, value);
    assert.deepEqual(parseEdit(argvRow(value)[0].spec, text, value), { ok: true, value });
    assert.deepEqual(argvChange(value, text), { changes: [], errors: new Map() });
  }
});

test('an edit of one operand drops no other', () => {
  assert.deepEqual(argvChange(['x', '', 'y', ' '], 'z\n\ny\n ').changes[0].value, ['z', '', 'y', ' ']);
  assert.deepEqual(argvChange(['x', ''], 'z\n').changes[0].value, ['z', '']);   // the empty last one stays
});

test('a trailing newline typed by accident adds no operand', () => {
  assert.deepEqual(argvChange(['x', 'y'], 'x\ny\n\n').changes, []);
  assert.deepEqual(argvChange(['x', '', 'y'], 'x\n\nz\n').changes[0].value, ['x', '', 'z']);
  assert.deepEqual(parseEdit(spec('a', 'argv'), '\n'), { ok: true, value: [] });
});

test('an operand that runs over lines is edited by hand', () => {
  const { changes, errors } = argvChange(['sh', '-c', 'a\nb'], 'bash\n-c\na\nb');
  assert.deepEqual(changes, []);
  assert.match(errors.get('poster.review_command'), /by hand/);
});

test('a value the server sent masked is no change while it is untouched', () => {
  const value = ['curl', 'PRIVATE-TOKEN: «hidden»'];
  assert.deepEqual(changeSet(argvRow(value), new Map()).changes, []);
  assert.deepEqual(argvChange(value, value.join('\n')).changes, []);
});
