// Memory inside a VM (08-monitoring.md section 1.1): the host value of a VM (the footprint of its VZ process) is full
// soon after the VM started and says nothing about pressure, so the monitoring and the platform overview show what the
// runner measured inside the VM - MemAvailable against the VM's RAM, the reserve it always keeps free, the memory
// pressure (PSI `some`/`full`), the processes the kernel ended for lack of memory and whether swap is set up - and the
// runner's light: `ok` (enough reserve), `tight`, `full` (at the limit). The rule of the light lives in the runner
// (`agent_runner.metrics.memory`); the client only shows it and checks the shape. A sample without these fields (a
// device or session, an older runner, a VM whose guest did not answer) has none.
import type { MetricSample } from './overview';
import { share } from './units';

export const MEMORY_STATES = ['ok', 'tight', 'full'] as const;
export type MemoryState = (typeof MEMORY_STATES)[number];
export const MEMORY_ALARMS = ['reserve', 'pressure', 'oom'] as const;
export type MemoryAlarm = (typeof MEMORY_ALARMS)[number];

export interface VmMemory {
  readonly totalBytes: number;
  readonly availableBytes: number;
  readonly reserveBytes: number;
  /** 0: no swap set up; null: not reported. */
  readonly swapTotalBytes: number | null;
  /** PSI in percent of wall time; null on a kernel without PSI. */
  readonly someAvg10: number | null;
  readonly someAvg60: number | null;
  readonly fullAvg10: number | null;
  readonly fullAvg60: number | null;
  /** Processes the VM's kernel ended for lack of memory since boot; null: not reported. */
  readonly oomKills: number | null;
  readonly state: MemoryState;
  readonly alarms: readonly MemoryAlarm[];
}

const count = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const countOrNull = (value: unknown): number | null | undefined =>
  value === null || value === undefined ? null : count(value) ? value : undefined;
const percentOrNull = (value: unknown): number | null | undefined =>
  value === null || value === undefined
    ? null
    : typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 100
      ? value
      : undefined;

/** The memory inside the VM of a sample, null when the sample has none or a malformed one. */
export function vmMemory(sample: MetricSample | null): VmMemory | null {
  const raw = sample as Readonly<Record<string, unknown>> | null;
  if (raw === null || !MEMORY_STATES.includes(raw.mem_state as MemoryState)) return null;
  const total = raw.guest_mem_total_bytes;
  const available = raw.guest_mem_available_bytes;
  const reserve = raw.mem_reserve_bytes;
  const alarms = raw.mem_alarms;
  if (!count(total) || !count(available) || !count(reserve) || !Array.isArray(alarms)) return null;
  if (!alarms.every((item) => MEMORY_ALARMS.includes(item as MemoryAlarm))) return null;
  if (new Set(alarms).size !== alarms.length) return null;
  const optional = [
    countOrNull(raw.swap_total_bytes),
    percentOrNull(raw.mem_psi_some_avg10),
    percentOrNull(raw.mem_psi_some_avg60),
    percentOrNull(raw.mem_psi_full_avg10),
    percentOrNull(raw.mem_psi_full_avg60),
    countOrNull(raw.oom_kills),
  ] as const;
  if (optional.includes(undefined)) return null;
  type Value = number | null;
  const [swap, some10, some60, full10, full60, oom] = optional as readonly [Value, Value, Value, Value, Value, Value];
  return {
    totalBytes: total,
    availableBytes: available,
    reserveBytes: reserve,
    swapTotalBytes: swap,
    someAvg10: some10,
    someAvg60: some60,
    fullAvg10: full10,
    fullAvg60: full60,
    oomKills: oom,
    state: raw.mem_state as MemoryState,
    alarms: alarms as MemoryAlarm[],
  };
}

/** A PSI value (percent of wall time) with at most two decimals: `0.13 %`. */
export function formatPsi(percent: number, locale: string): string {
  return `${new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }).format(percent)} %`;
}

/** The available share of `MemTotal` (0…1); null without RAM or when the values do not fit together (available above
 * the total: no percentage, 08-monitoring.md section 1). */
export function availableShare(memory: VmMemory): number | null {
  return share(memory.availableBytes, memory.totalBytes);
}

/** The entities of `items` whose newest memory raised an alarm (below the reserve, pressure, a process ended); a stale
 * sample (an offline device, a work VM that is gone) counts no more. */
export function alarmed<T extends { readonly latest: MetricSample | null; readonly stale: boolean }>(
  items: readonly T[],
): T[] {
  return items.filter((item) => !item.stale && (vmMemory(item.latest)?.alarms.length ?? 0) > 0);
}
