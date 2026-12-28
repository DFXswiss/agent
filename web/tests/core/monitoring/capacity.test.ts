// U-WEB-monitoring-capacity: the ranges, request targets and answers of the device capacity charts (08-monitoring.md
// section 6.3, 03-api.md section 4.11): the hub's figures are read as they are, null stays a gap.
import { describe, expect, it, vi } from 'vitest';
import {
  CAPACITY_RANGES,
  capacityChartData,
  capacityRange,
  capacityTarget,
  DEFAULT_CAPACITY_RANGE,
  DEVICE_LINES,
  loadCapacity,
  loadRunnerUsage,
  parseCapacity,
  parseRunnerUsage,
  runnerUsageTarget,
  TOTAL_LINE,
} from '../../../src/core/monitoring/capacity';
import { HubError } from '../../../src/core/net/signedFetch';
import type { RequestsContext } from '../../../src/core/requests/client';
import { HISTORY_RANGES } from '../../../src/core/subscriptions/summary';
import {
  CAPACITY,
  capacityWithoutDevicePoints,
  capacityWithoutTotal,
  DEV_A,
  DEV_B,
  ORG,
  PENDING,
  RUNNER_USAGE,
  T1,
  T2,
  totalMissing,
  USER_A,
  USER_B,
} from './capacity-fixtures';

const unavailable = (run: () => unknown) => expect(run).toThrow(new HubError('unavailable', 200));

describe('ranges and targets', () => {
  it('takes the IDs of the chart of "My subscriptions" and defaults an unknown one', () => {
    expect(CAPACITY_RANGES.map((range) => range.id)).toEqual(HISTORY_RANGES.map((range) => range.id));
    expect(capacityRange('7d')).toBe(CAPACITY_RANGES[3]);
    expect(capacityRange(null).id).toBe(DEFAULT_CAPACITY_RANGE);
    expect(capacityRange('2y').id).toBe(DEFAULT_CAPACITY_RANGE);
  });

  it('names the organization and the range', () => {
    expect(capacityTarget(ORG, '5h')).toBe(`/v1/monitoring/capacity?org=${ORG}&range=5h`);
    expect(runnerUsageTarget('a b', '90d', null, 10)).toBe('/v1/monitoring/runner-usage?org=a+b&range=90d&limit=10');
    expect(runnerUsageTarget(ORG, '1h', 'a/b', 100)).toBe(
      `/v1/monitoring/runner-usage?org=${ORG}&range=1h&before=a%2Fb&limit=100`,
    );
  });
});

describe('parseCapacity', () => {
  it('reads the window, the total, the devices counted and every device as the hub answers them', () => {
    const capacity = parseCapacity(CAPACITY);
    expect(capacity.window).toEqual({ from: Date.parse(T1), to: Date.parse(CAPACITY.to), step: 300, rollup: false });
    expect(capacity.points).toEqual([
      [Date.parse(T1), 41.3],
      [Date.parse(T2), null],
    ]);
    expect(capacity.available).toEqual([
      [Date.parse(T1), 2],
      [Date.parse(T2), 0],
    ]);
    expect(capacity.devices).toEqual([
      {
        deviceId: DEV_A,
        nameHint: 'Mac Studio M5 Ultra',
        cpus: 24,
        points: [
          [Date.parse(T1), 63],
          [Date.parse(T2), null],
        ],
      },
      { deviceId: DEV_B, nameHint: null, cpus: null, points: [[Date.parse(T2), 12.5]] },
    ]);
    expect(capacity.truncated).toBe(false);
    expect(
      parseCapacity({ ...CAPACITY, devices: [{ ...CAPACITY.devices[0], name_hint: null }] }).devices[0]!.nameHint,
    ).toBeNull();
  });

  it('refuses a malformed answer or device', () => {
    unavailable(() => parseCapacity(null));
    unavailable(() => parseCapacity({ ...CAPACITY, step: 'x' }));
    unavailable(() => parseCapacity({ ...CAPACITY, available: null }));
    unavailable(() => parseCapacity({ ...CAPACITY, devices: {} }));
    unavailable(() => parseCapacity({ ...CAPACITY, devices_truncated: 'no' }));
    unavailable(() => parseCapacity({ ...CAPACITY, devices: [7] }));
    unavailable(() => parseCapacity({ ...CAPACITY, devices: [{ ...CAPACITY.devices[0], device_id: 1 }] }));
    unavailable(() => parseCapacity({ ...CAPACITY, devices: [{ ...CAPACITY.devices[0], name_hint: 3 }] }));
    unavailable(() => parseCapacity({ ...CAPACITY, devices: [{ ...CAPACITY.devices[0], cpus: -1 }] }));
    unavailable(() => parseCapacity({ ...CAPACITY, devices: [{ ...CAPACITY.devices[0], points: null }] }));
  });

  it('reads why the total is missing as the hub names it; a hub before the field sends none', () => {
    expect(parseCapacity(CAPACITY).totalMissing).toBeNull();
    const { total_missing: _, ...older } = CAPACITY;
    expect(parseCapacity(older).totalMissing).toBeNull();
    expect(parseCapacity(capacityWithoutTotal(totalMissing('no_cores', 3))).totalMissing).toEqual({
      steps: 2,
      all: true,
      devices: [
        { deviceId: DEV_A, nameHint: 'Mac Studio M5 Ultra', reason: 'no_cores', steps: 2 },
        { deviceId: 'd0', nameHint: null, reason: 'no_measurement', steps: 1 },
        { deviceId: 'd1', nameHint: null, reason: 'no_measurement', steps: 1 },
      ],
      devicesTotal: 3,
    });
    // a name the hub knows none of, null or left out
    const unnamed = totalMissing('no_measurement', 1, false);
    expect(parseCapacity(capacityWithoutTotal(unnamed)).totalMissing!.devices[0]!.nameHint).toBeNull();
    const nulled = { ...unnamed, devices: [{ ...unnamed.devices[0], name_hint: null }] };
    expect(parseCapacity(capacityWithoutTotal(nulled)).totalMissing!.devices[0]!.nameHint).toBeNull();
    // gaps in only some steps: the account without `all`
    expect(parseCapacity(capacityWithoutTotal({ ...totalMissing(), all: false })).totalMissing!.all).toBe(false);
  });

  it('refuses a malformed account of the missing total', () => {
    const good = totalMissing();
    const device = good.devices[0]!;
    for (const missing of [
      'x',
      7,
      { ...good, steps: -1 },
      // at least one step, as the contract says, for the account and for each device
      { ...good, steps: 0 },
      { ...good, steps: 1.5 },
      { ...good, all: 'yes' },
      { ...good, devices: null },
      { ...good, devices: [] },
      { ...good, devices_total: null },
      { ...good, devices_total: 0 },
      { ...good, devices: [3] },
      { ...good, devices: [{ ...device, device_id: 1 }] },
      { ...good, devices: [{ ...device, name_hint: 3 }] },
      { ...good, devices: [{ ...device, reason: 'gone' }] },
      { ...good, devices: [{ ...device, reason: null }] },
      { ...good, devices: [{ ...device, steps: -1 }] },
      { ...good, devices: [{ ...device, steps: 0 }] },
    ])
      unavailable(() => parseCapacity(capacityWithoutTotal(missing)));
  });
});

describe('capacityChartData', () => {
  it('draws the total and every device at the steps of the total, a missing step as a gap', () => {
    const data = capacityChartData(parseCapacity(CAPACITY));
    expect(data.x).toEqual([Date.parse(T1) / 1000, Date.parse(T2) / 1000]);
    expect(data.series).toEqual([
      { metric: TOTAL_LINE, values: [41.3, null] },
      { metric: DEV_A, values: [63, null] },
      { metric: DEV_B, values: [null, 12.5] },
    ]);
  });

  it('draws the total alone beyond the most device lines', () => {
    const devices = Array.from({ length: DEVICE_LINES + 1 }, (_, index) => ({
      ...CAPACITY.devices[0],
      device_id: `d${index}`,
    }));
    expect(capacityChartData(parseCapacity({ ...CAPACITY, devices })).series.map((item) => item.metric)).toEqual([
      TOTAL_LINE,
    ]);
  });

  it('reads the answer without device points (device_points false) as devices without points', () => {
    const capacity = parseCapacity(capacityWithoutDevicePoints(DEVICE_LINES + 1));
    expect(capacity.devices).toHaveLength(DEVICE_LINES + 1);
    expect(capacity.devices.every((device) => device.points.length === 0)).toBe(true);
    expect(capacity.points).toEqual(parseCapacity(CAPACITY).points);
    expect(capacityChartData(capacity).series).toEqual([{ metric: TOTAL_LINE, values: [41.3, null] }]);
  });
});

describe('parseRunnerUsage', () => {
  it('reads the people in the hub order and the total as they are', () => {
    const usage = parseRunnerUsage(RUNNER_USAGE);
    expect(usage.window).toEqual({
      from: Date.parse(T1),
      to: Date.parse(RUNNER_USAGE.to),
      step: 1800,
      rollup: true,
    });
    expect(usage.pending).toBeNull();
    expect(usage.nextBefore).toBeNull();
    expect(parseRunnerUsage({ ...RUNNER_USAGE, next_before: 'c-1' }).nextBefore).toBe('c-1');
    expect(usage.people.map((person) => person.userId)).toEqual([USER_A, USER_B]);
    expect(usage.people[0]).toEqual({
      userId: USER_A,
      coreSeconds: 86400,
      measuredSeconds: 50400,
      sessionCoreSeconds: 7200,
      workvmCoreSeconds: 79200,
      sessions: 3,
      workvms: 2,
      meanCores: 0.143,
      share: 0.8,
    });
    expect(usage.people[1]!.workvmCoreSeconds).toBeNull();
    expect(usage.total).toEqual({
      people: 2,
      coreSeconds: 108000,
      measuredSeconds: 72000,
      sessions: 5,
      workvms: 2,
      meanCores: 0.179,
    });
    const nothing = parseRunnerUsage({
      ...RUNNER_USAGE,
      people: [],
      total: { ...RUNNER_USAGE.total, people: 0, core_seconds: null, mean_cores: null },
    });
    expect(nothing.people).toEqual([]);
    expect(nothing.total.coreSeconds).toBeNull();
    expect(nothing.total.meanCores).toBeNull();
  });

  it('reads the span the hub has not computed yet; a hub before the field counted the whole window', () => {
    expect(parseRunnerUsage({ ...RUNNER_USAGE, pending: PENDING }).pending).toEqual({
      from: Date.parse(PENDING.from),
      to: Date.parse(PENDING.to),
    });
    const { pending: _, ...older } = RUNNER_USAGE;
    expect(parseRunnerUsage(older).pending).toBeNull();
  });

  it('refuses a malformed answer, person or total', () => {
    const person = RUNNER_USAGE.people[0]!;
    unavailable(() => parseRunnerUsage({ ...RUNNER_USAGE, pending: 'x' }));
    unavailable(() => parseRunnerUsage({ ...RUNNER_USAGE, pending: { from: PENDING.from } }));
    unavailable(() => parseRunnerUsage({ ...RUNNER_USAGE, pending: { ...PENDING, from: 'yesterday' } }));
    unavailable(() => parseRunnerUsage(null));
    unavailable(() => parseRunnerUsage({ ...RUNNER_USAGE, people: null }));
    unavailable(() => parseRunnerUsage({ ...RUNNER_USAGE, next_before: 5 }));
    unavailable(() => parseRunnerUsage({ ...RUNNER_USAGE, rollup: 1 }));
    unavailable(() => parseRunnerUsage({ ...RUNNER_USAGE, total: null }));
    unavailable(() => parseRunnerUsage({ ...RUNNER_USAGE, total: { ...RUNNER_USAGE.total, mean_cores: -1 } }));
    unavailable(() => parseRunnerUsage({ ...RUNNER_USAGE, people: [3] }));
    for (const change of [
      { user_id: 1 },
      { core_seconds: -1 },
      { measured_seconds: 1.5 },
      { session_core_seconds: 'x' },
      { workvm_core_seconds: Infinity },
      { sessions: -1 },
      { workvms: null },
      { mean_cores: null },
      { share: 'all' },
      { share: 1.5 },
    ])
      unavailable(() => parseRunnerUsage({ ...RUNNER_USAGE, people: [{ ...person, ...change }] }));
    for (const change of [
      { people: -1 },
      { core_seconds: 'x' },
      { measured_seconds: null },
      { sessions: 0.5 },
      { workvms: 'x' },
    ])
      unavailable(() => parseRunnerUsage({ ...RUNNER_USAGE, total: { ...RUNNER_USAGE.total, ...change } }));
  });
});

describe('reads', () => {
  it('asks the hub for the range of the organization and parses its answer', async () => {
    const request = vi.fn().mockResolvedValueOnce(CAPACITY).mockResolvedValueOnce(RUNNER_USAGE);
    const context = { client: { request } } as unknown as RequestsContext;
    expect((await loadCapacity(context, ORG, '1h')).points).toHaveLength(2);
    expect((await loadRunnerUsage(context, ORG, '7d', null, 10)).people).toHaveLength(2);
    expect(request.mock.calls).toEqual([
      ['GET', capacityTarget(ORG, '1h')],
      ['GET', runnerUsageTarget(ORG, '7d', null, 10)],
    ]);
  });
});
