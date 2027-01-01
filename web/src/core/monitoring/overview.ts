// The monitoring overview (03-api.md section 4.11, 08-monitoring.md section 6): devices of the org with presence,
// capacity and the hub's figures of it (`capacity_low` with its reasons), VMs of readable workgroups and their sessions,
// each with the newest sample, and the hub's `summary` of what the screen warns about. The hub already filters by rights
// (a shared platform device shows only its device sample) and computes every figure – the network rates of a sample
// (`net_rx_rate`/`net_tx_rate`), the VM of a session (`vm_id`), the counts of the summary; the client only checks
// shapes, keeps the newest sample per entity from the live `metrics` frames (at-least-once, possibly repeated) and
// arranges what the screen shows. The shares of a sample (`mem_share`, `disk_share`, `guest_mem_available_share`) and
// of a session's context window (`context_share`) are the hub's as well; the cost in USD is the hub's
// `cost_micro_usd` in another unit (presentation only):
//
// - **freshness**: a value is stale once the client clock is past the hub's `stale_at` of its sample (60 s after it,
//   `agent_hub.monitoring.read.stale_at`) and shown greyed with its age; the hub's `stale` flag of the load holds until
//   a newer sample arrives, the age is counted on the client clock while the screen is open;
// - **the tree** device → VM → session: a session belongs to the listed VM its row names (`vm_id`); anything else is
//   listed separately. Work VMs (KOR-29; agent docs/platform/spec/13-work-vm.md section 10) hang below the session they
//   belong to (device → VM → session → work VM); an older hub sends no `workvms` list (none).
// - **CPU health** of a VM and a work VM (CPU-HEALTH, 08-monitoring.md sections 1 and 6): the guest's busy share, a
//   work VM's busy share of its job limit (vCPUs − 1), the CPU pressure (PSI, percent 0…100) and the load, and the hub's
//   `cpu_state` of the item (ok, tight, full or null); an older hub omits all of them. A live `metrics` frame carries the
//   CPU state of its sample, which replaces the item's with the sample, so a badge always belongs to the values shown
//   beside it.
import { HubError } from '../net/signedFetch';
import {
  type Capacity,
  type CapacityFigures,
  capacityFigures,
  type CapacityReason,
  capacityReasons,
  isCapacity,
} from '../org/capacity';
import { isRecord } from '../registry';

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
  readonly free_mem_bytes: number | null;
  /** Bytes per second since the entity's sample before (the hub's; null without one or after a counter reset). */
  readonly net_rx_rate: number | null;
  readonly net_tx_rate: number | null;
  /** The hub's shares (0…1) of memory and disk in use and of the memory available inside a VM; null when the values
   *  do not fit together (or, for the last, without the memory inside). */
  readonly mem_share: number | null;
  readonly disk_share: number | null;
  readonly guest_mem_available_share: number | null;
  /** When the sample turns stale (the hub's, 60 s after `ts`). */
  readonly stale_at: string;
  // CPU health measured inside the guest of a VM or work VM (CPU-HEALTH); absent from an older hub
  /** Busy share of the guest's vCPUs since the previous sample (0…1). */
  readonly cpu_busy_ratio?: number | null;
  /** A work VM's busy share of the vCPUs its jobs may use (vCPUs − 1, #374) since the previous sample (0…1). */
  readonly cpu_job_busy_ratio?: number | null;
  /** Percent (0…100) of the last 10 s in which some task waited for a CPU. */
  readonly cpu_psi_some_avg10?: number | null;
  readonly cpu_psi_some_total_usec?: number | null;
  readonly load1?: number | null;
  /** Whether the guest's CPU probe answered (null: not asked). */
  readonly cpu_probe?: CpuProbe | null;
}

export type CpuProbe = 'ok' | 'unavailable';

/** The optional CPU health fields of a sample (number or null when present). */
export const CPU_FIELDS = [
  'cpu_busy_ratio',
  'cpu_job_busy_ratio',
  'cpu_psi_some_avg10',
  'cpu_psi_some_total_usec',
  'load1',
] as const;

/** The levels of `cpu_state` (`contracts/api/objects.json#/$defs/cpu_state`). */
export const CPU_STATES = ['ok', 'tight', 'full'] as const;
export type CpuState = (typeof CPU_STATES)[number];

/** The hub's shares of a sample. */
export const SHARE_FIELDS = ['mem_share', 'disk_share', 'guest_mem_available_share'] as const;

export const NUMERIC_FIELDS = [
  'cpu_ratio',
  'mem_used_bytes',
  'mem_limit_bytes',
  'disk_used_bytes',
  'disk_limit_bytes',
  'net_rx_bytes',
  'net_tx_bytes',
  'uptime_seconds',
  'free_mem_bytes',
  'net_rx_rate',
  'net_tx_rate',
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

/** What every entity of the overview carries: the newest sample and the hub's flag. */
export interface Sampled {
  readonly latest: MetricSample | null;
  readonly stale: boolean;
}

export interface MonitoredDevice extends Sampled, CapacityFigures {
  readonly device_id: string;
  readonly online: boolean;
  readonly capacity: Capacity;
  readonly capacity_low: boolean;
  /** What the hub found short (`capacityReasons`, CAPACITY-STATE; null from an older hub). */
  readonly capacity_reasons: readonly CapacityReason[] | null;
  /** The hub's number of the listed VMs on the device; absent from older hubs. */
  readonly vms_total?: number;
  // the hub's `name_hint` of a row is not read here: a device is named on its card from the device list (ADR-760)
}

export interface MonitoredVm extends Sampled {
  readonly vm_id: string;
  readonly device_id: string;
  readonly wg_id: string | null;
  readonly state: string;
  /** The hub's CPU state of the VM; null without a fresh measured sample and from an older hub. */
  readonly cpu_state: CpuState | null;
  /** The hub's number of the visible sessions on the VM; absent from older hubs. */
  readonly sessions_total?: number;
  /** The `ts` of the live sample whose CPU state a `metrics` frame brought (absent: that of the read). */
  readonly judged?: string;
}

export interface MonitoredSession extends Sampled {
  readonly session_id: string;
  readonly task_id: string;
  readonly wg_id: string;
  readonly state: string;
  /** What the session does, stored by the hub (ADR-4759, `sessions/shown.ts`); absent from older hubs. */
  readonly meaning?: unknown;
  /** The VM the session row names (the hub's `vm_id`), null without one. */
  readonly vm_id: string | null;
  readonly usage: Usage | null;
  /** The hub's share of the context window the newest request used; null without usage or a window. */
  readonly context_share: number | null;
  /** The hub's number of the session's work VMs; absent from older hubs. */
  readonly workvms_total?: number;
}

export interface MonitoredWorkvm extends Sampled {
  readonly workvm_id: string;
  readonly device_id: string;
  readonly session_id: string;
  readonly task_id: string;
  readonly wg_id: string;
  readonly state: string;
  /** The hub's CPU state of the work VM; null without a fresh measured sample and from an older hub. */
  readonly cpu_state: CpuState | null;
  /** The `ts` of the live sample whose CPU state a `metrics` frame brought (absent: that of the read). */
  readonly judged?: string;
}

/** What the screen warns about, counted by the hub over everything the member sees and before the session cap. */
export interface OverviewSummary {
  /** Devices with `capacity_low`. */
  readonly capacity_low: number;
  /** VMs and work VMs whose fresh memory sample raised an alarm (08-monitoring.md section 1.1). */
  readonly memory_alarms: number;
  /** Entries assigned to no listed device or VM (VMs of an unlisted device, sessions without a listed VM). */
  readonly unassigned: number;
}

export interface Overview {
  readonly devices: readonly MonitoredDevice[];
  readonly vms: readonly MonitoredVm[];
  readonly sessions: readonly MonitoredSession[];
  readonly workvms: readonly MonitoredWorkvm[];
  readonly summary: OverviewSummary;
  /** All active sessions when the hub cut the list (ADR-086 section 2: at most 2 000); absent from older hubs. */
  readonly sessions_total?: number;
  /** The hub cut the session list. */
  readonly truncated?: boolean;
  /** The hub cut the device list at its cap (10 000); absent from older hubs. */
  readonly devices_truncated?: boolean;
}

/** The measured entities of an answer: of the whole overview, or of one page of a part of it. */
export type Entities = Pick<Overview, 'devices' | 'vms' | 'sessions' | 'workvms'>;

export type EntityKind = 'device' | 'vm' | 'session' | 'workvm';

const isText = (value: unknown): value is string => typeof value === 'string';
const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const isNumberOrNull = (value: unknown): boolean =>
  value === null || (typeof value === 'number' && Number.isFinite(value) && value >= 0);
const isShareOrNull = (value: unknown): boolean => isNumberOrNull(value) && (value === null || (value as number) <= 1);
const isTime = (value: unknown): value is string => isText(value) && !Number.isNaN(Date.parse(value));

export function isSample(value: unknown): value is MetricSample {
  return (
    isRecord(value) &&
    isTime(value.ts) &&
    isTime(value.stale_at) &&
    typeof value.reachable === 'boolean' &&
    isText(value.state) &&
    NUMERIC_FIELDS.every((field) => isNumberOrNull(value[field])) &&
    SHARE_FIELDS.every((field) => isShareOrNull(value[field])) &&
    CPU_FIELDS.every((field) => value[field] === undefined || isNumberOrNull(value[field])) &&
    (value.cpu_probe === undefined || value.cpu_probe === null || isCpuProbe(value.cpu_probe))
  );
}

const isCpuProbe = (value: unknown): value is CpuProbe => value === 'ok' || value === 'unavailable';

/** The hub's `cpu_state` of an item; null when absent, null or unknown (an older hub). */
export function cpuState(value: unknown): CpuState | null {
  return (CPU_STATES as readonly unknown[]).includes(value) ? (value as CpuState) : null;
}

export interface CpuHealth {
  /** Busy share of the vCPUs (0…1), null for the first sample of a VM. */
  readonly busy: number | null;
  /** A work VM's busy share of its job limit (0…1); null for a workgroup VM or when unknown. */
  readonly jobBusy: number | null;
  /** CPU pressure: percent (0…100) of the last 10 s in which some task waited for a CPU. */
  readonly psiSome: number | null;
  readonly load1: number | null;
  readonly probe: CpuProbe | null;
}

const CPU_HEALTH_FIELDS = ['cpu_busy_ratio', 'cpu_job_busy_ratio', 'cpu_psi_some_avg10', 'load1'] as const;

/** The CPU health of a sample, null when it carries none (an older hub, a device or session). */
export function cpuHealth(sample: MetricSample | null): CpuHealth | null {
  if (sample === null) return null;
  if (sample.cpu_probe === undefined && CPU_HEALTH_FIELDS.every((field) => sample[field] === undefined)) return null;
  return {
    busy: sample.cpu_busy_ratio ?? null,
    jobBusy: sample.cpu_job_busy_ratio ?? null,
    psiSome: sample.cpu_psi_some_avg10 ?? null,
    load1: sample.load1 ?? null,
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
  return { latest, stale: item.stale === true || latest === null };
}

function device(item: unknown): MonitoredDevice | null {
  if (!isRecord(item) || !isText(item.device_id) || typeof item.online !== 'boolean') return null;
  if (!isCapacity(item.capacity) || typeof item.capacity_low !== 'boolean') return null;
  const figures = capacityFigures(item);
  const part = sampled(item);
  if (figures === null || part === null) return null;
  return {
    device_id: item.device_id,
    online: item.online,
    capacity: item.capacity,
    capacity_low: item.capacity_low,
    ...figures,
    capacity_reasons: capacityReasons(item.capacity_reasons),
    ...(isCount(item.vms_total) && { vms_total: item.vms_total }),
    ...part,
  };
}

function vm(item: unknown): MonitoredVm | null {
  if (!isRecord(item) || !isText(item.vm_id) || !isText(item.device_id) || !isText(item.state)) return null;
  if (item.wg_id !== null && !isText(item.wg_id)) return null;
  const part = sampled(item);
  if (part === null) return null;
  const { vm_id, device_id, wg_id, state } = item;
  const total = isCount(item.sessions_total) && { sessions_total: item.sessions_total };
  return { vm_id, device_id, wg_id, state, cpu_state: cpuState(item.cpu_state), ...total, ...part };
}

function session(item: unknown): MonitoredSession | null {
  if (!isRecord(item) || !isText(item.session_id) || !isText(item.task_id) || !isText(item.wg_id)) return null;
  if (!isText(item.state) || (item.usage !== null && !isUsage(item.usage))) return null;
  if (item.vm_id !== null && !isText(item.vm_id)) return null;
  if (!isNumberOrNull(item.context_share)) return null;
  const part = sampled(item);
  if (part === null) return null;
  const { session_id, task_id, wg_id, state, vm_id, usage, context_share } = item;
  const share = context_share as number | null;
  const total = isCount(item.workvms_total) && { workvms_total: item.workvms_total };
  const does = item.meaning !== undefined && { meaning: item.meaning };
  return { session_id, task_id, wg_id, state, ...does, vm_id, usage, context_share: share, ...total, ...part };
}

function workvm(item: unknown): MonitoredWorkvm | null {
  if (!isRecord(item) || !isText(item.workvm_id) || !isText(item.device_id) || !isText(item.session_id)) return null;
  if (!isText(item.task_id) || !isText(item.wg_id) || !isText(item.state)) return null;
  const part = sampled(item);
  if (part === null) return null;
  const { workvm_id, device_id, session_id, task_id, wg_id, state } = item;
  return { workvm_id, device_id, session_id, task_id, wg_id, state, cpu_state: cpuState(item.cpu_state), ...part };
}

function items<T>(value: unknown, parse: (item: unknown) => T | null): T[] {
  if (!Array.isArray(value)) throw new HubError('unavailable', 200);
  return value.map(parse).filter((item): item is T => item !== null);
}

/** The hub's `summary`, null when it is missing or malformed. */
function summaryOf(value: unknown): OverviewSummary | null {
  if (!isRecord(value) || !isCount(value.capacity_low) || !isCount(value.memory_alarms)) return null;
  if (!isCount(value.unassigned)) return null;
  return { capacity_low: value.capacity_low, memory_alarms: value.memory_alarms, unassigned: value.unassigned };
}

/** The entities of an answer; malformed items are left out, a missing list is `unavailable`. */
export const entitiesOf = (body: Readonly<Record<string, unknown>>): Entities => ({
  devices: items(body.devices, device),
  vms: items(body.vms, vm),
  sessions: items(body.sessions, session),
  workvms: body.workvms === undefined ? [] : items(body.workvms, workvm),
});

/** The body of `GET /v1/monitoring/overview`; malformed items are left out, a malformed body (also its `summary`) is
 *  `unavailable`. */
export function parseOverview(body: unknown): Overview {
  if (!isRecord(body)) throw new HubError('unavailable', 200);
  const total = body.sessions_total;
  const summary = summaryOf(body.summary);
  if (summary === null) throw new HubError('unavailable', 200);
  return {
    ...entitiesOf(body),
    summary,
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
  /** A VM's or work VM's CPU state of this very sample (CPU-HEALTH); absent from an older hub. */
  readonly cpu_state?: CpuState | null;
}

const KINDS: readonly string[] = ['device', 'vm', 'session', 'workvm'];

/**
 * The samples of a `metrics` frame (`{samples:[{entity_kind, entity_id, sample, cpu_state?}]}`); malformed ones are
 * left out.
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
      ...(item.cpu_state !== undefined && { cpu_state: cpuState(item.cpu_state) }),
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

const listOf = (overview: Entities, kind: EntityKind): readonly Monitored[] =>
  kind === 'device'
    ? overview.devices
    : kind === 'vm'
      ? overview.vms
      : kind === 'session'
        ? overview.sessions
        : overview.workvms;

/**
 * `item` with the live sample as its newest sample, if it is newer than the current one (else `item` itself); a VM's
 * or work VM's CPU state comes with it when the frame carries it, so a badge never belongs to an older sample than the
 * values beside it.
 */
function withSample<T extends Sampled>(item: T, live: LiveSample): T {
  const { sample } = live;
  if (item.latest !== null && Date.parse(sample.ts) <= Date.parse(item.latest.ts)) return item;
  const judged = 'cpu_state' in item && live.cpu_state !== undefined;
  return {
    ...item,
    latest: sample,
    stale: false,
    ...(judged && { cpu_state: live.cpu_state, judged: sample.ts }),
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
export function applySamples<T extends Entities>(
  overview: T,
  samples: readonly LiveSample[],
): { overview: T; unknown: string[] } {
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

/** `item` of a new read with a live sample the previous overview knew that is newer than the read one (both are the
 *  hub's: the frame came after the read's snapshot). A read that names no sample is shown as it is: a sample the hub
 *  no longer reports is never kept (owner rule 2026-12-10). */
function carry<T extends Sampled>(old: T | undefined, item: T): T {
  if (old === undefined || old.latest === null || item.latest === null) return item;
  if (tsOf(item.latest) < tsOf(old.latest)) {
    // the newer live sample stays, and with it the CPU state a frame brought for that very sample
    const vm = old as Partial<MonitoredWorkvm>;
    const own = vm.judged !== undefined && vm.judged === old.latest.ts;
    const judged = own && { cpu_state: vm.cpu_state, judged: vm.judged };
    return { ...item, latest: old.latest, stale: old.stale, ...judged };
  }
  return item;
}

/** Newly read entities with the samples of the previous ones carried over: a live sample newer than the read one is
 *  kept, with the CPU state a frame brought for it. */
export function carrySamples(previous: Entities, next: Entities): Entities {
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

/** A newly read overview with the samples of the previous one carried over (`carrySamples`). */
export const carryOver = (previous: Overview | null, next: Overview): Overview =>
  previous === null ? next : { ...carrySamples(previous, next), summary: next.summary };

/** The overview with the VM of `session` as its row names it now (a live `session` frame); the same overview when
 *  the session is not listed or its VM did not change. */
export function withSessionVm(overview: Overview, session: string, vm: string | null): Overview {
  const index = overview.sessions.findIndex((item) => item.session_id === session);
  if (index < 0 || overview.sessions[index]!.vm_id === vm) return overview;
  const sessions = [...overview.sessions];
  sessions[index] = { ...sessions[index]!, vm_id: vm };
  return { ...overview, sessions };
}

// --- derived values ---

export interface Freshness {
  readonly stale: boolean;
  /** Age of the newest sample in ms (never negative), null without one. */
  readonly ageMs: number | null;
}

/** Stale: no sample, the hub's flag of the load, or `now` past the hub's `stale_at` of the sample. */
export function freshness(item: Sampled, now: number): Freshness {
  if (item.latest === null) return { stale: true, ageMs: null };
  const ageMs = Math.max(0, now - Date.parse(item.latest.ts));
  return { stale: item.stale || now > Date.parse(item.latest.stale_at), ageMs };
}

export interface Rates {
  readonly rx: number;
  readonly tx: number;
}

/** The hub's network rates of the newest sample (bytes per second), null unless it gives both. */
export function netRates(item: Sampled): Rates | null {
  const rx = item.latest?.net_rx_rate ?? null;
  const tx = item.latest?.net_tx_rate ?? null;
  return rx === null || tx === null ? null : { rx, tx };
}

/** The hub's cost in USD (`cost_micro_usd` in another unit: presentation only). */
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

/** Device → VM → session (module comment): a session below the listed VM its row names. */
export function buildTree(overview: Entities): Tree {
  const vmIds = new Set(overview.vms.map((item) => item.vm_id));
  const placed = new Map<string, MonitoredSession[]>();
  const loose: MonitoredSession[] = [];
  for (const item of overview.sessions) {
    const target = item.vm_id;
    if (target === null || !vmIds.has(target)) loose.push(item);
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
