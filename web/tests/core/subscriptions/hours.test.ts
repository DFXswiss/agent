// U-WEB-subscriptions (hours, SUB-HOURS, ADR-896): the token use per hour – the span the page reads for a range (from
// the start of the hour that holds now minus the range up to now, in the hours of the viewer's zone), the answer of
// `GET /v1/me/subscriptions/usage/hours` checked hour by hour and line by line, one series per line of the course
// "net free" (and the user's own use of other subscriptions) with the hub's sums (an hour without use a bar of 0, no
// series when nothing was used), and the label of an hour on a night the clock changes.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { historyRange } from '../../../src/core/subscriptions/summary';
import {
  browserOffset,
  HOUR_MS,
  hourLabel,
  hoursChart,
  hoursLineOf,
  hoursLineParts,
  hourTime,
  hourStart,
  hoursTarget,
  hoursWindow,
  loadHours,
  OTHER,
  parseHours,
  zoneMinute,
  type ZoneOffset,
} from '../../../src/core/subscriptions/hours';

const T = Date.parse('2026-12-02T12:07:30.000Z');
const iso = (at: number) => new Date(at).toISOString();
const at = (text: string) => Date.parse(text);
const ZONE = process.env.TZ;

// the zone of the process comes back after each test (the CI runners' zone is UTC when none is set)
afterEach(() => {
  process.env.TZ = ZONE ?? 'UTC';
  vi.useRealTimers();
});

/** A fixed offset of `minutes` east of UTC (as `getTimezoneOffset` counts it: the negative). */
const east =
  (minutes: number): ZoneOffset =>
  () =>
    -minutes;

describe('every answer the hub gives for a range', () => {
  /** The hub's answer of a request of the hours (`agent_hub.subscriptions.hours.answer`): first the order it leaves,
   *  with its figures null, then the hours of the span the request named, every hour, a line per category and provider
   *  of both providers and the user's use of others. */
  function hub(prepared: boolean) {
    const asked: string[] = [];
    const request = async (_method: string, target: string) => {
      asked.push(target);
      const query = new URL(target, 'https://hub.invalid').searchParams;
      const since = Date.parse(query.get('since')!);
      const until = Date.parse(query.get('until')!);
      const head = { since: iso(since), until: iso(until), minute: Number(query.get('minute')) };
      if (!query.has('order'))
        return { ...head, hours: null, lines: null, order: { id: 'o'.repeat(22), state: 'waiting' } };
      const count = Math.ceil((until - since) / HOUR_MS);
      const tokens = (seed: number) => Array.from({ length: count }, (_, index) => (index * seed) % 7);
      const lines = [
        { category: 'workspace', provider: 'claude', tokens: tokens(1) },
        { category: 'workspace', provider: 'openai', tokens: tokens(2) },
        { category: 'view', provider: 'claude', tokens: tokens(3) },
        { category: OTHER, provider: 'openai', tokens: tokens(4) },
      ];
      const hours = Array.from({ length: count }, (_, index) => ({
        start: iso(since + index * HOUR_MS),
        tokens: lines.reduce((sum, line) => sum + line.tokens[index]!, 0),
      }));
      return { ...head, hours, lines, prepared };
    };
    return { asked, context: { client: { request } } as never };
  }

  const ranges = ['1h', '5h', '24h', '7d', '30d', '90d'];
  // UTC, a zone of half and of three quarters of an hour east, one of half an hour west, and one a whole hour west
  const zones = [0, 330, 345, -210, -60];

  it.each(ranges.flatMap((range) => zones.flatMap((zone) => [true, false].map((prepared) => [range, zone, prepared]))))(
    'reads the bars of %s in a zone %i minutes east (prepared %s) without a failure',
    async (range, zone, prepared) => {
      vi.useFakeTimers({ now: T });
      const { asked, context } = hub(prepared as boolean);
      const read = loadHours(context, historyRange(range as string), T, () => true, east(zone as number));
      await vi.advanceTimersByTimeAsync(100);
      const found = await read;
      const window = hoursWindow(historyRange(range as string), T, zoneMinute(T, east(zone as number)));
      const count = Math.ceil((window.until - window.since) / HOUR_MS);
      expect(asked).toEqual([hoursTarget(window), `${hoursTarget(window)}&order=${'o'.repeat(22)}`]);
      expect(found.hours).toHaveLength(count);
      expect(found.prepared).toBe(prepared);
      expect(found.lines.map((line) => hoursLineOf(line.category, line.provider))).toEqual([
        'workspace:claude',
        'workspace:openai',
        'view:claude',
        'other:openai',
      ]);
      const course = ['view:openai', 'workspace:claude'];
      expect(hoursChart(found, course).series.map((series) => series.metric)).toEqual([
        'view:openai',
        'workspace:claude',
        'workspace:openai',
        'view:claude',
        'other:openai',
      ]);
    },
  );

  it('reads an answer without an hour as the empty state', () => {
    const found = parseHours({ since: iso(T), until: iso(T), minute: 0, hours: [], lines: [], prepared: true });
    expect(found).toEqual({ hours: [], lines: [], prepared: true });
    expect(hoursChart(found)).toEqual({ x: [], series: [] });
  });
});

describe('the span of the bars', () => {
  it('begins at the hour of the viewer that holds now minus the range and ends now', () => {
    expect(hourStart(T, 0)).toBe(at('2026-12-02T12:00:00.000Z'));
    expect(hourStart(T, 30)).toBe(at('2026-12-02T11:30:00.000Z'));
    expect(hourStart(at('2026-12-02T12:45:00.000Z'), 45)).toBe(at('2026-12-02T12:45:00.000Z'));
    expect(hoursWindow(historyRange('24h'), T, 0)).toEqual({
      since: at('2026-12-01T12:00:00.000Z'),
      until: T,
      minute: 0,
    });
    expect(hoursWindow(historyRange('1h'), T, 30)).toEqual({
      since: at('2026-12-02T10:30:00.000Z'),
      until: T,
      minute: 30,
    });
    expect(hoursTarget(hoursWindow(historyRange('7d'), T, 15))).toBe(
      '/v1/me/subscriptions/usage/hours?since=2026-11-25T11%3A15%3A00.000Z&until=2026-12-02T12%3A07%3A30.000Z&minute=15',
    );
  });

  it('takes the minute of the zone: whole hours, half and three quarters of an hour, east and west', () => {
    expect(zoneMinute(T, east(0))).toBe(0);
    expect(zoneMinute(T, east(60))).toBe(0);
    expect(zoneMinute(T, east(-300))).toBe(0);
    expect(zoneMinute(T, east(330))).toBe(30); // UTC+05:30: 00:00 there is 18:30 UTC
    expect(zoneMinute(T, east(345))).toBe(15); // UTC+05:45
    expect(zoneMinute(T, east(-210))).toBe(30); // UTC−03:30
    expect(zoneMinute(T, east(-570))).toBe(30); // UTC−09:30
    expect(zoneMinute(T, east(358))).toBe(0); // rounded to the hub's five minutes
    // the browser's zone
    process.env.TZ = 'Asia/Kolkata';
    expect(browserOffset(T)).toBe(-330);
    expect(zoneMinute(T)).toBe(30);
  });
});

describe('the answer of the hub', () => {
  const answer = {
    since: '2026-12-02T09:00:00.000Z',
    until: iso(T),
    minute: 0,
    hours: [
      { start: '2026-12-02T10:00:00.000Z', tokens: 0 },
      { start: '2026-12-02T09:00:00.000Z', tokens: 1250 },
      { start: '2026-12-02T11:00:00.000Z', tokens: 37 },
      { start: '2026-12-02T12:00:00.000Z', tokens: 4 },
    ],
    // in the order of `hours` as the hub sends them
    lines: [
      { category: 'workspace', provider: 'claude', tokens: [0, 1000, 30, 0] },
      { category: 'workspace', provider: 'openai', tokens: [0, 200, 0, 4] },
      { category: 'view', provider: 'claude', tokens: [0, 0, 0, 0] },
      { category: 'view', provider: 'openai', tokens: [0, 0, 0, 0] },
      { category: 'other', provider: 'claude', tokens: [0, 50, 0, 0] },
      { category: 'other', provider: 'openai', tokens: [0, 0, 7, 0] },
    ],
  };

  it('is read hour by hour, oldest first, and drawn as one series per line with the sums of the hub', async () => {
    const found = parseHours(answer);
    expect(found.hours.map((hour) => [iso(hour.start), hour.tokens])).toEqual([
      ['2026-12-02T09:00:00.000Z', 1250],
      ['2026-12-02T10:00:00.000Z', 0],
      ['2026-12-02T11:00:00.000Z', 37],
      ['2026-12-02T12:00:00.000Z', 4],
    ]);
    // every line in the order of the hours, oldest first
    expect(found.lines).toEqual([
      { category: 'workspace', provider: 'claude', tokens: [1000, 0, 30, 0] },
      { category: 'workspace', provider: 'openai', tokens: [200, 0, 0, 4] },
      { category: 'view', provider: 'claude', tokens: [0, 0, 0, 0] },
      { category: 'view', provider: 'openai', tokens: [0, 0, 0, 0] },
      { category: 'other', provider: 'claude', tokens: [50, 0, 0, 0] },
      { category: 'other', provider: 'openai', tokens: [0, 0, 7, 0] },
    ]);
    const chart = hoursChart(found);
    // the hour without use is an empty slot of its own, not left out; a line without use keeps its series (the legend
    // stays that of the course)
    expect(chart).toEqual({
      x: found.hours.map((hour) => hour.start / 1000),
      series: [
        { metric: 'workspace:claude', values: [1000, 0, 30, 0] },
        { metric: 'workspace:openai', values: [200, 0, 0, 4] },
        { metric: 'view:claude', values: [0, 0, 0, 0] },
        { metric: 'view:openai', values: [0, 0, 0, 0] },
        { metric: 'other:claude', values: [50, 0, 0, 0] },
        { metric: 'other:openai', values: [0, 0, 7, 0] },
      ],
    });
    // the series add up to the hub's hours: the browser sums nothing of its own
    const sums = chart.x.map((_x, index) => chart.series.reduce((sum, series) => sum + series.values[index]!, 0));
    expect(sums).toEqual(found.hours.map((hour) => hour.tokens));
    // nothing used in the span: no series, so the chart shows its empty state
    const unused = { ...answer, hours: [{ start: answer.since, tokens: 0 }], lines: [] };
    expect(hoursChart(parseHours(unused)).series).toEqual([]);
    const zero = { ...unused, lines: [{ category: 'workspace', provider: 'claude', tokens: [0] }] };
    expect(hoursChart(parseHours(zero)).series).toEqual([]);
    expect(hoursChart({ hours: [], lines: [] })).toEqual({ x: [], series: [] });
    // with the lines of the course: its lines first in its order – one the hours do not hold without use – so each
    // keeps the course's position and colour, the others after them
    const course = ['view:openai', 'workspace:claude'];
    expect(hoursChart({ ...found, lines: found.lines.slice(4) }, course).series).toEqual([
      { metric: 'view:openai', values: [0, 0, 0, 0] },
      { metric: 'workspace:claude', values: [0, 0, 0, 0] },
      { metric: 'other:claude', values: [50, 0, 0, 0] },
      { metric: 'other:openai', values: [0, 0, 7, 0] },
    ]);
    expect(hoursChart(found, ['workspace:openai']).series.map((series) => series.metric)).toEqual([
      'workspace:openai',
      'workspace:claude',
      'view:claude',
      'view:openai',
      'other:claude',
      'other:openai',
    ]);
    // nothing used: no series, whatever the course
    expect(hoursChart(parseHours(unused), course).series).toEqual([]);
    const asked: string[] = [];
    const context = {
      client: {
        request: async (method: string, target: string) => {
          asked.push(`${method} ${target}`);
          return answer;
        },
      },
    } as never;
    const loaded = await loadHours(context, historyRange('5h'), T, undefined, east(330));
    expect(loaded).toEqual(found);
    expect(asked).toEqual([`GET ${hoursTarget({ since: at('2026-12-02T06:30:00.000Z'), until: T, minute: 30 })}`]);
    // the browser's zone by default
    process.env.TZ = 'UTC';
    await loadHours(context, historyRange('1h'), T);
    expect(asked.at(-1)).toBe(`GET ${hoursTarget({ since: at('2026-12-02T11:00:00.000Z'), until: T, minute: 0 })}`);
  });

  it('is asked for again by its order until the hub has made it, and no longer once the read was replaced', async () => {
    vi.useFakeTimers();
    const asked: string[] = [];
    const placed = (name: string) => ({
      ...answer,
      hours: null,
      lines: null,
      order: { id: name.repeat(22), state: 'waiting' },
    });
    let answers: unknown[] = [placed('a'), placed('b'), answer];
    const context = {
      client: {
        request: async (_method: string, target: string) => {
          asked.push(target);
          return answers.length > 1 ? answers.shift() : answers[0];
        },
      },
    } as never;
    const target = hoursTarget({ since: at('2026-12-02T11:00:00.000Z'), until: T, minute: 0 });
    let live = true;
    const load = () => loadHours(context, historyRange('1h'), T, () => live, east(0));
    const read = load();
    await vi.advanceTimersByTimeAsync(250);
    expect(await read).toEqual(parseHours(answer));
    // the order of the newest answer: the hub starts a new one for an order it no longer keeps
    expect(asked).toEqual([target, `${target}&order=${'a'.repeat(22)}`, `${target}&order=${'b'.repeat(22)}`]);
    asked.length = 0;
    answers = [placed('a')];
    const replaced = expect(load()).rejects.toMatchObject({ code: 'unavailable' });
    live = false;
    await vi.advanceTimersByTimeAsync(5000);
    await replaced;
    expect(asked).toEqual([target]);
    // a read nobody can replace is asked for to its end
    process.env.TZ = 'UTC';
    answers = [placed('a'), answer];
    const alone = loadHours(context, historyRange('1h'), T);
    await vi.advanceTimersByTimeAsync(100);
    expect(await alone).toEqual(parseHours(answer));
  });

  it('is unavailable when it is malformed', () => {
    const hour = { start: answer.since, tokens: 1 };
    const line = (fields: Record<string, unknown>) => ({ hours: [hour], lines: [{ ...fields }] });
    const broken = [
      null,
      [],
      { hours: null, lines: [] },
      { hours: ['noise'], lines: [] },
      { hours: [{ start: 'noon', tokens: 1 }], lines: [] },
      { hours: [{ start: 7, tokens: 1 }], lines: [] },
      { hours: [{ start: answer.since, tokens: '1' }], lines: [] },
      { hours: [{ start: answer.since, tokens: -1 }], lines: [] },
      { hours: [{ start: answer.since, tokens: 1.5 }], lines: [] },
      { hours: [{ start: answer.since, tokens: 2 ** 60 }], lines: [] },
      // the lines: none, not a list, a line of no known category, without a provider, with too few or too many
      // values or a value that is no count
      { hours: [hour] },
      { hours: [hour], lines: 'noise' },
      { hours: [hour], lines: ['noise'] },
      line({ category: 'pool', provider: 'claude', tokens: [1] }),
      line({ category: 'workspace', tokens: [1] }),
      line({ category: 'workspace', provider: 'claude', tokens: 'noise' }),
      line({ category: 'workspace', provider: 'claude', tokens: [] }),
      line({ category: 'workspace', provider: 'claude', tokens: [1, 1] }),
      line({ category: 'workspace', provider: 'claude', tokens: [-1] }),
      line({ category: 'workspace', provider: 'claude', tokens: [0.5] }),
    ];
    for (const body of broken) {
      expect(() => parseHours(body), JSON.stringify(body)).toThrow(HubError);
    }
  });

  it('says whether the hub summed every hour; an older hub, which sends nothing, did', () => {
    expect(parseHours(answer).prepared).toBe(true);
    expect(parseHours({ ...answer, prepared: true }).prepared).toBe(true);
    expect(parseHours({ ...answer, prepared: false }).prepared).toBe(false);
    expect(() => parseHours({ ...answer, prepared: 'yes' })).toThrow(HubError);
  });

  it('keys a line by its category and provider, as the course keys its lines', () => {
    expect(hoursLineOf('workspace', 'claude')).toBe('workspace:claude');
    expect(hoursLineOf(OTHER, 'claude')).toBe('other:claude');
    expect(hoursLineParts('view:claude')).toEqual({ category: 'view', provider: 'claude' });
    expect(hoursLineParts(hoursLineOf(OTHER, 'codex'))).toEqual({ category: OTHER, provider: 'codex' });
  });
});

describe('the hours of a night the clock changes (Europe/Zurich)', () => {
  // 2026-10-25: at 01:00 UTC the clock goes back from 03:00 CEST to 02:00 CET; 2026-03-29: at 01:00 UTC it goes on
  // from 02:00 CET to 03:00 CEST
  // the times as the page writes them (`hourTime`), in the viewer's zone
  const time = hourTime('en-GB', 'Europe/Zurich');

  it('has 25 bars on the day the clock goes back, the two hours "02:00" told apart by their offset', () => {
    process.env.TZ = 'Europe/Zurich';
    // the local day 25 October: 22:00 UTC the day before to 23:00 UTC – the hub's hours of that span
    const since = at('2026-10-24T22:00:00.000Z');
    expect(zoneMinute(since)).toBe(0);
    const hours = Array.from({ length: 25 }, (_, index) => ({
      start: iso(since + index * HOUR_MS),
      tokens: index === 3 ? 0 : 100 + index, // 01:00–02:00 UTC (the second "02:00") without use
    }));
    const lines = [{ category: 'workspace', provider: 'claude', tokens: hours.map((hour) => hour.tokens) }];
    const found = parseHours({ hours, lines });
    const chart = hoursChart(found);
    expect(chart.x).toHaveLength(25);
    expect(chart.series[0]!.values[3]).toBe(0);
    expect(chart.series[0]!.values.reduce((sum, value) => sum! + value!, 0)).toBe(
      hours.reduce((sum, hour) => sum + hour.tokens, 0),
    );
    const labels = found.hours.map((hour) => hourLabel(hour.start, time));
    expect(labels.slice(0, 2)).toEqual(['25/10, 00:00–01:00', '25/10, 01:00–02:00']);
    // the hour in which the clock goes back and the one after it name their offsets
    expect(labels[2]).toBe('25/10, 02:00 CEST–02:00 CET');
    expect(labels[3]).toBe('25/10, 02:00 CET–03:00 CET');
    expect(labels[4]).toBe('25/10, 03:00–04:00');
    expect(labels.at(-1)).toBe('25/10, 23:00–00:00');
    // the same format again comes from the one made for it
    expect(time(since, false, true)).toBe('25/10, 00:00');
    expect(hourTime('de', 'Europe/Zurich')(since, true, false)).toBe('00:00 MESZ');
  });

  it('has 23 bars on the day the clock goes on', () => {
    process.env.TZ = 'Europe/Zurich';
    const since = at('2026-03-28T23:00:00.000Z');
    const labels = Array.from({ length: 23 }, (_, index) => hourLabel(since + index * HOUR_MS, time));
    expect(labels[0]).toBe('29/03, 00:00–01:00');
    expect(labels[1]).toBe('29/03, 01:00 CET–03:00 CEST');
    expect(labels[2]).toBe('29/03, 03:00 CEST–04:00 CEST');
    expect(labels[3]).toBe('29/03, 04:00–05:00');
    expect(labels.at(-1)).toBe('29/03, 23:00–00:00');
  });
});
