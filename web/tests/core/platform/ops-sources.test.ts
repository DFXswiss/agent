// U-WEB-ops-sources (06-web.md section 7.7, ADR-4755): the reader of the operations sources refuses every answer out
// of form, a result is never green once its `stale_at` has passed or without one, every time stays the hub's beside its
// clock from when the answer was asked for, and when the next one ends.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { endTime, moment } from '../../../src/core/platform/hub-clock';
import {
  COLOURS,
  nextEnd,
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
const readSources = (...sources: readonly unknown[]) => read({ as_of: AT, sources });

afterEach(() => void vi.useRealTimers());

describe('readOpsSources', () => {
  it('reads the sources in the order of the hub', async () => {
    const request = vi.fn(async () => ({
      as_of: AT,
      sources: [
        source({ items: [item({ measured_at: null, stale_at: null, state: 'not_reported', colour: 'grey' })] }),
        source({ id: 's2', name: 'live-a', retired_at: AT, items: [] }),
      ],
      truncated: false,
    }));
    expect((await readOpsSources({ request: request as never })).sources).toEqual([
      {
        id: 's1',
        name: 'hub-env-a',
        retired: false,
        items: [
          {
            kind: 'hub',
            state: 'not_reported',
            colour: 'grey',
            value: {},
            failedTests: [],
            passedTests: [],
            measuredAt: null,
            staleAt: null,
          },
        ],
      },
      { id: 's2', name: 'live-a', retired: true, items: [] },
    ]);
    expect(request).toHaveBeenCalledWith('GET', '/v1/platform/ops-sources');
  });

  it.each([
    ['behind', -2 * 3_600_000],
    ['ahead of', 2 * 3_600_000],
  ])('ends a result on time in a browser whose clock is %s that of the hub', async (_, wrong) => {
    vi.useFakeTimers({ toFake: ['Date', 'performance', 'setTimeout'], now: Date.parse(AT) + wrong });
    // the answer takes 20 seconds: the hub's clock is one within them, so the time counts from before the request
    const request = async () => {
      vi.advanceTimersByTime(20_000);
      return { as_of: AT, sources: [source()] };
    };
    const { clock, sources } = await readOpsSources({ request: request as never });
    const [hub] = sources[0]!.items;
    expect([hub!.measuredAt, hub!.staleAt]).toEqual([Date.parse(AT), Date.parse(AT) + 3 * 60_000]); // the hub's own
    vi.advanceTimersByTime(3 * 60_000 - 20_000 - 1);
    expect(shownResult(hub!, endTime(clock, moment())).colour).toBe('green');
    vi.advanceTimersByTime(1);
    expect(shownResult(hub!, endTime(clock, moment()))).toEqual({ state: 'outdated', colour: 'grey' });
  });

  it('reads the single tests of a run, the failed ones apart', async () => {
    const single = (name: string) => ({ name, group: 'pages', duration_ms: 5 });
    const value = { failed_tests: [single('a')], passed_tests: [single('b'), single('c')] };
    const { sources } = await readSources(source({ items: [item({ value })] }));
    const [found] = sources;
    expect(found!.items[0]!.failedTests).toEqual([{ name: 'a', group: 'pages', durationMs: 5 }]);
    expect(found!.items[0]!.passedTests.map(({ name }) => name)).toEqual(['b', 'c']);
  });

  it.each([
    ['no list', {}],
    ['a test that is none', ['a']],
    ['a test without a name', [{ group: 'g', duration_ms: 5 }]],
    ['a test without a group', [{ name: 'a', duration_ms: 5 }]],
    ['a test without its duration', [{ name: 'a', group: 'g' }]],
  ])('refuses single tests that are %s', async (_, tests) => {
    for (const value of [{ failed_tests: tests }, { passed_tests: tests }])
      await expect(readSources(source({ items: [item({ value })] }))).rejects.toMatchObject({ code: 'unavailable' });
  });

  it.each([
    ['no object', null],
    ['no list', { as_of: AT, sources: {} }],
    ["no time of the hub's clock", { sources: [source()] }],
    ["a time of the hub's clock out of form", { as_of: 'now', sources: [source()] }],
  ])('refuses %s', async (_, answer) => {
    await expect(read(answer)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it.each([
    ['a source that is none', 'x'],
    ['a source without an ID', source({ id: 1 })],
    ['a source without a name', source({ name: null })],
    ['a source without its results', source({ items: null })],
    ['a source without the time it was retired', source({ retired_at: undefined })],
    ['a result that is none', source({ items: [1] })],
    ['an unknown kind', source({ items: [item({ kind: 'x' })] })],
    ['an unknown state', source({ items: [item({ state: 'x' })] })],
    ['an unknown colour', source({ items: [item({ colour: 'blue' })] })],
    ['no value', source({ items: [item({ value: null })] })],
    ['a time out of form', source({ items: [item({ stale_at: 'soon' })] })],
  ])('refuses %s', async (_, one) => {
    await expect(readSources(one)).rejects.toMatchObject({ code: 'unavailable' });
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
    failedTests: [],
    passedTests: [],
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

describe('nextEnd', () => {
  it('names the first end that comes', () => {
    expect(nextEnd([], 0)).toBeNull();
    expect(nextEnd([5, 10], 10)).toBeNull();
    expect(nextEnd([5, 30, 20], 5)).toBe(20);
  });
});
