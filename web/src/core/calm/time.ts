// Times of calm pages (ADR-796, 06-web.md section 12.4): never milliseconds. A list shows a relative label ("5 min
// ago", "yesterday", by locale through `Intl.RelativeTimeFormat`, the English minutes and hours in the prototype's words) with the exact local date and time on demand, a log
// the absolute `HH:MM:SS` (the date in front when it is not today), and a reset the time left ("2 hr 14 min"). Only
// formatting: every time is Unix milliseconds, the zone and the clock come from the caller.
import type { I18n } from '../i18n';
import { formatEventTime, type TimeOptions } from '../i18n/format';
import type { Locale } from '../i18n/locale';

const MINUTE = 60_000;
const HOUR = 3_600_000;
const DAY = 86_400_000;

/** Formats per locale or zone, created once (a list formats a time per row). */
const relativeFormats = new Map<Locale, Intl.RelativeTimeFormat>();
const dayFormats = new Map<string, Intl.DateTimeFormat>();
const exactFormats = new Map<string, Intl.DateTimeFormat>();
const unitFormats = new Map<string, Intl.NumberFormat>();

function cached<K, V>(formats: Map<K, V>, key: K, create: () => V): V {
  let format = formats.get(key);
  if (format === undefined) {
    format = create();
    formats.set(key, format);
  }
  return format;
}

/** The calendar day of a time in a zone, as a number of days (two times of one local date give the same number). */
function dayNumber(epochMs: number, timeZone: string): number {
  const format = cached(
    dayFormats,
    timeZone,
    () => new Intl.DateTimeFormat('en-US', { timeZone, year: 'numeric', month: 'numeric', day: 'numeric' }),
  );
  const parts = format.formatToParts(epochMs);
  const part = (type: Intl.DateTimeFormatPartTypes) => Number(parts.find((found) => found.type === type)!.value);
  return Date.UTC(part('year'), part('month') - 1, part('day')) / DAY;
}

/** The prototype's English words of the minutes and hours (its `PROTO.time`: "12 min ago", "1 h ago", "in 5 min"),
 *  where `Intl.RelativeTimeFormat` writes "12 min. ago" and "1 hr. ago"; German keeps the locale's own short form
 *  ("vor 12 Min.", "vor 1 Std."). */
const NEAR_UNITS = { minute: 'min', hour: 'h' } as const;

function near(locale: Locale, format: Intl.RelativeTimeFormat, amount: number, unit: 'minute' | 'hour'): string {
  if (locale !== 'en') return format.format(amount, unit);
  const words = `${Math.abs(amount)} ${NEAR_UNITS[unit]}`;
  return amount < 0 ? `${words} ago` : `in ${words}`;
}

/**
 * The relative label of a time: "now" within a minute, then whole minutes and hours, from 24 hours on calendar days of
 * the zone ("yesterday", "3 days ago"), then weeks, months and years; in English the minutes and hours in the
 * prototype's words ("12 min ago", "1 h ago", `near`). A time ahead reads the same way ("in 5 min", "tomorrow").
 */
export function relativeTime(epochMs: number, { locale, timeZone, now }: TimeOptions): string {
  const format = cached(
    relativeFormats,
    locale,
    () => new Intl.RelativeTimeFormat(locale, { numeric: 'auto', style: 'short' }),
  );
  const delta = epochMs - now;
  const size = Math.abs(delta);
  const sign = delta < 0 ? -1 : 1;
  if (size < MINUTE) return format.format(0, 'second');
  if (size < HOUR) return near(locale, format, sign * Math.floor(size / MINUTE), 'minute');
  if (size < DAY) return near(locale, format, sign * Math.floor(size / HOUR), 'hour');
  // 24 hours and more within one calendar day (the day a clock is set back) are still a day apart
  const days = dayNumber(epochMs, timeZone) - dayNumber(now, timeZone) || sign;
  const count = Math.abs(days);
  if (count < 7) return format.format(days, 'day');
  if (count < 30) return format.format(sign * Math.floor(count / 7), 'week');
  if (count < 365) return format.format(sign * Math.floor(count / 30), 'month');
  return format.format(sign * Math.floor(count / 365), 'year');
}

const clockFormats = new Map<string, Intl.DateTimeFormat>();
const weekdayFormats = new Map<string, Intl.DateTimeFormat>();

/**
 * A time of day as the design's clock writes it (the prototype's `quotaClock`): `14:05` today, the next day's word in
 * front tomorrow ("Tomorrow 14:05", "Morgen 14:05", by `Intl.RelativeTimeFormat`), the short weekday within the week
 * around today ("Mon 14:05", "Mo. 14:05"), the date beyond it (`08.12.2026 14:05`); the zone and the clock from the
 * caller.
 */
export function dayClock(epochMs: number, { locale, timeZone, now }: TimeOptions): string {
  const key = `${locale} ${timeZone}`;
  const time = cached(
    clockFormats,
    key,
    () => new Intl.DateTimeFormat(locale, { timeZone, hourCycle: 'h23', hour: '2-digit', minute: '2-digit' }),
  ).format(epochMs);
  const days = dayNumber(epochMs, timeZone) - dayNumber(now, timeZone);
  if (days === 0) return time;
  if (days === 1) {
    const word = cached(
      relativeFormats,
      locale,
      () => new Intl.RelativeTimeFormat(locale, { numeric: 'auto', style: 'short' }),
    ).format(1, 'day');
    return `${word.charAt(0).toLocaleUpperCase(locale)}${word.slice(1)} ${time}`;
  }
  if (Math.abs(days) < 7) {
    const weekday = cached(
      weekdayFormats,
      key,
      () => new Intl.DateTimeFormat(locale, { timeZone, weekday: 'short' }),
    ).format(epochMs);
    return `${weekday} ${time}`;
  }
  return `${exactDate(epochMs, { locale, timeZone })} ${time}`;
}

/** The exact local date and time of a relative label, to the minute (`08.12.2026, 14:05`). */
export function exactTime(epochMs: number, { locale, timeZone }: Pick<TimeOptions, 'locale' | 'timeZone'>): string {
  return cached(
    exactFormats,
    `${locale} ${timeZone}`,
    () =>
      new Intl.DateTimeFormat(locale, {
        timeZone,
        hourCycle: 'h23',
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
      }),
  ).format(epochMs);
}

const dateFormats = new Map<string, Intl.DateTimeFormat>();

/** The exact local date of a time, without its time of day (`08.12.2026`): a day such as the target day of a
 *  milestone, in the zone it is meant in. */
export function exactDate(epochMs: number, { locale, timeZone }: Pick<TimeOptions, 'locale' | 'timeZone'>): string {
  return cached(
    dateFormats,
    `${locale} ${timeZone}`,
    () => new Intl.DateTimeFormat(locale, { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' }),
  ).format(epochMs);
}

const shortDateFormats = new Map<string, Intl.DateTimeFormat>();

/** The local date as it is written in a sentence, without leading zeros (`10.1.2027`, `1/10/2027`): a day that stands
 *  beside its relative label, such as the expiry of an ignored entry. */
export function shortDate(epochMs: number, { locale, timeZone }: Pick<TimeOptions, 'locale' | 'timeZone'>): string {
  return cached(
    shortDateFormats,
    `${locale} ${timeZone}`,
    () => new Intl.DateTimeFormat(locale, { timeZone, year: 'numeric', month: 'numeric', day: 'numeric' }),
  ).format(epochMs);
}

/** The time of a log line: local `HH:MM:SS`, the date in front when it is not today (the event time without its
 *  milliseconds). */
export function logTime(epochMs: number, options: TimeOptions): string {
  return formatEventTime(epochMs, options).replace(/[.,]\d{3}$/, '');
}

const offsetFormats = new Map<string, Intl.DateTimeFormat>();

/** The log time with the zone's UTC offset at that time (`02:30:00 GMT+2`), for a time that names a thing: the hour a
 *  clock is set back reads twice without it. */
export function zonedLogTime(epochMs: number, options: TimeOptions): string {
  const { locale, timeZone } = options;
  const offset = cached(
    offsetFormats,
    `${locale} ${timeZone}`,
    () => new Intl.DateTimeFormat(locale, { timeZone, timeZoneName: 'shortOffset' }),
  )
    .formatToParts(epochMs)
    .find((part) => part.type === 'timeZoneName')!.value;
  return `${logTime(epochMs, options)} ${offset}`;
}

const SPAN_UNITS = ['day', 'hour', 'minute'] as const;

/**
 * A time span in the words of the locale ("2 hr 14 min", "3 days 4 hr", "5 min"): whole minutes, rounded up, so a span
 * that is not over never reads as nothing; its largest unit and, unless that is zero, the unit after it ("3 days", not
 * "3 days 5 min"). A span of zero or less is "0 min".
 */
export function spanText(ms: number, locale: Locale): string {
  const total = Math.max(0, Math.ceil(ms / MINUTE));
  const amounts = [Math.floor(total / 1440), Math.floor((total % 1440) / 60), total % 60] as const;
  const first = amounts[0] > 0 ? 0 : amounts[1] > 0 ? 1 : 2;
  return [first, first + 1]
    .filter((index) => index === first || (amounts[index] ?? 0) > 0)
    .map((index) => {
      const unit = SPAN_UNITS[index]!;
      return cached(
        unitFormats,
        `${locale} ${unit}`,
        () => new Intl.NumberFormat(locale, { style: 'unit', unit, unitDisplay: 'short' }),
      ).format(amounts[index]!);
    })
    .join(' ');
}

/** The time left until `epochMs` ("2 hr 14 min"), null once it is reached. */
export function durationUntil(epochMs: number, { locale, now }: Pick<TimeOptions, 'locale' | 'now'>): string | null {
  return epochMs <= now ? null : spanText(epochMs - now, locale);
}

/**
 * The time to `epochMs` in the words of the catalog `calm` ("in 2 hr 14 min", "now" once it is reached): the one
 * wording of the time to a reset, for the time label and for a sentence that names the time beside it. The caller
 * loads the catalog (`core/i18n/lazy/calm`).
 */
export function untilLabel(epochMs: number, options: Pick<TimeOptions, 'locale' | 'now'>, t: I18n['t']): string {
  const left = durationUntil(epochMs, options);
  return left === null ? t('calm.time.now') : t('calm.time.in', { duration: left });
}
