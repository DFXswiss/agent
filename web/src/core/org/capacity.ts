// The capacity a device reports to the hub (03-api.md section 4.6.2, ADR-075 section 2) and its check, and the figures
// the hub computes from it for every device row (why the capacity is low, the memory use, the device's load score, the
// session limit per VM): the client shows them and judges nothing itself. A module of its own so that the monitoring slice of the first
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
  /** The inputs of the capacity warning (contracts/changes/CAPACITY-STATE.md): the RAM a new VM may take as far as the
   *  memory goes, the RAM really free (measured), the memory promised to the VMs and how much may be promised, the VMs
   *  waiting in the device's queue and their RAM. */
  readonly memory_free_mib?: number;
  readonly memory_measured_free_mib?: number;
  readonly memory_promised_mib?: number;
  readonly memory_promise_max_mib?: number;
  readonly memory_queued_mib?: number;
  readonly vms_queued?: number;
  /** The load measurement of the device's last heartbeat (contracts/changes/E-69.md): the CPU use and the RAM use of
   *  the whole device in whole percent, both or neither. The client shows the hub's `load` of the row, not these. */
  readonly cpu_use_pct?: number;
  readonly memory_use_pct?: number;
}

const CAPACITY_FIELDS = ['vm_memory_budget_mib', 'vm_memory_used_mib', 'vm_slots_total', 'vm_slots_free', 'pool_ready'];

/** A non-negative safe integer. */
export const count = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

export const isCapacity = (value: unknown): value is Capacity =>
  isRecord(value) && CAPACITY_FIELDS.every((field) => count(value[field]));

/** What the hub names as short (`capacity_reasons`, contracts/changes/CAPACITY-STATE.md; the reason `cpu` ended with
 *  E-69.md): the really free memory, the promise to the VMs, the VMs waiting in the device's queue, or an older
 *  runner's VM slots. The warning shows room for a new VM, not load. */
export type CapacityReason = 'memory' | 'promised' | 'queued' | 'slots';

const REASONS: readonly string[] = ['memory', 'promised', 'queued', 'slots'];

/** `capacity_reasons` of a device row is absent (a hub before CAPACITY-STATE) or a list of strings. */
export const isCapacityReasons = (value: unknown): boolean =>
  value === undefined || (Array.isArray(value) && value.every((reason) => typeof reason === 'string'));

/** The reasons the hub named that this client knows, in the hub's order; null when the hub named none (a hub before
 *  CAPACITY-STATE). The client decides nothing itself: the hub computes the reasons (`Capacity.reasons`). */
export function capacityReasons(value: unknown): readonly CapacityReason[] | null {
  if (!Array.isArray(value)) return null;
  return value.filter((reason): reason is CapacityReason => REASONS.includes(reason as string));
}

/** The reasons for which the host itself is short (the badge is red): the really free memory, the slots. The
 *  promise and the queue leave RAM really free; their badge is amber (CAPACITY-STATE). */
const HOST_SHORT: readonly CapacityReason[] = ['memory', 'slots'];

/** Whether the badge of `reasons` is red: the host itself is short, or the hub names no reason (an older hub). */
export const hostShort = (reasons: readonly CapacityReason[] | null): boolean =>
  reasons === null || reasons.length === 0 || reasons.some((reason) => HOST_SHORT.includes(reason));

// --- the hub's figures of every device row (03-api.md section 4.5, `agent_hub.scheduler.core.Capacity.fields`) ---

/** The memory the host really uses of the RAM above its reserve, its share, whether the host itself is short of memory
 *  (the hub names the really free memory or an older runner's slots, `capacity_reasons`) and the free RAM under which a
 *  memory figure is short. */
export interface MemoryUse {
  readonly used_mib: number;
  readonly budget_mib: number;
  readonly share: number;
  readonly short: boolean;
  readonly low_below_mib: number;
}

/** The load of a device (`load` of every device row, contracts/changes/E-69.md, ADR-819): its one load score in
 *  percent - the larger of the two figures, the number the hub places new sessions by -, the CPU use and the RAM use of
 *  the whole device it was computed from (null where the hub cannot read them), the hub's time of the measurement and
 *  whether the hub counts the score as fresh. A device without a fresh score takes no new session; the hub judges the
 *  age, the client never does. */
export interface DeviceLoad {
  readonly score_pct: number;
  readonly cpu_pct: number | null;
  readonly memory_pct: number | null;
  readonly measured_at: string;
  readonly fresh: boolean;
}

/** The capacity figures the hub serves with every device row (its reasons: `capacityReasons`); `load` is null for a
 *  device that never reported a measurement. */
export interface CapacityFigures {
  readonly memory_use: MemoryUse;
  readonly load: DeviceLoad | null;
  readonly session_limit: number | null;
}

const isAmount = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0;
const isShare = (value: unknown): value is number => isAmount(value) && value <= 1;
const isPercent = (value: unknown): value is number => count(value) && value <= 100;

const isMemoryUse = (value: unknown): value is MemoryUse =>
  isRecord(value) &&
  count(value.used_mib) &&
  count(value.budget_mib) &&
  isShare(value.share) &&
  typeof value.short === 'boolean' &&
  isAmount(value.low_below_mib);

const isDeviceLoad = (value: unknown): value is DeviceLoad =>
  isRecord(value) &&
  isPercent(value.score_pct) &&
  (value.cpu_pct === null || isPercent(value.cpu_pct)) &&
  (value.memory_pct === null || isPercent(value.memory_pct)) &&
  typeof value.measured_at === 'string' &&
  typeof value.fresh === 'boolean';

/** The figures of a device row, null when one of them is missing or malformed. */
export function capacityFigures(row: Readonly<Record<string, unknown>>): CapacityFigures | null {
  const limit = row.session_limit;
  if (!isMemoryUse(row.memory_use) || !(row.load === null || isDeviceLoad(row.load))) return null;
  if (!(limit === null || (count(limit) && limit > 0))) return null;
  return {
    memory_use: row.memory_use,
    load: row.load,
    session_limit: limit,
  };
}
