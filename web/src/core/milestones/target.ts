// The target a person enters for a milestone (ADR-1049 section 3): a day, an optional time of day and the zone they
// mean, by default the browser's own, so "by today" is the person's day. The form checks only the form of the input;
// the hub computes the due time from it and refuses a local time that does not exist in the zone (`/target/time`).
import type { Target } from './model';

const DAY = /^(\d{4})-(\d{2})-(\d{2})$/;
const TIME = /^([01]\d|2[0-3]):([0-5]\d)$/;

/** A day `YYYY-MM-DD` of the calendar between the years 1900 and 2999 (the hub's bound). */
export function dayValid(value: string): boolean {
  const match = DAY.exec(value);
  if (match === null) return false;
  const [year, month, day] = [Number(match[1]), Number(match[2]), Number(match[3])];
  const date = new Date(Date.UTC(year, month - 1, day));
  return (
    year >= 1900 &&
    year <= 2999 &&
    date.getUTCFullYear() === year &&
    date.getUTCMonth() === month - 1 &&
    date.getUTCDate() === day
  );
}

/** A time of day `HH:MM`, or '' for none (the end of the day). */
export const timeValid = (value: string): boolean => value === '' || TIME.test(value);

/** The time of a stored target as the form shows it (`HH:MM`; the hub may keep seconds). */
export const timeOfTarget = (target: Pick<Target, 'time'>): string => target.time?.slice(0, 5) ?? '';

/** The zones to choose from: `UTC` and the regions the browser knows, with `current` among them. */
export function zones(current: string): string[] {
  const known = typeof Intl.supportedValuesOf === 'function' ? Intl.supportedValuesOf('timeZone') : [];
  return [...new Set(['UTC', current, ...known])].sort((a, b) => (a === 'UTC' ? -1 : b === 'UTC' ? 1 : a < b ? -1 : 1));
}

/** The target of the form's fields. */
export const targetOf = (day: string, time: string, zone: string): Target => ({
  day,
  time: time === '' ? null : time,
  zone,
});
