// Whether the hub leads the pull requests of a workgroup (owner order of 2026-12-28; it replaces the feature switch
// `hub_leads_pulls`; the twin of the agent tool's command of the same setting): on, the hub switches the working mode
// `coordinator` on for the task of every open pull request of the workgroup and leads it to the merge; off, it
// switches the mode on for none. Without a row the setting is off (`set_at` null).
//
// - `loadHubLeads`: `GET /v1/workgroups/{wg}/hub-leads` (`wg:read`), checked by `parseHubLeads` (anything outside the
//   contract `contracts/api/workgroup-hub-leads.response.json` is `response_invalid`).
// - `setHubLeads`: `PUT /v1/workgroups/{wg}/hub-leads {enabled}` (an admin of the organization, refused on an archived
//   workgroup); the setting as it is now.
import { isRecord } from '../registry';
import { RequestError, type RequestsContext } from '../requests/client';

export interface HubLeads {
  readonly enabled: boolean;
  readonly setBy: string | null;
  readonly setAt: string | null;
}

const optionalText = (value: unknown): value is string | null => value === null || typeof value === 'string';

export function parseHubLeads(body: unknown): HubLeads {
  if (!isRecord(body)) throw new RequestError('response_invalid');
  const { enabled, set_by: setBy, set_at: setAt } = body;
  if (typeof enabled !== 'boolean' || !optionalText(setBy) || !optionalText(setAt)) {
    throw new RequestError('response_invalid');
  }
  return { enabled, setBy, setAt };
}

const path = (wg: string) => `/v1/workgroups/${encodeURIComponent(wg)}/hub-leads`;

export async function loadHubLeads(context: RequestsContext, wg: string): Promise<HubLeads> {
  return parseHubLeads(await context.client.request('GET', path(wg)));
}

export async function setHubLeads(context: RequestsContext, wg: string, enabled: boolean): Promise<HubLeads> {
  return parseHubLeads(await context.client.request('PUT', path(wg), { body: { enabled } }));
}
