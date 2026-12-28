// The bounded title search of a task list, and of its other filters of sealed values (06-web.md section 5.1a, ADR-086
// section 1). Titles are encrypted, so these filters run in the browser over the loaded rows; a rare match may sit on a
// page not loaded yet. ("My tasks" is none of them: the hub applies it, `core/tasks/filters.ts`.)
// One step of a search (a new search text or filter starts the first) loads at most `SCAN_PAGES` further pages – one
// `loadTasks` call each, always of the list that binds the merged order – and stops earlier once a page of matches is
// shown or no list has a further page. A list goes on by itself while the reader scrolls to its end (`WindowedList`);
// a choice of a few candidates has no end to scroll to, so its search goes on by itself with a pause before each
// further page (`goesOn`) until it found enough or its text changes. The view says how many tasks were searched.
import { useEffect, useState } from 'react';
import { loadTasks, PAGE_SIZE } from '../../../core/tasks/list';
import { loadOverview, type Overview, overview, type OverviewQuery } from '../../../core/tasks/overview';
import type { TasksContext } from '../../../core/tasks/pull';

/** Further pages one step of a search loads at most. */
export const SCAN_PAGES = 10;
/** The pause before each further page of a search that goes on by itself after its first step. */
export const SCAN_PAUSE_MS = 1000;

/** What the view shows of a bounded search. */
export interface SearchScan {
  /** Rows searched: the merged rows loaded so far. */
  readonly scanned: number;
  /** Tasks in the searched lists when the hub says it, else null. */
  readonly total: number | null;
  /** A list has a further page. */
  readonly hasMore: boolean;
  /** A step of the search is loading pages. */
  readonly loading: boolean;
  /** The last read failed: the search stands until `again` starts it anew. */
  readonly failed: boolean;
  readonly again: () => void;
}

/** Resolves once no list of `query` is loading (a page the list or an earlier step asked for). */
export function idle(context: TasksContext, query: OverviewQuery): Promise<void> {
  return new Promise((resolve) => {
    const check = (): boolean => !overview(context.store.getState(), query).busy;
    if (check()) return resolve();
    const unsubscribe = context.store.subscribe(() => {
      if (!check()) return;
      unsubscribe();
      resolve();
    });
  });
}

/** When a search has found enough: by default `hits` matching rows. */
export type Enough = (view: Overview, hits: number) => boolean;

const enoughHits: Enough = (view, hits) => view.rows.length >= hits;

/**
 * Loads further pages of `query` until `enough` (by default `hits` rows match), no list has a further page, a load
 * brings nothing (a failure), `stopped()` turns true, or `SCAN_PAGES` pages were loaded - with `goesOn` it goes on
 * then, one page after each pause. A load already running is awaited first (it may come from the search this one
 * replaced: typing a search text replaces the search at every key).
 */
export async function scanPages(
  context: TasksContext,
  query: OverviewQuery,
  hits: number,
  stopped: () => boolean,
  enough: Enough = enoughHits,
  goesOn = false,
): Promise<void> {
  for (let page = 0; goesOn || page < SCAN_PAGES; page += 1) {
    if (page >= SCAN_PAGES) await new Promise((resolve) => setTimeout(resolve, SCAN_PAUSE_MS));
    await idle(context, query);
    const view = overview(context.store.getState(), query);
    if (stopped() || view.binding === null || enough(view, hits)) return;
    const rows = await loadTasks(context, view.binding, query.state, true);
    if (rows.length === 0) return;
  }
}

/**
 * The bounded search of `query` while `active` (a search text or another browser filter is set): a new query starts it
 * anew, for one page of matches. `enough` replaces "one page of matches" (the link picker stops at the task of a
 * number; create it once per wanted thing), `goesOn` lets it go on by itself (module comment).
 */
export function useSearchScan(
  context: TasksContext,
  query: OverviewQuery,
  view: Overview,
  active: boolean,
  enough: Enough = enoughHits,
  goesOn = false,
): SearchScan {
  const key = JSON.stringify(query);
  const [round, setRound] = useState(0);
  const [finished, setFinished] = useState<string | null>(null);
  const token = `${key}#${round}`;
  const running = active && view.status === 'ready';
  useEffect(() => {
    if (!running) return;
    let stopped = false;
    void scanPages(context, query, PAGE_SIZE, () => stopped, enough, goesOn).then(() => {
      if (!stopped) setFinished(token);
    });
    return () => {
      stopped = true;
    };
  }, [context, query, token, running, enough, goesOn]);
  // a list that has not answered yet may have any number of tasks
  const hasMore = view.binding !== null || view.status !== 'ready';
  return {
    scanned: view.merged.length,
    total: null,
    hasMore,
    loading: running && finished !== token && hasMore && !enough(view, PAGE_SIZE),
    failed: view.code !== null,
    again: () => {
      void loadOverview(context, view.failed, query.state);
      setRound((value) => value + 1);
    },
  };
}
