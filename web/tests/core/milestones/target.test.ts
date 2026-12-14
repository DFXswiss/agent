// The target a person enters (ADR-1049 section 3): the form of the day and the time, the zones to choose from and the
// target of the form's fields.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { dayValid, targetOf, timeOfTarget, timeValid, zones } from '../../../src/core/milestones/target';

afterEach(() => vi.unstubAllGlobals());

describe('the target of a milestone', () => {
  it('takes a day of the calendar between 1900 and 2999', () => {
    expect(dayValid('2026-12-20')).toBe(true);
    expect(dayValid('2028-02-29')).toBe(true);
    expect(dayValid('1900-01-01')).toBe(true);
    expect(dayValid('2999-12-31')).toBe(true);
    for (const day of [
      '',
      '2026-12-2',
      '20-12-2026',
      '2026-02-30',
      '2026-13-01',
      '2026-00-10',
      '1899-12-31',
      '3000-01-01',
    ])
      expect(dayValid(day), day).toBe(false);
  });

  it('takes a time of day or none', () => {
    expect(timeValid('')).toBe(true);
    expect(timeValid('00:00')).toBe(true);
    expect(timeValid('23:59')).toBe(true);
    for (const time of ['24:00', '9:00', '12:60', '12:00:00']) expect(timeValid(time), time).toBe(false);
    expect(timeOfTarget({ time: '14:30:00' })).toBe('14:30');
    expect(timeOfTarget({ time: null })).toBe('');
  });

  it('offers UTC first, the zone of the person and the regions the browser knows', () => {
    const list = zones('Europe/Zurich');
    expect(list[0]).toBe('UTC');
    expect(list).toContain('Europe/Zurich');
    expect(list).toContain('America/New_York');
    expect([...list.slice(1)].sort()).toEqual(list.slice(1));
    expect(new Set(list).size).toBe(list.length);
  });

  it('keeps UTC and the zone of the person where the browser lists no regions', () => {
    // an Intl of an older browser: everything else as it is
    vi.stubGlobal('Intl', Object.assign(Object.create(Intl) as object, { supportedValuesOf: undefined }));
    expect(zones('Asia/Tokyo')).toEqual(['UTC', 'Asia/Tokyo']);
    expect(zones('UTC')).toEqual(['UTC']);
  });

  it('builds the target of the fields, without a time for an empty one', () => {
    expect(targetOf('2026-12-20', '', 'UTC')).toEqual({ day: '2026-12-20', time: null, zone: 'UTC' });
    expect(targetOf('2026-12-20', '09:30', 'UTC')).toEqual({ day: '2026-12-20', time: '09:30', zone: 'UTC' });
  });
});
