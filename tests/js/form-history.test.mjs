// Keeping a form with unsaved edits when a hash change is declined (dashboard/static/js/form-history.js).
// Run: node --test 'tests/js/*.test.mjs'
import { test } from 'node:test';
import assert from 'node:assert/strict';

const { returnToForm } = await import('../../dashboard/static/js/form-history.js');

// The window's history as far as the form uses it: the entries' states, and the one shown.
function fakeHistory(states, at) {
  return {
    states, at,
    get state() { return this.states[this.at]; },
    replaceState(state) { this.states[this.at] = state; },
    go(delta) { this.at += delta; },
  };
}

test('a declined new entry is numbered after the form, and the form is shown again', () => {
  const history = fakeHistory([{ seq: 0 }, { seq: 1 }, null], 2);   // the form is entry 1; a link added one
  returnToForm(history, 1);
  assert.equal(history.at, 1);
  assert.deepEqual(history.states, [{ seq: 0 }, { seq: 1 }, { seq: 2 }]);
});

test('a declined Back or Forward returns by the difference and numbers nothing', () => {
  for (const at of [0, 1, 3]) {
    const states = [{ seq: 0 }, { seq: 1 }, { seq: 2 }, { seq: 3 }];
    const history = fakeHistory(states, at);
    returnToForm(history, 2);
    assert.equal(history.at, 2);
    assert.deepEqual(history.states, [{ seq: 0 }, { seq: 1 }, { seq: 2 }, { seq: 3 }]);
  }
});

test('a Forward to the entry declined before is declined again the same way', () => {
  const history = fakeHistory([{ seq: 1 }, null], 1);
  returnToForm(history, 1);
  history.go(1);
  returnToForm(history, 1);
  assert.equal(history.at, 0);
  assert.deepEqual(history.states, [{ seq: 1 }, { seq: 2 }]);
});
