// U-WEB-calm-time (ADR-796, 06-web.md section 12.4): the times of calm pages – relative labels by locale, the exact
// local time, the log time without milliseconds and the time left until a reset, as a span and as its label.
import { describe, expect, it } from 'vitest';
import {
  dayClock,
  durationUntil,
  exactDate,
  exactTime,
  logTime,
  relativeTime,
  shortDate,
  spanText,
  untilLabel,
  zonedLogTime,
} from '../../src/core/calm/time';
import { createI18n, type Locale } from '../../src/core/i18n';
import '../../src/core/i18n/lazy/calm';

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
const ZURICH = 'Europe/Zurich';
/** 2026-12-08 14:00 in Zurich. */
const NOW = Date.UTC(2026, 11, 8, 13, 0, 0);

const relative = (locale: Locale, at: number, now = NOW, timeZone = ZURICH) =>
  relativeTime(at, { locale, timeZone, now });

describe('dayClock', () => {
  const clock = (locale: Locale, at: number) => dayClock(at, { locale, timeZone: ZURICH, now: NOW });

  it('writes the time of day today, "Tomorrow" or the weekday in front otherwise, as the design\'s clock', () => {
    // today (Tuesday, 8 December, in Zurich)
    expect(clock('en', NOW - 5 * MINUTE)).toBe('13:55');
    expect(clock('de', NOW - 5 * MINUTE)).toBe('13:55');
    // tomorrow, with the locale's word, capitalized
    expect(clock('en', NOW + DAY)).toBe('Tomorrow 14:00');
    expect(clock('de', NOW + DAY)).toBe('Morgen 14:00');
    // another day of the week around today: its short weekday in the locale's form ("Mo" or "Mo." by the ICU data)
    const weekday = (locale: Locale, at: number) =>
      new Intl.DateTimeFormat(locale, { timeZone: ZURICH, weekday: 'short' }).format(at);
    expect(clock('en', NOW - DAY)).toBe('Mon 14:00');
    expect(clock('de', NOW - DAY)).toBe(`${weekday('de', NOW - DAY)} 14:00`);
    expect(clock('de', NOW - DAY)).toMatch(/^Mo\.? 14:00$/);
    expect(clock('en', NOW + 3 * DAY)).toBe('Fri 14:00');
    expect(clock('de', NOW + 3 * DAY)).toMatch(/^Fr\.? 14:00$/);
    // beyond the week: the date
    const far = NOW - 10 * DAY;
    expect(clock('de', far)).toBe(`${exactDate(far, { locale: 'de', timeZone: ZURICH })} 14:00`);
    // the calendar day of the zone decides: 23:30 in Zurich on the same date is still today
    expect(clock('en', Date.UTC(2026, 11, 8, 22, 30))).toBe('23:30');
  });
});

describe('relativeTime', () => {
  it('says "now" within a minute, before and after', () => {
    expect(relative('de', NOW)).toBe('jetzt');
    expect(relative('de', NOW - 30_000)).toBe('jetzt');
    expect(relative('en', NOW - 59_999)).toBe('now');
    expect(relative('en', NOW + 59_999)).toBe('now');
  });

  it('counts whole minutes and hours below a day', () => {
    expect(relative('de', NOW - 5 * MINUTE)).toBe('vor 5 Min.');
    expect(relative('en', NOW - 5 * MINUTE)).toBe('5 min ago');
    expect(relative('de', NOW - (HOUR - 1))).toBe('vor 59 Min.');
    expect(relative('de', NOW - 3 * HOUR)).toBe('vor 3 Std.');
    expect(relative('en', NOW - 3 * HOUR - 59 * MINUTE)).toBe('3 h ago');
    expect(relative('de', NOW - (DAY - 1))).toBe('vor 23 Std.');
  });

  it('reads a time ahead the same way', () => {
    expect(relative('de', NOW + 5 * MINUTE)).toBe('in 5 Min.');
    expect(relative('en', NOW + 2 * HOUR)).toBe('in 2 h');
    expect(relative('de', NOW + DAY)).toBe('morgen');
    expect(relative('en', NOW + DAY)).toBe('tomorrow');
    expect(relative('de', NOW + 800 * DAY)).toBe('in 2 Jahren');
  });

  it('counts calendar days of the zone from 24 hours on', () => {
    expect(relative('de', NOW - DAY)).toBe('gestern');
    expect(relative('en', NOW - DAY)).toBe('yesterday');
    expect(relative('de', NOW - 6 * DAY)).toBe('vor 6 Tagen');
    // 47 hours before 00:30 in Zurich is two calendar days back there, one in UTC (23:30 there)
    const night = Date.UTC(2026, 11, 8, 23, 30);
    expect(relative('en', night - 47 * HOUR, night)).toBe('2 days ago');
    expect(relative('de', night - 47 * HOUR, night)).toBe('vorgestern');
    expect(relative('en', night - 47 * HOUR, night, 'UTC')).toBe('yesterday');
  });

  it('keeps a day between two times of the one calendar day that has 25 hours', () => {
    // Zurich, 2026-10-25: 00:10 summer time and 23:50 winter time are 24 h 40 min apart
    const early = Date.UTC(2026, 9, 24, 22, 10);
    const late = Date.UTC(2026, 9, 25, 22, 50);
    expect(relative('de', early, late)).toBe('gestern');
    expect(relative('en', late, early)).toBe('tomorrow');
  });

  it('counts weeks, months and years beyond', () => {
    expect(relative('de', NOW - 7 * DAY)).toBe('letzte Woche');
    expect(relative('en', NOW - 14 * DAY)).toBe('2 wk. ago');
    expect(relative('de', NOW - 29 * DAY)).toBe('vor 4 Wochen');
    expect(relative('de', NOW - 30 * DAY)).toBe('letzten Monat');
    expect(relative('en', NOW - 120 * DAY)).toBe('4 mo. ago');
    // the locale data sets a no-break space before the short month word
    expect(relative('de', NOW - 364 * DAY).replace('\u00a0', ' ')).toBe('vor 12 Monaten');
    expect(relative('de', NOW - 365 * DAY)).toBe('letztes Jahr');
    expect(relative('en', NOW - 800 * DAY)).toBe('2 yr. ago');
  });
});

describe('exactTime', () => {
  it('gives the local date and time to the minute, by locale and zone', () => {
    const at = Date.UTC(2026, 11, 8, 13, 5, 9, 123);
    expect(exactTime(at, { locale: 'de', timeZone: ZURICH })).toBe('08.12.2026, 14:05');
    expect(exactTime(at, { locale: 'en', timeZone: ZURICH })).toBe('12/08/2026, 14:05');
    expect(exactTime(at, { locale: 'de', timeZone: 'UTC' })).toBe('08.12.2026, 13:05');
    // midnight is 00, not 24
    expect(exactTime(Date.UTC(2026, 11, 8, 23, 0), { locale: 'en', timeZone: ZURICH })).toBe('12/09/2026, 00:00');
  });
});

describe('exactDate', () => {
  it('gives the local date without a time of day, by locale and zone', () => {
    // 23:30 UTC is already the next day in Zurich
    const at = Date.UTC(2026, 11, 8, 23, 30);
    expect(exactDate(at, { locale: 'de', timeZone: ZURICH })).toBe('09.12.2026');
    expect(exactDate(at, { locale: 'en', timeZone: ZURICH })).toBe('12/09/2026');
    expect(exactDate(at, { locale: 'de', timeZone: 'UTC' })).toBe('08.12.2026');
  });
});

describe('shortDate', () => {
  it('gives the local date without leading zeros, by locale and zone', () => {
    // 23:30 UTC is already the next day in Zurich
    const at = Date.UTC(2027, 0, 9, 23, 30);
    expect(shortDate(at, { locale: 'de', timeZone: ZURICH })).toBe('10.1.2027');
    expect(shortDate(at, { locale: 'en', timeZone: ZURICH })).toBe('1/10/2027');
    expect(shortDate(at, { locale: 'de', timeZone: 'UTC' })).toBe('9.1.2027');
  });
});

describe('logTime', () => {
  it('is HH:MM:SS today and carries the date on another day, never milliseconds', () => {
    const at = Date.UTC(2026, 11, 8, 9, 7, 3, 987);
    expect(logTime(at, { locale: 'de', timeZone: ZURICH, now: NOW })).toBe('10:07:03');
    expect(logTime(at, { locale: 'en', timeZone: ZURICH, now: NOW })).toBe('10:07:03');
    expect(logTime(at - DAY, { locale: 'de', timeZone: ZURICH, now: NOW })).toBe('07.12.2026 10:07:03');
    expect(logTime(at - DAY, { locale: 'en', timeZone: ZURICH, now: NOW })).toBe('12/07/2026 10:07:03');
  });
});

describe('zonedLogTime', () => {
  it('tells the two hours apart when the clock is set back, by the UTC offset', () => {
    const first = Date.UTC(2026, 9, 25, 0, 30, 0);
    const zoned = (locale: Locale, at: number, timeZone = ZURICH) => zonedLogTime(at, { locale, timeZone, now: NOW });
    expect(zoned('de', first)).toBe('25.10.2026 02:30:00 GMT+2');
    expect(zoned('de', first + HOUR)).toBe('25.10.2026 02:30:00 GMT+1');
    expect(zoned('en', first)).toBe('10/25/2026 02:30:00 GMT+2');
    expect(zoned('en', first + HOUR)).toBe('10/25/2026 02:30:00 GMT+1');
    expect(zoned('en', NOW, 'Asia/Kolkata')).toBe('18:30:00 GMT+5:30');
  });
});

describe('spanText', () => {
  it('names the two largest units in the words of the locale', () => {
    expect(spanText(2 * HOUR + 14 * MINUTE, 'de')).toBe('2 Std. 14 Min.');
    expect(spanText(2 * HOUR + 14 * MINUTE, 'en')).toBe('2 hr 14 min');
    expect(spanText(3 * DAY + 4 * HOUR + 30 * MINUTE, 'de')).toBe('3 Tg. 4 Std.');
    expect(spanText(3 * DAY + 4 * HOUR + 30 * MINUTE, 'en')).toBe('3 days 4 hr');
    expect(spanText(5 * MINUTE, 'de')).toBe('5 Min.');
  });

  it('leaves a zero second unit away and never skips a unit', () => {
    expect(spanText(2 * HOUR, 'de')).toBe('2 Std.');
    expect(spanText(DAY, 'en')).toBe('1 day');
    expect(spanText(3 * DAY + 5 * MINUTE, 'en')).toBe('3 days');
  });

  it('rounds up to whole minutes and is never negative', () => {
    expect(spanText(1, 'de')).toBe('1 Min.');
    expect(spanText(2 * HOUR + 13 * MINUTE + 1000, 'de')).toBe('2 Std. 14 Min.');
    expect(spanText(0, 'de')).toBe('0 Min.');
    expect(spanText(-5 * MINUTE, 'en')).toBe('0 min');
  });
});

describe('durationUntil', () => {
  it('is the time left, null once the time is reached', () => {
    expect(durationUntil(NOW + 2 * HOUR + 14 * MINUTE, { locale: 'de', now: NOW })).toBe('2 Std. 14 Min.');
    expect(durationUntil(NOW + 1, { locale: 'en', now: NOW })).toBe('1 min');
    expect(durationUntil(NOW, { locale: 'de', now: NOW })).toBeNull();
    expect(durationUntil(NOW - HOUR, { locale: 'de', now: NOW })).toBeNull();
  });
});

describe('untilLabel', () => {
  it('is "in" and the time left in the words of the catalog, "now" once the time is reached', () => {
    const label = (locale: Locale, at: number) => untilLabel(at, { locale, now: NOW }, createI18n(locale).t);
    expect(label('de', NOW + 2 * HOUR + 14 * MINUTE)).toBe('in 2 Std. 14 Min.');
    expect(label('en', NOW + 3 * DAY)).toBe('in 3 days');
    expect(label('en', NOW + 1)).toBe('in 1 min');
    expect(label('de', NOW)).toBe('jetzt');
    expect(label('en', NOW - HOUR)).toBe('now');
  });
});
