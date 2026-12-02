// The device load of the admin page "Device load" (DEVICE-LOAD, 08-monitoring.md sections 1 and 6): every value comes
// from the newest stored sample of the monitoring overview (`GET /v1/monitoring/overview`), nothing live from a device.
//
// - a device's `device_load` splits its physical RAM (bytes) and its cores into categories, each with its share of the
//   whole (`loadParts`);
// - a work VM or workgroup ("session") VM shows what it holds on the device (`host_mem_bytes`, `host_cpu_ratio`), what
//   it was given (`mem_limit_bytes`, `vcpus`) and its status with the values measured inside it (`vmRam`, `vmCpu`). A
//   VM without a fresh sample (none, older than `STALE_MS`, or the hub's stale flag) has no value at all, and one whose
//   probe did not answer has no in-VM value: those are null - shown as "unavailable", never as 0. A work VM also
//   shows the busy share of the vCPUs its jobs may use, the figure its CPU status was judged on (`jobBusy`);
// - a work VM names its task and what runs in it now (`runningJob`); a workgroup VM the tasks of the sessions that live
//   in it (`sessions[].vm_id`, `tasksByVm`).
import {
  CPU_PARTS,
  type DeviceLoad,
  freshness,
  jobBusyOf,
  type JobKind,
  type MonitoredSession,
  type MonitoredVm,
  type MonitoredWorkvm,
  type Overview,
  RAM_PARTS,
  type RamPart,
  type Sampled,
  type StatusLevel,
  type VmStatus,
} from './overview';

/** The switch at the top of the page: the RAM in bytes or the cores. */
export type LoadMode = 'ram' | 'cpu';

export interface LoadPart {
  readonly part: RamPart;
  /** Bytes (RAM) or cores (CPU). */
  readonly amount: number;
  /** The share of the device's RAM or cores (0…1), null without a positive total. */
  readonly share: number | null;
}

/** The device's whole RAM in bytes or its cores. */
export const loadTotal = (load: DeviceLoad, mode: LoadMode): number =>
  mode === 'ram' ? load.ram.total_bytes : load.cpu.cores;

/** The categories of the RAM (kernel … free) or of the cores (work VMs … free) in their fixed order. */
export function loadParts(load: DeviceLoad, mode: LoadMode): LoadPart[] {
  const total = loadTotal(load, mode);
  const share = (amount: number): number | null => (total > 0 ? amount / total : null);
  if (mode === 'ram') {
    return RAM_PARTS.map((part) => ({
      part,
      amount: load.ram[`${part}_bytes`],
      share: share(load.ram[`${part}_bytes`]),
    }));
  }
  return CPU_PARTS.map((part) => ({
    part,
    amount: load.cpu[`${part}_cores`],
    share: share(load.cpu[`${part}_cores`]),
  }));
}

/** A work VM or a workgroup VM (the VM of sessions). */
export type VmKind = 'workvm' | 'sessionvm';

type AnyVm = MonitoredVm | MonitoredWorkvm;

export interface VmRam {
  /** What the VM holds of the device's RAM. */
  readonly host: number | null;
  /** The RAM the VM was given. */
  readonly assigned: number | null;
  readonly status: StatusLevel | null;
  /** MemAvailable inside the VM and its share of MemTotal. */
  readonly available: number | null;
  readonly availableShare: number | null;
  readonly oomKills: number | null;
}

export interface VmCpu {
  /** Cores of the device the VM uses. */
  readonly host: number | null;
  readonly vcpus: number | null;
  readonly status: StatusLevel | null;
  /** The busy share of all the VM's vCPUs. */
  readonly busy: number | null;
  /**
   * A work VM: the busy share of the vCPUs its jobs may use (vCPUs - 1, #374), the figure the hub judged the CPU
   * status on; null for a workgroup VM or an older hub.
   */
  readonly jobBusy: number | null;
  /** CPU pressure inside the VM (share of the last 10 s some task waited for a CPU). */
  readonly wait: number | null;
  readonly load1: number | null;
}

const NO_RAM: VmRam = {
  host: null,
  assigned: null,
  status: null,
  available: null,
  availableShare: null,
  oomKills: null,
};
const NO_CPU: VmCpu = { host: null, vcpus: null, status: null, busy: null, jobBusy: null, wait: null, load1: null };

const statusOf = (status: VmStatus | null, part: 'memory' | 'cpu'): StatusLevel | null =>
  status === null ? null : status[part];

/** Whether the VM has a fresh sample at `now` (module comment). */
export const isFresh = (item: Sampled, now: number): boolean => !freshness(item, now).stale;

/**
 * The RAM of a VM at `now`: null values without a fresh sample, no in-VM value while its memory probe failed - but the
 * hub's level stays then (an OOM kill within the window keeps memory `at_limit`, `read.vm_status`).
 */
export function vmRam(item: AnyVm, now: number): VmRam {
  const sample = item.latest;
  if (sample === null || !isFresh(item, now)) return NO_RAM;
  const host = sample.host_mem_bytes ?? null;
  const assigned = sample.mem_limit_bytes;
  if (sample.mem_probe === 'unavailable') return { ...NO_RAM, host, assigned, status: statusOf(item.status, 'memory') };
  const total = sample.mem_total_bytes ?? null;
  const available = sample.mem_available_bytes ?? null;
  return {
    host,
    assigned,
    status: statusOf(item.status, 'memory'),
    available,
    availableShare: available === null || total === null || total <= 0 ? null : available / total,
    oomKills: sample.oom_kills_total ?? null,
  };
}

/** The CPU of a VM at `now`: null values without a fresh sample, no in-VM value while its CPU probe failed. */
export function vmCpu(item: AnyVm, now: number): VmCpu {
  const sample = item.latest;
  if (sample === null || !isFresh(item, now)) return NO_CPU;
  const host = sample.host_cpu_ratio ?? null;
  if (sample.cpu_probe === 'unavailable') return { ...NO_CPU, host };
  return {
    host,
    vcpus: sample.vcpus ?? null,
    status: statusOf(item.status, 'cpu'),
    busy: sample.cpu_busy_ratio ?? null,
    jobBusy: jobBusyOf(item),
    wait: sample.cpu_psi_some_avg10 ?? null,
    load1: sample.load1 ?? null,
  };
}

export interface RunningJob {
  /** `j-…` of a command, null for the VM of a test run or a CI check. */
  readonly id: string | null;
  readonly kind: Exclude<JobKind, 'unknown'>;
  readonly since: string | null;
}

/**
 * What runs in a work VM now, from its fresh sample: null when nothing runs, undefined when it is not known (no fresh
 * sample, a sample of an older runner, or `unknown`: no job the runner knows) - "unavailable", never "nothing runs".
 * The hub returns `job_kind` null also for a sample of a runner older than DEVICE-LOAD, which sends none; such a sample
 * carries no `mem_probe` either (a runner of DEVICE-LOAD sets it for every running work VM it samples), so null counts
 * as "nothing runs" only beside a `mem_probe`.
 */
export function runningJob(item: MonitoredWorkvm, now: number): RunningJob | null | undefined {
  const sample = item.latest;
  if (sample === null || !isFresh(item, now) || sample.job_kind === undefined || sample.job_kind === 'unknown') {
    return undefined;
  }
  if (sample.job_kind === null) return sample.mem_probe === undefined || sample.mem_probe === null ? undefined : null;
  return { id: sample.job_id ?? null, kind: sample.job_kind, since: sample.job_started_at ?? null };
}

export interface TaskRef {
  readonly wg_id: string;
  readonly task_id: string;
}

/** The tasks of the sessions living in each workgroup VM (`vm_id` of the session items), each task once. */
export function tasksByVm(sessions: readonly MonitoredSession[]): Map<string, TaskRef[]> {
  const tasks = new Map<string, TaskRef[]>();
  for (const item of sessions) {
    if (item.vm_id === undefined) continue;
    const list = tasks.get(item.vm_id) ?? [];
    if (!list.some((task) => task.task_id === item.task_id)) list.push({ wg_id: item.wg_id, task_id: item.task_id });
    tasks.set(item.vm_id, list);
  }
  return tasks;
}

export interface DeviceVms {
  readonly workvm: readonly MonitoredWorkvm[];
  readonly sessionvm: readonly MonitoredVm[];
}

const NO_VMS: DeviceVms = { workvm: [], sessionvm: [] };

/** The work VMs and workgroup VMs of every device, in the overview's order (grouped once, never a scan per device). */
export function vmsByDevice(overview: Overview): (device: string) => DeviceVms {
  const groups = new Map<string, { workvm: MonitoredWorkvm[]; sessionvm: MonitoredVm[] }>();
  const group = (device: string) => {
    let found = groups.get(device);
    if (found === undefined) {
      found = { workvm: [], sessionvm: [] };
      groups.set(device, found);
    }
    return found;
  };
  for (const item of overview.workvms) group(item.device_id).workvm.push(item);
  for (const item of overview.vms) group(item.device_id).sessionvm.push(item);
  return (device) => groups.get(device) ?? NO_VMS;
}
