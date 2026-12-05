// The capacity a device reports to the hub (03-api.md section 4.6.2, ADR-075 section 2) and its check, and the figures
// the hub computes from it for every device row (why the capacity is low, the memory and CPU use, the session limit per
// VM): the client shows them and judges nothing itself. A module of its own so that the monitoring slice of the first
// load does not pull the device screen's flows (`devices.ts`).
import { isRecord } from '../registry';

export interface Capacity {
  readonly vm_memory_budget_mib: number;
  readonly vm_memory_used_mib: number;
  readonly vm_slots_total: number;
  readonly vm_slots_free: number;
  readonly pool_ready: number;
  // optional counters and settings of a runner that reports them (ADR-075 section 2)
  readonly cpus?: number;
  readonly memory_total_mib?: number;
  readonly disk_free_mib?: number;
  readonly vms_running?: number;
  readonly sessions_active?: number;
  readonly work_vms_running?: number;
  /** Occupying sessions per VM (0 = no limit). */
  readonly sessions_per_vm?: number;
  /** VMs of the device that occupy a slot (0 = only the memory budget decides). */
  readonly vms_max?: number;
  /** The stock of dedicated Macs (ADR-325 section 9): boxes not retired, free, assigned, being erased or set up. */
  readonly macs_total?: number;
  readonly macs_free?: number;
  readonly macs_assigned?: number;
  readonly macs_erasing?: number;
  /** The inputs of the capacity warning (contracts/changes/DEVICE-CPU.md): the RAM a new VM may take as far as the
   *  memory goes, the 1-minute load per core and the admission's bound for it, both in whole percent. */
  readonly memory_free_mib?: number;
  readonly cpu_load_pct?: number;
  readonly cpu_load_max_pct?: number;
}

const CAPACITY_FIELDS = ['vm_memory_budget_mib', 'vm_memory_used_mib', 'vm_slots_total', 'vm_slots_free', 'pool_ready'];

/** A non-negative safe integer. */
export const count = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

export const isCapacity = (value: unknown): value is Capacity =>
  isRecord(value) && CAPACITY_FIELDS.every((field) => count(value[field]));

// --- the hub's figures of every device row (03-api.md section 4.5, `agent_hub.scheduler.core.Capacity.fields`) ---

/** What makes a device's capacity low: the CPU, the memory, or – for an older runner – its VM slots. */
export type LowReason = 'cpu' | 'memory' | 'slots';
const LOW_REASONS: readonly string[] = ['cpu', 'memory', 'slots'];

/** The memory the host really uses of the RAM above its reserve, its share, whether it is short and the free RAM under
 *  which it is short. */
export interface MemoryUse {
  readonly used_mib: number;
  readonly budget_mib: number;
  readonly share: number;
  readonly short: boolean;
  readonly low_below_mib: number;
}

/** The CPU load per core and the admission's bound in percent, whether the load is over the bound, the busy share of
 *  the cores and – with the reported cores – load and bound in cores. */
export interface CpuUse {
  readonly load_pct: number;
  readonly bound_pct: number;
  readonly short: boolean;
  readonly share: number;
  readonly cores: number | null;
  readonly load_cores: number | null;
  readonly bound_cores: number | null;
}

/** The capacity figures the hub serves with every device row. */
export interface CapacityFigures {
  readonly capacity_low_reasons: readonly LowReason[];
  readonly memory_use: MemoryUse;
  readonly cpu_use: CpuUse | null;
  readonly session_limit: number | null;
}

const isAmount = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0;
const isShare = (value: unknown): value is number => isAmount(value) && value <= 1;
const isAmountOrNull = (value: unknown): boolean => value === null || isAmount(value);

const isMemoryUse = (value: unknown): value is MemoryUse =>
  isRecord(value) &&
  count(value.used_mib) &&
  count(value.budget_mib) &&
  isShare(value.share) &&
  typeof value.short === 'boolean' &&
  isAmount(value.low_below_mib);

const isCpuUse = (value: unknown): value is CpuUse =>
  isRecord(value) &&
  count(value.load_pct) &&
  count(value.bound_pct) &&
  typeof value.short === 'boolean' &&
  isShare(value.share) &&
  (value.cores === null || (count(value.cores) && value.cores > 0)) &&
  isAmountOrNull(value.load_cores) &&
  isAmountOrNull(value.bound_cores);

/** The figures of a device row, null when one of them is missing or malformed. */
export function capacityFigures(row: Readonly<Record<string, unknown>>): CapacityFigures | null {
  const reasons = row.capacity_low_reasons;
  if (!Array.isArray(reasons) || !reasons.every((item) => LOW_REASONS.includes(item as string))) return null;
  const limit = row.session_limit;
  if (!isMemoryUse(row.memory_use) || !(row.cpu_use === null || isCpuUse(row.cpu_use))) return null;
  if (!(limit === null || (count(limit) && limit > 0))) return null;
  return {
    capacity_low_reasons: reasons as LowReason[],
    memory_use: row.memory_use,
    cpu_use: row.cpu_use,
    session_limit: limit,
  };
}
