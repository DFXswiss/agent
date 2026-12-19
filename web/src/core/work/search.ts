// The header search of work management (ADR-906 section 10, "Top bar"; work package WM-18): a field in the header that
// jumps to a task from anywhere. What the person typed is one of
// - a key (`PAY-12`): resolved through the hub (`resolveKey` of `keys.ts`, the topic that holds its prefix now before
//   one that held it before) - for a reader who can open the organization's sealed events; for any other reader a key
//   stays text (invariant 16);
// - a number (`12`, `#12`): the hub's query `number = 12` on the task list of each workgroup the reader reads (a number
//   is the organization's, so at most one task holds it, and the hub answers only a task the reader reads: invariant 2);
// - any other text: a title, which the hub cannot search (titles are sealed, D-906-11 case 1), so the search leads to
//   the title search of the task overview (06-web.md section 5.1a) with the text in its fragment (`#q=`), the one place
//   that searches titles - the header search jumps, the overview's search filters its list, and both stay.
// A query (`status = "In progress" AND …`) is the fourth kind, added by the query field of WM-11 (`SearchText`).
import type { TaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { queryPage } from './children';
import { typedKey, typedNumber } from './parents';

/** What a search text is (module comment). */
export type SearchText =
  | { readonly kind: 'empty' }
  | { readonly kind: 'key'; readonly prefix: string; readonly number: number }
  | { readonly kind: 'number'; readonly number: number }
  | { readonly kind: 'title'; readonly text: string };

/** The most characters of a search text (the overview's search field takes the same). */
export const SEARCH_MAX = 200;

/** What `text` is (module comment); `keys` false for a reader to whom a key is text (invariant 16). */
export function classifySearch(text: string, keys: boolean): SearchText {
  const trimmed = text.trim().slice(0, SEARCH_MAX);
  if (trimmed === '') return { kind: 'empty' };
  const key = keys ? typedKey(trimmed) : null;
  if (key !== null) return { kind: 'key', ...key };
  const number = typedNumber(trimmed);
  if (number !== null) return { kind: 'number', number };
  return { kind: 'title', text: trimmed };
}

/** The title search of the task overview of `org` with `text` (module comment). */
export function overviewSearchPath(org: string, text: string): string {
  return `/o/${encodeURIComponent(org)}/tasks#${new URLSearchParams({ q: text.trim().slice(0, SEARCH_MAX) })}`;
}

/** The hub part of a query that selects the task with the number `number`. */
export const numberQuery = (number: number): string =>
  JSON.stringify({ where: { field: 'number', op: '=', value: number } });

/** The task of `org` with `number` that the store holds already, or null. */
export function heldByNumber(state: StoreState, org: string, number: number): TaskRow | null {
  return Object.values(state.tasks.tasks).find((row) => row.org_id === org && row.number === number) ?? null;
}

/**
 * The task with `number` among the workgroups `wgs` the reader reads (module comment), or null when none of them holds
 * one the reader reads. One request per workgroup, at once; the first that names a task wins (a number is held by one
 * task). A workgroup whose read fails makes the whole search fail - never "no such task" over lists it did not read.
 */
export async function findByNumber(
  context: TasksContext,
  wgs: readonly string[],
  number: number,
): Promise<string | null> {
  const query = numberQuery(number);
  const pages = await Promise.all(wgs.map((wg) => queryPage(context, wg, { query, before: null, limit: 1 })));
  return pages.find((page) => page.ids.length > 0)?.ids[0] ?? null;
}
