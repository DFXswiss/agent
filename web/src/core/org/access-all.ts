// The accounts and access of every member of an organization, for the list page of the members, which orders them by the
// hub's figures (ADR-1811; `access.ts`). The pages are read one after the other (`after`), at most `ACCESS_PAGES`; the
// totals and their state are those of the first.
import type { RequestsContext } from '../requests/client';
import { type AccessOverview, type AccessPage, type MemberAccessInfo, overview, readAccessPage } from './access';

/** The page size asked for (the hub's most for figures alone) and the most pages read in one load (10 000 members). */
export const ACCESS_PAGE = 50;
export const ACCESS_PAGES = 200;

export async function loadEveryAccess(context: RequestsContext, org: string): Promise<AccessOverview> {
  const members = new Map<string, MemberAccessInfo>();
  let first: AccessPage | null = null;
  let after: string | null = null;
  for (let number = 0; number < ACCESS_PAGES; number += 1) {
    const cursor: string = after === null ? '' : `&after=${encodeURIComponent(after)}`;
    const page = await readAccessPage(context, org, `&limit=${ACCESS_PAGE}${cursor}`);
    first ??= page;
    for (const row of page.members) members.set(row.userId, row);
    if (page.nextAfter === null) return overview(first, members, false);
    after = page.nextAfter;
  }
  return overview(first!, members, true);
}
