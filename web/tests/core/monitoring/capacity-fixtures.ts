// Answers of `GET /v1/monitoring/capacity` and `GET /v1/monitoring/runner-usage` in the form of their contracts
// (`contracts/api/monitoring-capacity.response.json`, `monitoring-runner-usage.response.json`).
export const ORG = '0193002d-0000-7000-8000-000000000001';
export const DEV_A = '0193002d-0000-7000-8000-0000000000a1';
export const DEV_B = '0193002d-0000-7000-8000-0000000000b2';
export const T1 = '2026-12-14T09:05:00.000Z';
export const T2 = '2026-12-14T09:10:00.000Z';
export const USER_A = '0193002d-0000-7000-8000-0000000000c1';
export const USER_B = '0193002d-0000-7000-8000-0000000000c2';

export const CAPACITY = {
  from: T1,
  to: '2026-12-14T10:05:00.000Z',
  step: 300,
  rollup: false,
  points: [
    [T1, 41.3],
    [T2, null],
  ],
  available: [
    [T1, 2],
    [T2, 0],
  ],
  devices: [
    {
      device_id: DEV_A,
      name_hint: 'Mac Studio M5 Ultra',
      cpus: 24,
      points: [
        [T1, 63],
        [T2, null],
      ],
    },
    { device_id: DEV_B, cpus: null, points: [[T2, 12.5]] },
  ],
  devices_truncated: false,
  device_points: true,
  total_missing: null,
};

/** The hub's `total_missing` of a window without any total: `devices` devices give no figure, the first `DEV_A`
 *  ("Mac Studio M5 Ultra") for `reason`. */
export function totalMissing(reason: 'no_cores' | 'no_measurement' = 'no_cores', devices = 1, named = true) {
  return {
    steps: 2,
    all: true,
    devices: [
      { device_id: DEV_A, ...(named && { name_hint: 'Mac Studio M5 Ultra' }), reason, steps: 2 },
      ...Array.from({ length: Math.min(devices, 10) - 1 }, (_, index) => ({
        device_id: `d${index}`,
        reason: 'no_measurement',
        steps: 1,
      })),
    ],
    devices_total: devices,
  };
}

/** The answer of a window in which devices were measured in every step and the total has no value at all. */
export function capacityWithoutTotal(missing: unknown = totalMissing(), devicePoints = true) {
  return {
    ...CAPACITY,
    points: [
      [T1, null],
      [T2, null],
    ],
    available: [
      [T1, 1],
      [T2, 1],
    ],
    devices: devicePoints ? CAPACITY.devices : [],
    total_missing: missing,
  };
}

/** The answer for more devices than the chart draws lines for: the hub leaves every device's points out
 *  (`device_points` false, each `points` empty). */
export function capacityWithoutDevicePoints(count: number, truncated = false) {
  return {
    ...CAPACITY,
    devices: Array.from({ length: count }, (_, index) => ({ device_id: `d${index}`, cpus: 8, points: [] })),
    devices_truncated: truncated,
    device_points: false,
  };
}

export const RUNNER_USAGE = {
  from: T1,
  to: '2026-12-15T09:05:00.000Z',
  step: 1800,
  rollup: true,
  pending: null,
  people: [
    {
      user_id: USER_A,
      core_seconds: 86400,
      measured_seconds: 50400,
      session_core_seconds: 7200,
      workvm_core_seconds: 79200,
      sessions: 3,
      workvms: 2,
      mean_cores: 0.143,
      share: 0.8,
    },
    {
      user_id: USER_B,
      core_seconds: 21600,
      measured_seconds: 21600,
      session_core_seconds: 21600,
      workvm_core_seconds: null,
      sessions: 2,
      workvms: 0,
      mean_cores: 0.036,
      share: 0.2,
    },
  ],
  total: { people: 2, core_seconds: 108000, measured_seconds: 72000, sessions: 5, workvms: 2, mean_cores: 0.179 },
};

/** The span of `RUNNER_USAGE` the hub has not computed yet (its rollup pass lags): 09:05 to 08:05 of the next day. */
export const PENDING = { from: T1, to: '2026-12-15T08:05:00.000Z' };
