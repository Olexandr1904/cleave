// What the preview dialog of a repo's Settings draws (dashboard/static/js/repo-settings.js).
// Run: node --test 'tests/js/*.test.mjs'
import { test } from 'node:test';
import assert from 'node:assert/strict';

globalThis.window = { addEventListener() {} };
globalThis.document = { addEventListener() {} };

const { diffHtml, privilegedHtml } = await import('../../dashboard/static/js/repo-settings.js');

const SAID = 'The hidden part changes.';
const page = { rows: [{ spec: { path: 'testing.run_command', type: 'str' } }] };
const change = { path: 'testing.run_command', old: './x --token «hidden»', new: './x --token «hidden»' };

test('a change in the hidden part is told in the confirmation list, and no other is', () => {
  assert.ok(privilegedHtml(page, [{ ...change, hidden_change: true }]).includes(SAID));
  assert.ok(!privilegedHtml(page, [change]).includes(SAID));
});

test('the same line in the diff is drawn as a note', () => {
  assert.ok(diffHtml(`testing.run_command: ${SAID}\n`).includes(`<span class="rs-d-note">testing.run_command: ${SAID}</span>`));
});
