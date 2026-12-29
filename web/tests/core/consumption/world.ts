// Answers of `GET /v1/tasks/{task}/consumption` (ADR-477) for the web tests: a task with a main session, a subagent
// that was never measured and a work VM, two models and the rest without a model; and the shared fixture of the hub,
// web and tool tests (`contracts/fixtures/api/task-consumption.response/valid/shown.json`, and the task answer of the same
// data, `task-get.response/valid/usage.json`).
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const AI = {
  requests: 4,
  input_tokens: 1000,
  output_tokens: 200,
  cache_read_tokens: 5000,
  cache_write_tokens: 300,
  thinking_tokens: 50,
  tokens: 6500,
};
export const CPU = { core_seconds: 90, mean_cores: 1.2, peak_cores: 2, measured_seconds: 75 };
export const MEMORY = { mean_bytes: 2048, peak_bytes: 4096, gib_hours: 0.25, measured_seconds: 75 };
export const MAIN = '0190f000-0000-7000-8000-00000000aaaa';
export const CHILD = '0190f000-0000-7000-8000-00000000bbbb';
/** The main session's workgroup VM share: 2 vCPU-hours and 4 GiB-hours priced, a little disk without a price; and
 * 0.5 GiB of network egress. */
const RESERVED = [
  { resource: 'vcpu', unit: 'vcpu_hour', quantity: 2, amount_micro_usd: 45_804, unpriced_quantity: 0 },
  { resource: 'memory', unit: 'gib_hour', quantity: 4, amount_micro_usd: 12_279, unpriced_quantity: 0 },
  { resource: 'disk', unit: 'gib_month', quantity: 0.0137, amount_micro_usd: 0, unpriced_quantity: 0.0137 },
  { resource: 'egress', unit: 'gib', quantity: 0.5, amount_micro_usd: 60_000, unpriced_quantity: 0 },
];
export const MAIN_EQUIVALENT = {
  total_micro_usd: 2_118_083,
  tokens_micro_usd: 2_000_000,
  resources: RESERVED,
  held_ms: 3_600_000,
  unpriced: ['disk'],
};
const CHILD_EQUIVALENT = {
  total_micro_usd: 500_000,
  tokens_micro_usd: 500_000,
  resources: [],
  held_ms: 0,
  unpriced: [],
};
export const TOTAL_EQUIVALENT = { ...MAIN_EQUIVALENT, total_micro_usd: 2_618_083, tokens_micro_usd: 2_500_000 };

export function consumptionBody(task: string, overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    task_id: task,
    at: '2026-11-21T12:00:00.000Z',
    measured_at: '2026-11-21T11:59:45.000Z',
    sample_seconds: 15,
    total: {
      sessions: 2,
      workvms: 1,
      ...AI,
      cache_tokens: 5300,
      context_share: 0.25,
      value_micro_usd: 2_500_000,
      value_bases: ['list_price', 'subscription_equivalent'],
      charged_micro_usd: 445_200,
      runtime_ms: 4_800_000,
      workvm_measured_ms: 60_000,
      cpu: CPU,
      memory: MEMORY,
      equivalent: TOTAL_EQUIVALENT,
    },
    models: [
      { model_id: 'claude-opus-5-5', model_label: 'Claude Opus 5.5', ...AI, value_micro_usd: 2_000_000 },
      { model_id: null, ...AI, value_micro_usd: 500_000 },
    ],
    sessions: [
      {
        session_id: CHILD,
        parent_session_id: MAIN,
        depth: 1,
        role: 'subagent',
        state: 'stopped',
        model_id: null,
        created_at: '2026-11-21T11:00:00.000Z',
        ended_at: '2026-11-21T11:20:00.000Z',
        runtime_ms: 1_200_000,
        ...AI,
        value_micro_usd: 500_000,
        cost_basis: 'list_price',
        charged_micro_usd: 0,
        cpu: null,
        memory: null,
        equivalent: CHILD_EQUIVALENT,
      },
      {
        session_id: MAIN,
        parent_session_id: null,
        depth: 0,
        role: 'main',
        state: 'working',
        model_id: 'claude-opus-5-5',
        model_label: 'Claude Opus 5.5',
        created_at: '2026-11-21T10:00:00.000Z',
        ended_at: null,
        runtime_ms: 3_600_000,
        ...AI,
        value_micro_usd: 2_000_000,
        cost_basis: 'subscription_equivalent',
        charged_micro_usd: 445_200,
        cpu: CPU,
        memory: MEMORY,
        equivalent: MAIN_EQUIVALENT,
      },
    ],
    workvms: [
      {
        workvm_id: 'wvm-0a1b2c3d',
        session_id: MAIN,
        measured_ms: 60_000,
        first_at: '2026-11-21T11:00:00.000Z',
        last_at: '2026-11-21T11:05:00.000Z',
        cpu: CPU,
        memory: MEMORY,
      },
    ],
    sizes: SIZES,
    ...overrides,
  };
}

/** The hub's `sizes`. */
export const SIZES = {
  standard: { cpus: 4, memory_mib: 8192, disk_gib: 50 },
  large: { cpus: 8, memory_mib: 16384, disk_gib: 100 },
  xlarge: { cpus: 16, memory_mib: 32768, disk_gib: 200 },
};

/** The shared fixture: the hub's answer for the data its test writes (the usage strip and the reserved capacity). */
export const SHOWN = JSON.parse(
  readFileSync(
    join(import.meta.dirname, '../../../../contracts/fixtures/api/task-consumption.response/valid/shown.json'),
    'utf8',
  ),
) as Record<string, unknown> & { readonly task_id: string };

/** The task answer of the same data (`contracts/fixtures/api/task-get.response/valid/usage.json`): its `usage`, the
 * task totals of the usage strip, is what the hub test produces and the strip renders. */
export const TASK_USAGE = JSON.parse(
  readFileSync(
    join(import.meta.dirname, '../../../../contracts/fixtures/api/task-get.response/valid/usage.json'),
    'utf8',
  ),
) as Record<string, unknown> & { readonly usage: Record<string, unknown> };
