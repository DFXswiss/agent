// Calendar days of work management (ADR-906 section 5; work package WM-22): the start and the due date of a task are
// calendar days the hub holds (`work_day` of `contracts/common.json`, `YYYY-MM-DD` of the years 1900 to 2999), never a
// moment. The timeline and the date fields count with them as whole days since 1970-01-01 (`dayNumber`), so no time
// zone and no daylight saving time touches a day; a day is shown in words by `formatDay`, which formats it as the UTC
// day it is. The client computes no "today" of its own: the timeline takes the reader's day from the hub's window (the
// hub answers the 91 days from the reader's day when a read names no window, WM-09), and whether a task is overdue is
// the hub's state for the reader's day (`task_reader.overdue`).
import type { Locale } from '../i18n';

/** The form of a day (`work_day`): the years 1900 to 2999 (`agent_hub.tasks.days.DAY_MIN`, `DAY_MAX`). */
export const DAY_RE = /^(19|2[0-9])[0-9]{2}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$/;

const MS_PER_DAY = 86_400_000;

/** Whether `value` is a day the hub takes: the form and a date that exists (no 31 February). */
export function isDay(value: unknown): value is string {
  if (typeof value !== 'string' || !DAY_RE.test(value)) return false;
  return dayText(dayNumber(value)) === value;
}

/** The day as whole days since 1970-01-01 (its form checked by the caller). */
export function dayNumber(day: string): number {
  const [year, month, date] = day.split('-').map(Number) as [number, number, number];
  return Math.round(Date.UTC(year, month - 1, date) / MS_PER_DAY);
}

/** The day of a number of days since 1970-01-01. */
export function dayText(number: number): string {
  return new Date(number * MS_PER_DAY).toISOString().slice(0, 10);
}

/** The day `count` days after `day` (before it for a negative count). */
export const addDays = (day: string, count: number): string => dayText(dayNumber(day) + count);

/** The days from `from` to `to`, `to` included (0 for the same day, negative when `to` is earlier). */
export const daysBetween = (from: string, to: string): number => dayNumber(to) - dayNumber(from);

/** The weekday of a day: 0 Monday … 6 Sunday (1970-01-01 was a Thursday; a day before it counts the same way). */
export const weekday = (day: string): number => (((dayNumber(day) + 3) % 7) + 7) % 7;

/** A day in words for `locale` ("Dec 21, 2026", "21. Dez. 2026"), formatted as the UTC day it is. */
export function formatDay(day: string, locale: Locale, style: 'long' | 'short' = 'long'): string {
  const options: Intl.DateTimeFormatOptions =
    style === 'long'
      ? { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' }
      : { day: 'numeric', month: 'short', timeZone: 'UTC' };
  return new Intl.DateTimeFormat(locale, options).format(new Date(dayNumber(day) * MS_PER_DAY));
}

/** The first and the last day a date field takes (`work_day`: the years 1900 to 2999). */
export const DAY_MIN = '1900-01-01';
export const DAY_MAX = '2999-12-31';

/** What a date field holds as the hub takes it: a day, null for an empty field, undefined for a value of no day. */
export function fieldDay(value: string): string | null | undefined {
  if (value === '') return null;
  return isDay(value) ? value : undefined;
}

/** Why a form of the two dates does not send: a field that holds no day, or a start after the due date (the hub
 *  refuses that order); null when it may send. */
export function datesProblem(start: string, due: string): 'invalid' | 'order' | null {
  const from = fieldDay(start);
  const to = fieldDay(due);
  if (from === undefined || to === undefined) return 'invalid';
  if (from !== null && to !== null && dayNumber(from) > dayNumber(to)) return 'order';
  return null;
}

/** A month in words for `locale` ("Jan 2027"; the short form "Jan" without the year). */
export function formatMonth(day: string, locale: Locale, style: 'long' | 'short' = 'long'): string {
  const options: Intl.DateTimeFormatOptions =
    style === 'long' ? { month: 'short', year: 'numeric', timeZone: 'UTC' } : { month: 'short', timeZone: 'UTC' };
  return new Intl.DateTimeFormat(locale, options).format(new Date(dayNumber(day) * MS_PER_DAY));
}
