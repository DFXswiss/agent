// U-WEB-subscriptions (hours, SUB-HOURS): the token use per hour – the span the page reads for a range (from the start
// of the hour that holds now minus the range up to now, in the hours of the viewer's zone), the answer of
// `GET /v1/me/subscriptions/usage/hours` checked hour by hour, one bar per hour with the hub's sum (an hour without use
// a bar of 0, no series when nothing was used), and the label of an hour on a night the clock changes.
import { afterEach, describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { historyRange } from '../../../src/core/subscriptions/summary';
import {
  browserOffset,
  HOUR_MS,
  hourLabel,
  hoursChart,
  hourTime,
  hourStart,
  hoursTarget,
  hoursWindow,
  loadHours,
  parseHours,
  TOKENS,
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
});

/** A fixed offset of `minutes` east of UTC (as `getTimezoneOffset` counts it: the negative). */
const east =
  (minutes: number): ZoneOffset =>
  () =>
    -minutes;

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
  };

  it('is read hour by hour, oldest first, and drawn as one bar per hour with the sum of the hub', async () => {
    const hours = parseHours(answer);
    expect(hours.map((hour) => [iso(hour.start), hour.tokens])).toEqual([
      ['2026-12-02T09:00:00.000Z', 1250],
      ['2026-12-02T10:00:00.000Z', 0],
      ['2026-12-02T11:00:00.000Z', 37],
      ['2026-12-02T12:00:00.000Z', 4],
    ]);
    const chart = hoursChart(hours);
    // the hour without use is an empty slot of its own, not left out
    expect(chart).toEqual({
      x: hours.map((hour) => hour.start / 1000),
      series: [{ metric: TOKENS, values: [1250, 0, 37, 4] }],
    });
    // the bars add up to the hub's hours: the browser sums nothing of its own
    expect(chart.series[0]!.values.reduce((sum, value) => sum! + value!, 0)).toBe(1291);
    // nothing used in the span: no series, so the chart shows its empty state
    expect(hoursChart(parseHours({ ...answer, hours: [{ start: answer.since, tokens: 0 }] })).series).toEqual([]);
    expect(hoursChart([])).toEqual({ x: [], series: [] });
    const asked: string[] = [];
    const context = {
      client: {
        request: async (method: string, target: string) => {
          asked.push(`${method} ${target}`);
          return answer;
        },
      },
    } as never;
    const loaded = await loadHours(context, historyRange('5h'), T, east(330));
    expect(loaded).toEqual(hours);
    expect(asked).toEqual([`GET ${hoursTarget({ since: at('2026-12-02T06:30:00.000Z'), until: T, minute: 30 })}`]);
    // the browser's zone by default
    process.env.TZ = 'UTC';
    await loadHours(context, historyRange('1h'), T);
    expect(asked.at(-1)).toBe(`GET ${hoursTarget({ since: at('2026-12-02T11:00:00.000Z'), until: T, minute: 0 })}`);
  });

  it('is unavailable when it is malformed', () => {
    const broken = [
      null,
      [],
      { hours: null },
      { hours: ['noise'] },
      { hours: [{ start: 'noon', tokens: 1 }] },
      { hours: [{ start: 7, tokens: 1 }] },
      { hours: [{ start: answer.since, tokens: '1' }] },
      { hours: [{ start: answer.since, tokens: -1 }] },
      { hours: [{ start: answer.since, tokens: 1.5 }] },
      { hours: [{ start: answer.since, tokens: 2 ** 60 }] },
    ];
    for (const body of broken) {
      expect(() => parseHours(body), JSON.stringify(body)).toThrow(HubError);
    }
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
    const found = parseHours({ hours });
    const chart = hoursChart(found);
    expect(chart.x).toHaveLength(25);
    expect(chart.series[0]!.values[3]).toBe(0);
    expect(chart.series[0]!.values.reduce((sum, value) => sum! + value!, 0)).toBe(
      hours.reduce((sum, hour) => sum + hour.tokens, 0),
    );
    const labels = found.map((hour) => hourLabel(hour.start, time));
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
