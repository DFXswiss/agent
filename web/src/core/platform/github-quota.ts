// The GitHub quota over time (06-web.md section 4.0; the owner's order of 2026-12-27): `GET /v1/platform/github-quota`,
// for platform admins only. Per GitHub identity the platform uses the lowest share of its hourly quota left in each
// step of the period, its current figure and the requests held back for it. Every figure is the hub's; the browser
// computes none and asks no other source.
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
  /** The live window: the share left in percent and its reset (Unix ms); null while no executor has one. */
  readonly now: { readonly percent: number; readonly resetAt: number } | null;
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
  /** The identities the hub leaves out of `lines` and `held`, none with less left than these. */
  readonly leftOut: number;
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
  if (!isRecord(value) || !isPercent(value.percent) || typeof value.reset_at !== 'string') return malformed();
  const resetAt = Date.parse(value.reset_at);
  return Number.isFinite(resetAt) ? { percent: value.percent, resetAt } : malformed();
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

/** The hub's answer; a malformed one is `unavailable`. */
export function parseGitHubQuota(body: unknown): GitHubQuota {
  if (
    !isRecord(body) ||
    !Array.isArray(body.times) ||
    !body.times.every(isCount) ||
    !Array.isArray(body.lines) ||
    !isCount(body.held) ||
    !isCount(body.left_out) ||
    !isName(body.scarcest)
  )
    return malformed();
  const times = body.times as number[];
  const lines = body.lines.map((line: unknown) => lineOf(line, times.length));
  const scarcest = lines.find((line) => line.identity === body.scarcest) ?? null;
  return { times, lines, held: body.held, scarcest, leftOut: body.left_out };
}

/** The quota of the period `range` (an ID of `HISTORY_RANGES`, which the hub knows by the same names). */
export async function loadGitHubQuota(context: RequestsContext, range: string): Promise<GitHubQuota> {
  const target = `/v1/platform/github-quota?range=${encodeURIComponent(range)}`;
  return parseGitHubQuota(await context.client.request('GET', target));
}

/** The chart data: one series per identity, in the hub's order. */
export const quotaChart = (found: GitHubQuota): ChartData => ({
  x: found.times,
  series: found.lines.map((line) => ({ metric: line.identity, values: line.values })),
});
