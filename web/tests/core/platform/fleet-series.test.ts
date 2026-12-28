// U-WEB-core-platform-fleet-series: the charts of the platform overview (06-web.md section 7.6, FLEET-STATE) - the
// platform's free capacity, the devices behind it and the work it carries, and what is free of one device and of its
// CPU, memory and disk, read as the hub sends them: a step without a figure and a step not computed yet stay gaps, never zeros, and a malformed
// answer is `unavailable` (rule E-58).
import { describe, expect, it, vi } from 'vitest';
import deviceFixture from '../../../../contracts/fixtures/api/platform-fleet-device-series.response/valid/basic.json';
import platformFixture from '../../../../contracts/fixtures/api/platform-fleet-series.response/valid/basic.json';
import firstPass from '../../../../contracts/fixtures/api/platform-fleet-series.response/valid/before-the-first-pass.json';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  DEVICE_LINES,
  deviceChartData,
  devicesChartData,
  deviceSeriesTarget,
  fleetSeriesTarget,
  freeChartData,
  loadDeviceSeries,
  loadFleetSeries,
  parseDeviceSeries,
  parseFleetSeries,
  workChartData,
} from '../../../src/core/platform/fleet-series';

const FROM = '2026-12-01T09:00:00.000Z';
const TO = '2026-12-01T10:00:00.000Z';
const at = (minute: number): string => `2026-12-01T09:${String(minute).padStart(2, '0')}:00.000Z`;
const ms = (minute: number): number => Date.parse(at(minute));
const seconds = (minute: number): number => ms(minute) / 1000;

const body = (points: unknown[]) => ({ range: '1h', from: FROM, to: TO, step: 300, computed_through: TO, points });

describe('the series of the platform', () => {
  it("reads the contract's answer: the free capacity, the devices, the cores, the core hours, a step not computed as gaps", () => {
    const series = parseFleetSeries(platformFixture);
    const time = (value: string) => Date.parse(value);
    expect(series.window).toEqual({
      from: time('2026-12-26T10:05:00.000Z'),
      to: time('2026-12-26T11:05:00.000Z'),
      step: 300,
      rollup: false,
    });
    expect(series.steps).toEqual([
      { at: time('2026-12-26T10:05:00.000Z'), free: 58.3, devices: 3, measured: 2, cores: 36, coreHours: 1.25 },
      { at: time('2026-12-26T10:10:00.000Z'), free: null, devices: 2, measured: 0, cores: 0, coreHours: null },
      // measured devices that carry nothing are wholly free, no gap
      { at: time('2026-12-26T10:15:00.000Z'), free: 100, devices: 2, measured: 2, cores: 36, coreHours: 0 },
      // not computed yet: every figure a gap, also the counts of 0 the hub sends with it
      { at: time('2026-12-26T10:20:00.000Z'), free: null, devices: null, measured: null, cores: null, coreHours: null },
    ]);
    expect(parseFleetSeries(firstPass).steps).toEqual([]);
  });

  it('keeps the steps in time order and leaves a step without a time out', () => {
    const series = parseFleetSeries(
      body([
        { ts: at(5), computed: true, load_pct: 40, free_pct: 60, devices: 3, measured: 2, cores: 24, core_hours: 1.5 },
        { ts: 'never', computed: true, free_pct: 50 },
        'not a step',
        { ts: at(0), computed: true, free_pct: 120, devices: -1, measured: 'two', cores: 12, core_hours: null },
      ]),
    );
    expect(series.steps).toEqual([
      { at: ms(0), free: null, devices: null, measured: null, cores: 12, coreHours: null },
      { at: ms(5), free: 60, devices: 3, measured: 2, cores: 24, coreHours: 1.5 },
    ]);
  });

  it('lays out the free capacity, the devices and the work for the charts, a gap where the hub has no figure', () => {
    const series = parseFleetSeries(
      body([
        { ts: at(0), computed: true, free_pct: 64.5, devices: 3, measured: 3, cores: 36, core_hours: 1.25 },
        { ts: at(5), computed: true, free_pct: null, devices: 2, measured: 0, cores: 0, core_hours: null },
        { ts: at(10), computed: false, free_pct: null, devices: 0, measured: 0, cores: 0, core_hours: null },
      ]),
    );
    const x = [seconds(0), seconds(5), seconds(10)];
    expect(freeChartData(series)).toEqual({ x, series: [{ metric: 'free', values: [64.5, null, null] }] });
    expect(devicesChartData(series)).toEqual({
      x,
      series: [
        { metric: 'devices', values: [3, 2, null] },
        { metric: 'measured', values: [3, 0, null] },
      ],
    });
    expect(workChartData(series)).toEqual({ x, series: [{ metric: 'core_hours', values: [1.25, null, null] }] });
  });

  it('calls a malformed answer unavailable', () => {
    for (const answer of [
      null,
      'text',
      { from: FROM, to: TO, step: 300 },
      { from: 'x', to: TO, step: 300, points: [] },
      { from: FROM, to: TO, step: 0, points: [] },
      { from: FROM, to: TO, step: 1.5, points: [] },
      { from: FROM, to: TO, step: 300, points: {} },
    ]) {
      expect(() => parseFleetSeries(answer)).toThrow(HubError);
    }
  });

  it('reads the range it names from the hub', async () => {
    expect(fleetSeriesTarget('24h')).toBe('/v1/platform/fleet/series?range=24h');
    const request = vi.fn().mockResolvedValue(body([{ ts: at(0), computed: true, free_pct: 10 }]));
    const series = await loadFleetSeries({ client: { request } } as never, 'fleet', '7d');
    expect(request).toHaveBeenCalledWith('GET', '/v1/platform/fleet/series?range=7d');
    expect(series.steps[0]?.free).toBe(10);
  });
});

describe('the series of one device', () => {
  it("reads the contract's answer: what is free of the device and of its CPU, memory and disk per step, a missing figure and a step not computed as gaps", () => {
    const series = parseDeviceSeries(deviceFixture);
    const time = (value: string) => Date.parse(value);
    expect(series.steps).toEqual([
      { at: time('2026-12-26T10:05:00.000Z'), free: 38.6, cpu: 64.5, memory: 38.8, disk: 51.7 },
      { at: time('2026-12-26T10:10:00.000Z'), free: null, cpu: null, memory: null, disk: null },
      { at: time('2026-12-26T10:15:00.000Z'), free: null, cpu: null, memory: null, disk: null },
      { at: time('2026-12-26T10:20:00.000Z'), free: null, cpu: null, memory: null, disk: null },
    ]);
  });

  it('lays out what is free of the device, of its CPU, memory and disk, in that order', () => {
    const series = parseDeviceSeries(
      body([
        { ts: at(5), computed: true, free_cpu_pct: 90, free_memory_pct: 80, free_disk_pct: 70, free_pct: 70 },
        { ts: at(0), computed: true, free_cpu_pct: null, free_memory_pct: 50, free_disk_pct: null, free_pct: null },
      ]),
    );
    expect(DEVICE_LINES).toEqual(['free', 'cpu', 'memory', 'disk']);
    expect(deviceChartData(series)).toEqual({
      x: [seconds(0), seconds(5)],
      series: [
        { metric: 'free', values: [null, 70] },
        { metric: 'cpu', values: [null, 90] },
        { metric: 'memory', values: [50, 80] },
        { metric: 'disk', values: [null, 70] },
      ],
    });
  });

  it('calls a malformed answer unavailable', () => {
    expect(() => parseDeviceSeries({ from: FROM, to: TO, step: 300, points: null })).toThrow(HubError);
    expect(() => parseDeviceSeries([])).toThrow(HubError);
  });

  it('reads its own target, the device escaped', async () => {
    expect(deviceSeriesTarget('a b', '1h')).toBe('/v1/platform/fleet/a%20b/series?range=1h');
    const request = vi.fn().mockResolvedValue(body([]));
    await loadDeviceSeries({ client: { request } } as never, '01930014-0000-7000-8000-000000000015', '30d');
    expect(request).toHaveBeenCalledWith(
      'GET',
      '/v1/platform/fleet/01930014-0000-7000-8000-000000000015/series?range=30d',
    );
  });
});
