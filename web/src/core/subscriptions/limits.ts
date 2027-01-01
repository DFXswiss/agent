// The history of the limits of one own subscription (SUB-LIMITS; twin of `agent-platform subscriptions limits`): each
// limit the hub made because the provider or the platform refused it or held it back, with which status, and what
// ended it. The hub reads every limit it made from its database at request time (`GET /v1/subscriptions/{id}/limits`,
// newest first or, with `sort=oldest`, oldest first, 50 a page with `next_cursor`) and names what ended each one; the
// browser computes nothing: it checks the answer and shows it as it is. A refusal the hub did not count makes no limit
// and is not listed. The provider's own error text is stored nowhere, so the status is all a limit says about the
// answer.
import { type HubView, readViewed } from '../lists/view';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';

/** The kinds of a limit (`agent_hub.models.limits`). */
export const LIMIT_KINDS = ['blocked', 'exhausted', 'deferred', 'refused_model', 'runner_refused'] as const;
export type LimitKind = (typeof LIMIT_KINDS)[number];

/** The statuses of the observation that made a limit; a refusal of the runner's own check has none. */
export const LIMIT_STATUSES = ['401', '403', '429', '402', 'model_not_in_plan'] as const;
export type LimitStatus = (typeof LIMIT_STATUSES)[number];

/** What ended a limit; `other_version`: it was made for a version the record does not hold, so it does not hold. */
export const END_CAUSES = ['until', 'reading', 'success', 'version', 'other_version'] as const;
export type EndCause = (typeof END_CAUSES)[number];

export interface LimitEnd {
  readonly cause: EndCause;
  /** Unix ms; null for a new version whose time the hub does not keep and for `other_version`. */
  readonly at: number | null;
}

export interface Limit {
  readonly id: string;
  /** Unix ms. */
  readonly at: number;
  readonly kind: LimitKind;
  readonly status: LimitStatus | null;
  readonly model: string | null;
  readonly reason: string | null;
  /** The record version the limit was made for (null for the primary record's). */
  readonly identity: string | null;
  /** Unix ms, null without a known end. */
  readonly until: number | null;
  readonly sessionId: string | null;
  readonly taskId: string | null;
  /** The user reads the session's workgroup: its organization and the device are named. */
  readonly readable: boolean;
  readonly orgId: string | null;
  readonly deviceId: string | null;
  /** Null while it holds. */
  readonly end: LimitEnd | null;
}

export interface LimitsPage {
  readonly primary: boolean;
  readonly limits: readonly Limit[];
  /** The cursor of the next page of the same order; null on the last one. */
  readonly nextCursor: string | null;
}

const invalid = (): HubError => new HubError('unavailable', 200);

function time(value: unknown): number {
  const parsed = typeof value === 'string' ? Date.parse(value) : NaN;
  if (!Number.isFinite(parsed)) throw invalid();
  return parsed;
}

const timeOrNull = (value: unknown): number | null => (value === null ? null : time(value));

function text(value: unknown): string {
  if (typeof value !== 'string' || value === '') throw invalid();
  return value;
}

const textOrNull = (value: unknown): string | null => (value === null ? null : text(value));

function oneOf<T extends string>(values: readonly T[], value: unknown): T {
  if (!values.includes(value as T)) throw invalid();
  return value as T;
}

function endOf(value: unknown): LimitEnd | null {
  if (value === null) return null;
  if (!isRecord(value)) throw invalid();
  return { cause: oneOf(END_CAUSES, value.cause), at: timeOrNull(value.at) };
}

function limitOf(value: unknown): Limit {
  if (!isRecord(value) || typeof value.readable !== 'boolean') throw invalid();
  return {
    id: text(value.id),
    at: time(value.at),
    kind: oneOf(LIMIT_KINDS, value.kind),
    status: value.status === null ? null : oneOf(LIMIT_STATUSES, value.status),
    model: textOrNull(value.model),
    reason: textOrNull(value.reason),
    identity: textOrNull(value.identity),
    until: timeOrNull(value.until),
    sessionId: textOrNull(value.session_id),
    taskId: textOrNull(value.task_id),
    readable: value.readable,
    orgId: textOrNull(value.org_id),
    deviceId: textOrNull(value.device_id),
    end: endOf(value.end),
  };
}

/** A page of the hub's answer, checked; a malformed answer is `unavailable`. */
export function parseLimits(body: unknown): LimitsPage {
  if (!isRecord(body) || !Array.isArray(body.limits) || typeof body.primary !== 'boolean') throw invalid();
  return { primary: body.primary, limits: body.limits.map(limitOf), nextCursor: textOrNull(body.next_cursor) };
}

/** The target of the read of a page of the subscription `id` (after `cursor`, the first page without one), with `view`
 *  in its order. */
export function limitsTarget(id: string, cursor: string | null, view: HubView | null = null): string {
  const path = `/v1/subscriptions/${encodeURIComponent(id)}/limits`;
  const query = new URLSearchParams({ ...(view !== null && { sort: view.sort }), ...(cursor !== null && { cursor }) });
  return query.size === 0 ? path : `${path}?${query.toString()}`;
}

/** A page of the limits of the user's subscription `id`; with `view` in its order, where the hub takes one
 *  (`core/lists/view.ts`). */
export async function loadLimits(
  context: RequestsContext,
  id: string,
  cursor: string | null,
  view?: HubView,
): Promise<LimitsPage & { readonly viewed?: boolean }> {
  return readViewed(context.client, limitsTarget(id, null), view, cursor, async (asked) =>
    parseLimits(await context.client.request('GET', limitsTarget(id, cursor, asked))),
  );
}
