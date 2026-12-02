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
  /** The inputs of the capacity warning (contracts/changes/DEVICE-CPU.md): the RAM a new VM may take as far as the
   *  memory goes, the 1-minute load per core and the admission's bound for it, both in whole percent. */
  readonly memory_free_mib?: number;
  readonly cpu_load_pct?: number;
  readonly cpu_load_max_pct?: number;
  /** The vCPUs the VMs may reserve (the cores minus the host reserve) and those every VM that is not stopped reserves
   *  (contracts/changes/DEVICE-VCPU.md, ADR-364 addendum 1: VMs never share cores). */
  readonly vcpus_total?: number;
  readonly vcpus_reserved?: number;
}

const CAPACITY_FIELDS = ['vm_memory_budget_mib', 'vm_memory_used_mib', 'vm_slots_total', 'vm_slots_free', 'pool_ready'];

/** A non-negative safe integer. */
export const count = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

export const isCapacity = (value: unknown): value is Capacity =>
  isRecord(value) && CAPACITY_FIELDS.every((field) => count(value[field]));

/** The share of the RAM above the reserve, and of the vCPU budget, under which it is short (the runner's
 *  `LOW_FRACTION`). */
export const LOW_DIVISOR = 10;

/** The vCPUs of a device as its runner reports them (contracts/changes/DEVICE-VCPU.md): VMs never share cores. */
export interface VcpuUse {
  /** The vCPUs the VMs may reserve together (the cores minus the host reserve). */
  readonly total: number;
  /** The vCPUs every VM that is not stopped reserves; above `total` only after a deploy onto a fuller device. */
  readonly reserved: number;
  /** The vCPUs a new VM may still reserve (never below 0). */
  readonly free: number;
  /** The reserved share of the budget (at most 1; 1 for a device without a budget). */
  readonly share: number;
  /** Less than a tenth of the budget is free (a device without a budget is short) – the hub's `Capacity.cpu_short`. */
  readonly short: boolean;
}

/** The reported vCPU budget and reservation; null while the runner does not report both. */
export function vcpuUse(capacity: Capacity): VcpuUse | null {
  const { vcpus_total: total, vcpus_reserved: reserved } = capacity;
  if (!count(total) || !count(reserved)) return null;
  const free = Math.max(total - reserved, 0);
  return {
    total,
    reserved,
    free,
    share: total === 0 ? 1 : Math.min(reserved / total, 1),
    short: total === 0 || free * LOW_DIVISOR < total,
  };
}
