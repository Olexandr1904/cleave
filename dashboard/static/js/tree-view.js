// tree-view.js — what the tree's selected node shows: the run cards, To do lists, review repos and switch pills in it,
// the repo a To do card starts with, the tabs with their counts, the organizations left collapsed. Pure functions of
// the node and the API answers: no DOM and no fetch, so Node can test them (tests/js/tree-view.test.mjs). A node is
// tree.js's {org, repo}.

import { esc } from './helpers.js';
import { inNode, nodeHash, nodeKey } from './tree.js';

const TABS = [['tickets', 'Tickets'], ['reviews', 'Reviews']];

// The items with a scope (<org>/<repo>) in the node: run cards, review repos, switch repos.
export const scopedIn = (items, node) => items.filter(item => inNode(item.scope, node));

// The To do lists the node shows: every list on All; on an organization or one of its repos, its organization's.
export const todoIn = (todo, node) => (node.org ? todo.filter(list => list.project === node.org) : todo);

// The repo a To do card of `project` starts with: the one picked on it, else on a repo node of that organization the
// node's repo; '' for none. The card keeps it only when it offers it (runs-board.js todoCardHtml).
export function todoPick(project, picked, node) {
  if (picked) return picked;
  return node.repo && node.org === project ? node.repo : '';
}

// What Reviews shows on the node: its review repos, and the line said when it has none.
export function reviewsOf(repos, node) {
  const shown = scopedIn(repos, node);
  if (shown.length) return { shown, empty: '' };
  return { shown, empty: node.repo ? 'Reviews are off for this repo.' : 'No repo has reviews enabled.' };
}

// The toolbar's tabs: each a link to the node in that tab, with the node's count unless 0. `counts`: {tickets,
// reviews}, tree.js's ticketCounts and reviewCounts. A repo node has a third tab, Settings, which has no count.
export function tabsHtml(node, tab, counts) {
  const tabs = node.repo ? [...TABS, ['config', 'Settings']] : TABS;
  return tabs.map(([view, label]) => {
    const count = counts[view]?.get(nodeKey(node));
    return `<a class="view-tab" href="${esc(nodeHash(view, node))}" aria-current="${view === tab ? 'page' : 'false'}"
      data-fk="tab:${view}">${label}${count ? ` <span class="tab-count">${count}</span>` : ''}</a>`;
  }).join('');
}

// The organizations left collapsed once the node is shown: a repo's organization opens, so its row is seen.
export function collapsedFor(collapsed, node) {
  if (!node.repo || !collapsed.has(node.org)) return collapsed;
  const open = new Set(collapsed);
  open.delete(node.org);
  return open;
}
