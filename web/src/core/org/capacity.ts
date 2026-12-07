// The capacity a device reports to the hub (03-api.md section 4.6.2, ADR-075 section 2) and its check. A module of its
// own so that the monitoring slice of the first load does not pull the device screen's flows (`devices.ts`).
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
  /** The inputs of the capacity warning (contracts/changes/DEVICE-CPU.md, CAPACITY-STATE.md): the RAM a new VM may
   *  take as far as the memory goes, the RAM really free (measured), the memory promised to the VMs and how much may be
   *  promised, the VMs waiting in the device's queue and their RAM, the 1-minute load per core and the admission's
   *  bound for it, both in whole percent. */
  readonly memory_free_mib?: number;
  readonly memory_measured_free_mib?: number;
  readonly memory_promised_mib?: number;
  readonly memory_promise_max_mib?: number;
  readonly memory_queued_mib?: number;
  readonly vms_queued?: number;
  readonly cpu_load_pct?: number;
  readonly cpu_load_max_pct?: number;
}

const CAPACITY_FIELDS = ['vm_memory_budget_mib', 'vm_memory_used_mib', 'vm_slots_total', 'vm_slots_free', 'pool_ready'];

/** A non-negative safe integer. */
export const count = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

export const isCapacity = (value: unknown): value is Capacity =>
  isRecord(value) && CAPACITY_FIELDS.every((field) => count(value[field]));

/** What the hub names as short (`capacity_reasons`, contracts/changes/CAPACITY-STATE.md): the CPU, the really free
 *  memory, the promise to the VMs, the VMs waiting in the device's queue, or an older runner's VM slots. */
export type CapacityReason = 'cpu' | 'memory' | 'promised' | 'queued' | 'slots';

const REASONS: readonly string[] = ['cpu', 'memory', 'promised', 'queued', 'slots'];

/** `capacity_reasons` of a device row is absent (a hub before CAPACITY-STATE) or a list of strings. */
export const isCapacityReasons = (value: unknown): boolean =>
  value === undefined || (Array.isArray(value) && value.every((reason) => typeof reason === 'string'));

/** The reasons the hub named that this client knows, in the hub's order; null when the hub named none (a hub before
 *  CAPACITY-STATE). The client decides nothing itself: the hub computes the reasons (`Capacity.reasons`). */
export function capacityReasons(value: unknown): readonly CapacityReason[] | null {
  if (!Array.isArray(value)) return null;
  return value.filter((reason): reason is CapacityReason => REASONS.includes(reason as string));
}

/** The reasons for which the host itself is short (the badge is red): the CPU, the really free memory, the slots. The
 *  promise and the queue leave RAM really free; their badge is amber (CAPACITY-STATE). */
const HOST_SHORT: readonly CapacityReason[] = ['cpu', 'memory', 'slots'];

/** Whether the badge of `reasons` is red: the host itself is short, or the hub names no reason (an older hub). */
export const hostShort = (reasons: readonly CapacityReason[] | null): boolean =>
  reasons === null || reasons.length === 0 || reasons.some((reason) => HOST_SHORT.includes(reason));
