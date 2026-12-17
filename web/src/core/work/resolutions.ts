// The resolutions the status button offers (ADR-906 section 1; work package WM-08): a task takes one when it enters a
// done status, and the hub asks for one where a move names the condition `resolution_required` (WM-02). The list is
// the organization's (`GET /v1/orgs/{org}/resolutions`, org:member, a route of work management), live ones only, in
// the hub's order (position, then ID; at most 20 live ones, the hub's bound); the built-in resolution has no row and is
// the client's. The names are sealed (`resolution.profile`, `core/work/names.ts`). Read when the button asks for a
// resolution, never before.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';

/** The stored bound of resolutions per organization (ADR-906 section 1, Bounds): an answer holds at most this many. */
export const RESOLUTIONS_MAX = 100;

/** The IDs of the live resolutions of an answer in the hub's order; null when it is out of form. */
export function parseResolutions(body: unknown): string[] | null {
  if (!isRecord(body) || !Array.isArray(body.resolutions) || body.resolutions.length > RESOLUTIONS_MAX) return null;
  const found: string[] = [];
  for (const item of body.resolutions) {
    if (!isRecord(item) || typeof item.resolution_id !== 'string') return null;
    if (item.archived_at == null) found.push(item.resolution_id);
  }
  return found;
}

/** Reads the live resolutions of `org` (module comment). */
export async function loadResolutions(context: Pick<TasksContext, 'client'>, org: string): Promise<string[]> {
  const body = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/resolutions`);
  const found = parseResolutions(body);
  if (found === null) throw new HubError('unavailable', 200);
  return found;
}
