// U-WEB-platform (operations page, ADR-4753): the target of `GET /v1/platform/operations`, the hub's items with their
// times and its clock whatever this browser's says, a colour that ends at `stale_at` and never holds without an end, the
// moment the first of them ends, a neutral word for a kind or a state the page does not know, and a malformed answer as
// `unavailable`.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  COLOURS,
  colourAt,
  decidingResult,
  endTime,
  firingAlert,
  hubTime,
  isAhead,
  isAlerting,
  isLastKnown,
  isOld,
  isSource,
  kindWord,
  loadOperations,
  moment,
  nextEnd,
  numberedText,
  operationsSearch,
  parseOperations,
  stateWord,
} from '../../../src/core/platform/operations';
import type { RequestsContext } from '../../../src/core/requests/client';

/** The browser's clock when it asks: two hours behind the hub's. */
const WALL = Date.parse('2026-12-31T08:00:00.000Z');
const ASKED = { steady: 7_000, wall: WALL };
/** The hub's clock at the answer. */
const HUB = Date.parse('2026-12-31T10:00:00.000Z');
const ITEM = {
  key: 'device:a',
  kind: 'device',
  ref: 'a',
  name: 'device-a',
  state: 'online',
  colour: 'green',
  value: { reasons: [] },
  measured_at: '2026-12-31T09:59:50.000Z',
  stale_at: '2026-12-31T10:00:50.000Z',
  changed_at: '2026-12-31T09:00:00.000Z',
};
const MISSING = {
  ...ITEM,
  key: 'backup',
  kind: 'backup',
  ref: null,
  name: null,
  state: 'not_measured',
  colour: 'grey',
  measured_at: null,
  stale_at: null,
};
const SUMMARY = {
  total: 2,
  green: 1,
  yellow: 0,
  red: 0,
  grey: 1,
  measured_at: '2026-12-31T09:59:50.000Z',
  stale_at: '2026-12-31T10:00:40.000Z',
};
const ANSWER = { as_of: '2026-12-31T10:00:00.000Z', summary: SUMMARY, items: [ITEM, MISSING], truncated: false };

describe('the items of the operations page', () => {
  beforeEach(() => vi.useFakeTimers({ now: WALL }));
  afterEach(() => vi.useRealTimers());

  it('asks the hub for the order and the limit', async () => {
    const request = vi.fn(async () => ANSWER);
    const context = { client: { request } } as unknown as Pick<RequestsContext, 'client'>;
    expect(await loadOperations(context, 'kind', 500)).toEqual(parseOperations(ANSWER, moment()));
    expect(request).toHaveBeenCalledWith('GET', '/v1/platform/operations?order=kind&limit=500');
  });

  it('sends a search in the body, with the codes whose words hold the text', async () => {
    const words: Record<string, string> = {
      'platform-operations.kind.backup': 'Backup',
      'platform-operations.state.failed': 'Backup failed',
      'platform-operations.state.quiet': 'No alert is firing',
      'platform-alerts.rule.rule-a': 'The backup is old',
    };
    const search = (text: string) =>
      operationsSearch(text, ['rule-a', 'rule-b'], (key) => (words[key] ?? '').toLowerCase().includes(text));
    expect(search('backup')).toEqual({ text: 'backup', kinds: ['backup'], states: ['failed'], rules: ['rule-a'] });
    // the word of the evaluation while nothing fires, never its other states
    expect(search('no alert')).toEqual({ text: 'no alert', kinds: [], states: ['quiet'], rules: [] });
    const request = vi.fn(async () => ANSWER);
    const context = { client: { request } } as unknown as Pick<RequestsContext, 'client'>;
    expect(await loadOperations(context, 'kind', 500, search('backup'))).toEqual(parseOperations(ANSWER, moment()));
    const body = { q: 'backup', order: 'kind', limit: 500, kinds: ['backup'], states: ['failed'], rules: ['rule-a'] };
    expect(request.mock.calls).toEqual([['POST', '/v1/platform/operations/search', { body }]]);
  });

  it('keeps every time as the hub dated it, beside the clock of the hub', () => {
    const found = parseOperations(ANSWER, ASKED);
    const clock = { asOf: HUB, asked: ASKED };
    expect(found).toEqual({
      clock,
      summary: { total: 2, green: 1, yellow: 0, red: 0, grey: 1, staleAt: HUB + 40_000 },
      items: [
        {
          key: 'device:a',
          kind: 'device',
          ref: 'a',
          name: 'device-a',
          state: 'online',
          colour: 'green',
          value: { reasons: [] },
          measuredAt: Date.parse('2026-12-31T09:59:50.000Z'),
          staleAt: HUB + 50_000,
        },
        expect.objectContaining({ key: 'backup', ref: null, name: null, measuredAt: null, staleAt: null }),
      ],
      truncated: false,
    });
    expect(parseOperations({ ...ANSWER, summary: null, items: [], truncated: true }, ASKED)).toEqual({
      clock,
      summary: null,
      items: [],
      truncated: true,
    });
  });

  it('moves the clock of the hub by the time that passed, whatever the clock of the browser is set to', () => {
    const { clock } = parseOperations(ANSWER, ASKED);
    const after = (steady: number, wall: number) => ({ steady: ASKED.steady + steady, wall: WALL + wall });
    expect([0, 5_000, 90_000].map((passed) => hubTime(clock, ASKED.steady + passed) - HUB)).toEqual([0, 5_000, 90_000]);
    expect(hubTime(clock, ASKED.steady - 5_000)).toBe(HUB); // read before the answer came
    // an end: set back the browser's clock prolongs nothing, and the sleep only that one counts ends a colour
    expect(endTime(clock, after(5_000, 5_000))).toBe(HUB + 5_000);
    expect(endTime(clock, after(5_000, -3_600_000))).toBe(HUB + 5_000);
    expect(endTime(clock, after(5_000, 3_600_000))).toBe(HUB + 3_600_000);
  });

  it('takes up to a second of the future for the difference of two clocks', () => {
    expect([-1, 0, 1_000, 1_001].map((ahead) => isAhead(HUB + ahead, HUB))).toEqual([false, false, false, true]);
  });

  it('ends every colour at its time, and gives none to an item without an end', () => {
    for (const colour of COLOURS) {
      const [item] = parseOperations({ ...ANSWER, items: [{ ...ITEM, colour }] }, ASKED).items;
      expect(colourAt(item!, HUB + 49_999)).toBe(colour);
      expect(isOld(item!, HUB + 49_999)).toBe(false);
      expect(colourAt(item!, HUB + 50_000)).toBe('grey');
      expect(isOld(item!, HUB + 50_000)).toBe(true);
      const [endless] = parseOperations({ ...ANSWER, items: [{ ...ITEM, colour, stale_at: null }] }, ASKED).items;
      expect(colourAt(endless!, HUB)).toBe('grey');
      expect(isOld(endless!, HUB)).toBe(false);
    }
  });

  it('ends the numbers with the first item they count in a colour', () => {
    const until = (stale_at: string, colour = 'green') =>
      parseOperations({ ...ANSWER, items: [{ ...ITEM, colour, stale_at }, MISSING] }, ASKED).summary!;
    // an older hub counts an item that has ended as green: the numbers are old with it
    const ended = until('2026-12-31T09:59:59.000Z');
    expect([ended.green, isOld(ended, HUB)]).toEqual([1, true]);
    expect(isOld(until('2026-12-31T09:59:59.000Z', 'grey'), HUB)).toBe(false);
    expect(until('2027-01-01T10:00:00.000Z').staleAt).toBe(parseOperations(ANSWER, ASKED).summary!.staleAt);
  });

  it('finds the shown number of a name as the bare one', () => {
    const shown = (text: string) => numberedText(text, ' · no. ', 'Device without a readable name');
    expect(['device-a · no. 501', 'device-a · NO. 1,234', '· no. 7'].map(shown)).toEqual([
      'device-a 501',
      'device-a 1234',
      '7',
    ]);
    expect(shown('Device without a readable name · no. 1,234')).toBe('1234'); // the hub knows no name of it
    for (const text of ['device-a', 'device-a 501', 'device-a · no.', 'a · no. one']) expect(shown(text)).toBe(text);
  });

  it('names when the first of what is shown in a colour ends', () => {
    const found = parseOperations(ANSWER, ASKED);
    expect(nextEnd(found, HUB)).toBe(HUB + 40_000);
    expect(nextEnd(found, HUB + 40_000)).toBe(HUB + 50_000);
    expect(nextEnd(found, HUB + 50_000)).toBeNull();
    const grey = parseOperations({ ...ANSWER, summary: null, items: [{ ...ITEM, colour: 'grey' }, MISSING] }, ASKED);
    expect(nextEnd(grey, HUB)).toBeNull();
  });

  it('has a neutral word for what it does not know', () => {
    expect([kindWord('volume'), kindWord('probe')]).toEqual(['volume', 'other']);
    expect([stateWord('critical'), stateWord('odd')]).toEqual(['critical', 'other']);
  });

  it('knows an operations source, the result that decides its line and that "out of date" was never a known state', () => {
    expect(['hub_env', 'live_tests', 'device', 'hub'].map((kind) => isSource({ kind }))).toEqual([
      true,
      true,
      false,
      false,
    ]);
    const values = [{ result: 'host' }, { result: 'odd' }, { result: 5 }, {}];
    expect(values.map((value) => decidingResult({ value }))).toEqual(['host', null, null, null]);
    const items = ['ok', 'outdated'].map((state) => ({ ...ITEM, state }));
    const found = parseOperations({ ...ANSWER, items }, ASKED).items;
    expect(found.map((item) => isLastKnown(item, HUB + 49_999))).toEqual([false, false]);
    expect(found.map((item) => isLastKnown(item, HUB + 50_000))).toEqual([true, false]);
  });

  it('reads what a firing alert is about, and leaves out what is none', () => {
    expect(['alert', 'alerts', 'hub_env'].map((kind) => isAlerting({ kind }))).toEqual([true, true, false]);
    const alertOf = (fields: Record<string, unknown>) =>
      firingAlert(parseOperations({ ...ANSWER, items: [{ ...ITEM, kind: 'alert', ...fields }] }, ASKED).items[0]!);
    const value = { since: '2026-12-31T09:00:00.000Z', labels: { vm: 'vm-a' }, device_name: 'device-a', more: true };
    expect(alertOf({ ref: 'rule-a', name: 'A rule', value })).toEqual({
      rule: 'rule-a',
      title: 'A rule',
      labels: { vm: 'vm-a' },
      deviceName: 'device-a',
      since: Date.parse('2026-12-31T09:00:00.000Z'),
      more: true,
    });
    const bare = { rule: 'rule-a', title: 'rule-a', labels: {}, deviceName: null, since: null, more: false };
    for (const odd of [{}, { since: 'odd', labels: { vm: 1 }, device_name: 5, more: 'yes' }])
      expect(alertOf({ ref: 'rule-a', name: null, value: odd })).toEqual(bare);
    expect(alertOf({ ref: null })).toBeNull();
    expect(alertOf({ kind: 'alerts', ref: null })).toBeNull();
  });

  type Case = [name: string, body: unknown];
  it.each<Case>([
    ['nothing', null],
    ['no items', { ...ANSWER, items: {} }],
    ['no word on a cut', { ...ANSWER, truncated: 'no' }],
    ['no clock', { ...ANSWER, as_of: null }],
    ['an odd clock', { ...ANSWER, as_of: 'now' }],
    ['an odd summary', { ...ANSWER, summary: 5 }],
    ...['total', 'red', 'yellow', 'green', 'grey'].map((name): Case => [
      `no number ${name}`,
      { ...ANSWER, summary: { ...SUMMARY, [name]: -1 } },
    ]),
    ['a summary without an end', { ...ANSWER, summary: { ...SUMMARY, stale_at: null } }],
    ['an item that is none', { ...ANSWER, items: ['a'] }],
    ...Object.entries({
      key: '',
      kind: null,
      ref: 3,
      name: '',
      state: null,
      colour: 'blue',
      value: null,
      measured_at: 'x',
      stale_at: 7,
    }).map(([name, value]): Case => [`an odd ${name}`, { ...ANSWER, items: [{ ...ITEM, [name]: value }] }]),
  ])('takes no answer with %s', (_name, body) => {
    expect(() => parseOperations(body, ASKED)).toThrow(HubError);
  });
});
