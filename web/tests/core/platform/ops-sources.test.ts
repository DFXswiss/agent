// U-WEB-ops-sources (06-web.md section 7.7, ADR-4755): the reader of the operations sources refuses every answer out
// of form, a result is never green once its `stale_at` has passed or without one, and the times of the next reads.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it, vi } from 'vitest';
import {
  COLOURS,
  LEAD_MS,
  nextEnd,
  nextRead,
  type OpsResult,
  readOpsSources,
  RESULT_KINDS,
  RESULT_STATES,
  shownResult,
} from '../../../src/core/platform/ops-sources';
import { WEB_DIR } from '../../helpers';

const AT = '2026-12-31T10:00:00.000Z';
const item = (over: Record<string, unknown> = {}) => ({
  kind: 'hub',
  state: 'ok',
  colour: 'green',
  value: {},
  measured_at: AT,
  stale_at: '2026-12-31T10:03:00.000Z',
  changed_at: AT,
  ...over,
});
const source = (over: Record<string, unknown> = {}) => ({
  id: 's1',
  kind: 'hub_env',
  name: 'hub-env-a',
  origin: 'https://hub-a.example',
  created_at: AT,
  retired_at: null,
  items: [item()],
  ...over,
});
const read = (answer: unknown) => readOpsSources({ request: vi.fn(async () => answer) as never });

describe('readOpsSources', () => {
  it('reads the sources in the order of the hub', async () => {
    const request = vi.fn(async () => ({
      sources: [
        source({ items: [item({ measured_at: null, stale_at: null, state: 'not_reported', colour: 'grey' })] }),
        source({ id: 's2', name: 'live-a', retired_at: AT, items: [] }),
      ],
      truncated: false,
    }));
    expect(await readOpsSources({ request: request as never })).toEqual([
      {
        id: 's1',
        name: 'hub-env-a',
        retired: false,
        items: [{ kind: 'hub', state: 'not_reported', colour: 'grey', value: {}, measuredAt: null, staleAt: null }],
      },
      { id: 's2', name: 'live-a', retired: true, items: [] },
    ]);
    expect(request).toHaveBeenCalledWith('GET', '/v1/platform/ops-sources');
  });

  it.each([
    ['no object', null],
    ['no list', { sources: {} }],
    ['a source that is none', { sources: ['x'] }],
    ['a source without an ID', { sources: [source({ id: 1 })] }],
    ['a source without a name', { sources: [source({ name: null })] }],
    ['a source without its results', { sources: [source({ items: null })] }],
    ['a source without the time it was retired', { sources: [source({ retired_at: undefined })] }],
    ['a result that is none', { sources: [source({ items: [1] })] }],
    ['an unknown kind', { sources: [source({ items: [item({ kind: 'x' })] })] }],
    ['an unknown state', { sources: [source({ items: [item({ state: 'x' })] })] }],
    ['an unknown colour', { sources: [source({ items: [item({ colour: 'blue' })] })] }],
    ['no value', { sources: [source({ items: [item({ value: null })] })] }],
    ['a time out of form', { sources: [source({ items: [item({ stale_at: 'soon' })] })] }],
  ])('refuses %s', async (_, answer) => {
    await expect(read(answer)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('knows the kinds, states and colours of the contract', () => {
    const contract = JSON.parse(
      readFileSync(join(WEB_DIR, '../contracts/api/platform-ops-sources.response.json'), 'utf8'),
    ) as { $defs: { item: { properties: Record<'kind' | 'state' | 'colour', { enum: string[] }> } } };
    const { kind, state, colour } = contract.$defs.item.properties;
    expect([kind.enum, state.enum, colour.enum]).toEqual([[...RESULT_KINDS], [...RESULT_STATES], [...COLOURS]]);
  });
});

describe('shownResult', () => {
  const stored = (colour: OpsResult['colour'], staleAt: number | null): OpsResult => ({
    kind: 'hub',
    state: 'ok',
    colour,
    value: {},
    measuredAt: 0,
    staleAt,
  });

  it('shows the stored colour until the result ends, then grey', () => {
    expect(shownResult(stored('green', 1000), 999)).toEqual({ state: 'ok', colour: 'green' });
    expect(shownResult(stored('red', 1000), 999)).toEqual({ state: 'ok', colour: 'red' });
    for (const colour of COLOURS)
      expect(shownResult(stored(colour, 1000), 1000)).toEqual({ state: 'outdated', colour: 'grey' });
  });

  it('never shows a result without an end better than grey', () => {
    expect(shownResult(stored('green', null), 0)).toEqual({ state: 'ok', colour: 'grey' });
  });
});

describe('the next times', () => {
  it('names the first end that comes', () => {
    expect(nextEnd([], 0)).toBeNull();
    expect(nextEnd([5, 10], 10)).toBeNull();
    expect(nextEnd([5, 30, 20], 5)).toBe(20);
  });

  it('reads shortly before an end, once more at it and never after it', () => {
    const end = 100_000;
    expect(nextRead([end], 0)).toBe(end - LEAD_MS);
    expect(nextRead([end], end - LEAD_MS)).toBe(end);
    expect(nextRead([end], end)).toBeNull();
    expect(nextRead([end, end - 5_000], 0)).toBe(end - 5_000 - LEAD_MS);
  });
});
