// The lists of linked pull requests as the hub orders, filters, counts and pages them
// (`GET /v1/workgroups/{wg}/pr-links`, contracts/changes/LISTS-LINKED-PULLS.md; ADR-1516 sections 12 and 15): the list
// pages, which read on while scrolling, and the page "Pull Requests", which takes only the figures of a first page of
// one row.
//
// - `LinkQuery`: what a list asks for. The person and the age are the page's filters; `sort`, `kept` (the filter
//   "State") and `auto` (the filter "Auto-merge") are the list's, which only the open list has (the merged ones have the
//   orders by time); `people` asks for the first persons of the hub's numbers per person, `total` for the total of the
//   whole filtered list.
// - `linkSearch`: the query of the request in one fixed order, without the cursor. It is the list's key in the store as
//   well (`queryKey`), so two lists that ask for different things never share IDs or figures.
// - `watchQuery` and `rereadQueries`: a list on the screen is read again after a link, an unlink or a change of a link's
//   person, as many pages as it holds (`loadQuery` `again`). The hub decides which entries it holds then; a list nobody
//   looks at is not read.
// - `watchList`: the same for a list that shows rows, which is also read again after the live frame `pr_watch` brought
//   the end of a link it holds (`PullsState.lastEnd`): the frame carries no stored state, and only a new row brings it.
//   The hub sends the frame at once and works the stored state out in a pass that follows within 10 s
//   (contracts/changes/PULLS-LINK-STATES.md), so the lists are read `END_REREAD_MS` after the last such frame, once for
//   all of them and one list at a time; the rows show the end meanwhile (`core/pulls/view.ts`). Ends that keep arriving
//   postpone the read to `END_REREAD_MAX_MS` after the first of them at most; the newest ones, whose pass that read may
//   have missed, then get theirs `END_REREAD_MS` after the last frame.
//
// The client orders, filters and counts nothing of these lists (CONTRIBUTING "The frontend shows what the database holds").
import { type Store, subscribe } from '../store/store';

/** The orders of the open list; the first one is what the pages start with, as every list of pull requests does. */
export const LINK_SORTS = ['newest', 'oldest', 'need'] as const;
export type LinkSort = (typeof LINK_SORTS)[number];

/** The most entries one read of a list page asks for. */
export const LINK_PAGE = 50;

export interface LinkQuery {
  /** The links of this task alone, every one of them, by the time of the link: of the filters and orders below the hub
   *  knows `sort` alone, `newest` or `oldest` (contracts/changes/LISTS-VIEWS-TIMES.md). */
  readonly task?: string;
  /** The merged pull requests with reviews or fixes pending (`state=obligation`) in place of the open ones. */
  readonly obligations?: boolean;
  /** The ones whose state the hub does not know (`state=unknown`) in place of the open ones, for `reason` alone or,
   *  with '', for every reason (contracts/changes/PULLS-LINK-STATES.md). */
  readonly unknown?: { readonly reason: string };
  /** A user ID, null for everyone. */
  readonly person?: string | null;
  readonly age?: string | null;
  readonly sort?: LinkSort;
  /** The filter "State" ('' for none). */
  readonly kept?: string;
  /** The filter "Auto-merge" ('' for none). */
  readonly auto?: string;
  readonly limit: number;
  /** How many persons of the hub's numbers per person to answer; absent: every one. */
  readonly people?: number;
}

/** The order the address names, the first one by default. */
export const linkSort = (value: string): LinkSort => LINK_SORTS.find((sort) => sort === value) ?? LINK_SORTS[0];

/** The query of the request (module comment). */
export function linkSearch(query: LinkQuery): string {
  if (query.task !== undefined) {
    const order = query.sort === undefined ? {} : { sort: query.sort };
    return new URLSearchParams({ task: query.task, ...order, limit: String(query.limit), total: 'true' }).toString();
  }
  const state = query.unknown !== undefined ? 'unknown' : query.obligations === true ? 'obligation' : 'open';
  const params = new URLSearchParams({ state });
  const set = (name: string, value: string | null | undefined) => {
    if (value !== undefined && value !== null && value !== '') params.set(name, value);
  };
  set('person', query.person);
  set('age', query.age);
  set('reason', query.unknown?.reason);
  // only the open ones have the order by need, the filters below and the numbers per person
  if (state === 'open' || query.sort !== 'need') set('sort', query.sort);
  if (state === 'open') {
    set('kept', query.kept);
    set('auto', query.auto);
    if (query.people !== undefined) params.set('people', String(query.people));
  }
  params.set('limit', String(query.limit));
  params.set('total', 'true');
  return params.toString();
}

/** The newest ten links of `task` with the number of them all: what the task's tab "Pull requests" shows. */
export const taskPreview = (task: string): string => linkSearch({ task, limit: 10 });

/** The key of the list of `wg` that asks with `search` (`linkSearch`). */
export const queryKey = (wg: string, search: string): string => `${wg} query ${search}`;

/** The lists on the screen of a store: the read of each by its workgroup. */
const watched = new WeakMap<Store, Set<{ readonly wg: string; readonly read: () => Promise<void> }>>();

/** Reads the list again with `rereadQueries` until the returned function is called. */
export function watchQuery(store: Store, wg: string, read: () => Promise<void>): () => void {
  const lists = watched.get(store) ?? new Set();
  watched.set(store, lists);
  const entry = { wg, read };
  lists.add(entry);
  return () => void lists.delete(entry);
}

/** Every list of `wg` on the screen again, one after the other (module comment). */
export async function rereadQueries(store: Store, wg: string): Promise<void> {
  for (const entry of [...(watched.get(store) ?? [])]) {
    if (entry.wg === wg) await entry.read();
  }
}

/** How long after the last live end the lists that hold its link are read again: past the hub's pass (module comment). */
export const END_REREAD_MS = 12_000;

/** How long after the first of them ends that keep arriving postpone that read at most. */
export const END_REREAD_MAX_MS = 60_000;

/** A read after live ends that waits for its time: `first` is when the first end it waits for arrived. */
interface Waiting {
  readonly first: number;
  readonly timer: ReturnType<typeof setTimeout>;
}

/** The reads that wait, by what they read again. */
const waiting = new WeakMap<Store, Map<string, Waiting>>();

function rereadAfterEnd(store: Store, group: string): void {
  const reads = waiting.get(store) ?? new Map<string, Waiting>();
  waiting.set(store, reads);
  const held = reads.get(group);
  clearTimeout(held?.timer);
  /** The read for the ends from `first` on, planned at `now`; the hub's pass for the last one is over at `settled`. */
  const plan = (first: number, now: number, settled: number) => {
    const at = Math.min(settled, first + END_REREAD_MAX_MS);
    const run = () => {
      reads.delete(group);
      void store.queue('pulls after an end', () => rereadQueries(store, group));
      if (at < settled) plan(at, at, settled);
    };
    reads.set(group, { first, timer: setTimeout(run, at - now) });
  };
  const now = Date.now();
  plan(held?.first ?? now, now, now + END_REREAD_MS);
}

/** Reads the list `key` again with `rereadQueries` of `group` and after a live end of a link it holds (module comment)
 *  until the returned function is called. `group`: the workgroup for a list the hub orders and filters, whose lists are
 *  read together; the list's own key for one that only its own links concern. */
export function watchList(store: Store, group: string, key: string, read: () => Promise<void>): () => void {
  const forget = watchQuery(store, group, read);
  const quiet = subscribe(
    store,
    (state) => state.pulls.lastEnd,
    (end) => {
      if (end !== undefined && store.getState().pulls.lists[key]?.ids.includes(end.id)) rereadAfterEnd(store, group);
    },
  );
  return () => {
    forget();
    quiet();
  };
}
