// The reader's day in the web client (ADR-906 section 12, invariant 15; work package WM-11): the twin of the hub's
// `agent_hub.tasks.days` and of the agent tool's `agent_platform.querydays`. All three are tested against the shared
// vectors `contracts/vectors/query/days.json`.
//
// The hub computes every day-dependent value for the time zone a request names (`tz`). The one exception is the part
// of a query the client evaluates itself: there the client makes every day-dependent comparison - a function of the
// reader's day and a time compared with a day alike - for the same time zone it sends to the hub. That is what this
// module is for; nothing else in the web client computes a day of a query.
//
// A time is a number of milliseconds since 1970 in UTC (the resolution of the API, 03-api.md section 1). A zone is
// read through the browser's time zone data (`Intl.DateTimeFormat`); a wall time that does not exist in a zone (a
// clock change) is read as Python's `zoneinfo` reads it with `fold=0`: the offset before the change, so a day whose
// midnight falls into a gap starts at the first instant after the gap, and a wall time that exists twice is its
// first instant.

/** A calendar day: year, month 1-12, day 1-31. */
export interface Day {
  readonly year: number;
  readonly month: number;
  readonly day: number;
}

export const UTC_NAME = 'UTC';
export const DAY_RE = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/;
export const DURATION_RE = /^([+-]?)([0-9]{1,5})([dwhm])$/;
/** An instant in the time form of the API. */
export const INSTANT_RE =
  /^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]\.[0-9]{3}Z$/;
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY_MS = 24 * HOUR;
/** The calendar days a query names (the hub's bounds): every one of them has its instants in every time zone. */
export const DAY_MIN: Day = { year: 1900, month: 1, day: 1 };
export const DAY_MAX: Day = { year: 2999, month: 12, day: 31 };
export const INSTANT_MIN = utc(1900, 1, 1);
export const INSTANT_MAX = utc(2999, 12, 31, 23, 59, 59, 999);
export const DAY = 'day';
export const WEEK = 'week';
export type Unit = typeof DAY | typeof WEEK;
export type Duration = readonly [number, 'd' | 'w' | 'h' | 'm'];

/** The milliseconds of a UTC wall time; a year below 100 stays that year (`Date.UTC` would read 1900 + it). */
export function utc(year: number, month: number, day: number, hour = 0, minute = 0, second = 0, ms = 0): number {
  const found = new Date(0);
  found.setUTCFullYear(year, month - 1, day);
  found.setUTCHours(hour, minute, second, ms);
  return found.getTime();
}

/** The calendar day of a UTC wall time in milliseconds. */
export function dayOf(wall: number): Day {
  const found = new Date(wall);
  return { year: found.getUTCFullYear(), month: found.getUTCMonth() + 1, day: found.getUTCDate() };
}

/** A day in the form `YYYY-MM-DD`. */
export function dayText(day: Day): string {
  const pad = (value: number, width: number) => String(value).padStart(width, '0');
  return `${pad(day.year, 4)}-${pad(day.month, 2)}-${pad(day.day, 2)}`;
}

/** The first milliseconds of a day as a UTC wall time. */
export function dayWall(day: Day): number {
  return utc(day.year, day.month, day.day);
}

function compareDays(a: Day, b: Day): number {
  return dayWall(a) - dayWall(b);
}

/** The calendar day of `YYYY-MM-DD` (years 0001 to 9999), null for any other text. */
export function calendarDay(text: string): Day | null {
  if (!DAY_RE.test(text)) return null;
  const [year, month, day] = text.split('-').map(Number) as [number, number, number];
  if (year < 1 || month < 1 || month > 12 || day < 1) return null;
  const found = dayOf(utc(year, month, day));
  return found.year === year && found.month === month && found.day === day ? found : null;
}

/** The calendar day of `YYYY-MM-DD` between `DAY_MIN` and `DAY_MAX`, null for any other text. */
export function parseDay(text: string): Day | null {
  const found = calendarDay(text);
  return found !== null && compareDays(found, DAY_MIN) >= 0 && compareDays(found, DAY_MAX) <= 0 ? found : null;
}

/** The time of a text in the API's time form that names an instant of the calendar, null for any other text. */
export function rowTime(text: string): number | null {
  if (!INSTANT_RE.test(text)) return null;
  const day = calendarDay(text.slice(0, 10));
  if (day === null) return null;
  const [hour, minute, second] = text.slice(11, 19).split(':').map(Number) as [number, number, number];
  return utc(day.year, day.month, day.day, hour, minute, second, Number(text.slice(20, 23)));
}

/** The instant of a text in the API's time form between `INSTANT_MIN` and `INSTANT_MAX`, null for any other text. */
export function parseInstant(text: string): number | null {
  const found = rowTime(text);
  return found !== null && found >= INSTANT_MIN && found <= INSTANT_MAX ? found : null;
}

/** A time in the API's time form. */
export function instantText(time: number): string {
  const found = new Date(time);
  const pad = (value: number, width: number) => String(value).padStart(width, '0');
  return (
    `${dayText(dayOf(time))}T${pad(found.getUTCHours(), 2)}:${pad(found.getUTCMinutes(), 2)}:` +
    `${pad(found.getUTCSeconds(), 2)}.${pad(found.getUTCMilliseconds(), 3)}Z`
  );
}

/** `[amount, unit]` of a duration (`-7d` is `[-7, 'd']`), null for a text out of form. */
export function parseDuration(text: string): Duration | null {
  const found = DURATION_RE.exec(text);
  if (found === null) return null;
  const amount = Number(found[2]);
  return [found[1] === '-' ? -amount : amount, found[3] as Duration[1]];
}

/** A time zone: the offset in milliseconds of its wall clock from UTC at a time. */
export interface Zone {
  readonly name: string;
  offset(time: number): number;
}

export const UTC_ZONE: Zone = { name: UTC_NAME, offset: () => 0 };

const FORMATS = new Map<string, Intl.DateTimeFormat>();

/**
 * The zone of a name through the browser's time zone data, null for a name the browser does not know. The name is
 * taken as it is: which names the hub takes is the hub's to say (`zone.ts`: a refused zone is read again without it).
 */
export function zoneOf(name: string): Zone | null {
  if (name === UTC_NAME) return UTC_ZONE;
  let format = FORMATS.get(name);
  if (format === undefined) {
    try {
      format = new Intl.DateTimeFormat('en-US', {
        timeZone: name,
        hourCycle: 'h23',
        era: 'short',
        year: 'numeric',
        month: 'numeric',
        day: 'numeric',
        hour: 'numeric',
        minute: 'numeric',
        second: 'numeric',
      });
    } catch {
      return null;
    }
    FORMATS.set(name, format);
  }
  const reader = format;
  return {
    name,
    offset(time: number): number {
      const parts: Record<string, string> = {};
      for (const part of reader.formatToParts(new Date(time))) parts[part.type] = part.value;
      const year = parts.era === 'BC' || parts.era === 'B' ? 1 - Number(parts.year) : Number(parts.year);
      const wall = utc(
        year,
        Number(parts.month),
        Number(parts.day),
        Number(parts.hour),
        Number(parts.minute),
        Number(parts.second),
      );
      // the wall clock in whole seconds: the offset is the difference to the time without its milliseconds
      return wall - (time - (((time % 1000) + 1000) % 1000));
    },
  };
}

/** The wall time of a time in a zone, as a UTC wall time in milliseconds. */
export function wallOf(time: number, zone: Zone): number {
  return time + zone.offset(time);
}

/**
 * The time of a wall time in a zone (`fold=0`, module comment): the one time whose wall time it is; of two, the
 * first; of none (a gap), the wall time read with the offset before the gap.
 */
export function timeOf(wall: number, zone: Zone): number {
  const before = zone.offset(wall - DAY_MS);
  const after = zone.offset(wall + DAY_MS);
  const found = [...new Set([before, after])]
    .map((offset) => wall - offset)
    .filter((time) => wallOf(time, zone) === wall)
    .sort((a, b) => a - b);
  return found.length > 0 ? (found[0] as number) : wall - before;
}

/** The first instant of a calendar day in a zone. */
export function dayStart(day: Day, zone: Zone): number {
  return timeOf(dayWall(day), zone);
}

/** The day after a day. */
export function nextDay(day: Day, days = 1): Day {
  return dayOf(dayWall(day) + days * DAY_MS);
}

/** `now` moved by a duration: days and weeks move the wall clock of the zone, hours and minutes the instant. */
export function shifted(now: number, zone: Zone, duration: Duration): number {
  const [amount, unit] = duration;
  if (unit === 'h') return now + amount * HOUR;
  if (unit === 'm') return now + amount * MINUTE;
  return timeOf(wallOf(now, zone) + amount * (unit === 'd' ? DAY_MS : 7 * DAY_MS), zone);
}

/** The calendar day of a time in a zone. */
export function localDay(time: number, zone: Zone): Day {
  return dayOf(wallOf(time, zone));
}

function firstDay(unit: Unit, now: number, zone: Zone): Day {
  const today = localDay(now, zone);
  if (unit === DAY) return today;
  // Monday is the first day of a week: `getUTCDay` counts from Sunday
  const weekday = (new Date(dayWall(today)).getUTCDay() + 6) % 7;
  return nextDay(today, -weekday);
}

/** The first instant of the reader's day or week (Monday to Sunday) that holds `now`. */
export function startOf(unit: Unit, now: number, zone: Zone): number {
  return dayStart(firstDay(unit, now, zone), zone);
}

/** The first instant after the reader's day or week that holds `now` (exclusive). */
export function endOf(unit: Unit, now: number, zone: Zone): number {
  return dayStart(nextDay(firstDay(unit, now, zone), unit === DAY ? 1 : 7), zone);
}
