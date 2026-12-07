// The token use per hour on "My subscriptions" (SUB-HOURS; 2026-12-07: "ein Diagramm mit dem Tokenverbrauch pro Stunde
// als Balken", below the course of "net free"). The hub sums the hours (`GET /v1/me/subscriptions/usage/hours`): per
// hour the tokens the usage overview counts – every use of the user's own subscriptions and the user's own use of other
// owners' subscriptions (ADR-103 section 3) –, every hour of the span, also one without use. The browser sums nothing:
// it asks for the span, draws one bar per hour and labels the hours in the viewer's time zone.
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
import type { HistoryRange } from './history';

export const HOUR_MS = 3_600_000;

/** The metric of the one series of the chart. */
export const TOKENS = 'tokens';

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

/** The target of the read of `window`. */
export function hoursTarget(window: HoursWindow): string {
  const query = new URLSearchParams({
    since: formatTime(window.since),
    until: formatTime(window.until),
    minute: String(window.minute),
  });
  return `/v1/me/subscriptions/usage/hours?${query.toString()}`;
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

/** The hours of an answer of the hub, oldest first; a malformed answer is `unavailable`. */
export function parseHours(body: unknown): Hour[] {
  if (!isRecord(body) || !Array.isArray(body.hours)) throw new HubError('unavailable', 200);
  return body.hours.map(hourOf).sort((a, b) => a.start - b.start);
}

/** The hours of `range` up to `now` in the hours of the viewer's zone. */
export async function loadHours(
  context: RequestsContext,
  range: HistoryRange,
  now: number,
  offset: ZoneOffset = browserOffset,
): Promise<Hour[]> {
  const window = hoursWindow(range, now, zoneMinute(now, offset));
  return parseHours(await context.client.request('GET', hoursTarget(window)));
}

/** The chart data: per hour (x: its start in Unix seconds) its tokens; no series when no hour has any (module
 *  comment). */
export function hoursChart(hours: readonly Hour[]): ChartData {
  const x = hours.map((hour) => hour.start / 1000);
  const used = hours.some((hour) => hour.tokens > 0);
  return { x, series: used ? [{ metric: TOKENS, values: hours.map((hour) => hour.tokens) }] : [] };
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
