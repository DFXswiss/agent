// U-WEB-monitoring-series: ranges, series requests by range, the hub's window and rates, and chart data (06-web.md
// section 9.1, 08-monitoring.md section 6, 03-api.md section 4.11).
import { describe, expect, it } from 'vitest';
import range from '../../../../contracts/fixtures/api/monitoring-series.response/valid/range.json';
import {
  CHARTS,
  chartData,
  chartsOf,
  DEFAULT_RANGE,
  hasData,
  INSIDE_CHART,
  lastValue,
  parsePoints,
  parseSeries,
  RANGES,
  rangeOf,
  seriesKey,
  seriesTarget,
} from '../../../src/core/monitoring/series';
import { HubError } from '../../../src/core/net/signedFetch';
import { DEV, iso, T0 } from './fixtures';

describe('ranges and requests', () => {
  it('knows the ranges of 08 section 6 by their IDs only (the hub owns length, step and source)', () => {
    expect(RANGES).toEqual(['15m', '1h', '6h', '24h', '7d', '30d', '90d'].map((id) => ({ id })));
    expect(rangeOf('7d')).toBe(RANGES[4]);
    expect(rangeOf(null).id).toBe(DEFAULT_RANGE);
    expect(rangeOf('2y').id).toBe(DEFAULT_RANGE);
  });

  it('asks the hub for a range by its ID, a further metric with the window of the first', () => {
    const request = { kind: 'device' as const, id: DEV, metric: 'cpu_ratio' as const, range: '15m' };
    const url = new URL(seriesTarget(request), 'https://hub.example');
    expect(url.pathname).toBe('/v1/monitoring/series');
    expect(Object.fromEntries(url.searchParams)).toEqual({
      entity_kind: 'device',
      entity_id: DEV,
      metric: 'cpu_ratio',
      range: '15m',
    });
    expect(seriesKey(request)).toBe(`device ${DEV} cpu_ratio 15m`);
    const window = { from: T0 - 900_000, to: T0, step: 15, rollup: false };
    const second = new URL(seriesTarget({ ...request, metric: 'net_tx_rate' }, window), 'https://hub.example');
    expect(Object.fromEntries(second.searchParams)).toEqual({
      entity_kind: 'device',
      entity_id: DEV,
      metric: 'net_tx_rate',
      from: iso(T0 - 900_000),
      to: iso(T0),
      step: '15',
    });
  });
});

describe('the answer of a range (shared fixture)', () => {
  it('takes the window and the rates of a counter as the hub answered them', () => {
    // contracts/fixtures/api/monitoring-series.response/valid/range.json: the hub tests produce it, the agent tool
    // prints it
    const { points, window } = parseSeries(range);
    expect(window).toEqual({ from: Date.parse(range.from), to: Date.parse(range.to), step: 15, rollup: false });
    expect(points.map(([, value]) => value)).toEqual([null, 1000, null, 500, null]);
    for (const broken of [
      { ...range, from: 'x' },
      { ...range, from: 5 },
      { ...range, to: undefined },
      { ...range, step: '15' },
      { ...range, rollup: 'no' },
    ]) {
      expect(() => parseSeries(broken)).toThrow(HubError);
    }
  });
});

describe('points and chart data', () => {
  it('parses points and leaves malformed ones out', () => {
    expect(
      parsePoints({
        points: [
          [iso(T0), 1],
          [iso(T0 + 15_000), null],
          ['nope', 1],
          [5, 1],
          [iso(T0), 'x'],
          [iso(T0), Number.POSITIVE_INFINITY],
          'x',
        ],
      }),
    ).toEqual([
      [T0, 1],
      [T0 + 15_000, null],
    ]);
    expect(() => parsePoints({})).toThrow(HubError);
    expect(() => parsePoints(null)).toThrow(HubError);
  });

  it('charts the memory inside a VM and a work VM over time, no other entity', () => {
    // 08-monitoring.md section 1.1: MemAvailable against MemTotal, read as series like every other metric
    expect(INSIDE_CHART).toEqual({
      id: 'inside',
      unit: 'bytes',
      metrics: ['guest_mem_available_bytes', 'guest_mem_total_bytes'],
    });
    for (const kind of ['vm', 'workvm'] as const) {
      expect(chartsOf(kind).map((chart) => chart.id)).toContain('inside');
    }
    for (const kind of ['device', 'session'] as const) {
      expect(chartsOf(kind).map((chart) => chart.id)).not.toContain('inside');
    }
    const data = chartData(INSIDE_CHART, { guest_mem_available_bytes: [[T0, 3]], guest_mem_total_bytes: [[T0, 8]] });
    expect(data.series).toEqual([
      { metric: 'guest_mem_available_bytes', values: [3] },
      { metric: 'guest_mem_total_bytes', values: [8] },
    ]);
  });

  it('aligns the metrics of a chart by bucket time', () => {
    const memory = CHARTS.find((chart) => chart.id === 'memory')!;
    const data = chartData(memory, {
      mem_used_bytes: [
        [T0, 1],
        [T0 + 15_000, 2],
      ],
      mem_limit_bytes: [[T0 + 15_000, 8]],
    });
    expect(data.x).toEqual([T0 / 1000, T0 / 1000 + 15]);
    expect(data.series).toEqual([
      { metric: 'mem_used_bytes', values: [1, 2] },
      { metric: 'mem_limit_bytes', values: [null, 8] },
    ]);
    // the network chart shows the hub's rates as they came
    const network = CHARTS.find((chart) => chart.id === 'network')!;
    const rates = chartData(network, {
      net_rx_rate: [
        [T0, null],
        [T0 + 15_000, 100],
      ],
    });
    expect(rates.series).toEqual([
      { metric: 'net_rx_rate', values: [null, 100] },
      { metric: 'net_tx_rate', values: [null, null] },
    ]);
    expect(hasData(rates)).toBe(true);
    expect(hasData(chartData(network, {}))).toBe(false);
  });

  it('finds the newest value', () => {
    expect(lastValue([1, 2, null])).toBe(2);
    expect(lastValue([null])).toBeNull();
    expect(lastValue([])).toBeNull();
  });
});
