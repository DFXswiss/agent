// Who used how much of which subscription (ADR-103; twin of `agent_platform/subscriptions.py` `subscriptions usage`):
// `GET /v1/me/subscriptions/usage?period=five_hour|week|range[&since&until]`.
//
// - `five_hour` / `week`: the running window of each subscription as its newest reading names it; `measured` carries
//   the window's used share, its reset and the time of the reading, null when there is no such reading (then the last
//   5 hours or 7 days count and no share of the quota can be estimated).
// - `range`: a span the user chooses (at most 92 days); the provider measures no quota for it, so `measured` is null.
//
// Per person the hub counts requests, input, output, cache read and cache write tokens, their sum and the sessions,
// the person's share of the tokens on that subscription and `estimatedPercent` = that share times the measured use.
// The provider measures the quota per subscription only, so this is an estimate and always shown as such.
// A subscription of the caller lists every person and the total; one of the caller's workspace (`workspace`, ADR-896:
// another owner's the caller's sessions may use through the caller's organizations) every person of those
// organizations' use and the total; any other subscription of another owner the caller used lists the caller's own row
// only (`total` null). An entry of another owner carries its address sealed for one of the caller's organizations
// (`address`, ADR-1892 section 6e); else numbers only, no content. A malformed answer is `unavailable`; a malformed
// subscription, person or session row is left out (nothing is shown twice). Asked for one subscription
// (`&subscription=`, ADR-103 section 8), the hub lists per person every session that used it in the span (`bySession`,
// ADR-103 section 5; without that parameter none): session and task, whether the caller reads
// the task's workgroup (then its title may be opened), the first and the last use and the person's tokens in it.
//
// Per person across every subscription (`people`, `peopleTotal`; the owner's decision of 2026-12-11) the hub computes
// the consumption in percent of one subscription's quota (`quotaPercent`: the sum of the person's estimated shares;
// 100 = one full window of one subscription), its share of everybody's consumption and of everybody's tokens, and the
// subscriptions the person used as the detail; the page shows them as they come, in the hub's order. With `&people=`
// the hub answers with the first people alone, each with at most ten subscriptions, and with the number of the entries
// and of the unused ones instead of the entries (LISTS-ADMIN): what the overview shows.
//
// A chosen span is ordered and its answer fetched (`orders.ts`, SUB-USAGE-ORDER): it can cover 92 days, more than one
// request may work on.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { ordered } from './orders';
import { formatCompactCount } from '../i18n/format';
import type { Locale } from '../i18n/locale';
import { hubAddress, type SealedAddress } from './addresses';

export const PERIODS = ['five_hour', 'week', 'range'] as const;
export type UsagePeriod = (typeof PERIODS)[number];
/** The longest span of `range` the hub answers. */
export const MAX_DAYS = 92;
const DAY_MS = 86_400_000;

export interface UsageFigures {
  readonly requests: number;
  readonly inputTokens: number;
  readonly outputTokens: number;
  readonly cacheReadTokens: number;
  readonly cacheWriteTokens: number;
  readonly tokens: number;
  readonly sessions: number;
}

/** One session's use of the subscription by the person in the span (ADR-103 section 5). */
export interface SessionUse extends TokenFigures {
  readonly sessionId: string;
  /** Null: the hub no longer has the session. */
  readonly taskId: string | null;
  /** The caller reads the session's workgroup: the task's title may be opened. */
  readonly readable: boolean;
  /** The session's workgroup and organization where `readable`, else null. */
  readonly wgId: string | null;
  readonly orgId: string | null;
  /** Unix ms: the start of the first and the end of the last five-minute slot with a request. */
  readonly firstAt: number;
  readonly lastAt: number;
}

export interface PersonUsage extends UsageFigures {
  readonly userId: string;
  /** 0..1: the person's share of all tokens on the subscription in the span. */
  readonly tokenShare: number;
  /** The estimated share of the quota in percent, null without a measured window. */
  readonly estimatedPercent: number | null;
  /** The person's sessions on the subscription, the latest use first (only when asked for one subscription). */
  readonly bySession: readonly SessionUse[];
  /** More sessions than were asked for, or than the hub lists (500): the oldest uses were cut. */
  readonly bySessionTruncated: boolean;
}

export interface Measured {
  readonly usedPercent: number;
  /** Unix ms. */
  readonly resetsAt: number;
  /** Unix ms of the reading. */
  readonly fetchedAt: number;
}

export interface SubscriptionUsage {
  readonly subscriptionId: string;
  readonly ownerId: string;
  /** The address of another owner's subscription, sealed for one of the caller's organizations; null for an own one,
   *  whose record the caller opens. */
  readonly address: SealedAddress | null;
  readonly primary: boolean;
  /** The provider family (`claude`, `openai`): `providerName` names it; null when the hub names none (an older one). */
  readonly provider: string | null;
  /** The caller owns it (every person and the total are listed). */
  readonly own: boolean;
  /** A subscription of the caller's workspace (ADR-896): another owner's that the caller's sessions may use through
   *  the caller's organizations; every person of those organizations' use and the total are listed. */
  readonly workspace: boolean;
  /** Unix ms. */
  readonly since: number;
  /** Unix ms. */
  readonly until: number;
  readonly measured: Measured | null;
  readonly total: UsageFigures | null;
  readonly people: readonly PersonUsage[];
}

/** One subscription a person used, with the person's figures of it (the detail of a person). */
export interface PersonSubscription {
  readonly subscriptionId: string;
  /** The provider family as in `SubscriptionUsage.provider`; null when the hub names none (an older one). */
  readonly provider: string | null;
  /** The sealed address of one of another owner in an answer to `people`, which holds no entry (ADR-1892 section 6e);
   *  null for an own one, in a whole answer and from an older hub. */
  readonly address: SealedAddress | null;
  readonly tokens: number;
  /** 0..1: the person's share of the tokens on that subscription. */
  readonly tokenShare: number;
  /** The person's estimated share of that subscription's quota in percent, null without a measured window. */
  readonly estimatedPercent: number | null;
}

/** One person across every subscription of the answer (the owner's decision of 2026-12-11), as the hub computes it. */
export interface PersonOverall extends UsageFigures {
  readonly userId: string;
  /** The consumption in percent of one subscription's quota (100 = one full window of one subscription), null without
   *  a measured window (always for a chosen span). */
  readonly quotaPercent: number | null;
  /** 0..1: the person's share of everybody's consumption, null with `quotaPercent` null. */
  readonly quotaShare: number | null;
  /** 0..1: the person's share of everybody's tokens. */
  readonly tokenShare: number;
  /** The subscriptions the person used, the largest estimated share first (at most ten in an answer to `people`). */
  readonly subscriptions: readonly PersonSubscription[];
  /** How many the person used. */
  readonly subscriptionsTotal: number;
}

/** The figures of every person together. */
export interface PeopleTotal extends UsageFigures {
  readonly people: number;
  readonly quotaPercent: number | null;
}

export interface UsageAnswer {
  readonly period: UsagePeriod;
  /** The entries; none in an answer to `people`. */
  readonly subscriptions: readonly SubscriptionUsage[];
  /** How many entries the period has, and how many of them nobody used. */
  readonly subscriptionsTotal: number;
  readonly subscriptionsUnused: number;
  /** The people, the most consumed first (the hub's order). */
  readonly people: readonly PersonOverall[];
  readonly peopleTotal: PeopleTotal;
}

const time = (value: unknown): number | null => {
  const parsed = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : null;
};

const count = (value: unknown): number | null =>
  typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : null;

const share = (value: unknown, most: number): number | null =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= most ? value : null;

type TokenFigures = Omit<UsageFigures, 'sessions'>;

function tokenFigures(value: Record<string, unknown>): TokenFigures | null {
  const found = {
    requests: count(value.requests),
    inputTokens: count(value.input_tokens),
    outputTokens: count(value.output_tokens),
    cacheReadTokens: count(value.cache_read_tokens),
    cacheWriteTokens: count(value.cache_write_tokens),
    tokens: count(value.tokens),
  };
  return Object.values(found).every((item) => item !== null) ? (found as TokenFigures) : null;
}

function figures(value: Record<string, unknown>): UsageFigures | null {
  const found = tokenFigures(value);
  const sessions = count(value.sessions);
  return found === null || sessions === null ? null : { ...found, sessions };
}

function sessionUse(value: unknown): SessionUse | null {
  if (!isRecord(value) || typeof value.session_id !== 'string' || typeof value.readable !== 'boolean') return null;
  const found = tokenFigures(value);
  const [firstAt, lastAt] = [time(value.first_at), time(value.last_at)];
  const idOrNull = (item: unknown) =>
    item === null || item === undefined ? null : typeof item === 'string' ? item : undefined;
  const [taskId, wgId, orgId] = [idOrNull(value.task_id), idOrNull(value.wg_id), idOrNull(value.org_id)];
  if (found === null || firstAt === null || lastAt === null || value.task_id === undefined) return null;
  if (taskId === undefined || wgId === undefined || orgId === undefined) return null;
  return { ...found, sessionId: value.session_id, taskId, readable: value.readable, wgId, orgId, firstAt, lastAt };
}

function person(value: unknown): PersonUsage | null {
  if (!isRecord(value) || typeof value.user_id !== 'string') return null;
  const found = figures(value);
  const tokenShare = share(value.token_share, 1);
  const estimated = value.estimated_percent === null ? null : share(value.estimated_percent, 1000);
  if (found === null || tokenShare === null || (value.estimated_percent !== null && estimated === null)) return null;
  // a malformed session row is left out, as a malformed person is (module comment)
  const rows = Array.isArray(value.by_session) ? value.by_session : [];
  const bySession = rows.flatMap((item) => {
    const use = sessionUse(item);
    return use === null ? [] : [use];
  });
  return {
    ...found,
    userId: value.user_id,
    tokenShare,
    estimatedPercent: estimated,
    bySession,
    bySessionTruncated: value.by_session_truncated === true,
  };
}

function measured(value: unknown): Measured | null {
  if (!isRecord(value)) return null;
  const usedPercent = share(value.used_percent, 1000);
  const resetsAt = time(value.resets_at);
  const fetchedAt = time(value.fetched_at);
  return usedPercent === null || resetsAt === null || fetchedAt === null ? null : { usedPercent, resetsAt, fetchedAt };
}

function subscription(value: unknown): SubscriptionUsage | null {
  if (!isRecord(value) || typeof value.subscription_id !== 'string' || typeof value.owner_id !== 'string') return null;
  const since = time(value.since);
  const until = time(value.until);
  if (since === null || until === null || typeof value.own !== 'boolean' || !Array.isArray(value.people)) return null;
  const total = isRecord(value.total) ? figures(value.total) : null;
  const seen = new Set<string>();
  const people = value.people.flatMap((item) => {
    const found = person(item);
    if (found === null || seen.has(found.userId)) return [];
    seen.add(found.userId);
    return [found];
  });
  // an older hub sends no `workspace`: none
  const workspace = !value.own && value.workspace === true;
  return {
    subscriptionId: value.subscription_id,
    ownerId: value.owner_id,
    address: value.own ? null : hubAddress(value.address),
    primary: value.primary === true,
    // an older hub names none, whatever program the record is of: never guessed
    provider: typeof value.provider === 'string' ? value.provider : null,
    own: value.own,
    workspace,
    since,
    until,
    measured: measured(value.measured),
    total: value.own || workspace ? total : null,
    people,
  };
}

/** A consumption in percent of one subscription's quota: a number of at least 0 or null; undefined when malformed. */
function quota(value: unknown): number | null | undefined {
  if (value === null) return null;
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : undefined;
}

function personSubscription(value: unknown): PersonSubscription | null {
  if (!isRecord(value) || typeof value.subscription_id !== 'string') return null;
  const tokens = count(value.tokens);
  const tokenShare = share(value.token_share, 1);
  const estimated = value.estimated_percent === null ? null : share(value.estimated_percent, 1000);
  if (tokens === null || tokenShare === null || (value.estimated_percent !== null && estimated === null)) return null;
  return {
    subscriptionId: value.subscription_id,
    provider: typeof value.provider === 'string' ? value.provider : null,
    address: hubAddress(value.address),
    tokens,
    tokenShare,
    estimatedPercent: estimated,
  };
}

function personOverall(value: unknown): PersonOverall | null {
  if (!isRecord(value) || typeof value.user_id !== 'string' || !Array.isArray(value.subscriptions)) return null;
  const found = figures(value);
  const quotaPercent = quota(value.quota_percent);
  const quotaShare = value.quota_share === null ? null : share(value.quota_share, 1);
  const tokenShare = share(value.token_share, 1);
  if (found === null || quotaPercent === undefined || tokenShare === null) return null;
  if (value.quota_share !== null && quotaShare === null) return null;
  // a malformed subscription of the detail is left out, as a malformed person is (module comment)
  const subscriptions = value.subscriptions.flatMap((item) => {
    const use = personSubscription(item);
    return use === null ? [] : [use];
  });
  // only an answer that cuts the list names its number
  const subscriptionsTotal = count(value.subscriptions_total) ?? subscriptions.length;
  return { ...found, userId: value.user_id, quotaPercent, quotaShare, tokenShare, subscriptions, subscriptionsTotal };
}

function peopleTotal(value: unknown): PeopleTotal | null {
  if (!isRecord(value)) return null;
  const found = figures(value);
  const people = count(value.people);
  const quotaPercent = quota(value.quota_percent);
  return found === null || people === null || quotaPercent === undefined ? null : { ...found, people, quotaPercent };
}

/** The checked answer (module comment); without the people or their total it is `unavailable`. */
export function parseUsage(body: unknown): UsageAnswer {
  if (
    !isRecord(body) ||
    !Array.isArray(body.subscriptions) ||
    !Array.isArray(body.people) ||
    !PERIODS.includes(body.period as UsagePeriod)
  ) {
    throw new HubError('unavailable', 200);
  }
  const total = peopleTotal(body.people_total);
  if (total === null) throw new HubError('unavailable', 200);
  const seen = new Set<string>();
  const subscriptions = body.subscriptions.flatMap((item) => {
    const found = subscription(item);
    if (found === null || seen.has(found.subscriptionId)) return [];
    seen.add(found.subscriptionId);
    return [found];
  });
  const named = new Set<string>();
  const people = body.people.flatMap((item) => {
    const found = personOverall(item);
    if (found === null || named.has(found.userId)) return [];
    named.add(found.userId);
    return [found];
  });
  return {
    period: body.period as UsagePeriod,
    subscriptions,
    // the whole answer names no number beside its rows
    subscriptionsTotal: count(body.subscriptions_total) ?? subscriptions.length,
    subscriptionsUnused:
      count(body.subscriptions_unused) ?? subscriptions.filter((item) => item.people.length === 0).length,
    people,
    peopleTotal: total,
  };
}

/** A local calendar day `YYYY-MM-DD` as Unix ms of its local midnight, null when it is no day. */
export function dayStart(day: string): number | null {
  const match = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/.exec(day);
  if (match === null) return null;
  const at = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3])).getTime();
  return Number.isFinite(at) && new Date(at).getDate() === Number(match[3]) ? at : null;
}

/** The local calendar day of `at` as `YYYY-MM-DD`. */
export function dayOf(at: number): string {
  const date = new Date(at);
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** The span of the days `from` to `to` (both included, local time), or null when it is not a valid span of at most
 *  `MAX_DAYS`. */
export function rangeOf(from: string, to: string): { readonly since: number; readonly until: number } | null {
  const since = dayStart(from);
  const last = dayStart(to);
  if (since === null || last === null) return null;
  const next = new Date(last);
  next.setDate(next.getDate() + 1); // the next local midnight, also across a change of the clock
  const until = next.getTime();
  return until > since && until - since <= MAX_DAYS * DAY_MS ? { since, until } : null;
}

/** The request target of a period (`range` needs the span), of one subscription with the sessions of its people, at most
 *  `sessions` of each (without it as many as the hub lists), or of the first `people` alone. */
export function usageTarget(
  period: UsagePeriod,
  span?: { readonly since: number; readonly until: number },
  subscription?: string,
  sessions?: number,
  people?: number,
): string {
  const params = new URLSearchParams({ period });
  if (subscription !== undefined) params.set('subscription', subscription);
  if (subscription !== undefined && sessions !== undefined) params.set('by_session', String(sessions));
  if (subscription === undefined && people !== undefined) params.set('people', String(people));
  if (period === 'range' && span !== undefined) {
    params.set('since', new Date(span.since).toISOString());
    params.set('until', new Date(span.until).toISOString());
  }
  return `/v1/me/subscriptions/usage?${params.toString()}`;
}

/** Whether the hub refused a query parameter it does not know: it names no pointer then, for a wrong value it does. */
const unknownParameter = (error: unknown): boolean =>
  error instanceof HubError && error.code === 'request_invalid' && error.detail === null;

/** The hub's answer of a period, of one `subscription` alone with the sessions of its people; a chosen span is ordered
 *  (module comment) until `live` is false. An older hub refuses a parameter it does not know and is asked once more
 *  without it: one before SUB-USAGE-ORDER without the order, one that counts no sessions without that number, one
 *  before SUB-USAGE-SESSIONS, which lists the sessions of
 *  every subscription, without `subscription`; the page finds its subscription in the full answer. With `people` the
 *  answer holds the first people alone; there is no second question without it: the client comes with its hub. */
export async function loadUsage(
  context: RequestsContext,
  period: UsagePeriod,
  span?: { readonly since: number; readonly until: number },
  subscription?: string,
  live: () => boolean = () => true,
  sessions?: number,
  people?: number,
): Promise<UsageAnswer> {
  const target = usageTarget(period, span, subscription, sessions, people);
  const asks: (() => Promise<unknown>)[] = [
    ...(period === 'range' ? [() => ordered(context, target, live, 'new')] : []),
    () => context.client.request('GET', target),
    ...(subscription === undefined || sessions === undefined
      ? []
      : [() => context.client.request('GET', usageTarget(period, span, subscription))]),
    ...(subscription === undefined ? [] : [() => context.client.request('GET', usageTarget(period, span))]),
  ];
  for (let turn = 0; ; turn += 1) {
    try {
      return parseUsage(await asks[turn]!());
    } catch (error) {
      if (turn === asks.length - 1 || !unknownParameter(error)) throw error;
    }
  }
}

/** A token count as a short number of the locale (`12.3K`, `4.1M`), grouped like the chart axis (German "2.500"),
 *  through the cached formats of `formatCompactCount` (ADR-086). */
export function formatTokens(value: number, locale: Locale): string {
  return formatCompactCount(value, locale);
}
