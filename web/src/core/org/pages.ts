// Pages of the hub's bounded organization lists (ADR-086 section 2; 03-api.md sections 4.2 and 4.5):
// `GET /v1/orgs/{org}/invites`, `GET /v1/platform/invites`, `GET /v1/orgs/{org}/devices` and
// `GET /v1/workgroups/{wg}/device-candidates` (and the charges of a task, `core/billing`) take optional `before` (the opaque `next_before` of the previous page)
// and `limit` (at most `LIMIT_MAX`) and answer one page newest first with `next_before` (null at the end). Without the
// parameters a hub answers the whole list up to its cap, with `truncated: true` when the cap cut it.
//
// The views read the first page and the next one as the reader reaches the end – never every page in a loop. A view
// that reads its list again (a change, a revocation, the presence poll of the device list) reads the range it has
// loaded so far: the same number of pages from the newest one (`readPages`), so rows of further pages stay current and
// a removed row disappears.
//
// An old hub does not know the parameters and answers them with `400 request_invalid`. The client then repeats the
// request once without them – the old whole answer (`next_before` absent: the end) – and remembers for this hub (per
// signed client, i.e. per loaded configuration) that the lists are not paged.
import { HubError, type SignedClient } from '../net/signedFetch';
import { isRecord } from '../registry';

/** The page size of the invitation lists (the window shows two pages of 50 at first). */
export const LIMIT = 100;
/** The largest page the hub serves (the device lists use it: a presence poll re-reads the loaded range). */
export const LIMIT_MAX = 200;

/** The entries a list on a page that shows anything else as well asks for: ten, with the hub's total beside them. */
export const PREVIEW = 10;

/** The hub counts the entries of a list exactly up to here; one more says "more than" that. */
export const COUNTED_MAX = 10_000;

/** The hub's number of the entries of a list, null when it names none; above `COUNTED_MAX` it says "more than" that. */
export const countedTotal = (value: unknown): number | null =>
  Number.isSafeInteger(value) && (value as number) >= 0 ? (value as number) : null;

/** One page of a list. */
export interface ListPage<T, M = unknown> {
  readonly rows: T[];
  /** `before` of the next older page; null when the list ends here (or the hub does not page). */
  readonly nextBefore: string | null;
  /** The hub cut its unpaged answer at its cap (only an unpaged answer says so). */
  readonly truncated: boolean;
  /** The hub's number of the whole list under the filters of the request; null or absent where the answer names none;
   *  above `COUNTED_MAX` it says "more than" that (`pageTotal`). */
  readonly total?: number | null | undefined;
  /** What the answer says beside its rows (the prices in force, the span of a sum): the view takes it with them. */
  readonly meta?: M | undefined;
  /** Whether the hub applied the view the page asked for (`core/lists/view.ts`); absent for a read without one. */
  readonly viewed?: boolean;
}

/** A page as the hub sent it: the named array's items (for the caller's own check) and the paging fields. */
export interface HubPage {
  readonly items: readonly unknown[];
  readonly nextBefore: string | null;
  readonly truncated: boolean;
  /** The whole answer (its other fields, such as a total; empty for the older page of an old hub). */
  readonly body: Readonly<Record<string, unknown>>;
}

/** The total of a page as `ListPage` carries it: nothing for an answer without one. One past the bound of the hub's
 *  count (10 001) means "more than 10 000", as `Overview` says it; a view that prints a total itself checks the bound. */
export function pageTotal(body: Readonly<Record<string, unknown>>): { readonly total?: number } {
  const total = countedTotal(body.total);
  return total === null ? {} : { total };
}

type Client = Pick<SignedClient, 'request'>;

/** Hubs (signed clients) that refused `before`/`limit` on a list. */
const unpaged = new WeakSet<object>();

/** Whether the hub behind `client` is known not to page the organization lists (old hub). */
export const lacksListPaging = (client: Client): boolean => unpaged.has(client);

function hubPage(body: unknown, key: string): HubPage {
  if (!isRecord(body) || !Array.isArray(body[key])) throw new HubError('unavailable', 200);
  const next = body.next_before;
  // absent: an unpaged answer (the whole list)
  if (!(next === undefined || next === null || typeof next === 'string')) throw new HubError('unavailable', 200);
  return { items: body[key] as unknown[], nextBefore: next ?? null, truncated: body.truncated === true, body };
}

/** The page of `path` below `before` with the list's own parameters `more`; the hub's refusal is passed on. */
export async function askHubPage(
  client: Client,
  path: string,
  key: string,
  before: string | null,
  limit: number,
  more: Readonly<Record<string, string>>,
): Promise<HubPage> {
  const params = new URLSearchParams(more);
  if (before !== null) params.set('before', before);
  params.set('limit', String(limit));
  return hubPage(await client.request('GET', `${path}?${params.toString()}`), key);
}

/** The page of a list with a view (`core/lists/view.ts`): its parameters `params`, null for the list as it is. */
export const readViewPage = (
  client: Client,
  path: string,
  key: string,
  before: string | null,
  limit: number,
  params: Readonly<Record<string, string>> | null,
): Promise<HubPage> =>
  params === null
    ? readHubPage(client, path, key, before, limit)
    : askHubPage(client, path, key, before, limit, params);

/**
 * The page of `path` below `before` (null: the newest), at most `limit` items of the array `key`; on an old hub the
 * whole list (module comment). `more` are the list's own parameters; an old hub refuses them like the paging and
 * answers without them, so the caller checks what it filters by. The caller checks the items (`unavailable` for a body
 * without the array).
 */
export async function readHubPage(
  client: Client,
  path: string,
  key: string,
  before: string | null,
  limit: number,
  more: Readonly<Record<string, string>> = {},
): Promise<HubPage> {
  if (!unpaged.has(client)) {
    try {
      return await askHubPage(client, path, key, before, limit, more);
    } catch (error) {
      if (!(error instanceof HubError && error.code === 'request_invalid')) throw error;
      unpaged.add(client);
    }
  }
  // an old hub has only the whole list: an older page of it is empty
  if (before !== null) return { items: [], nextBefore: null, truncated: false, body: {} };
  return hubPage(await client.request('GET', path), key);
}

/**
 * The first `count` pages of a list (at least one), following `nextBefore`, each row once; stops at the end. `pages`
 * is how many were read – the range a later re-read covers -, `total` and `meta` what the last of them names.
 */
export async function readPages<T, M = unknown>(
  read: (before: string | null) => Promise<ListPage<T, M>>,
  count: number,
  id: (row: T) => string,
): Promise<ListPage<T, M> & { readonly pages: number }> {
  let page = await read(null);
  let rows = page.rows;
  let truncated = page.truncated;
  let pages = 1;
  while (pages < count && page.nextBefore !== null) {
    page = await read(page.nextBefore);
    rows = appendRows(rows, page.rows, id);
    truncated ||= page.truncated;
    pages += 1;
  }
  return { rows, nextBefore: page.nextBefore, truncated, total: page.total, meta: page.meta, pages };
}

/** `older` appended to `loaded`, without rows `loaded` already holds (a row moved between two pages). */
export function appendRows<T>(loaded: readonly T[], older: readonly T[], id: (row: T) => string): T[] {
  const known = new Set(loaded.map(id));
  return [...loaded, ...older.filter((row) => !known.has(id(row)))];
}
