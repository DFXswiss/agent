// The token use per hour on "My subscriptions" (SUB-HOURS; 2026-12-07: "ein Diagramm mit dem Tokenverbrauch pro Stunde
// als Balken", below the course of "net free"). The hub sums the hours (`GET /v1/me/subscriptions/usage/hours`, ADR-896):
// per hour and line of the course "net free" (category and provider: "DFX Workspace · Claude", "DFX Workspace · ChatGPT")
// the tokens of everybody's use of the subscriptions the page lists – the own ones, and the workspace's by the sessions
// of the user's organizations –, and per provider a line `other`, the user's own use of subscriptions the page does not
// list; the provider is the one the hub names (SUB-HOURS-PROVIDER; an older hub names "claude" on every line);
// every hour of the span, also one without use. The browser sums nothing: it asks for the span, draws per hour one bar
// per line, stacked, and labels the hours in the viewer's time zone.
//
// - The span follows the range switch of the course of "net free" (`HISTORY_RANGES`): from the start of the hour that
//   holds now minus the range up to now (`hoursWindow`), so the bars cover every hour the course's range touches.
// - The hours are those of the viewer's clock: they begin at the minute after the full UTC hour at which the zone's
//   hours begin (`zoneMinute`; 30 at UTC+05:30), taken at now. An hour is an hour of real time, so a day on which the
//   clock is set back has 25 bars and one on which it is set forward 23; the label of an hour whose clock changes, or
//   follows a change, names the zone's offset (`hourLabel`), so the two hours "02:00" of a night are told apart.
// - A span without any use has no series: the chart shows its empty state, as the course does for a span without a
//   measurement.
import { formatTime } from '../encoding/time';
import type { ChartData } from '../monitoring/series';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { type Category, CATEGORIES, type HistoryRange } from './summary';

export const HOUR_MS = 3_600_000;

/** The category of the user's own use of subscriptions the page does not list (ADR-896 section 6). */
export const OTHER = 'other';

/** The category of a line of the bars: one of the page, or `OTHER`. */
export type HoursCategory = Category | typeof OTHER;

const HOURS_CATEGORIES: readonly string[] = [...CATEGORIES, OTHER];

/** One line of the bars: its category and provider and, per hour of the answer, its tokens. */
export interface HoursLine {
  readonly category: HoursCategory;
  readonly provider: string;
  readonly tokens: readonly number[];
}

/** The key of a line (the metric of its series): category and provider, as the course of "net free" keys its lines
 *  (`lineOf`). */
export const hoursLineOf = (category: HoursCategory, provider: string): string => `${category}:${provider}`;

/** The category and provider of a line's key. */
export function hoursLineParts(key: string): { readonly category: HoursCategory; readonly provider: string } {
  const at = key.indexOf(':');
  return { category: key.slice(0, at) as HoursCategory, provider: key.slice(at + 1) };
}

/** The offset of the viewer's zone at a time, in minutes as `Date.getTimezoneOffset` gives it (UTC minus local). */
export type ZoneOffset = (at: number) => number;

/** The offset of the browser's zone. */
export const browserOffset: ZoneOffset = (at) => new Date(at).getTimezoneOffset();

/** The minute after the full UTC hour at which the hours of the zone begin at `at` (0, or 30 at UTC+05:30, 15 at
 *  UTC+05:45), to the hub's five minutes. */
export const zoneMinute = (at: number, offset: ZoneOffset = browserOffset): number =>
  (Math.round((((offset(at) % 60) + 60) % 60) / 5) * 5) % 60;

/** The start of the hour that holds `at` for hours that begin `minute` minutes after the full UTC hour. */
export function hourStart(at: number, minute: number): number {
  const shift = minute * 60_000;
  return Math.floor((at - shift) / HOUR_MS) * HOUR_MS + shift;
}

export interface HoursWindow {
  /** Unix ms: the start of the first hour. */
  readonly since: number;
  /** Unix ms: now, the end of the span. */
  readonly until: number;
  readonly minute: number;
}

/** The span of the bars for `range` at `now` (module comment). */
export function hoursWindow(range: HistoryRange, now: number, minute: number): HoursWindow {
  return { since: hourStart(now - range.seconds * 1000, minute), until: now, minute };
}

/** The query of a read of `window`. `partial`: the page takes an answer in which hours the hub still sums are missing
 *  and names them (`Hours.prepared`); a hub asked without it answers every hour in full (SUB-HOURS-PREPARED). */
export function hoursQuery(window: HoursWindow, partial: boolean): string {
  const query = new URLSearchParams({
    since: formatTime(window.since),
    until: formatTime(window.until),
    minute: String(window.minute),
  });
  if (partial) query.set('partial', 'true');
  return query.toString();
}

/** The target of the read of `window`. */
export const hoursTarget = (window: HoursWindow, partial = true): string =>
  `/v1/me/subscriptions/usage/hours?${hoursQuery(window, partial)}`;

/** The hub's answer to the target of a read that takes a partial answer. A hub from before the parameter refuses it
 *  (`request_invalid`); it is asked once more without it, and its answer misses nothing. */
export async function requestHours(context: RequestsContext, target: (partial: boolean) => string): Promise<unknown> {
  try {
    return await context.client.request('GET', target(true));
  } catch (error) {
    if (!(error instanceof HubError) || error.code !== 'request_invalid') throw error;
    return await context.client.request('GET', target(false));
  }
}

export interface Hour {
  /** Unix ms. */
  readonly start: number;
  readonly tokens: number;
}

const startOf = (value: unknown): number | null => {
  const parsed = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : null;
};

function hourOf(value: unknown): Hour {
  const start = isRecord(value) ? startOf(value.start) : null;
  const tokens = isRecord(value) ? value.tokens : null;
  if (start === null || typeof tokens !== 'number' || !Number.isSafeInteger(tokens) || tokens < 0) {
    throw new HubError('unavailable', 200);
  }
  return { start, tokens };
}

/** The hours and the lines of an answer of the hub. */
export interface Hours {
  /** Oldest first. */
  readonly hours: readonly Hour[];
  /** In the hub's order (the categories of the page, `OTHER` last, in each one line per provider), their tokens in the order of `hours`. */
  readonly lines: readonly HoursLine[];
  /** False while the hub still sums hours of the span: tokens of older hours may be missing (SUB-HOURS-PREPARED); an
   *  older hub sends none, and its hours miss nothing. */
  readonly prepared: boolean;
}

/** The hub's `prepared` of an answer with token use per hour (`Hours.prepared`); a malformed one is `unavailable`. */
export function preparedOf(value: unknown): boolean {
  if (value === undefined) return true;
  if (typeof value !== 'boolean') throw new HubError('unavailable', 200);
  return value;
}

const isCount = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;

function lineOfAnswer(value: unknown, order: readonly number[]): HoursLine {
  const tokens = isRecord(value) ? value.tokens : null;
  if (
    !isRecord(value) ||
    !HOURS_CATEGORIES.includes(value.category as string) ||
    typeof value.provider !== 'string' ||
    !Array.isArray(tokens) ||
    tokens.length !== order.length ||
    !tokens.every(isCount)
  ) {
    throw new HubError('unavailable', 200);
  }
  return {
    category: value.category as HoursCategory,
    provider: value.provider,
    tokens: order.map((index) => tokens[index] as number),
  };
}

/** The hours (oldest first) and the lines of an answer of the hub, each line's tokens in the order of the hours; a
 *  malformed answer is `unavailable`. */
export function parseHours(body: unknown): Hours {
  if (!isRecord(body) || !Array.isArray(body.hours) || !Array.isArray(body.lines)) {
    throw new HubError('unavailable', 200);
  }
  const listed = body.hours.map(hourOf);
  const order = listed.map((_hour, index) => index).sort((a, b) => listed[a]!.start - listed[b]!.start);
  return {
    hours: order.map((index) => listed[index]!),
    lines: body.lines.map((line) => lineOfAnswer(line, order)),
    prepared: preparedOf(body.prepared),
  };
}

/** The hours of `range` up to `now` in the hours of the viewer's zone. */
export async function loadHours(
  context: RequestsContext,
  range: HistoryRange,
  now: number,
  offset: ZoneOffset = browserOffset,
): Promise<Hours> {
  const window = hoursWindow(range, now, zoneMinute(now, offset));
  return parseHours(await requestHours(context, (partial) => hoursTarget(window, partial)));
}

/** The chart data: per hour (x: its start in Unix seconds) one series per line (its key `hoursLineOf`) with its tokens;
 *  no series when no hour of any line has any (module comment). `course`: the keys of the lines of the course of "net
 *  free" in its order – they come first, in that order, a line the hours do not hold with no use, so every line keeps
 *  the position, and with it the colour, it has in the course (ADR-896 section 6); the hub's other lines follow in its
 *  order (`OTHER` last). */
export function hoursChart(found: Pick<Hours, 'hours' | 'lines'>, course: readonly string[] = []): ChartData {
  const x = found.hours.map((hour) => hour.start / 1000);
  const used = found.lines.some((line) => line.tokens.some((tokens) => tokens > 0));
  if (!used) return { x, series: [] };
  const byKey = new Map(found.lines.map((line) => [hoursLineOf(line.category, line.provider), line.tokens]));
  const keys = [...new Set([...course, ...byKey.keys()])];
  return { x, series: keys.map((key) => ({ metric: key, values: byKey.get(key) ?? x.map(() => 0) })) };
}

/** How `hourLabel` writes a time (Unix ms): `zoned` with the zone's offset, `first` (the start) with its date. */
export type HourTime = (at: number, zoned: boolean, first: boolean) => string;

/** The times of the hours in `timeZone` and the language `locale`: 24 hours, the start with day and month, the zone's
 *  short name where `zoned` (one format per kind, made when first used). */
export function hourTime(locale: string, timeZone: string): HourTime {
  const formats = new Map<string, Intl.DateTimeFormat>();
  return (at, zoned, first) => {
    const key = `${String(zoned)} ${String(first)}`;
    let format = formats.get(key);
    if (format === undefined) {
      format = new Intl.DateTimeFormat(locale, {
        timeZone,
        hourCycle: 'h23',
        hour: '2-digit',
        minute: '2-digit',
        ...(first && { day: '2-digit', month: '2-digit' }),
        ...(zoned && { timeZoneName: 'short' }),
      });
      formats.set(key, format);
    }
    return format.format(at);
  };
}

/** The label of the hour that begins at `start` (Unix ms): its start (`first` true: with its date) and its end as
 *  `time` writes them, each with the zone's offset (`zoned` true) when the offset changes within the hour or at its
 *  start (module comment). */
export function hourLabel(start: number, time: HourTime, offset: ZoneOffset = browserOffset): string {
  const end = start + HOUR_MS;
  const zoned = offset(start) !== offset(end) || offset(start - HOUR_MS) !== offset(start);
  return `${time(start, zoned, true)}–${time(end, zoned, false)}`;
}
