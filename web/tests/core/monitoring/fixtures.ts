// Overview and sample fixtures of the monitoring tests (shapes of contracts/api/monitoring-overview.response.json).
import type { MetricSample, Usage } from '../../../src/core/monitoring/overview';

export const T0 = Date.parse('2026-11-22T12:00:00.000Z');
export const iso = (ms: number): string => new Date(ms).toISOString();

export const DEV = '01930000-0000-7000-8000-00000000d001';
export const DEV2 = '01930000-0000-7000-8000-00000000d002';
export const WG = '01930000-0000-7000-8000-00000000a001';
export const WG2 = '01930000-0000-7000-8000-00000000a002';
export const TASK = '01930000-0000-7000-8000-00000000c001';
export const S1 = '01930000-0000-7000-8000-00000000e001';
export const S2 = '01930000-0000-7000-8000-00000000e002';

export function sample(ts: number, extra: Partial<MetricSample> = {}): MetricSample {
  return {
    ts: iso(ts),
    cpu_ratio: 0.5,
    mem_used_bytes: 2 * 1024 ** 3,
    mem_limit_bytes: 8 * 1024 ** 3,
    disk_used_bytes: 10 * 1024 ** 3,
    disk_limit_bytes: 100 * 1024 ** 3,
    net_rx_bytes: 1000,
    net_tx_bytes: 500,
    uptime_seconds: 3600,
    reachable: true,
    state: 'ready',
    free_vm_slots: 6,
    free_mem_bytes: 48 * 1024 ** 3,
    net_rx_rate: null,
    net_tx_rate: null,
    // the hub's figures of these values (`agent_hub.monitoring.read.sample_json`): 2 of 8 GiB, 10 of 100 GiB, 60 s on
    mem_share: 0.25,
    disk_share: 0.1,
    guest_mem_available_share: null,
    stale_at: iso(ts + 60_000),
    ...extra,
  };
}

export const CAPACITY = {
  vm_memory_budget_mib: 65_536,
  vm_memory_used_mib: 16_384,
  vm_slots_total: 8,
  vm_slots_free: 6,
  pool_ready: 1,
};

/** The hub's figures of `CAPACITY` (`agent_hub.scheduler.core.Capacity.fields`): nothing short. */
export const FIGURES = {
  capacity_reasons: [],
  memory_use: { used_mib: 16_384, budget_mib: 65_536, share: 0.25, short: false, low_below_mib: 6553.6 },
  cpu_use: null,
  session_limit: null,
} as const;

/** The hub's `summary` of an overview without warnings. */
export const SUMMARY = { capacity_low: 0, memory_alarms: 0, unassigned: 0 };

export function usage(extra: Partial<Usage> = {}): Usage {
  return {
    requests: 3,
    input_tokens: 1200,
    output_tokens: 300,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    thinking_tokens: 0,
    cost_micro_usd: 12_345,
    cost_basis: 'list_price',
    context_used_tokens: 50_000,
    context_window_tokens: 200_000,
    last_provider: 'anthropic',
    updated_at: iso(T0),
    ...extra,
  };
}

/** A hub overview body: device DEV with VMs vm-00000001 (WG) and vm-00000002 (WG2), sessions S1 on the first, S2 on
 *  the second. */
export function overviewBody(extra: Record<string, unknown> = {}) {
  return {
    devices: [
      {
        device_id: DEV,
        online: true,
        capacity: CAPACITY,
        capacity_low: false,
        ...FIGURES,
        latest: sample(T0),
        stale: false,
      },
    ],
    vms: [
      { vm_id: 'vm-00000001', device_id: DEV, wg_id: WG, state: 'running', latest: sample(T0), stale: false },
      { vm_id: 'vm-00000002', device_id: DEV, wg_id: WG2, state: 'running', latest: null, stale: true },
    ],
    sessions: [
      {
        session_id: S1,
        task_id: TASK,
        wg_id: WG,
        state: 'working',
        vm_id: 'vm-00000001',
        latest: sample(T0),
        usage: usage(),
        context_share: 0.25,
        stale: false,
      },
      {
        session_id: S2,
        task_id: TASK,
        wg_id: WG2,
        state: 'idle',
        vm_id: 'vm-00000002',
        latest: null,
        usage: null,
        context_share: null,
      },
    ],
    summary: SUMMARY,
    ...extra,
  };
}

export const ORG = '01930000-0000-7000-8000-0000000000aa';

export const GIB = 1024 ** 3;

/** The hub's summary of `jobBody`'s points (E-58), with `extra` changed. */
export function jobSummary(extra: Record<string, unknown> = {}) {
  return {
    points: 3,
    missing: 1,
    max_job_bytes: 3 * GIB,
    min_available_bytes: 4 * GIB,
    max_psi_some_avg10: 5,
    max_job_cores: null,
    peak_bytes: 3 * GIB,
    oom_killed: false,
    ...extra,
  };
}

/**
 * A `GET /v1/monitoring/job` body (contracts/api/monitoring-job.response.json): one missed point at 10 s, so no cores
 * are known on either side of it.
 */
export function jobBody(extra: Record<string, unknown> = {}) {
  return {
    job_id: 'tr-0123456789ab',
    run_id: 'tr-0123456789ab',
    workvm_id: 'wvm-00000001',
    session_id: S1,
    task_id: TASK,
    wg_id: WG,
    started_at: iso(T0),
    ended_at: iso(T0 + 30_000),
    interval_ms: 1000,
    step_ms: 10_000,
    peak_bytes: 3 * GIB,
    oom_kills: 0,
    oom_killed: false,
    samples: [
      [0, GIB, 6 * GIB, 0, 0, 0],
      [10_000, null, null, null, null, null],
      [20_000, 3 * GIB, 4 * GIB, 5, 1, 30_000_000],
    ],
    cores: [null, null, null],
    summary: jobSummary(),
    ...extra,
  };
}

/** An audit row as `GET /v1/orgs/{org}/audit` lists it. */
export function auditRow(seq: number, at: number, extra: Record<string, unknown> = {}) {
  return {
    seq,
    at: iso(at),
    actor_id: ORG,
    actor_kind: 'user',
    action: 'log.genesis',
    result: 'ok',
    org_id: ORG,
    wg_id: null,
    task_id: null,
    session_id: null,
    device_id: null,
    target_kind: null,
    target_id: null,
    detail: {},
    event_id: null,
    ...extra,
  };
}
