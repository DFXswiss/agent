// U-WEB-work-timeline (ADR-906 section 5; WM-22): the calendar days of work management - the hub's form of a day
// (1900 to 2999, a date that exists), whole days since 1970-01-01 with no time zone and no daylight saving time, the
// weekday, and a day and a month in words as the UTC day they are.
import { describe, expect, it } from 'vitest';
import {
  addDays,
  DAY_RE,
  dayNumber,
  dayText,
  daysBetween,
  formatDay,
  formatMonth,
  isDay,
  weekday,
} from '../../../src/core/work/days';

describe('the form of a day', () => {
  it('takes the days of the years 1900 to 2999 that exist', () => {
    for (const day of ['1900-01-01', '1970-01-01', '2026-12-23', '2028-02-29', '2999-12-31']) {
      expect(isDay(day)).toBe(true);
      expect(DAY_RE.test(day)).toBe(true);
    }
  });

  it('refuses a day of another form, of another century, or one that does not exist', () => {
    for (const value of [
      '1899-12-31',
      '3000-01-01',
      '2026-02-30',
      '2027-02-29',
      '2026-13-01',
      '2026-00-10',
      '2026-1-01',
      '2026-01-01T00:00:00Z',
      ' 2026-01-01',
      '',
      20260101,
      null,
      undefined,
    ]) {
      expect(isDay(value)).toBe(false);
    }
  });
});

describe('days as numbers', () => {
  it('counts whole days since 1970-01-01, before it negative', () => {
    expect(dayNumber('1970-01-01')).toBe(0);
    expect(dayNumber('1970-01-02')).toBe(1);
    expect(dayNumber('1969-12-31')).toBe(-1);
    expect(dayText(0)).toBe('1970-01-01');
    expect(dayText(dayNumber('2026-12-23'))).toBe('2026-12-23');
    expect(dayText(dayNumber('1900-01-01'))).toBe('1900-01-01');
  });

  it('adds days over the end of a month, a year and a leap day, and counts the days between two days', () => {
    expect(addDays('2026-12-23', 9)).toBe('2027-01-01');
    expect(addDays('2028-02-28', 1)).toBe('2028-02-29');
    expect(addDays('2028-03-01', -1)).toBe('2028-02-29');
    expect(addDays('2026-03-28', 2)).toBe('2026-03-30');
    expect(daysBetween('2026-12-23', '2026-12-23')).toBe(0);
    expect(daysBetween('2026-12-23', '2027-03-23')).toBe(90);
    expect(daysBetween('2027-03-23', '2026-12-23')).toBe(-90);
  });

  it('names the weekday from Monday 0 to Sunday 6, also before 1970', () => {
    expect(weekday('2026-12-21')).toBe(0);
    expect(weekday('2026-12-23')).toBe(2);
    expect(weekday('2026-12-27')).toBe(6);
    expect(weekday('1970-01-01')).toBe(3);
    expect(weekday('1969-12-29')).toBe(0);
    expect(weekday('1900-01-01')).toBe(0);
  });
});

describe('days in words', () => {
  it('formats the UTC day in the long and the short form of the locale', () => {
    expect(formatDay('2026-12-23', 'en')).toBe('Dec 23, 2026');
    expect(formatDay('2026-12-23', 'en', 'short')).toBe('Dec 23');
    expect(formatDay('2026-03-01', 'de')).toBe('1. März 2026');
    expect(formatDay('2026-03-01', 'de', 'short')).toBe('1. März');
    expect(formatMonth('2027-01-15', 'en')).toBe('Jan 2027');
    expect(formatMonth('2027-03-15', 'de')).toBe('März 2027');
    expect(formatMonth('2027-01-15', 'en', 'short')).toBe('Jan');
    expect(formatMonth('2027-03-15', 'de', 'short')).toBe('Mär');
  });
});
