// The monitoring overview (03-api.md section 4.11, 08-monitoring.md section 6): devices of the org with presence,
// capacity and `capacity_low`, VMs of readable workgroups and their sessions, each with the newest sample. The hub
// already filters by rights (a shared platform device shows only its device sample); the client only checks shapes,
// keeps the newest sample per entity from the live `metrics` frames (at-least-once, possibly repeated) and derives what
// the screen shows:
//
// - **freshness**: a value older than `STALE_MS` (60 s) is stale and shown greyed with its age; the hub's `stale` flag
//   of the load holds until a newer sample arrives, the age is counted on the client clock while the screen is open;
// - **network rates** from two consecutive samples of the counters (a counter that went back is a restart: no rate);
// - **the tree** device → VM → session: a session belongs to the VM its session row names (`vm_id`, read once per
//   session), or – while that is not known – to the only VM of its workgroup; anything else is listed separately.
//   Work VMs (KOR-29; agent docs/platform/spec/13-work-vm.md section 10) hang below the session they belong to
//   (device → VM → session → work VM); an older hub sends no `workvms` list (none).
// - **memory health** of a VM and a work VM (08-monitoring.md sections 1 and 4.1): the guest's MemTotal, MemAvailable,
//   memory pressure (PSI) and OOM kills in the sample, and the hub's `memory_alerts` of the item; an older hub omits
//   both (no values, no alerts).
// - **CPU health and the host share** of a VM and a work VM (CPU-HEALTH, DEVICE-LOAD, 08-monitoring.md sections 1 and
//   6): the guest's busy share, CPU pressure, load and vCPUs, what the VM holds of its device (`host_mem_bytes`,
//   `host_cpu_ratio`), a work VM's running job, a device's `device_load`, and the hub's `status` of the item
//   (`{memory, cpu}`: ok, tight, at_limit or null; a work VM's adds the busy share of its job limit the level was
//   judged on); an older hub omits all of them. A live `metrics` frame carries the status and memory alerts of its
//   sample, which replace the item's with the sample, so a badge always belongs to the values shown beside it. A session names its workgroup VM
//   (`vm_id`) when the hub knows it.
import { HubError } from '../net/signedFetch';
import { isCapacity, type Capacity } from '../org/capacity';
import { withNameHint } from '../org/name-hint';
import { isRecord } from '../registry';

export const STALE_MS = 60_000;

export interface MetricSample {
  readonly ts: string;
  readonly cpu_ratio: number | null;
  readonly mem_used_bytes: number | null;
  readonly mem_limit_bytes: number | null;
  readonly disk_used_bytes: number | null;
  readonly disk_limit_bytes: number | null;
  readonly net_rx_bytes: number | null;
  readonly net_tx_bytes: number | null;
  readonly uptime_seconds: number | null;
  readonly reachable: boolean;
  readonly state: string;
  readonly free_vm_slots: number | null;
  readonly free_mem_bytes: number | null;
  // memory health measured inside the guest of a VM or work VM; absent from an older hub
  readonly mem_total_bytes?: number | null;
  readonly mem_available_bytes?: number | null;
  /** Share of the last 10 s in which some task waited for memory (0…1). */
  readonly mem_psi_some_avg10?: number | null;
  /** Share of the last 10 s in which every task waited for memory (0…1). */
  readonly mem_psi_full_avg10?: number | null;
  readonly mem_psi_some_total_usec?: number | null;
  readonly mem_psi_full_total_usec?: number | null;
  readonly oom_kills_total?: number | null;
  /** Whether the guest's memory probe answered (null: not asked). */
  readonly mem_probe?: MemProbe | null;
  // CPU health measured inside the guest of a VM or work VM (CPU-HEALTH); absent from an older hub
  /** Busy share of the guest's vCPUs since the previous sample (0…1). */
  readonly cpu_busy_ratio?: number | null;
  /** Share of the last 10 s in which some task waited for a CPU (0…1). */
  readonly cpu_psi_some_avg10?: number | null;
  readonly cpu_psi_some_total_usec?: number | null;
  readonly load1?: number | null;
  readonly vcpus?: number | null;
  /** Whether the guest's CPU probe answered (null: not asked). */
  readonly cpu_probe?: MemProbe | null;
  // what a VM holds of its device (DEVICE-LOAD); absent from an older hub
  readonly host_mem_bytes?: number | null;
  /** Cores of the device the VM's process uses. */
  readonly host_cpu_ratio?: number | null;
  // the newest running command of a work VM (DEVICE-LOAD)
  readonly job_id?: string | null;
  readonly job_kind?: JobKind | null;
  readonly job_started_at?: string | null;
  /** What uses a device's RAM and cores (DEVICE-LOAD, device samples). */
  readonly device_load?: DeviceLoad | null;
}

export type MemProbe = 'ok' | 'unavailable';

/**
 * What runs in a work VM now (`job_kind` of `contracts/api/objects.json#/$defs/metric_sample`); `unknown`: no job the
 * runner knows (a browser or login VM, or a VM taken up after a restart before no command of before was seen to run).
 */
export const JOB_KINDS = ['exec', 'browse', 'test', 'ci', 'unknown'] as const;
export type JobKind = (typeof JOB_KINDS)[number];

/** The categories of a device's RAM in bytes (`#/$defs/device_load` `ram`, besides `total_bytes`). */
export const RAM_PARTS = [
  'wired',
  'workvm',
  'sessionvm',
  'lima',
  'runner',
  'system',
  'unassigned',
  'cache',
  'free',
] as const;
export type RamPart = (typeof RAM_PARTS)[number];

/** The categories of a device's cores (`#/$defs/device_load` `cpu`, besides `cores`). */
export const CPU_PARTS = ['workvm', 'sessionvm', 'lima', 'runner', 'system', 'unassigned', 'free'] as const;
export type CpuPart = (typeof CPU_PARTS)[number];

export interface DeviceLoad {
  readonly ram: { readonly total_bytes: number } & { readonly [K in `${RamPart}_bytes`]: number };
  readonly cpu: { readonly cores: number } & { readonly [K in `${CpuPart}_cores`]: number };
}

/** The optional CPU health and host share fields of a sample (number or null when present). */
export const CPU_FIELDS = [
  'cpu_busy_ratio',
  'cpu_psi_some_avg10',
  'cpu_psi_some_total_usec',
  'load1',
  'vcpus',
  'host_mem_bytes',
  'host_cpu_ratio',
] as const;

/** A status level of `vm_status` (`contracts/api/objects.json#/$defs/vm_status_level`). */
export const STATUS_LEVELS = ['ok', 'tight', 'at_limit'] as const;
export type StatusLevel = (typeof STATUS_LEVELS)[number];

/** The hub's status of a VM or work VM from its newest fresh measured sample (null: no such sample). */
export interface VmStatus {
  readonly memory: StatusLevel | null;
  readonly cpu: StatusLevel | null;
  /**
   * A work VM's busy share the CPU level was judged on: the share of the vCPUs its jobs may use (#374); absent for a
   * workgroup VM and from an older hub.
   */
  readonly job_busy_ratio?: number | null;
}

/** The optional memory health fields of a sample (number or null when present). */
export const MEMORY_FIELDS = [
  'mem_total_bytes',
  'mem_available_bytes',
  'mem_psi_some_avg10',
  'mem_psi_full_avg10',
  'mem_psi_some_total_usec',
  'mem_psi_full_total_usec',
  'oom_kills_total',
] as const;

/** The reasons of `memory_alerts` (`contracts/api/monitoring-overview.response.json`). */
export const MEMORY_ALERTS = ['available_low', 'pressure', 'oom_kill'] as const;
export type MemoryAlert = (typeof MEMORY_ALERTS)[number];

export const NUMERIC_FIELDS = [
  'cpu_ratio',
  'mem_used_bytes',
  'mem_limit_bytes',
  'disk_used_bytes',
  'disk_limit_bytes',
  'net_rx_bytes',
  'net_tx_bytes',
  'uptime_seconds',
  'free_vm_slots',
  'free_mem_bytes',
] as const;

export interface Usage {
  readonly requests: number;
  readonly input_tokens: number;
  readonly output_tokens: number;
  readonly cache_read_tokens: number;
  readonly cache_write_tokens: number;
  readonly thinking_tokens: number;
  readonly cost_micro_usd: number;
  readonly cost_basis: string;
  readonly context_used_tokens: number;
  readonly context_window_tokens: number;
  readonly last_provider: string | null;
  readonly updated_at: string;
}

const USAGE_COUNTS = [
  'requests',
  'input_tokens',
  'output_tokens',
  'cache_read_tokens',
  'cache_write_tokens',
  'thinking_tokens',
  'cost_micro_usd',
  'context_used_tokens',
  'context_window_tokens',
] as const;

/** What every entity of the overview carries: the newest sample, the one before it (for rates) and the hub's flag. */
export interface Sampled {
  readonly latest: MetricSample | null;
  readonly previous: MetricSample | null;
  readonly stale: boolean;
}

export interface MonitoredDevice extends Sampled {
  readonly device_id: string;
  readonly online: boolean;
  readonly capacity: Capacity;
  readonly capacity_low: boolean;
  /** The hardware name the device's runner proposed (`nameHint`), absent while none is known. */
  readonly name_hint?: string;
}

export interface MonitoredVm extends Sampled {
  readonly vm_id: string;
  readonly device_id: string;
  readonly wg_id: string | null;
  readonly state: string;
  /** What the hub flagged in the VM's memory health (empty: nothing). */
  readonly memory_alerts: readonly MemoryAlert[];
  /** The hub's status of the VM; null from an older hub. */
  readonly status: VmStatus | null;
  /** The `ts` of the live sample whose status and alerts a `metrics` frame brought (absent: those of the read). */
  readonly judged?: string;
}

export interface MonitoredSession extends Sampled {
  readonly session_id: string;
  readonly task_id: string;
  readonly wg_id: string;
  readonly state: string;
  readonly usage: Usage | null;
  /** The workgroup VM the session lives in, as the hub names it (absent: not named). */
  readonly vm_id?: string;
}

export interface MonitoredWorkvm extends Sampled {
  readonly workvm_id: string;
  readonly device_id: string;
  readonly session_id: string;
  readonly task_id: string;
  readonly wg_id: string;
  readonly state: string;
  /** What the hub flagged in the work VM's memory health (empty: nothing). */
  readonly memory_alerts: readonly MemoryAlert[];
  /** The hub's status of the work VM; null from an older hub. */
  readonly status: VmStatus | null;
  /** The `ts` of the live sample whose status and alerts a `metrics` frame brought (absent: those of the read). */
  readonly judged?: string;
}

export interface Overview {
  readonly devices: readonly MonitoredDevice[];
  readonly vms: readonly MonitoredVm[];
  readonly sessions: readonly MonitoredSession[];
  readonly workvms: readonly MonitoredWorkvm[];
  /** All active sessions when the hub cut the list (ADR-086 section 2: at most 2 000); absent from older hubs. */
  readonly sessions_total?: number;
  /** The hub cut the session list. */
  readonly truncated?: boolean;
  /** The hub cut the device list at its cap (10 000); absent from older hubs. */
  readonly devices_truncated?: boolean;
}

export type EntityKind = 'device' | 'vm' | 'session' | 'workvm';

const isText = (value: unknown): value is string => typeof value === 'string';
const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const isNumberOrNull = (value: unknown): boolean =>
  value === null || (typeof value === 'number' && Number.isFinite(value) && value >= 0);

export function isSample(value: unknown): value is MetricSample {
  return (
    isRecord(value) &&
    isText(value.ts) &&
    !Number.isNaN(Date.parse(value.ts)) &&
    typeof value.reachable === 'boolean' &&
    isText(value.state) &&
    NUMERIC_FIELDS.every((field) => isNumberOrNull(value[field])) &&
    MEMORY_FIELDS.every((field) => value[field] === undefined || isNumberOrNull(value[field])) &&
    CPU_FIELDS.every((field) => value[field] === undefined || isNumberOrNull(value[field])) &&
    optional(value.mem_probe, isMemProbe) &&
    optional(value.cpu_probe, isMemProbe) &&
    optional(value.job_id, isText) &&
    optional(value.job_kind, isJobKind) &&
    optional(value.job_started_at, isTime) &&
    optional(value.device_load, isDeviceLoad)
  );
}

/** Absent, null or of the shape `check` accepts. */
const optional = (value: unknown, check: (value: unknown) => boolean): boolean =>
  value === undefined || value === null || check(value);

const isTime = (value: unknown): boolean => isText(value) && !Number.isNaN(Date.parse(value));
const isMemProbe = (value: unknown): value is MemProbe => value === 'ok' || value === 'unavailable';
const isJobKind = (value: unknown): value is JobKind => (JOB_KINDS as readonly unknown[]).includes(value);
const isAmount = (value: unknown): boolean => typeof value === 'number' && Number.isFinite(value) && value >= 0;

/** A `device_load` with every category of RAM and cores as a number. */
export function isDeviceLoad(value: unknown): value is DeviceLoad {
  return (
    isRecord(value) &&
    isRecord(value.ram) &&
    isRecord(value.cpu) &&
    ['total', ...RAM_PARTS].every((part) => isAmount((value.ram as Record<string, unknown>)[`${part}_bytes`])) &&
    isAmount(value.cpu.cores) &&
    CPU_PARTS.every((part) => isAmount((value.cpu as Record<string, unknown>)[`${part}_cores`]))
  );
}

const isLevel = (value: unknown): value is StatusLevel => (STATUS_LEVELS as readonly unknown[]).includes(value);

/** The hub's `status` of an item; null when absent or malformed (an older hub), an unknown level is null. */
export function vmStatus(value: unknown): VmStatus | null {
  if (!isRecord(value)) return null;
  const busy = value.job_busy_ratio;
  return {
    memory: isLevel(value.memory) ? value.memory : null,
    cpu: isLevel(value.cpu) ? value.cpu : null,
    ...(busy !== undefined && {
      job_busy_ratio: typeof busy === 'number' && Number.isFinite(busy) && busy >= 0 && busy <= 1 ? busy : null,
    }),
  };
}

/**
 * The busy share of the vCPUs a work VM's jobs may use, as the hub judged its CPU level on it (`status.job_busy_ratio`);
 * null for a workgroup VM, an older hub or without a measured busy share.
 */
export function jobBusyOf(item: Sampled): number | null {
  const status = 'status' in item ? (item.status as VmStatus | null) : null;
  return status?.job_busy_ratio ?? null;
}

/** The known reasons of an item's `memory_alerts`, in the contract's order (none when absent or malformed). */
export function memoryAlerts(value: unknown): MemoryAlert[] {
  if (!Array.isArray(value)) return [];
  return MEMORY_ALERTS.filter((alert) => value.includes(alert));
}

export interface MemoryHealth {
  readonly total: number | null;
  readonly available: number | null;
  /** MemAvailable / MemTotal, null without both. */
  readonly availableShare: number | null;
  readonly psiSome: number | null;
  readonly psiFull: number | null;
  readonly probe: MemProbe | null;
}

/** The memory health of a sample, null when it carries none (an older hub, a device or session). */
export function memoryHealth(sample: MetricSample | null): MemoryHealth | null {
  if (sample === null) return null;
  if (sample.mem_probe === undefined && MEMORY_FIELDS.every((field) => sample[field] === undefined)) return null;
  const total = sample.mem_total_bytes ?? null;
  const available = sample.mem_available_bytes ?? null;
  return {
    total,
    available,
    availableShare: available === null || total === null || total <= 0 ? null : available / total,
    psiSome: sample.mem_psi_some_avg10 ?? null,
    psiFull: sample.mem_psi_full_avg10 ?? null,
    probe: sample.mem_probe ?? null,
  };
}

export interface CpuHealth {
  /** Busy share of the vCPUs (0…1), null for the first sample of a VM. */
  readonly busy: number | null;
  /** CPU pressure: share of the last 10 s in which some task waited for a CPU (0…1). */
  readonly psiSome: number | null;
  readonly load1: number | null;
  readonly vcpus: number | null;
  readonly probe: MemProbe | null;
}

const CPU_HEALTH_FIELDS = ['cpu_busy_ratio', 'cpu_psi_some_avg10', 'load1', 'vcpus'] as const;

/** The CPU health of a sample, null when it carries none (an older hub, a device or session). */
export function cpuHealth(sample: MetricSample | null): CpuHealth | null {
  if (sample === null) return null;
  if (sample.cpu_probe === undefined && CPU_HEALTH_FIELDS.every((field) => sample[field] === undefined)) return null;
  return {
    busy: sample.cpu_busy_ratio ?? null,
    psiSome: sample.cpu_psi_some_avg10 ?? null,
    load1: sample.load1 ?? null,
    vcpus: sample.vcpus ?? null,
    probe: sample.cpu_probe ?? null,
  };
}

export function isUsage(value: unknown): value is Usage {
  return (
    isRecord(value) &&
    USAGE_COUNTS.every((field) => isCount(value[field])) &&
    isText(value.cost_basis) &&
    (value.last_provider === null || isText(value.last_provider)) &&
    isText(value.updated_at)
  );
}

const latestOf = (value: unknown): MetricSample | null | undefined =>
  value === null ? null : isSample(value) ? value : undefined;

/** The sampled part of an item, or null when `latest` is malformed. */
function sampled(item: Record<string, unknown>): Sampled | null {
  const latest = latestOf(item.latest);
  if (latest === undefined) return null;
  return { latest, previous: null, stale: item.stale === true || latest === null };
}

function device(item: unknown): MonitoredDevice | null {
  if (!isRecord(item) || !isText(item.device_id) || typeof item.online !== 'boolean') return null;
  if (!isCapacity(item.capacity) || typeof item.capacity_low !== 'boolean') return null;
  const part = sampled(item);
  if (part === null) return null;
  return {
    device_id: item.device_id,
    online: item.online,
    capacity: item.capacity,
    capacity_low: item.capacity_low,
    ...withNameHint(item.name_hint),
    ...part,
  };
}

function vm(item: unknown): MonitoredVm | null {
  if (!isRecord(item) || !isText(item.vm_id) || !isText(item.device_id) || !isText(item.state)) return null;
  if (item.wg_id !== null && !isText(item.wg_id)) return null;
  const part = sampled(item);
  if (part === null) return null;
  const memory_alerts = memoryAlerts(item.memory_alerts);
  const status = vmStatus(item.status);
  const { vm_id, device_id, wg_id, state } = item;
  return { vm_id, device_id, wg_id, state, memory_alerts, status, ...part };
}

function session(item: unknown): MonitoredSession | null {
  if (!isRecord(item) || !isText(item.session_id) || !isText(item.task_id) || !isText(item.wg_id)) return null;
  if (!isText(item.state) || (item.usage !== null && !isUsage(item.usage))) return null;
  const part = sampled(item);
  if (part === null) return null;
  const { session_id, task_id, wg_id, state, usage } = item;
  return { session_id, task_id, wg_id, state, usage, ...(isText(item.vm_id) && { vm_id: item.vm_id }), ...part };
}

function workvm(item: unknown): MonitoredWorkvm | null {
  if (!isRecord(item) || !isText(item.workvm_id) || !isText(item.device_id) || !isText(item.session_id)) return null;
  if (!isText(item.task_id) || !isText(item.wg_id) || !isText(item.state)) return null;
  const part = sampled(item);
  if (part === null) return null;
  const { workvm_id, device_id, session_id, task_id, wg_id, state } = item;
  const memory_alerts = memoryAlerts(item.memory_alerts);
  const status = vmStatus(item.status);
  return { workvm_id, device_id, session_id, task_id, wg_id, state, memory_alerts, status, ...part };
}

function items<T>(value: unknown, parse: (item: unknown) => T | null): T[] {
  if (!Array.isArray(value)) throw new HubError('unavailable', 200);
  return value.map(parse).filter((item): item is T => item !== null);
}

/** The body of `GET /v1/monitoring/overview`; malformed items are left out, a malformed body is `unavailable`. */
export function parseOverview(body: unknown): Overview {
  if (!isRecord(body)) throw new HubError('unavailable', 200);
  const total = body.sessions_total;
  return {
    devices: items(body.devices, device),
    vms: items(body.vms, vm),
    sessions: items(body.sessions, session),
    workvms: body.workvms === undefined ? [] : items(body.workvms, workvm),
    ...(typeof total === 'number' && Number.isSafeInteger(total) && total >= 0 && { sessions_total: total }),
    ...(body.truncated === true && { truncated: true }),
    ...(body.devices_truncated === true && { devices_truncated: true }),
  };
}

// --- live samples ---

export interface LiveSample {
  readonly entity_kind: EntityKind;
  readonly entity_id: string;
  readonly sample: MetricSample;
  /** A VM's or work VM's status and memory alerts of this very sample (CPU-HEALTH); absent from an older hub. */
  readonly status?: VmStatus | null;
  readonly memory_alerts?: readonly MemoryAlert[];
}

const KINDS: readonly string[] = ['device', 'vm', 'session', 'workvm'];

/**
 * The samples of a `metrics` frame (`{samples:[{entity_kind, entity_id, sample, status?, memory_alerts?}]}`);
 * malformed ones are left out.
 */
export function frameSamples(data: unknown): LiveSample[] {
  if (!isRecord(data) || !Array.isArray(data.samples)) return [];
  const found: LiveSample[] = [];
  for (const item of data.samples) {
    if (!isRecord(item) || !KINDS.includes(item.entity_kind as string) || !isText(item.entity_id)) continue;
    if (!isSample(item.sample)) continue;
    found.push({
      entity_kind: item.entity_kind as EntityKind,
      entity_id: item.entity_id,
      sample: item.sample,
      ...(item.status !== undefined && { status: vmStatus(item.status) }),
      ...(item.memory_alerts !== undefined && { memory_alerts: memoryAlerts(item.memory_alerts) }),
    });
  }
  return found;
}

type Monitored = MonitoredDevice | MonitoredVm | MonitoredSession | MonitoredWorkvm;

const idOf = (kind: EntityKind, item: Monitored): string =>
  kind === 'device'
    ? (item as MonitoredDevice).device_id
    : kind === 'vm'
      ? (item as MonitoredVm).vm_id
      : kind === 'session'
        ? (item as MonitoredSession).session_id
        : (item as MonitoredWorkvm).workvm_id;

const listOf = (overview: Overview, kind: EntityKind): readonly Monitored[] =>
  kind === 'device'
    ? overview.devices
    : kind === 'vm'
      ? overview.vms
      : kind === 'session'
        ? overview.sessions
        : overview.workvms;

/**
 * `item` with the live sample as its newest sample, if it is newer than the current one (else `item` itself); a VM's
 * or work VM's status and memory alerts come with it when the frame carries them, so a badge never belongs to an
 * older sample than the values beside it.
 */
function withSample<T extends Sampled>(item: T, live: LiveSample): T {
  const { sample } = live;
  if (item.latest !== null && Date.parse(sample.ts) <= Date.parse(item.latest.ts)) return item;
  const judged = 'status' in item && live.status !== undefined && live.memory_alerts !== undefined;
  return {
    ...item,
    previous: item.latest,
    latest: sample,
    stale: false,
    ...(judged && { status: live.status, memory_alerts: live.memory_alerts, judged: sample.ts }),
  };
}

/** The key of an entity in `unknown` lists: `<kind> <id>`. */
export const entityKey = (kind: EntityKind, id: string): string => `${kind} ${id}`;

/** Whether the overview lists the entity of `key`. */
export function lists(overview: Overview, key: string): boolean {
  const [kind, id] = key.split(' ') as [EntityKind, string];
  return listOf(overview, kind).some((item) => idOf(kind, item) === id);
}

/**
 * The overview with the live samples applied (only newer ones), and the keys of the entities a sample named that the
 * overview does not list (a new VM or session: the overview is read again).
 */
export function applySamples(
  overview: Overview,
  samples: readonly LiveSample[],
): { overview: Overview; unknown: string[] } {
  const all = {
    device: [...overview.devices],
    vm: [...overview.vms],
    session: [...overview.sessions],
    workvm: [...overview.workvms],
  };
  const unknown: string[] = [];
  let changed = false;
  for (const live of samples) {
    const { entity_kind: kind, entity_id: id } = live;
    const list = all[kind] as Monitored[];
    const index = list.findIndex((item) => idOf(kind, item) === id);
    if (index < 0) {
      unknown.push(entityKey(kind, id));
      continue;
    }
    const next = withSample(list[index]!, live);
    if (next !== list[index]) {
      list[index] = next;
      changed = true;
    }
  }
  if (!changed) return { overview, unknown };
  return {
    overview: { ...overview, devices: all.device, vms: all.vm, sessions: all.session, workvms: all.workvm },
    unknown,
  };
}

const tsOf = (sample: MetricSample): number => Date.parse(sample.ts);

/** `item` of a new read with what the previous overview knew of it: a newer live sample and the one before. */
function carry<T extends Sampled>(old: T | undefined, item: T): T {
  if (old === undefined || old.latest === null) return item;
  if (item.latest === null || tsOf(item.latest) < tsOf(old.latest)) {
    // the newer live sample stays, and with it the status and alerts a frame brought for that very sample
    const vm = old as Partial<MonitoredWorkvm>;
    const own = vm.judged !== undefined && vm.judged === old.latest.ts;
    const judged = own && { status: vm.status, memory_alerts: vm.memory_alerts, judged: vm.judged };
    return { ...item, latest: old.latest, previous: old.previous, stale: old.stale, ...judged };
  }
  return { ...item, previous: tsOf(item.latest) === tsOf(old.latest) ? old.previous : old.latest };
}

/**
 * A newly read overview with the samples of the previous one carried over: a live sample newer than the read one is
 * kept, and the sample before the newest stays known (so the network rate does not fall back to totals after a read).
 */
export function carryOver(previous: Overview | null, next: Overview): Overview {
  if (previous === null) return next;
  const devices = new Map(previous.devices.map((item) => [item.device_id, item]));
  const vms = new Map(previous.vms.map((item) => [item.vm_id, item]));
  const sessions = new Map(previous.sessions.map((item) => [item.session_id, item]));
  const workvms = new Map(previous.workvms.map((item) => [item.workvm_id, item]));
  return {
    devices: next.devices.map((item) => carry(devices.get(item.device_id), item)),
    vms: next.vms.map((item) => carry(vms.get(item.vm_id), item)),
    sessions: next.sessions.map((item) => carry(sessions.get(item.session_id), item)),
    workvms: next.workvms.map((item) => carry(workvms.get(item.workvm_id), item)),
  };
}

// --- derived values ---

export interface Freshness {
  readonly stale: boolean;
  /** Age of the newest sample in ms (never negative), null without one. */
  readonly ageMs: number | null;
}

/** Stale: no sample, the hub's flag of the load, or older than `STALE_MS` at `now`. */
export function freshness(item: Sampled, now: number): Freshness {
  if (item.latest === null) return { stale: true, ageMs: null };
  const ageMs = Math.max(0, now - Date.parse(item.latest.ts));
  return { stale: item.stale || ageMs > STALE_MS, ageMs };
}

export interface Rates {
  readonly rx: number;
  readonly tx: number;
}

/** Bytes per second between the two newest samples; null without both counters or after a counter reset. */
export function netRates(item: Sampled): Rates | null {
  const { previous, latest } = item;
  if (previous === null || latest === null) return null;
  const seconds = (Date.parse(latest.ts) - Date.parse(previous.ts)) / 1000;
  const rate = (now: number | null, before: number | null): number | null =>
    now === null || before === null || now < before ? null : (now - before) / seconds;
  const rx = rate(latest.net_rx_bytes, previous.net_rx_bytes);
  const tx = rate(latest.net_tx_bytes, previous.net_tx_bytes);
  return seconds <= 0 || rx === null || tx === null ? null : { rx, tx };
}

/** The share of the context window in use, null without a window. */
export function contextShare(usage: Usage): number | null {
  return usage.context_window_tokens > 0 ? usage.context_used_tokens / usage.context_window_tokens : null;
}

/** The cost in USD. */
export const costUsd = (usage: Usage): number => usage.cost_micro_usd / 1_000_000;

// --- tree ---

export interface VmNode {
  readonly vm: MonitoredVm;
  readonly sessions: readonly MonitoredSession[];
}

export interface DeviceNode {
  readonly device: MonitoredDevice;
  readonly vms: readonly VmNode[];
}

export interface Tree {
  readonly devices: readonly DeviceNode[];
  /** VMs whose device the overview does not list. */
  readonly vms: readonly VmNode[];
  /** Sessions without a known VM of the overview. */
  readonly sessions: readonly MonitoredSession[];
}

/** Device → VM → session (module comment); `links` maps a session to the `vm_id` of its row (null: none). */
export function buildTree(overview: Overview, links: Readonly<Record<string, string | null>>): Tree {
  const vmIds = new Set(overview.vms.map((item) => item.vm_id));
  const byWg = new Map<string, MonitoredVm[]>();
  for (const item of overview.vms) {
    if (item.wg_id !== null) byWg.set(item.wg_id, [...(byWg.get(item.wg_id) ?? []), item]);
  }
  const placed = new Map<string, MonitoredSession[]>();
  const loose: MonitoredSession[] = [];
  for (const item of overview.sessions) {
    const linked = links[item.session_id];
    const only = byWg.get(item.wg_id);
    const target =
      linked !== undefined && linked !== null && vmIds.has(linked)
        ? linked
        : linked === undefined && only?.length === 1
          ? only[0]!.vm_id
          : null;
    if (target === null) loose.push(item);
    else placed.set(target, [...(placed.get(target) ?? []), item]);
  }
  const node = (item: MonitoredVm): VmNode => ({ vm: item, sessions: placed.get(item.vm_id) ?? [] });
  const deviceIds = new Set(overview.devices.map((item) => item.device_id));
  return {
    devices: overview.devices.map((item) => ({
      device: item,
      vms: overview.vms.filter((vmItem) => vmItem.device_id === item.device_id).map(node),
    })),
    vms: overview.vms.filter((item) => !deviceIds.has(item.device_id)).map(node),
    sessions: loose,
  };
}

/** The work VMs of a session (KOR-29), in the order of the overview (newest sample first). */
export function workvmsOf(overview: Overview, session: string): readonly MonitoredWorkvm[] {
  return overview.workvms.filter((item) => item.session_id === session);
}
