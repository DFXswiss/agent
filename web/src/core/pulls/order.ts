// The order, the filters and the summary of the open pull requests of a workgroup (calm pages WP-6, ADR-796; the
// landing page `/o/:org/pulls` and its full list `/o/:org/pulls/all`). Everything here reads only what the hub serves on
// a link (rule E-58, CONTRIBUTING "The frontend shows what the database holds"): the merge state the platform keeps
// (`watch.state`, ADR-608), why a link is past the bound (`untold`), the auto-merge state the hub decided (`autoMerge`,
// ADR-695) and the outcome (`outcome`). Sorting by a value of the hub is presentation (C14); a figure and a filter are
// the delivered rows that carry one exact value of one such field, so a figure and the list it leads to always agree.
//
// - `needRank`: what needs a person first. A conflict, then a link whose conflict was not told or whose state was not
//   read past the bound, then a stopped auto-merge, then a link whose state is not known yet (no kept state, one being
//   checked, details unavailable), then the clean ones, then those the hub knows as ended. The rank never depends on a
//   device read, so the order stays put while the rows read their state in the background.
// - `byNeed`: the hub's order (newest first) within each rank.
// - `matchesFilters`: the filters "State" (a kept state, `untold` or `unknown` for a link without a kept state) and
//   "Auto-merge" (a state of the hub).
// - `summaryOf`: the figures of the landing page.
import type { PullLink } from './state';

/** The ranks of `needRank`, first one first. */
const RANKS = ['conflict', 'untold', 'stopped', 'checking', 'clean', 'ended'] as const;

/** The rank of a link in the order "needs action first" (0 first; module comment). */
export function needRank(link: PullLink): number {
  const kept = link.watch?.state;
  const rank = (name: (typeof RANKS)[number]) => RANKS.indexOf(name);
  if (link.outcome !== null || kept === 'merged' || kept === 'closed') return rank('ended');
  if (kept === 'conflict') return rank('conflict');
  if (link.untold !== undefined) return rank('untold');
  if (link.autoMerge?.state === 'stopped') return rank('stopped');
  if (link.pull === null || kept === undefined || kept === 'checking') return rank('checking');
  return rank('clean');
}

/** The items in the order "needs action first", the given order within a rank (a stable sort). */
export function byNeed<T>(items: readonly T[], linkOf: (item: T) => PullLink): T[] {
  return items
    .map((item, index) => ({ item, index, rank: needRank(linkOf(item)) }))
    .sort((a, b) => a.rank - b.rank || a.index - b.index)
    .map((entry) => entry.item);
}

/** The values of the filter "State": a kept state of the hub, `untold` (past the bound of ADR-608) and `unknown` (no
 *  kept state yet). */
export const STATE_FILTERS = ['conflict', 'untold', 'checking', 'clean', 'unknown'] as const;
export type StateFilter = (typeof STATE_FILTERS)[number];

/** The values of the filter "Auto-merge": the hub's states of ADR-695. */
export const AUTO_FILTERS = ['waiting', 'merging', 'stopped'] as const;

/** Whether a link carries the value `state` of the filter "State". */
export function hasState(link: PullLink, state: string): boolean {
  if (state === 'untold') return link.untold !== undefined;
  if (state === 'unknown') return link.watch === undefined;
  return link.watch?.state === state;
}

/** Whether a link passes the chosen filters (`state`, `auto`; '' or absent is all). */
export function matchesFilters(link: PullLink, values: Readonly<Record<string, string>>): boolean {
  const state = values.state ?? '';
  const auto = values.auto ?? '';
  return (state === '' || hasState(link, state)) && (auto === '' || link.autoMerge?.state === auto);
}

/** The figures of the landing page: the delivered open links, those with a kept conflict, those the hub names past the
 *  bound of ADR-608, and those whose auto-merge waits. */
export interface PullSummary {
  readonly open: number;
  readonly conflict: number;
  readonly untold: number;
  readonly waiting: number;
}

export function summaryOf(links: readonly PullLink[]): PullSummary {
  return {
    open: links.length,
    conflict: links.filter((link) => hasState(link, 'conflict')).length,
    untold: links.filter((link) => hasState(link, 'untold')).length,
    waiting: links.filter((link) => link.autoMerge?.state === 'waiting').length,
  };
}
