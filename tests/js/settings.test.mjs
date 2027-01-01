// The global Settings view (dashboard/static/js/settings.js): it clears #content only while the location names it. Its
// module loads after the click, so the operator may have opened a repo's Settings by then.
// Run: node --test 'tests/js/*.test.mjs'
import { test } from 'node:test';
import assert from 'node:assert/strict';

const content = { innerHTML: '' };
globalThis.document = { getElementById: () => content };
globalThis.location = { hash: '' };
globalThis.fetch = () => new Promise(() => {});   // no answer comes

const { renderSettings } = await import('../../dashboard/static/js/settings.js');

test('a form opened meanwhile is not cleared', () => {
  location.hash = '#/config/example-project/example-repo';
  content.innerHTML = 'the form';
  renderSettings();
  assert.equal(content.innerHTML, 'the form');
});

test('its own view shows that it is loading', () => {
  location.hash = '#/settings';
  renderSettings();
  assert.match(content.innerHTML, /Loading/);
});
