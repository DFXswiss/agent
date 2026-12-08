// How "Who used how much" presents the hub's answer (`usage.ts`, ADR-103) as a calm page (ADR-796): which
// subscriptions are full, nearly full, in use or unused, the order "fullest first", the people who used most of one,
// and the period of the page in its address. Only presentation: every number is the hub's, nothing is estimated here.
import { freeLevel } from './subscriptions';
import {
  dayOf,
  PERIODS,
  type PersonUsage,
  type SessionUse,
  type SubscriptionUsage,
  type UsageFigures,
  type UsagePeriod,
} from './usage';

const DAY_MS = 86_400_000;

/** The period a page opens with, and the one its address leaves out. */
export const DEFAULT_PERIOD: UsagePeriod = 'five_hour';
/** The keys of the period, and of the first and the last day of a chosen span, in the address. */
export const PERIOD_KEY = 'period';
export const FROM_KEY = 'from';
export const TO_KEY = 'to';

/** The period an address names (`?period=`): the default for none or an unknown one. */
export const periodOf = (value: string): UsagePeriod =>
  (PERIODS as readonly string[]).includes(value) ? (value as UsagePeriod) : DEFAULT_PERIOD;

/** A chosen span as two local calendar days. */
export interface DayRange {
  readonly from: string;
  readonly to: string;
}

/** The span a page proposes before the user chose one: the last seven days up to today. */
export const defaultRange = (now: number): DayRange => ({ from: dayOf(now - 6 * DAY_MS), to: dayOf(now) });

/** The query of a link to another page of "Who used how much" that keeps the period (and a chosen span): '' for the
 *  default period. */
export function periodQuery(period: UsagePeriod, range: DayRange | null): string {
  if (period === DEFAULT_PERIOD) return '';
  const query = new URLSearchParams({ [PERIOD_KEY]: period });
  if (period === 'range' && range !== null) {
    query.set(FROM_KEY, range.from);
    query.set(TO_KEY, range.to);
  }
  return `?${query.toString()}`;
}

/** How full a subscription is in its measured window: `full` from 100 % used, `near` from 90 % (10 % left or less,
 *  the red level of "My subscriptions", `freeLevel`), `open` below, `unmeasured` without a reading of the window. */
export type UsageLevel = 'full' | 'near' | 'open' | 'unmeasured';
export const USAGE_LEVELS: readonly UsageLevel[] = ['full', 'near', 'open', 'unmeasured'];

export function usageLevel(usage: Pick<SubscriptionUsage, 'measured'>): UsageLevel {
  if (usage.measured === null) return 'unmeasured';
  if (usage.measured.usedPercent >= 100) return 'full';
  return freeLevel(100 - usage.measured.usedPercent) === 'low' ? 'near' : 'open';
}

/** Somebody used the subscription in the span (the hub lists a person only with a use). */
export const isUsed = (usage: Pick<SubscriptionUsage, 'people'>): boolean => usage.people.length > 0;

/** The tokens the page knows of a subscription: the hub's total of an own one, else the listed people's (the caller's
 *  own use of another owner's subscription). */
export const usageTokens = (usage: Pick<SubscriptionUsage, 'total' | 'people'>): number =>
  usage.total?.tokens ?? usage.people.reduce((sum, person) => sum + person.tokens, 0);

/** The order of the page: the fullest measured window first, a subscription without a reading after every measured
 *  one, then the most tokens, then by ID (a stable order). */
export function byFullest(a: SubscriptionUsage, b: SubscriptionUsage): number {
  const used = (usage: SubscriptionUsage) => usage.measured?.usedPercent ?? -1;
  return (
    used(b) - used(a) ||
    usageTokens(b) - usageTokens(a) ||
    Number(a.subscriptionId > b.subscriptionId) - Number(a.subscriptionId < b.subscriptionId)
  );
}

/** The most tokens first (then as `byFullest`). */
export const byTokens = (a: SubscriptionUsage, b: SubscriptionUsage): number =>
  usageTokens(b) - usageTokens(a) || byFullest(a, b);

/** The counts the page opens with. */
export interface UsageCounts {
  readonly all: number;
  readonly full: number;
  readonly near: number;
  readonly used: number;
  readonly unused: number;
}

export function usageCounts(list: readonly SubscriptionUsage[]): UsageCounts {
  const level = (wanted: UsageLevel) => list.filter((usage) => usageLevel(usage) === wanted).length;
  const used = list.filter(isUsed).length;
  return { all: list.length, full: level('full'), near: level('near'), used, unused: list.length - used };
}

/** The largest share of the tokens first, then the most tokens, then by ID. */
export const byShare = (a: PersonUsage, b: PersonUsage): number =>
  b.tokenShare - a.tokenShare || b.tokens - a.tokens || Number(a.userId > b.userId) - Number(a.userId < b.userId);

/** The people who used most of a subscription (`shown`, the largest share of its tokens first) and how many more
 *  there are. */
export function topPeople(
  usage: Pick<SubscriptionUsage, 'people'>,
  most: number,
): { readonly shown: readonly PersonUsage[]; readonly more: number } {
  const sorted = [...usage.people].sort(byShare);
  return { shown: sorted.slice(0, most), more: Math.max(0, sorted.length - most) };
}

/** The parts of a token count in the order the page lists them (ADR-103): input, output, cache read, cache write and
 *  their sum. */
export const TOKEN_PARTS = ['input', 'output', 'cache_read', 'cache_write', 'tokens'] as const;
export type TokenPart = (typeof TOKEN_PARTS)[number];

type Tokens = Pick<
  UsageFigures | SessionUse,
  'inputTokens' | 'outputTokens' | 'cacheReadTokens' | 'cacheWriteTokens' | 'tokens'
>;

export function tokenPart(figures: Tokens, part: TokenPart): number {
  const values: Readonly<Record<TokenPart, number>> = {
    input: figures.inputTokens,
    output: figures.outputTokens,
    cache_read: figures.cacheReadTokens,
    cache_write: figures.cacheWriteTokens,
    tokens: figures.tokens,
  };
  return values[part];
}
