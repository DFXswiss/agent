// Setting, changing and removing the unique name of an organization (ADR-2813, 06-web.md section 7.2), by an admin. A
// module of its own: the names themselves are read with the first load (`unique-name.ts`), this only with the page.
import { HubError, type SignedClient } from '../net/signedFetch';
import { isRecord } from '../registry';
import { refuse } from './batch';

/** The refusals of a name that `409 conflict` tells apart in `detail.reason`. */
const REASONS: readonly unknown[] = ['name_taken', 'names_limit'];

/**
 * `PUT /v1/orgs/{org}/unique-name` (admins): `name` as typed, null removes it. The hub alone judges the form. A name
 * that belongs or belonged to another org is refused as `name_taken`, one name too many as `names_limit`
 * (`OrgActionError`); every other failure keeps its own code.
 */
export async function setUniqueName(
  client: Pick<SignedClient, 'request'>,
  org: string,
  name: string | null,
): Promise<void> {
  try {
    await client.request('PUT', `/v1/orgs/${encodeURIComponent(org)}/unique-name`, { body: { unique_name: name } });
  } catch (error) {
    const reason = error instanceof HubError && isRecord(error.detail) ? error.detail.reason : null;
    if (REASONS.includes(reason)) refuse(reason as string);
    throw error;
  }
}
