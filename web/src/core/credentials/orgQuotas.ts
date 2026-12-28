// Model access and quotas of an organization (ADR-081 section 6, 03-api.md `GET /v1/orgs/{org}/quotas`): the caller's
// own subscription (its windows as `quotas.ts` reads them, since when it is not readable, the latest observed limit),
// whether the organization may use the operator's shared subscriptions and whether DFX access over OpenRouter is
// available. No count and no list of the shared ones: they are rows of "My subscriptions" (the hub's summary,
// `subscriptions/summary.ts`, ADR-091 section 3b); the `summary` and the `subscriptions` of a hub of an older release
// are ignored. "Not readable" is shown as such with the last observed limit time; nothing is estimated. An answer
// without the own part or the two flags is `unavailable` (a hub of an older release has no such route and answers
// `not_found`). The settings section "Model access and quotas" reads it.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { type QuotaBar, quotaBars } from './quotas';

/** The latest observed limit of a subscription (Unix ms). */
export interface Limited {
  readonly at: number;
  /** The release, null when the provider names none. */
  readonly until: number | null;
  readonly readable: boolean;
}

export interface OrgQuotas {
  readonly own: {
    readonly bars: readonly QuotaBar[];
    readonly unreadableSince: number | null;
    readonly limited: Limited | null;
  };
  readonly operator: { readonly granted: boolean };
  readonly platformAvailable: boolean;
}

/** `[well-formed, Unix ms]` of an optional time: null is well-formed, a malformed time is not. */
function when(value: unknown): readonly [boolean, number | null] {
  if (value === null || value === undefined) return [true, null];
  const parsed = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? [true, parsed] : [false, null];
}

function limited(value: unknown): Limited | null {
  if (!isRecord(value) || typeof value.readable !== 'boolean') return null;
  const [atOk, at] = when(value.at);
  const [untilOk, until] = when(value.until);
  return atOk && at !== null && untilOk ? { at, until, readable: value.readable } : null;
}

/** The answer of `GET /v1/orgs/{org}/quotas` (module comment). */
export function parseOrgQuotas(body: unknown): OrgQuotas {
  if (!isRecord(body)) throw new HubError('unavailable', 200);
  const { own, operator, platform } = body;
  if (!isRecord(own) || !isRecord(operator) || !isRecord(platform)) throw new HubError('unavailable', 200);
  if (typeof operator.granted !== 'boolean' || typeof platform.available !== 'boolean') {
    throw new HubError('unavailable', 200);
  }
  const since = isRecord(own.unreadable) ? when(own.unreadable.since)[1] : null;
  return {
    own: {
      bars: quotaBars(Array.isArray(own.windows) ? own.windows : []),
      unreadableSince: since,
      limited: limited(own.limited),
    },
    operator: { granted: operator.granted },
    platformAvailable: platform.available,
  };
}

/** `GET /v1/orgs/{org}/quotas`. */
export async function loadOrgQuotas(context: RequestsContext, org: string): Promise<OrgQuotas> {
  return parseOrgQuotas(await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/quotas`));
}
