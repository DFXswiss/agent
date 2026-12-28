// The organizations of the user that hold a task by its urgency now (ADR-1148 section 7.3), page by page: `GET
// /v1/me/subscriptions/summary?part=urgency_holds&limit=&before=`, the most held tasks first, with the hub's number of
// them. The hub makes the page after the request, as every summary (`ordered`).
import { HubError } from '../net/signedFetch';
import { type ListPage, pageTotal } from '../org/pages';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { type OrgHolds, orgHolds } from '../urgency/hold';
import { ordered } from './orders';

const PATH = '/v1/me/subscriptions/summary?part=urgency_holds';

/** The page after the cursor `before` (null: the first one), at most `limit` organizations; it is asked for until
 *  `live` is false. */
export async function readOrgHolds(
  context: RequestsContext,
  before: string | null,
  limit: number,
  live: () => boolean = () => true,
): Promise<ListPage<OrgHolds>> {
  const from = before === null ? '' : `&before=${encodeURIComponent(before)}`;
  const body = await ordered(context, `${PATH}&limit=${limit}${from}`, live);
  if (!isRecord(body) || !Array.isArray(body.entries)) throw new HubError('unavailable', 200);
  const next = body.next_before;
  return {
    rows: orgHolds(body.entries),
    nextBefore: typeof next === 'string' ? next : null,
    truncated: false,
    ...pageTotal(body),
  };
}
