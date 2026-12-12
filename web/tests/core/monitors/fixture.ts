// A monitor as the hub answers it (`contracts/common.json#/$defs/monitor`), for the tests of `core/monitors` and of
// the monitor views.
import type { Monitor } from '../../../src/core/monitors/monitors';

export const MONITOR_TASK = '0190f000-0000-7000-8000-000000000001';
export const MONITOR_ORG = '0190f000-0000-7000-8000-00000000000a';
export const MONITOR_WG = '0190f000-0000-7000-8000-00000000000b';

/** A monitor with every field of the contract. */
export function monitor(overrides: Record<string, unknown> = {}): Monitor {
  return {
    task_id: MONITOR_TASK,
    org_id: MONITOR_ORG,
    wg_id: MONITOR_WG,
    state: 'running',
    reason: null,
    state_at: '2026-12-11T10:00:00.000Z',
    interval_s: 180,
    wakes_per_hour: 6,
    daily_cost_cap_micro_usd: 10_000_000,
    check_version: 2,
    last_started_at: '2026-12-11T11:57:00.000Z',
    last_ok_at: '2026-12-11T11:57:00.000Z',
    last_hit_at: null,
    last_error_code: null,
    last_run: {
      run_id: '0190f000-0000-7000-8000-0000000000e1',
      state: 'ok',
      error_code: null,
      ordered_at: '2026-12-11T11:57:00.000Z',
      ended_at: '2026-12-11T11:57:04.000Z',
      hits: 1,
    },
    open_hits: [
      {
        digest: 'AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA',
        severity: 'warn',
        opened_at: '2026-12-11T11:00:00.000Z',
        acked: false,
        muted_until: null,
      },
    ],
    wakes_last_hour: 1,
    cost_today_micro_usd: 1_250_000,
    ...overrides,
  } as Monitor;
}
