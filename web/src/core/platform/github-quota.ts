// The GitHub quota over time (06-web.md section 4.0; the owner's order of 2026-12-27): `GET /v1/platform/github-quota`,
// for platform admins only. Per GitHub identity the platform uses the lowest share of its hourly quota left in each
// step of the period, its current figure and the requests held back for it. Every figure is the hub's; the browser
// only puts the hub's pages together and asks no other source.
import type { ChartData } from '../monitoring/series';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';

export const QUOTA_KINDS = ['installation', 'app', 'account', 'key'] as const;
export type QuotaKind = (typeof QUOTA_KINDS)[number];

/** One GitHub identity: what the hub knows it by, its current figure and its share left per step. */
export interface QuotaLine {
  readonly identity: string;
  readonly kind: QuotaKind;
  /** The slug of the App; null for an account, a token or an unknown App. */
  readonly app: string | null;
  /** The login of the GitHub account; null when the hub does not know it. */
  readonly account: string | null;
  /** The live window: the share left in percent and unrounded (0 to 1), and its reset (Unix ms); null without one. */
  readonly now: { readonly percent: number; readonly share: number; readonly resetAt: number } | null;
  /** Percent; null in a step without a word of GitHub. */
  readonly values: readonly (number | null)[];
}

export interface GitHubQuota {
  /** The start of every step in Unix seconds. */
  readonly times: readonly number[];
  readonly lines: readonly QuotaLine[];
  /** The requests held back for the quota in the period. */
  readonly held: number;
  /** The line with the smallest current share; null while none has a live window. */
  readonly scarcest: QuotaLine | null;
}

/** One page of the hub: `after` asks for the next one, null on the last. */
export interface QuotaPage extends GitHubQuota {
  readonly after: string | null;
}

const malformed = (): never => {
  throw new HubError('unavailable', 200);
};

const isCount = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
const isPercent = (value: unknown): value is number => typeof value === 'number' && value >= 0 && value <= 100;
const isName = (value: unknown): value is string | null => value === null || typeof value === 'string';

function nowOf(value: unknown): QuotaLine['now'] {
  if (value === null) return null;
  if (
    !isRecord(value) ||
    !isPercent(value.percent) ||
    !isCount(value.limit) ||
    value.limit === 0 ||
    !isCount(value.remaining) ||
    typeof value.reset_at !== 'string'
  )
    return malformed();
  const resetAt = Date.parse(value.reset_at);
  if (!Number.isFinite(resetAt)) return malformed();
  return { percent: value.percent, share: value.remaining / value.limit, resetAt };
}

function lineOf(value: unknown, steps: number): QuotaLine {
  if (
    !isRecord(value) ||
    typeof value.identity !== 'string' ||
    !(QUOTA_KINDS as readonly unknown[]).includes(value.kind) ||
    !isName(value.app) ||
    !isName(value.account) ||
    !Array.isArray(value.values) ||
    value.values.length !== steps ||
    !value.values.every((item) => item === null || isPercent(item))
  )
    return malformed();
  return {
    identity: value.identity,
    kind: value.kind as QuotaKind,
    app: value.app,
    account: value.account,
    now: nowOf(value.now),
    values: value.values as (number | null)[],
  };
}

/** One page of the hub's answer; a malformed one is `unavailable`. */
export function parseGitHubQuota(body: unknown): QuotaPage {
  if (
    !isRecord(body) ||
    !Array.isArray(body.times) ||
    !body.times.every(isCount) ||
    !Array.isArray(body.lines) ||
    !isCount(body.held) ||
    !isName(body.scarcest) ||
    !isName(body.next_after)
  )
    return malformed();
  const times = body.times as number[];
  const lines = body.lines.map((line: unknown) => lineOf(line, times.length));
  const scarcest = lines.find((line) => line.identity === body.scarcest) ?? null;
  return { times, lines, held: body.held, scarcest, after: body.next_after };
}

/** Installations, Apps, accounts, tokens, each by name: the order the hub gives the lines of a page. */
function byName(a: QuotaLine, b: QuotaLine): number {
  const key = (line: QuotaLine) => [
    String(QUOTA_KINDS.indexOf(line.kind)),
    line.account ?? '~',
    line.app ?? '~',
    line.identity,
  ];
  const [one, other] = [key(a), key(b)];
  const at = one.findIndex((part, index) => part !== other[index]);
  if (at < 0) return 0;
  return one[at]! < other[at]! ? -1 : 1;
}

/** The pages as one answer. A step may begin between two of them, so each value stays at its own time. */
function together(pages: readonly QuotaPage[]): GitHubQuota {
  const [first] = pages;
  if (pages.length === 1) return first!;
  const { times } = first!;
  const lines = pages.flatMap((page) => {
    const places = new Map(page.times.map((time, place) => [time, place]));
    const valueAt = (line: QuotaLine, place: number | undefined) =>
      place === undefined ? null : (line.values[place] ?? null);
    return page.lines.map((line) => ({ ...line, values: times.map((time) => valueAt(line, places.get(time))) }));
  });
  lines.sort(byName);
  const scarcest = lines.reduce<QuotaLine | null>(
    (least, line) => (line.now !== null && line.now.share < (least?.now?.share ?? Infinity) ? line : least),
    null,
  );
  return { times, lines, held: pages.reduce((sum, page) => sum + page.held, 0), scarcest };
}

/** The quota of the period `range` (an ID of `HISTORY_RANGES`, which the hub knows by the same names), every page. */
export async function loadGitHubQuota(context: RequestsContext, range: string): Promise<GitHubQuota> {
  const target = `/v1/platform/github-quota?range=${encodeURIComponent(range)}`;
  const pages: QuotaPage[] = [];
  let after: string | null = null;
  do {
    const next: string = after === null ? target : `${target}&after=${encodeURIComponent(after)}`;
    const page = parseGitHubQuota(await context.client.request('GET', next));
    // a page that names the one before again would never end
    if (page.after !== null && pages.some((before) => before.after === page.after)) return malformed();
    pages.push(page);
    after = page.after;
  } while (after !== null);
  return together(pages);
}

/** The chart data: one series per identity, in the hub's order. */
export const quotaChart = (found: GitHubQuota): ChartData => ({
  x: found.times,
  series: found.lines.map((line) => ({ metric: line.identity, values: line.values })),
});
