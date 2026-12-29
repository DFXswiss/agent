// How many members an organization has (`GET /v1/orgs/{org}/members/count`, 03-api.md section 4.3), counted by the hub:
// the number of the link below the first ten members (06-web.md section 12.3c C3). The members themselves come with the
// verified log.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { pageTotal } from './pages';

/** The hub's number of the members of `org` (above `COUNTED_MAX` it says "more than" that), null when it names none. */
export async function loadMemberTotal(context: Pick<RequestsContext, 'client'>, org: string): Promise<number | null> {
  const body = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/members/count`);
  if (!isRecord(body)) throw new HubError('unavailable', 200);
  return pageTotal(body).total ?? null;
}
