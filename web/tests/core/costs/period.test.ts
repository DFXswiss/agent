// U-WEB-costs (ADR-1010, 06-web.md section 9.3): the period of the cost monitoring in the address - Today by default,
// 7 days, 30 days or a chosen span of two date-time fields sent as header times, the bucket Hour or Day or the hub's
// default, the viewer's time zone - and the query that keeps it on another page.
import { describe, expect, it } from 'vitest';
import {
  bucketOf,
  costQuery,
  fieldTime,
  fieldValue,
  periodOf,
  periodSearch,
  proposedSpan,
  queryParams,
  refusedField,
} from '../../../src/core/costs/period';
import { HubError } from '../../../src/core/net/signedFetch';

describe('the period of the address', () => {
  it('is Today without a choice or with an unknown one, else the chosen period', () => {
    expect([
      periodOf(undefined),
      periodOf(''),
      periodOf('year'),
      periodOf('7d'),
      periodOf('30d'),
      periodOf('range'),
    ]).toEqual(['today', 'today', 'today', '7d', '30d', 'range']);
    expect([bucketOf(undefined), bucketOf('week'), bucketOf('hour'), bucketOf('day')]).toEqual([
      null,
      null,
      'hour',
      'day',
    ]);
  });

  it('turns the fields of a chosen span into header times and back', () => {
    const at = new Date(2026, 11, 3, 9, 30).getTime();
    expect(fieldValue(at)).toBe('2026-12-03T09:30');
    expect(fieldTime('2026-12-03T09:30')).toBe(new Date(2026, 11, 3, 9, 30).toISOString());
    // no time, and a day that does not exist
    expect([
      fieldTime(''),
      fieldTime('2026-12-03'),
      fieldTime('2026-02-31T10:00'),
      fieldTime('2026-13-01T10:00'),
    ]).toEqual([null, null, null, null]);
    expect(proposedSpan(at)).toEqual({ from: '2026-11-26T09:30', to: '2026-12-03T09:30' });
  });

  it('asks the hub for the period, its bucket and the time zone; a chosen span only with two times', () => {
    expect(costQuery({}, 'UTC')).toEqual({ period: 'today', from: null, to: null, bucket: null, tz: 'UTC' });
    // a span of the address belongs to the chosen span only
    expect(costQuery({ period: '7d', from: '2026-12-01T00:00', bucket: 'hour' }, 'Europe/Zurich')).toEqual({
      period: '7d',
      from: null,
      to: null,
      bucket: 'hour',
      tz: 'Europe/Zurich',
    });
    expect(costQuery({ period: 'range', from: '2026-12-01T00:00', to: '2026-12-02T12:00' }, 'UTC')).toEqual({
      period: 'range',
      from: fieldTime('2026-12-01T00:00'),
      to: fieldTime('2026-12-02T12:00'),
      bucket: null,
      tz: 'UTC',
    });
    expect(costQuery({ period: 'range', from: '2026-12-01T00:00', to: '' }, 'UTC')).toBeNull();
    expect(costQuery({ period: 'range', to: '2026-12-01T00:00' }, 'UTC')).toBeNull();
    expect(costQuery({ period: 'range', from: '2026-12-01T00:00' }, 'UTC')).toBeNull();
  });

  it('writes the parameters of a request', () => {
    expect(queryParams({ period: '30d', from: null, to: null, bucket: 'day', tz: 'UTC' }).toString()).toBe(
      'period=30d&bucket=day&tz=UTC',
    );
    expect(
      queryParams({ period: 'range', from: '2026-12-01T00:00:00.000Z', to: null, bucket: null, tz: 'UTC' }).toString(),
    ).toBe('period=range&tz=UTC');
  });

  it("names the field of the period the hub's refusal points to, and none for any other failure", () => {
    const refused = (detail: unknown, code = 'request_invalid') => refusedField(new HubError(code, 400, detail));
    expect(refused({ pointers: ['/to'] })).toBe('to');
    expect(refused({ pointers: ['/x', 7, '/bucket'] })).toBe('bucket');
    expect(refused({ pointers: ['/from'] })).toBe('from');
    expect(refused({ pointers: ['/period'] })).toBe('period');
    expect(refused({ pointers: ['/tz'] })).toBeNull();
    expect(refused({ pointers: '/to' })).toBeNull();
    expect(refused(null)).toBeNull();
    expect(refused({ pointers: ['/to'] }, 'forbidden')).toBeNull();
    expect(refusedField(new Error('request_invalid'))).toBeNull();
  });

  it('keeps the period of the address on another page, and nothing for the default', () => {
    expect(periodSearch({})).toBe('');
    expect(periodSearch({ period: '', from: '', to: '', bucket: '' })).toBe('');
    expect(periodSearch({ period: 'range', from: '2026-12-01T00:00', to: '2026-12-02T00:00', bucket: 'hour' })).toBe(
      '?period=range&from=2026-12-01T00%3A00&to=2026-12-02T00%3A00&bucket=hour',
    );
  });
});
