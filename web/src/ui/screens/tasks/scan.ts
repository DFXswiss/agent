// The bounded title search and "only mine" of a task list (06-web.md section 5.1a, ADR-086 section 1). Titles are
// encrypted, so both filters run in the browser over the loaded rows; a rare match may sit on a page not loaded yet.
// One search request (a new search text or filter, or "Search further") loads at most `SCAN_PAGES` further pages –
// one `loadTasks` call each, always of the list that binds the merged order. The board shares that budget across its
// disjoint stage queries and advances the newest binding frontier, so the ten-page bound remains one user-request
// bound rather than multiplying by stage. The view then says how many tasks were searched and offers to search
// further; it never loads every page on its own.
import { useEffect, useState } from 'react';
import { taskList } from '../../../core/store/slices/tasks';
import { comesAfter, orderOf } from '../../../core/tasks/filters';
import { loadTasks, PAGE_SIZE } from '../../../core/tasks/list';
import { type Overview, overview, type OverviewQuery } from '../../../core/tasks/overview';
import type { TasksContext } from '../../../core/tasks/pull';

/** Further pages one search request loads at most. */
export const SCAN_PAGES = 10;

/** What the view shows of a bounded search. */
export interface SearchScan {
  /** Rows searched: the merged rows loaded so far. */
  readonly scanned: number;
  /** Tasks in the searched lists when the hub says it, else null. */
  readonly total: number | null;
  /** A list has a further page. */
  readonly hasMore: boolean;
  /** A search request is loading pages. */
  readonly loading: boolean;
  /** Starts the next search request (`SCAN_PAGES` further pages). */
  readonly searchFurther: () => void;
}

/** Resolves once none of `queries` is loading (a page requested by "Load more" or an earlier request). */
export function idle(context: TasksContext, queries: readonly OverviewQuery[]): Promise<void> {
  return new Promise((resolve) => {
    const check = (): boolean => queries.every((query) => !overview(context.store.getState(), query).busy);
    if (check()) return resolve();
    const unsubscribe = context.store.subscribe(() => {
      if (!check()) return;
      unsubscribe();
      resolve();
    });
  });
}

/**
 * Loads further pages of `queries` until `hits` rows match, no list has a further page, a load fails or makes no
 * paging progress, `stopped()` turns true, or `SCAN_PAGES` pages were loaded in aggregate. A load already running is
 * awaited first (it may come from the request this one replaced: typing a search text replaces the request at every
 * key). Among several bindings, the next page belongs to the newest loaded frontier in their common signed order;
 * this makes progress across empty-result stages without multiplying the request budget.
 */
export async function scanPages(
  context: TasksContext,
  queries: readonly OverviewQuery[],
  hits: number,
  stopped: () => boolean,
): Promise<void> {
  for (let page = 0; page < SCAN_PAGES; page += 1) {
    await idle(context, queries);
    const sources = queries.map((query) => ({ query, view: overview(context.store.getState(), query) }));
    if (stopped() || sources.reduce((total, source) => total + source.view.rows.length, 0) >= hits) return;
    const available = sources.filter((source) => source.view.binding !== null);
    if (available.length === 0) return;
    const order = orderOf(available[0]!.query.state);
    const source = available.slice(1).reduce((selected, candidate) => {
      const selectedFrontier = selected.view.merged.at(-1);
      const candidateFrontier = candidate.view.merged.at(-1);
      return selectedFrontier !== undefined &&
        (candidateFrontier === undefined || comesAfter(order, selectedFrontier, candidateFrontier))
        ? candidate
        : selected;
    }, available[0]!);
    const binding = source.view.binding!;
    const cursor = taskList(context.store.getState().tasks, binding, source.query.state).nextBefore;
    await loadTasks(context, binding, source.query.state, true);
    const result = taskList(context.store.getState().tasks, binding, source.query.state);
    if (result.status === 'error' || result.nextBefore === cursor) return;
  }
}

interface Further {
  /** The query the request belongs to. */
  readonly key: string;
  /** Requests made with "Search further" for this query. */
  readonly count: number;
  /** Matches wanted by the latest request. */
  readonly hits: number;
}

/**
 * The bounded search of `queries` while `active` (a search text or "only mine" is set): a new selection starts one
 * aggregate request for one page of matches; "Search further" starts one for one page more than shown.
 */
export function useSearchScan(
  context: TasksContext,
  queries: readonly OverviewQuery[],
  views: readonly Overview[],
  active: boolean,
): SearchScan {
  const key = JSON.stringify(queries);
  const [further, setFurther] = useState<Further | null>(null);
  const [finished, setFinished] = useState<string | null>(null);
  const own = further?.key === key ? further : null;
  const hits = own?.hits ?? PAGE_SIZE;
  const count = own?.count ?? 0;
  const token = `${key}#${count}`;
  const running = active && views.every((view) => view.status === 'ready');
  useEffect(() => {
    if (!running) return;
    let stopped = false;
    void scanPages(context, queries, hits, () => stopped).then(() => {
      if (!stopped) setFinished(token);
    });
    return () => {
      stopped = true;
    };
  }, [context, queries, hits, token, running]);
  const scanned = views.reduce((total, view) => total + view.merged.length, 0);
  const matches = views.reduce((total, view) => total + view.rows.length, 0);
  const hasMore = views.some((view) => view.binding !== null);
  return {
    scanned,
    total: null,
    hasMore,
    loading: running && finished !== token && hasMore && matches < hits,
    searchFurther: () => setFurther({ key, count: count + 1, hits: matches + PAGE_SIZE }),
  };
}
