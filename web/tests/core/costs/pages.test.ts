// U-WEB-costs (ADR-1010, 03-api.md section 4.11b "Short lists and pages"): one page of a full list of the cost
// monitoring - its span, its rows with a malformed one left out, and its cursor; an answer without one of them is
// `unavailable`; the pages after the first ask for exactly the span the first one summed.
import { describe, expect, it, vi } from 'vitest';
import { nextQuery, pageReader, parsePage, partParams } from '../../../src/core/costs/pages';
import type { CostQuery } from '../../../src/core/costs/period';
import { HubError } from '../../../src/core/net/signedFetch';
import { answered, FROM, overview, TO } from './fixtures';

const WEEK: CostQuery = { period: '7d', from: null, to: null, bucket: 'hour', tz: 'Europe/Zurich' };
const numbers = (list: readonly unknown[]) => list.filter((item) => typeof item === 'number');
const page = (patch: Record<string, unknown> = {}) => ({
  ...(answered('/?part=models', overview()) as object),
  models: [1, 'x', 2],
  ...patch,
});

describe('one page of a full list', () => {
  it('names its span, its rows and the cursor of the next page', () => {
    expect(parsePage(page({ next_before: 'c2' }), 'models', numbers)).toEqual({
      from: Date.parse(FROM),
      to: Date.parse(TO),
      timeZone: 'UTC',
      rows: [1, 2],
      next: 'c2',
    });
    expect(parsePage(page(), 'models', numbers).next).toBeNull();
  });

  it.each([
    ['no object', null],
    ['a span without a start', page({ from: 5 })],
    ['a span whose end is no time', page({ to: 'later' })],
    ['no time zone', page({ time_zone: null })],
    ['no rows', page({ models: undefined })],
    ['no cursor', page({ next_before: undefined })],
    ['a whole answer', overview()],
  ])('is unavailable: %s', (_name, body) => {
    expect(() => parsePage(body, 'models', numbers)).toThrow(new HubError('unavailable', 200));
  });

  it('is read at its target', async () => {
    const request = vi.fn(async () => page());
    const found = await pageReader('models', numbers)({ client: { request } } as never, 'target');
    expect(request).toHaveBeenCalledWith('GET', 'target');
    expect(found.rows).toEqual([1, 2]);
  });
});

describe('the parameters of a page', () => {
  it('name the list, its order unless it is the default, and the cursor', () => {
    expect(partParams(WEEK, 'tasks', 'tasks_sort', null, null).toString()).toBe(
      'period=7d&bucket=hour&tz=Europe%2FZurich&part=tasks',
    );
    expect(partParams(WEEK, 'tasks', 'tasks_sort', 'real_asc', 'c2').toString()).toBe(
      'period=7d&bucket=hour&tz=Europe%2FZurich&part=tasks&tasks_sort=real_asc&before=c2',
    );
  });

  it('of the pages after the first ask for the span it summed, without a bucket', () => {
    expect(nextQuery(WEEK, { from: Date.parse(FROM), to: Date.parse(TO) })).toEqual({
      period: 'range',
      from: FROM,
      to: TO,
      bucket: null,
      tz: 'Europe/Zurich',
    });
  });
});
