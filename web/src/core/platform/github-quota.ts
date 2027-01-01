// The GitHub quota over time (06-web.md section 4.0; the owner's order of 2026-12-27): `GET /v1/platform/github-quota`
// and `GET /v1/platform/github-quota/identities`, for platform admins only. Per GitHub identity the platform uses the
// lowest share of its hourly quota left in each step of the period, its current figure and the requests held back for
// it; of all identities the product of their free shares now. Every figure and every order is the hub's: the browser puts the
// hub's pages one after the other, computes, sorts and compares nothing and asks no other source (E-101).
import type { ChartData } from '../monitoring/series';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';

export const QUOTA_KINDS = ['installation', 'app', 'account', 'key'] as const;
export type QuotaKind = (typeof QUOTA_KINDS)[number];
/** Whether the hub's kept figures are the current ones: they are, no identity has a live window, a window they count has
 *  ended and they are worked out again within seconds, or the hub has not worked them out for a minute. */
export const KEPT_STATES = ['current', 'none', 'renewing', 'behind'] as const;
export type KeptState = (typeof KEPT_STATES)[number];
/** The orders the hub gives the full list in; the first one is its default. */
export const QUOTA_SORTS = ['scarcest', 'name'] as const;
export type QuotaSort = (typeof QUOTA_SORTS)[number];

/** What the hub knows a GitHub identity by. */
export interface QuotaIdentity {
  readonly identity: string;
  readonly kind: QuotaKind;
  /** The slug of the App; null for an account, a token or an unknown App. */
  readonly app: string | null;
  /** The login of the GitHub account; null when the hub does not know it. */
  readonly account: string | null;
}

/** One GitHub identity with its current figure. */
export interface QuotaRowItem extends QuotaIdentity {
  /** The live window: the share left in percent and its reset (Unix ms); null while neither an executor nor
   *  the hub's own clients have one. */
  readonly now: { readonly percent: number; readonly resetAt: number } | null;
}

/** One GitHub identity with its share left per step. */
export interface QuotaLine extends QuotaIdentity {
  /** Percent; null in a step without a word of GitHub. */
  readonly values: readonly (number | null)[];
}

/** The free share of all identities now, as the hub keeps it. */
export interface FreeQuota {
  /** The product of the free shares of all identities with a live window, in percent; 0 when one of them is used up. */
  readonly percent: number;
  /** The identities whose requests go out now, of those with a live window. */
  readonly usable: number;
  readonly live: number;
  /** When the scarcest identity is full again (Unix ms). */
  readonly resetAt: number;
}

export interface Kept {
  readonly state: KeptState;
  /** When the hub last worked the figures out (Unix ms); null while it never did. */
  readonly asOf: number | null;
  /** When `state` stops being the one that applies, on this browser's clock (Unix ms); null exactly for `behind`. */
  readonly until: number | null;
  /** The state that applies from `until` on, as the hub names it; null exactly for `behind`. */
  readonly then: KeptState | null;
}

export interface GitHubQuota {
  /** The start of every step in Unix seconds. */
  readonly times: readonly number[];
  /** By name, as the hub orders them. */
  readonly lines: readonly QuotaLine[];
  readonly kept: Kept;
  /** Null exactly while `kept.state` is not `current`. */
  readonly free: FreeQuota | null;
  /** The requests held back for the quota in the period, of all identities. */
  readonly held: number;
  /** The first ten identities in the hub's order, the scarcest first, and whether more follow. */
  readonly overview: { readonly identities: readonly QuotaRowItem[]; readonly more: boolean };
}

/** One page of the hub: `after` with `to` asks for the next one of the same window, null on the last. All but its lines
 *  are the hub's figures of all identities. */
export interface QuotaPage extends GitHubQuota {
  readonly to: string;
  readonly after: string | null;
}

/** Every identity of the period in one order of the hub. */
export interface QuotaIdentities {
  readonly kept: Kept;
  readonly identities: readonly QuotaRowItem[];
}

const malformed = (): never => {
  throw new HubError('unavailable', 200);
};

const isCount = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
const isPercent = (value: unknown): value is number => typeof value === 'number' && value >= 0 && value <= 100;
const isName = (value: unknown): value is string | null => value === null || typeof value === 'string';
const stateOf = (value: unknown): KeptState =>
  (KEPT_STATES as readonly unknown[]).includes(value) ? (value as KeptState) : malformed();

function timeOf(value: unknown): number {
  const at = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(at) ? at : malformed();
}

function nowOf(value: unknown): QuotaRowItem['now'] {
  if (value === null) return null;
  if (!isRecord(value) || !isPercent(value.percent)) return malformed();
  return { percent: value.percent, resetAt: timeOf(value.reset_at) };
}

/** The free share: of at least one live window, of which no more are usable than live. */
function freeOf(value: unknown): FreeQuota | null {
  const now = nowOf(value);
  if (now === null) return null;
  const { usable, live } = value as Record<string, unknown>;
  return isCount(usable) && isCount(live) && live > 0 && usable <= live ? { ...now, usable, live } : malformed();
}

/** The hub's word on its kept figures. How long it holds is the hub's `valid_until` seen from its own clock at the answer,
 *  counted here from `askedAt`, before the request went out: so it never holds too long, whatever this clock says. */
function keptOf(value: unknown, askedAt: number): Kept {
  if (!isRecord(value)) return malformed();
  const state = stateOf(value.state);
  const readAt = timeOf(value.read_at);
  // only a pass of the job ends "behind", and only a job that never ran has no time
  if (state === 'behind' && value.valid_until === null && value.then === null)
    return { state, asOf: value.as_of === null ? null : timeOf(value.as_of), until: null, then: null };
  if (state === 'behind') return malformed();
  const until = askedAt + timeOf(value.valid_until) - readAt;
  return { state, asOf: timeOf(value.as_of), until, then: stateOf(value.then) };
}

function identityOf(value: unknown): QuotaIdentity {
  if (
    !isRecord(value) ||
    typeof value.identity !== 'string' ||
    !(QUOTA_KINDS as readonly unknown[]).includes(value.kind) ||
    !isName(value.app) ||
    !isName(value.account)
  )
    return malformed();
  return { identity: value.identity, kind: value.kind as QuotaKind, app: value.app, account: value.account };
}

const rowOf = (value: unknown): QuotaRowItem => ({
  ...identityOf(value),
  now: nowOf((value as Record<string, unknown>).now),
});

function lineOf(value: unknown, steps: number): QuotaLine {
  const identity = identityOf(value);
  const { values } = value as Record<string, unknown>;
  if (!Array.isArray(values) || values.length !== steps || !values.every((item) => item === null || isPercent(item)))
    return malformed();
  return { ...identity, values: values as (number | null)[] };
}

/** One page of the hub's answer to a request of `askedAt` (Unix ms); a malformed one is `unavailable`. */
export function parseGitHubQuota(body: unknown, askedAt: number): QuotaPage {
  if (
    !isRecord(body) ||
    typeof body.to !== 'string' ||
    !Array.isArray(body.times) ||
    !body.times.every(isCount) ||
    !Array.isArray(body.lines) ||
    !isCount(body.held) ||
    !isRecord(body.overview) ||
    !Array.isArray(body.overview.identities) ||
    typeof body.overview.more !== 'boolean' ||
    !isName(body.next_after)
  )
    return malformed();
  const times = body.times as number[];
  const lines = body.lines.map((line: unknown) => lineOf(line, times.length));
  const [kept, free] = [keptOf(body.kept, askedAt), freeOf(body.free)];
  // a figure stands beside "current" alone: no other state has one, and this one always has
  if ((free !== null) !== (kept.state === 'current')) return malformed();
  const overview = { identities: body.overview.identities.map(rowOf), more: body.overview.more };
  return { times, lines, kept, free, held: body.held, overview, to: body.to, after: body.next_after };
}

/** One page of the full list, asked for at `askedAt`; a malformed one is `unavailable`. */
export function parseQuotaIdentities(
  body: unknown,
  askedAt: number,
): QuotaIdentities & { readonly after: string | null } {
  if (!isRecord(body) || !Array.isArray(body.identities) || !isName(body.next_after)) return malformed();
  return { kept: keptOf(body.kept, askedAt), identities: body.identities.map(rowOf), after: body.next_after };
}

/** How often a read begins: once more when the hub no longer keeps the order its first page was of. */
const READS = 2;

/** Every page from `first` on, each asked for by the one before it. `after` names the hub's order of the first page, so
 *  all of them are of that one, whatever the hub works out meanwhile; it answers `conflict` once that order is gone. */
async function everyPage<T extends { readonly after: string | null }>(
  context: RequestsContext,
  parse: (body: unknown, askedAt: number) => T,
  first: string,
  following: (after: string, first: T) => string,
): Promise<readonly [T, ...T[]]> {
  for (let begun = 1; ; begun += 1) {
    try {
      return await pagesOnce(context, parse, first, following);
    } catch (failure) {
      if (begun === READS || !(failure instanceof HubError) || failure.code !== 'conflict') throw failure;
    }
  }
}

async function pagesOnce<T extends { readonly after: string | null }>(
  context: RequestsContext,
  parse: (body: unknown, askedAt: number) => T,
  first: string,
  following: (after: string, first: T) => string,
): Promise<readonly [T, ...T[]]> {
  const read = async (target: string) => {
    const askedAt = Date.now();
    return parse(await context.client.request('GET', target), askedAt);
  };
  const pages: [T, ...T[]] = [await read(first)];
  for (let after = pages[0].after; after !== null;) {
    const page = await read(following(after, pages[0]));
    // a page that names the one before again would never end
    if (page.after !== null && pages.some((before) => before.after === page.after)) return malformed();
    pages.push(page);
    after = page.after;
  }
  return pages;
}

/** The quota of the period `range` (an ID of `HISTORY_RANGES`, which the hub knows by the same names): the lines of every
 *  page in the hub's order, all of the window of the first one, whose figures of all identities it keeps. */
export async function loadGitHubQuota(context: RequestsContext, range: string): Promise<GitHubQuota> {
  const target = `/v1/platform/github-quota?range=${encodeURIComponent(range)}`;
  const pages = await everyPage(
    context,
    parseGitHubQuota,
    target,
    (after, { to }) => `${target}&after=${encodeURIComponent(after)}&to=${encodeURIComponent(to)}`,
  );
  const { times, kept, free, held, overview } = pages[0];
  if (pages.some((page) => page.times.length !== times.length || page.times[0] !== times[0])) return malformed();
  return { times, lines: pages.flatMap((page) => page.lines), kept, free, held, overview };
}

/** Every identity of the period in the order `sort`, as the hub gives it, with the first page's word on the figures. */
export async function loadQuotaIdentities(
  context: RequestsContext,
  range: string,
  sort: QuotaSort,
): Promise<QuotaIdentities> {
  const target = `/v1/platform/github-quota/identities?range=${encodeURIComponent(range)}&sort=${sort}`;
  const pages = await everyPage(
    context,
    parseQuotaIdentities,
    target,
    (after) => `${target}&after=${encodeURIComponent(after)}`,
  );
  const identities = pages.flatMap((page) => page.identities);
  if (new Set(identities.map(({ identity }) => identity)).size !== identities.length) return malformed();
  return { kept: pages[0].kept, identities };
}

/** The chart data: one series per identity, in the hub's order. */
export const quotaChart = (found: Pick<GitHubQuota, 'times' | 'lines'>): ChartData => ({
  x: found.times,
  series: found.lines.map((line) => ({ metric: line.identity, values: line.values })),
});
