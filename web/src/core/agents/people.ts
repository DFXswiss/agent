// Loading the situation view by person (06-web.md section 4.0a, ADR-095 section 5; 03-api.md section 4.6):
//
// - `loadPeople`: the person rows of an org, `GET /v1/orgs/{org}/people/agents?limit=50`, then `after` = the previous
//   page's `next_after`. When the view opens again and after a reconnect (`refresh`, KOR-11) every page the list holds
//   is read again and replaces it at once, so the reader keeps the place and its order. Of two reads that start the list
//   over, the later one counts; a further page and a failure that were asked for before the list started over belong to
//   the old list and are dropped;
// - the order the view shows: the signed-in user's own row first, the others of the loaded pages by their shown name
//   (`orderPeople`, the names are known in the browser only).
// A person's agents are read by `core/agents/ofPerson.ts`.
// Failures are recorded in the list, never thrown; a list that starts over, or has no further page, is left alone, and
// while a further page loads only a read that starts the list over is asked for.
import { nextRead } from '../lists/reads';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { peopleFailed, peopleList, peopleLoading, peoplePage } from './state';
import type { PersonRow } from '../store/slices/mainAgents';
import type { TasksContext } from '../tasks/pull';
import { sendErrorCode } from '../tasks/send';

/** Rows per page of a full list (the hub's default; the view's window is as large). */
export const PAGE_SIZE = 50;

const COUNTS = ['agents', 'needs_decision', 'blocked', 'working', 'subagents_active'] as const;
/** The counts an older hub does not name (ADR-4759). */
const NEWER_COUNTS = ['pending', 'unknown'] as const;
const isCount = (value: unknown): boolean => Number.isSafeInteger(value) && (value as number) >= 0;

export function isPersonRow(value: unknown): value is PersonRow {
  return (
    isRecord(value) &&
    typeof value.owner_id === 'string' &&
    value.owner_id !== '' &&
    COUNTS.every((field) => isCount(value[field])) &&
    NEWER_COUNTS.every((field) => value[field] === undefined || isCount(value[field]))
  );
}

/** The request target of a page of person rows. */
export function peopleTarget(org: string, after: string | null): string {
  const params = new URLSearchParams();
  if (after !== null) params.set('after', after);
  params.set('limit', String(PAGE_SIZE));
  return `/v1/orgs/${encodeURIComponent(org)}/people/agents?${params.toString()}`;
}

interface Page {
  readonly rows: readonly PersonRow[];
  readonly next: string | null;
}

/** One page of the person rows behind `after`; `unavailable` for a malformed answer. */
async function readPage(context: TasksContext, org: string, after: string | null): Promise<Page> {
  const body = await context.client.request('GET', peopleTarget(org, after));
  const valid =
    isRecord(body) &&
    Array.isArray(body.people) &&
    body.people.every(isPersonRow) &&
    (body.next_after === null || typeof body.next_after === 'string');
  if (!valid) throw new HubError('unavailable', 200);
  return { rows: body.people as PersonRow[], next: body.next_after as string | null };
}

/**
 * Loads the list from its first page, as far as it is held (`further` false; with `refresh` quietly), or the next page of
 * the person rows; returns the number of rows the read brought. After a failed first read there is no next page: the
 * rows held are older than that read, so the list is read from its first page instead.
 */
export async function loadPeople(
  context: TasksContext,
  org: string,
  further = false,
  refresh = false,
): Promise<number> {
  const { store } = context;
  const held = () => peopleList(store.getState().mainAgents, org);
  const list = held();
  const more = further && !list.stale;
  const busy = list.status === 'loading' && (further || list.stale);
  if (!refresh && (busy || (more && list.nextAfter === null))) return 0;
  const generation = store.generation;
  const read = more ? list.read : nextRead();
  /** Whether this answer is older than the list held: a read that starts it over yields only to a later one. */
  const outdated = () => store.generation !== generation || (more ? held().read !== read : held().read > read);
  // a list that held every person is read to its end again: a part of it would lose the order of the whole one
  const whole = list.owners.length > 0 && list.nextAfter === null;
  if (!refresh) peopleLoading(store, org, more ? null : read);
  try {
    let { rows, next } = await readPage(context, org, more ? list.nextAfter : null);
    for (
      let pages = 1;
      !more && next !== null && !outdated() && (whole || pages * PAGE_SIZE < held().owners.length);
      pages += 1
    ) {
      const page = await readPage(context, org, next);
      rows = [...rows, ...page.rows];
      next = page.next;
    }
    if (outdated()) return 0;
    peoplePage(store, { org, rows, nextAfter: next, first: !more, read });
    return rows.length;
  } catch (error) {
    if (!refresh && !outdated()) peopleFailed(store, org, sendErrorCode(error));
    return 0;
  }
}

/** The owners in the order of the view: `me` first, the others by `name`, then by ID. */
export function orderPeople(owners: readonly string[], me: string | null, name: (owner: string) => string): string[] {
  const rank = (owner: string) => Number(owner !== me);
  return [...owners].sort(
    (a, b) => rank(a) - rank(b) || name(a).localeCompare(name(b)) || Number(a > b) - Number(a < b),
  );
}
