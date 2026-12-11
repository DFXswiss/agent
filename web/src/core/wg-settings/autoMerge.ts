// The auto-merge switch of a workgroup (ADR-695 section 10 point 1, contracts/changes/ADR-695.md; the twin of the agent
// tool's `wg auto-merge`): whether the platform may merge pull requests of the workgroup at all, and the merge account
// it merges with (a company account of the organization, decision D4). Without a row the switch is off; nothing merges
// while it is off or names no merge account.
//
// - `loadAutoMerge`: `GET /v1/workgroups/{wg}/auto-merge` (`wg:read`), checked by `parseRelease` (anything outside the
//   contract is `response_invalid`).
// - `setAutoMerge`: `PUT /v1/workgroups/{wg}/auto-merge {enabled, identity_id}` (an admin of the organization; the hub
//   answers `403` to anybody else); the switch as it is now.
import { isRecord } from '../registry';
import { RequestError, type RequestsContext } from '../requests/client';

export interface AutoMergeRelease {
  readonly enabled: boolean;
  /** The merge account's identity record, null without one. */
  readonly identityId: string | null;
  readonly setBy: string | null;
  readonly setAt: string | null;
}

const optionalText = (value: unknown): value is string | null => value === null || typeof value === 'string';

export function parseRelease(body: unknown): AutoMergeRelease {
  if (!isRecord(body)) throw new RequestError('response_invalid');
  const { enabled, identity_id: identityId, set_by: setBy, set_at: setAt } = body;
  if (typeof enabled !== 'boolean' || !optionalText(identityId) || !optionalText(setBy) || !optionalText(setAt)) {
    throw new RequestError('response_invalid');
  }
  return { enabled, identityId, setBy, setAt };
}

const path = (wg: string) => `/v1/workgroups/${encodeURIComponent(wg)}/auto-merge`;

export async function loadAutoMerge(context: RequestsContext, wg: string): Promise<AutoMergeRelease> {
  return parseRelease(await context.client.request('GET', path(wg)));
}

export async function setAutoMerge(
  context: RequestsContext,
  wg: string,
  enabled: boolean,
  identityId: string | null,
): Promise<AutoMergeRelease> {
  return parseRelease(
    await context.client.request('PUT', path(wg), { body: { enabled, identity_id: identityId } }),
  );
}
