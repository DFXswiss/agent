// The full lists of the cost monitoring and of the AI value overview, read page by page (03-api.md section 4.11b "Short
// lists and pages"): `?part=` names the one list, `?before=` goes on from the hub's cursor `next_before`. Every page
// sums the span anew, so the pages after the first one ask for exactly the span the first one summed (`nextQuery`). The
// hub orders and cuts; a row that moved between two pages may come a second time, so the page that holds the rows keeps
// each once (`appendRows` of `core/org/pages.ts`).
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { type CostQuery, queryParams } from './period';

/** One page of a full list. */
export interface CostPage<T> {
  /** The span the hub summed, Unix ms. */
  readonly from: number;
  readonly to: number;
  /** The time zone of the span's days, as the hub names it. */
  readonly timeZone: string;
  readonly rows: readonly T[];
  /** The cursor of the next page (`?before=`), null at the end. */
  readonly next: string | null;
}

/** Reads one page at a target of `partParams`. */
export type PageRead<T> = (context: Pick<RequestsContext, 'client'>, target: string) => Promise<CostPage<T>>;

const time = (value: unknown): number => (typeof value === 'string' ? Date.parse(value) : NaN);

/** The checked page: its rows stand under `key` and are checked by `rows`; a page without its span, its list or its
 *  cursor is `unavailable`. */
export function parsePage<T>(
  body: unknown,
  key: string,
  rows: (list: readonly unknown[]) => readonly T[],
): CostPage<T> {
  const found = isRecord(body) ? body : {};
  const [from, to] = [time(found.from), time(found.to)];
  const { [key]: list, next_before: next, time_zone: timeZone } = found;
  if (Number.isNaN(from) || Number.isNaN(to) || typeof timeZone !== 'string') throw new HubError('unavailable', 200);
  if (!Array.isArray(list)) throw new HubError('unavailable', 200);
  if (next !== null && typeof next !== 'string') throw new HubError('unavailable', 200);
  return { from, to, timeZone, rows: rows(list), next };
}

/** The read of the pages whose rows stand under `key`. */
export const pageReader =
  <T>(key: string, rows: (list: readonly unknown[]) => readonly T[]): PageRead<T> =>
  async (context, target) =>
    parsePage(await context.client.request('GET', target), key, rows);

/** The parameters of one page of the list `part` for `query`: in the hub's order `sort` under the name `sortKey` (null:
 *  the hub's default, not sent), from the cursor `before` on (null: the first page; a cursor belongs to its order). */
export function partParams(
  query: CostQuery,
  part: string,
  sortKey: string,
  sort: string | null,
  before: string | null,
): URLSearchParams {
  const params = queryParams(query);
  params.set('part', part);
  if (sort !== null) params.set(sortKey, sort);
  if (before !== null) params.set('before', before);
  return params;
}

/** The query of the pages after `first`: the span it summed as a chosen span. Without a bucket, which a list has none
 *  of. */
export const nextQuery = (query: CostQuery, first: Pick<CostPage<unknown>, 'from' | 'to'>): CostQuery => ({
  period: 'range',
  from: new Date(first.from).toISOString(),
  to: new Date(first.to).toISOString(),
  bucket: null,
  tz: query.tz,
});
