// "Security activity" of the connected-agents settings (11-agent-access.md section 7): the user's account audit
// (`GET /v1/me/audit`) – sign-in, passkeys, recovery, agents, and every row written by a request of one of the user's
// agents – newest first in pages with the hub's total; rows as in the org audit (`monitoring/audit.ts`), the agent
// marker by `agent_id`.
import { type HubView, readViewed } from '../lists/view';
import { ACCOUNT_AUDIT, accountAuditTarget, AUDIT_PAGE, type AuditRow, parseAuditPage } from '../monitoring/audit';
import type { SignedClient } from '../net/signedFetch';
import { type ListPage, pageTotal } from '../org/pages';
import { isRecord } from '../registry';

/** One page of the account audit (`before`: the cursor of the previous page), newest first or in the `view` of the list
 *  page. */
export async function loadAccountAudit(
  client: Pick<SignedClient, 'request'>,
  before: string | null = null,
  limit = AUDIT_PAGE,
  view?: HubView,
): Promise<ListPage<AuditRow>> {
  return readViewed(client, ACCOUNT_AUDIT, view, before, async (asked) => {
    const body = await client.request(
      'GET',
      accountAuditTarget(before, limit, asked === null ? {} : { sort: asked.sort }),
    );
    const { rows, next } = parseAuditPage(body);
    return { rows: [...rows], nextBefore: next, truncated: false, ...(isRecord(body) && pageTotal(body)) };
  });
}
