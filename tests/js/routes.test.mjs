import test from 'node:test';
import assert from 'node:assert/strict';

const { routeOf, routedHash, setRoutedHash } = await import('../../dashboard/static/js/routes.js');

test('no hash, an unknown one and the old Board, Comparison and ticket hashes land on Tickets', () => {
  for (const hash of ['', '#', '#/', '#/board', '#/board/acme', '#/comparison', '#/ticket/ACME-1', '#/nope']) {
    assert.deepEqual(routeOf(hash), { view: 'tickets', arg: null }, hash);
  }
});

test('the views that stay keep their hash', () => {
  assert.deepEqual(routeOf('#/tickets'), { view: 'tickets', arg: null });
  assert.deepEqual(routeOf('#/reviews'), { view: 'reviews', arg: null });
  assert.deepEqual(routeOf('#/reviews/acme/app'), { view: 'reviews', arg: 'acme/app' });
  assert.deepEqual(routeOf('#/eventlog'), { view: 'eventlog', arg: null });
  assert.deepEqual(routeOf('#/settings'), { view: 'settings', arg: null });
});

test('the tickets hash carries a node of the tree, as the reviews hash does', () => {
  assert.deepEqual(routeOf('#/tickets/initech'), { view: 'tickets', arg: 'initech' });
  assert.deepEqual(routeOf('#/tickets/initech/pos'), { view: 'tickets', arg: 'initech/pos' });
  assert.deepEqual(routeOf('#/reviews/initech'), { view: 'reviews', arg: 'initech' });
});

test('config view keeps its node', () => {
  assert.deepEqual(routeOf('#/config/example-project/example-repo'), { view: 'config', arg: 'example-project/example-repo' });
});

test('routedHash: the hash the dashboard last routed to, not the one the location shows meanwhile', () => {
  setRoutedHash('#/config/acme/app');
  assert.equal(routedHash(), '#/config/acme/app');
  setRoutedHash('#/tickets');
  assert.equal(routedHash(), '#/tickets');
});
