// The token use per hour of a whole workspace on "My subscriptions" (ADR-896 section 8, WS-HOURS; owner, 2026-12-12:
// "Ich will hier beim Tokenverbrauch den Gesamtverbrauch sehen, nicht nur meinen."). While the hub has the feature
// `workspace_usage` on, the bar chart "Token use per hour" reads `GET /v1/orgs/{org}/usage/hours` of the active
// organization instead of the subscriptions' hours (`hours.ts`): per hour every session of the organization on any
// access – the pool, a member's shared or own subscription, a member's API key, the platform's access –, the hour's total,
// one line per person (the largest first) and one per access kind. The hub sums every figure; the browser sums nothing:
// it asks for the span of the range switch (`hoursWindow`, the hours of the viewer's clock), draws one series per line
// of the chosen split, stacked, and shows the hub's totals.
import { formatTime } from '../encoding/time';
import type { ChartData } from '../monitoring/series';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import {
  type Hour,
  browserOffset,
  hoursWindow,
  type HoursWindow,
  preparedOf,
  zoneMinute,
  type ZoneOffset,
} from './hours';
import type { HistoryRange } from './summary';

/** The access kinds of the hub (`agent_hub.subscriptions.tokens.ACCESS`), in its order. */
export const ACCESS_KINDS = ['pool', 'shared', 'own_subscription', 'own_key', 'platform', 'unknown'] as const;
export type AccessKind = (typeof ACCESS_KINDS)[number];

/** How the bars are split: one part per person (the default) or per access kind. */
export type WorkspaceSplit = 'person' | 'category';
export const SPLITS: readonly WorkspaceSplit[] = ['person', 'category'];

/** One line of a split: its key (a user ID or an access kind), its total and its tokens per hour. */
export interface WorkspaceLine {
  readonly key: string;
  readonly total: number;
  readonly tokens: readonly number[];
}

export interface WorkspaceHours {
  /** Oldest first, each with the hub's total of the hour. */
  readonly hours: readonly Hour[];
  /** The hub's sum of the span. */
  readonly total: number;
  /** One line per person, the largest first (the hub's order). */
  readonly people: readonly WorkspaceLine[];
  /** One line per access kind that holds tokens, in the order of `ACCESS_KINDS`. */
  readonly categories: readonly WorkspaceLine[];
  /** The hub's sum of the people after the first `SERIES - 1` while there are more than `SERIES`; else null. */
  readonly peopleRest: WorkspaceRest | null;
  /** The same for the access kinds. */
  readonly categoriesRest: WorkspaceRest | null;
  /** False while the hub still sums hours of the span (`Hours.prepared`). */
  readonly prepared: boolean;
}

/** The hub's sum of the lines of a split beyond its first `SERIES - 1` (`people_rest`, `categories_rest`). */
export interface WorkspaceRest {
  /** How many lines it stands for (at least 2). */
  readonly count: number;
  readonly total: number;
  readonly tokens: readonly number[];
}

/** The parts a bar may have: the four series colours of the theme (`chart-series-1` to `-4`, `web/theme/tokens.ts`),
 *  the hub's `SERIES`; so no two parts of a bar share a colour. */
export const SERIES = 4;

/** The key of the part that stands for the hub's sum of the further lines of a split. */
export const REST = 'rest';

/** One part of the bars: a line of the hub (`count` null) or its sum of the further lines (`key` `REST`). */
export interface WorkspacePart {
  readonly key: string;
  readonly count: number | null;
  readonly tokens: readonly number[];
}

/** The target of the read of `window` for the organization `org`. */
export function workspaceHoursTarget(org: string, window: HoursWindow): string {
  const query = new URLSearchParams({
    since: formatTime(window.since),
    until: formatTime(window.until),
    minute: String(window.minute),
  });
  return `/v1/orgs/${encodeURIComponent(org)}/usage/hours?${query.toString()}`;
}

const isCount = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;

const malformed = (): never => {
  throw new HubError('unavailable', 200);
};

function startOf(value: unknown): number {
  const parsed = isRecord(value) && typeof value.start === 'string' ? Date.parse(value.start) : NaN;
  return Number.isFinite(parsed) ? parsed : malformed();
}

function lineOf(
  value: unknown,
  key: string,
  order: readonly number[],
  valid: (key: unknown) => boolean,
): WorkspaceLine {
  if (!isRecord(value) || !valid(value[key]) || !isCount(value.total)) return malformed();
  const tokens = value.tokens;
  if (!Array.isArray(tokens) || tokens.length !== order.length || !tokens.every(isCount)) return malformed();
  return { key: value[key] as string, total: value.total, tokens: order.map((index) => tokens[index] as number) };
}

function restOf(value: unknown, order: readonly number[]): WorkspaceRest | null {
  if (value === null) return null;
  if (!isRecord(value) || !isCount(value.count) || value.count < 2 || !isCount(value.total)) return malformed();
  const tokens = value.tokens;
  if (!Array.isArray(tokens) || tokens.length !== order.length || !tokens.every(isCount)) return malformed();
  return { count: value.count, total: value.total, tokens: order.map((index) => tokens[index] as number) };
}

const isUserId = (value: unknown): boolean => typeof value === 'string' && value !== '';
const isAccess = (value: unknown): boolean => (ACCESS_KINDS as readonly unknown[]).includes(value);

/** The hours (oldest first), the total and the lines of an answer of the hub, each line's tokens in the order of the
 *  hours; a malformed answer is `unavailable`. */
export function parseWorkspaceHours(body: unknown): WorkspaceHours {
  if (
    !isRecord(body) ||
    !Array.isArray(body.hours) ||
    !Array.isArray(body.people) ||
    !Array.isArray(body.categories) ||
    !isCount(body.total)
  ) {
    return malformed();
  }
  const listed = body.hours.map((value: unknown): Hour => {
    const tokens = isRecord(value) ? value.tokens : null;
    return { start: startOf(value), tokens: isCount(tokens) ? tokens : malformed() };
  });
  const order = listed.map((_hour, index) => index).sort((a, b) => listed[a]!.start - listed[b]!.start);
  return {
    hours: order.map((index) => listed[index]!),
    total: body.total,
    people: body.people.map((line: unknown) => lineOf(line, 'user_id', order, isUserId)),
    categories: body.categories.map((line: unknown) => lineOf(line, 'category', order, isAccess)),
    peopleRest: restOf(body.people_rest, order),
    categoriesRest: restOf(body.categories_rest, order),
    prepared: preparedOf(body.prepared),
  };
}

/** The hours of the organization `org` for `range` up to `now` in the hours of the viewer's zone. */
export async function loadWorkspaceHours(
  context: RequestsContext,
  org: string,
  range: HistoryRange,
  now: number,
  offset: ZoneOffset = browserOffset,
): Promise<WorkspaceHours> {
  const window = hoursWindow(range, now, zoneMinute(now, offset));
  return parseWorkspaceHours(await context.client.request('GET', workspaceHoursTarget(org, window)));
}

/** The key of a series (its metric): the split and the line's key. */
export const workspaceSeriesOf = (split: WorkspaceSplit, key: string): string => `${split}:${key}`;

/** The parts of the bars of a split: every line of the hub while it has no sum of further lines, else its first
 *  `SERIES - 1` lines and that sum (`REST`) – at most `SERIES` parts, so every part has a colour of its own. The
 *  browser picks the hub's lines and adds nothing up. */
export function workspaceParts(found: WorkspaceHours, split: WorkspaceSplit): readonly WorkspacePart[] {
  const lines = split === 'person' ? found.people : found.categories;
  const rest = split === 'person' ? found.peopleRest : found.categoriesRest;
  const parts = lines.map((line): WorkspacePart => ({ key: line.key, count: null, tokens: line.tokens }));
  if (rest === null) return parts;
  return [...parts.slice(0, SERIES - 1), { key: REST, count: rest.count, tokens: rest.tokens }];
}

/** The chart data of a split: per hour (x: its start in Unix seconds) one series per part (`workspaceParts`); no
 *  series when nobody used anything in the span (the chart's empty state). */
export function workspaceChart(found: WorkspaceHours, split: WorkspaceSplit): ChartData {
  const x = found.hours.map((hour) => hour.start / 1000);
  if (found.total === 0) return { x, series: [] };
  return {
    x,
    series: workspaceParts(found, split).map((part) => ({
      metric: workspaceSeriesOf(split, part.key),
      values: part.tokens,
    })),
  };
}
