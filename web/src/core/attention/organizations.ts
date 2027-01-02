// The other organizations of the user with tasks of a situation (03-api.md section 4.6,
// contracts/changes/LISTS-ELSEWHERE.md): `GET /v1/me/attention/organizations?of=&without=&limit=`, ten a page, the newest
// organization first or the one with the most tasks (`sort=tasks`), with the hub's number of each and of all of them.
// The hub stores both and counts them after every change; nothing is counted or ordered here. An answer of another form is refused as a whole (`unavailable`).
import { formatTime } from '../encoding/time';
import { HubError, type SignedClient } from '../net/signedFetch';
import { countedTotal, type ListPage, PREVIEW } from '../org/pages';
import { isUuid } from '../records/model';
import { isRecord } from '../registry';
import type { Tile } from './tiles';

/** An organization with the hub's number of its tasks. */
export interface OrgTasks {
  readonly org: string;
  readonly tasks: number;
}

/** What is asked: the tasks of a situation, or every open task, in every organization of the user but one. */
export interface OrgTasksAsked {
  readonly of: Tile | 'open';
  /** The organization left out: the one the page shows itself. */
  readonly without: string;
  /** Where "Finished today" begins (the local midnight); null for every other situation. */
  readonly since: number | null;
  /** The hub's order: the newest organization first, or the most tasks first. */
  readonly sort: 'newest' | 'tasks';
}

function rowOf(value: unknown): OrgTasks {
  if (!isRecord(value) || !isUuid(value.org_id) || countedTotal(value.tasks) === null || value.tasks === 0)
    throw new HubError('unavailable', 200);
  return { org: value.org_id, tasks: value.tasks as number };
}

/** The page below `before` (null: the newest); its `total` is null for the moment before the hub counted it. */
export async function readOrganizations(
  client: Pick<SignedClient, 'request'>,
  asked: OrgTasksAsked,
  before: string | null,
): Promise<ListPage<OrgTasks>> {
  const params = new URLSearchParams({ of: asked.of, without: asked.without, limit: String(PREVIEW) });
  if (asked.since !== null) params.set('since', formatTime(asked.since));
  if (asked.sort !== 'newest') params.set('sort', asked.sort);
  if (before !== null) params.set('before', before);
  const body = await client.request('GET', `/v1/me/attention/organizations?${params.toString()}`);
  const { rows, total: named, next_before: next } = isRecord(body) ? body : {};
  const total = countedTotal(named);
  if (!Array.isArray(rows) || total !== named || !(next === null || typeof next === 'string'))
    throw new HubError('unavailable', 200);
  return { rows: rows.map(rowOf), nextBefore: next, truncated: false, total };
}
