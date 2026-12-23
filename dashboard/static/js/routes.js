// routes.js — the view a location hash names. Tickets is the home: no hash, an unknown one, and the hashes of the
// views that are gone (the Board, a ticket's detail, the Comparison) land on it, so old bookmarks still open.

const VIEWS = new Set(['tickets', 'reviews', 'eventlog', 'settings', 'config']);

// {view, arg}: `arg` is what follows the view in the hash (#/reviews/<scope>), null when nothing does.
export function routeOf(hash) {
  const m = String(hash || '').match(/^#\/([a-z]+)(?:\/(.+))?$/);
  if (!m || !VIEWS.has(m[1])) return { view: 'tickets', arg: null };
  return { view: m[1], arg: m[2] || null };
}

// The hash the dashboard last routed to (app.js). A view's late answer checks it, not location.hash: while a cancelled
// Back or Forward returns to the form's entry, the location names the other one.
let routed = '';
export const routedHash = () => routed;
export function setRoutedHash(hash) {
  routed = hash;
}
