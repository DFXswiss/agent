// Model access and quotas of an organization (ADR-081 section 6, 03-api.md `GET /v1/orgs/{org}/quotas`): the caller's
// own subscription (its windows as `quotas.ts` reads them, since when it is not readable, the latest observed limit),
// the operator's subscriptions when the organization may use them (per subscription its label, state, whether its
// quota is readable, the used share of its binding window, the reset, the latest observed limit and its end), whether
// DFX access over OpenRouter is available. No count: the one count of the subscriptions is the provider line of "My
// subscriptions" (the hub's summary, `subscriptions/summary.ts`, ADR-091 section 3b); the `summary` of a hub of an older
// release is ignored. "Not readable" is shown as such with the last observed limit time; nothing is estimated. Malformed
// rows are left out; an answer without the own part or the two flags is `unavailable` (a hub of an older release has no
// such route and answers `not_found`). The settings section "Model access and quotas" reads it; "My subscriptions" gets
// the entries of the token files inside the summary and parses each with `operatorSubscription`.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { type QuotaBar, quotaBars } from './quotas';

/** The states of an operator subscription (`operator_quota` of ADR-081 section 6). */
export const SUBSCRIPTION_STATES = ['usable', 'exhausted', 'blocked', 'deferred', 'ignored'] as const;

/** The latest observed limit of a subscription (Unix ms). */
export interface Limited {
  readonly at: number;
  /** The release, null when the provider names none. */
  readonly until: number | null;
  readonly readable: boolean;
}

export interface OperatorSubscription {
  /** The file name the operator chose. */
  readonly label: string;
  /** The provider family (`claude`): `providerName` names it; null when the hub names none (an older one, and the entry
   *  of an account of the summary, whose account names it). */
  readonly provider: string | null;
  /** One of `SUBSCRIPTION_STATES`; a newer hub may send another one (shown generically). */
  readonly state: string;
  readonly readable: boolean;
  readonly usedPercent: number | null;
  /** What is left of its fullest window, as the hub computed it at its answer (owner rule 2026-12-10); null without a
   *  window and from an older hub. */
  readonly freePercent: number | null;
  /** The time the page names (the hub's choice): an exhausted one's release, else the reset; null when unknown. */
  readonly releaseAt: number | null;
  readonly resetsAt: number | null;
  readonly limitedAt: number | null;
  readonly until: number | null;
  readonly fetchedAt: number | null;
  /** For using Fable only (ADR-091 section 3a): the fullest of the 5 hours, the week and the week of Fable, its reset
   *  and the release of those windows when one is used up; null from an older hub or when malformed. */
  readonly fable: FableFullest | null;
}

export interface FableFullest {
  readonly usedPercent: number | null;
  readonly resetsAt: number | null;
  readonly release: number | null;
}

function fableFullest(value: unknown): FableFullest | null {
  if (!isRecord(value)) return null;
  const used = value.used_percent ?? null;
  if (used !== null && (typeof used !== 'number' || !Number.isFinite(used) || used < 0)) return null;
  const [resetsOk, resetsAt] = when(value.resets_at);
  const [releaseOk, release] = when(value.release);
  return resetsOk && releaseOk ? { usedPercent: used, resetsAt, release } : null;
}

export interface OrgQuotas {
  readonly own: {
    readonly bars: readonly QuotaBar[];
    readonly unreadableSince: number | null;
    readonly limited: Limited | null;
  };
  readonly operator: { readonly granted: boolean; readonly subscriptions: readonly OperatorSubscription[] };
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

/** One operator subscription, or null when it is malformed. */
export function operatorSubscription(value: unknown): OperatorSubscription | null {
  if (!isRecord(value) || typeof value.label !== 'string' || value.label === '') return null;
  if (typeof value.state !== 'string' || typeof value.readable !== 'boolean') return null;
  const used = value.used_percent ?? null;
  if (used !== null && (typeof used !== 'number' || !Number.isFinite(used) || used < 0)) return null;
  const free = value.free_percent ?? null;
  if (free !== null && (typeof free !== 'number' || !Number.isFinite(free) || free < 0 || free > 100)) return null;
  const times = [value.resets_at, value.limited_at, value.until, value.fetched_at, value.release_at].map(when);
  if (!times.every(([ok]) => ok)) return null;
  const [resetsAt, limitedAt, until, fetchedAt, releaseAt] = times.map(([, at]) => at);
  return {
    label: value.label,
    provider: typeof value.provider === 'string' ? value.provider : null,
    state: value.state,
    readable: value.readable,
    usedPercent: used,
    freePercent: free,
    releaseAt: releaseAt!,
    resetsAt: resetsAt!,
    limitedAt: limitedAt!,
    until: until!,
    fetchedAt: fetchedAt!,
    fable: fableFullest(value.fable),
  };
}

/** The answer of `GET /v1/orgs/{org}/quotas` (module comment). */
export function parseOrgQuotas(body: unknown): OrgQuotas {
  if (!isRecord(body)) throw new HubError('unavailable', 200);
  const { own, operator, platform } = body;
  if (!isRecord(own) || !isRecord(operator) || !isRecord(platform)) throw new HubError('unavailable', 200);
  if (typeof operator.granted !== 'boolean' || typeof platform.available !== 'boolean') {
    throw new HubError('unavailable', 200);
  }
  const subscriptions = Array.isArray(operator.subscriptions) ? operator.subscriptions : [];
  const since = isRecord(own.unreadable) ? when(own.unreadable.since)[1] : null;
  return {
    own: {
      bars: quotaBars(Array.isArray(own.windows) ? own.windows : []),
      unreadableSince: since,
      limited: limited(own.limited),
    },
    operator: {
      granted: operator.granted,
      subscriptions: subscriptions.map(operatorSubscription).filter((row) => row !== null),
    },
    platformAvailable: platform.available,
  };
}

/** `GET /v1/orgs/{org}/quotas`. */
export async function loadOrgQuotas(context: RequestsContext, org: string): Promise<OrgQuotas> {
  return parseOrgQuotas(await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/quotas`));
}

/** What is left of a subscription's binding window for a meter: 0…1, the hub's `free_percent` as it is (owner rule
 *  2026-12-10: never computed on the browser's clock); null when the hub names none. */
export const subscriptionShare = (row: OperatorSubscription): number | null =>
  row.freePercent === null ? null : row.freePercent / 100;
