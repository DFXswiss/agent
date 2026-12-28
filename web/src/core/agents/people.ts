// Loading the situation view by person (06-web.md section 4.0a, ADR-095 section 5; 03-api.md section 4.6):
//
// - `loadPeople`: the person rows of an org, `GET /v1/orgs/{org}/people/agents?limit=50`, then `after` = the previous
//   page's `next_after`; `refresh` (after a reconnect, KOR-11) loads the first page again and starts the list over;
// - the order the view shows: the signed-in user's own row first, the others of the loaded pages by their shown name
//   (`orderPeople`, the names are known in the browser only).
// A person's agents are read by `core/agents/ofPerson.ts`.
// Failures are recorded in the list, never thrown; a list that is loading, or has no further page, is left alone.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { peopleFailed, peopleList, peopleLoading, peoplePage } from './state';
import type { PersonRow } from '../store/slices/mainAgents';
import type { TasksContext } from '../tasks/pull';
import { sendErrorCode } from '../tasks/send';

/** Rows per page of a full list (the hub's default; the view's window is as large). */
export const PAGE_SIZE = 50;

const COUNTS = ['agents', 'needs_decision', 'blocked', 'working', 'subagents_active'] as const;
const isCount = (value: unknown): boolean => Number.isSafeInteger(value) && (value as number) >= 0;

export function isPersonRow(value: unknown): value is PersonRow {
  return (
    isRecord(value) &&
    typeof value.owner_id === 'string' &&
    value.owner_id !== '' &&
    COUNTS.every((field) => isCount(value[field]))
  );
}

/** The request target of a page of person rows. */
export function peopleTarget(org: string, after: string | null): string {
  const params = new URLSearchParams();
  if (after !== null) params.set('after', after);
  params.set('limit', String(PAGE_SIZE));
  return `/v1/orgs/${encodeURIComponent(org)}/people/agents?${params.toString()}`;
}

/** Loads the first page (`more` false) or the next page of the person rows; returns the number of rows it brought. */
export async function loadPeople(context: TasksContext, org: string, more = false, refresh = false): Promise<number> {
  const { store } = context;
  const list = peopleList(store.getState().mainAgents, org);
  if (!refresh && (list.status === 'loading' || (more && list.nextAfter === null))) return 0;
  const generation = store.generation;
  if (!refresh) peopleLoading(store, org);
  try {
    const body = await context.client.request('GET', peopleTarget(org, more ? list.nextAfter : null));
    const valid =
      isRecord(body) &&
      Array.isArray(body.people) &&
      body.people.every(isPersonRow) &&
      (body.next_after === null || typeof body.next_after === 'string');
    if (!valid) throw new HubError('unavailable', 200);
    if (store.generation !== generation) return 0;
    const rows = body.people as PersonRow[];
    peoplePage(store, { org, rows, nextAfter: body.next_after as string | null, first: !more });
    return rows.length;
  } catch (error) {
    if (store.generation === generation && !refresh) peopleFailed(store, org, sendErrorCode(error));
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
