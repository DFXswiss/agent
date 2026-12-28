// The GitHub quota over time (06-web.md section 4.0; the owner's order of 2026-12-27): `GET /v1/platform/github-quota`,
// for platform admins only. Per GitHub identity the platform uses the lowest share of its hourly quota left in each
// step of the period, its current figure and the requests held back for it; of all identities together the share free
// now. Every figure is the hub's; the browser only shows the lines of the hub's pages together and in an order of the
// hub's figures, computes none and asks no other source.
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
  /** The live window: the share left in percent and its reset (Unix ms); null while neither an executor nor
   *  the hub's own clients have one. */
  readonly now: { readonly percent: number; readonly resetAt: number } | null;
  /** Percent; null in a step without a word of GitHub. */
  readonly values: readonly (number | null)[];
}

/** The free share of all identities together now, as the hub keeps it. */
export interface FreeQuota {
  /** What is left of the hourly requests of every live window together, in percent. */
  readonly percent: number;
  /** The identities whose requests go out now, of those with a live window. */
  readonly usable: number;
  readonly live: number;
  /** When the scarcest identity is full again (Unix ms). */
  readonly resetAt: number;
}

export interface GitHubQuota {
  /** The start of every step in Unix seconds. */
  readonly times: readonly number[];
  readonly lines: readonly QuotaLine[];
  /** Null while no identity has a live window. */
  readonly free: FreeQuota | null;
  /** The requests held back for the quota in the period, of all identities. */
  readonly held: number;
  /** The line with the smallest current share; null while none has a live window. */
  readonly scarcest: QuotaLine | null;
}

/** One page of the hub: `after` with `to` asks for the next one of the same window, null on the last. `free`, `held`
 *  and `scarcest` (an identity, perhaps of another page) are the hub's figures of all identities. */
export interface QuotaPage extends Omit<GitHubQuota, 'scarcest'> {
  readonly scarcest: string | null;
  readonly to: string;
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
  if (!isRecord(value) || !isPercent(value.percent) || typeof value.reset_at !== 'string') return malformed();
  const resetAt = Date.parse(value.reset_at);
  return Number.isFinite(resetAt) ? { percent: value.percent, resetAt } : malformed();
}

function freeOf(value: unknown): FreeQuota | null {
  const now = nowOf(value);
  if (now === null) return null;
  const { usable, live } = value as Record<string, unknown>;
  return isCount(usable) && isCount(live) && usable <= live ? { ...now, usable, live } : malformed();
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
    typeof body.to !== 'string' ||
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
  const free = freeOf(body.free);
  return { times, lines, free, held: body.held, scarcest: body.scarcest, to: body.to, after: body.next_after };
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

/** The pages as one answer, all of the window of the first one, whose figures of all identities it keeps. */
function together(pages: readonly QuotaPage[]): GitHubQuota {
  const { times, free, held, scarcest } = pages[0]!;
  if (pages.some((page) => page.times.length !== times.length || page.times[0] !== times[0])) return malformed();
  const lines = pages.flatMap((page) => page.lines).sort(byName);
  return { times, lines, free, held, scarcest: lines.find((line) => line.identity === scarcest) ?? null };
}

/** Behind every share: the place of a line without a live window. */
const NO_WINDOW = 101;

/** The lines as rows: the smallest free share first, of equal ones the hub's scarcest; those without a live window
 *  last. */
export function scarcestFirst({ lines, scarcest }: Pick<GitHubQuota, 'lines' | 'scarcest'>): QuotaLine[] {
  const share = (line: QuotaLine) => line.now?.percent ?? NO_WINDOW;
  return [...lines].sort((a, b) => share(a) - share(b) || Number(b === scarcest) - Number(a === scarcest));
}

/** The quota of the period `range` (an ID of `HISTORY_RANGES`, which the hub knows by the same names), every page. */
export async function loadGitHubQuota(context: RequestsContext, range: string): Promise<GitHubQuota> {
  const target = `/v1/platform/github-quota?range=${encodeURIComponent(range)}`;
  const pages: QuotaPage[] = [];
  let next: string | null = target;
  do {
    const page: QuotaPage = parseGitHubQuota(await context.client.request('GET', next));
    // a page that names the one before again would never end
    if (page.after !== null && pages.some((before) => before.after === page.after)) return malformed();
    pages.push(page);
    const { to } = pages[0]!;
    next =
      page.after === null ? null : `${target}&after=${encodeURIComponent(page.after)}&to=${encodeURIComponent(to)}`;
  } while (next !== null);
  return together(pages);
}

/** The chart data: one series per identity, in the hub's order. */
export const quotaChart = (found: GitHubQuota): ChartData => ({
  x: found.times,
  series: found.lines.map((line) => ({ metric: line.identity, values: line.values })),
});
