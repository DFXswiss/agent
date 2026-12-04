// The platform overview of every device and VM for platform admins (06-web.md section 7.6; 03-api.md section 4.11;
// 08-monitoring.md section 6.2).
//
// A platform admin holds the platform role `operator` or `inviter` in the verified platform log (never the hub's word;
// the switch `open_platform_invites` grants nothing here). `GET /v1/platform/fleet` answers every device of the
// platform (platform and org devices of every org) with presence, version, capacity and the newest sample, every
// workgroup, pool and work VM with kind, state, `broken`, size, org, workgroup, sessions and the newest sample, and the
// orgs they name (`private`, the founder of a private org). The hub sends no name: names of orgs, workgroups, members
// and device labels are end-to-end encrypted, and the client shows one only where the admin decrypts it itself
// (`fleetNames`); anything else is its ID with "private" or "team".
//
// The VMs of a device are shown in groups (`groupOf`): agent VMs, the pool (reserve), work VMs, CI VMs (reserved for
// 16-ci-runners.md, no runner reports them yet), stopped VMs and the VMs set aside after a failed restart (`broken`).
import type { PlatformState } from '../log/platform';
import { isSample, type MetricSample } from '../monitoring/overview';
import { HubError, type SignedClient } from '../net/signedFetch';
import { type Capacity, type CapacityReason, capacityReasons, isCapacity } from '../org/capacity';
import { withNameHint } from '../org/name-hint';
import { isRecord } from '../registry';

type Client = Pick<SignedClient, 'request'>;

/** The platform roles that make a platform admin. */
export const ADMIN_ROLES = ['operator', 'inviter'] as const;

/** The user is a platform admin as the verified platform log says (false while it is not verified). */
export function isPlatformAdmin(platform: PlatformState | null, userId: string | null): boolean {
  return platform !== null && userId !== null && ADMIN_ROLES.some((role) => platform.hasRole(userId, role));
}

export interface FleetDevice {
  readonly device_id: string;
  readonly kind: 'platform' | 'org';
  readonly state: string;
  readonly owner_org: string | null;
  readonly org_ids: readonly string[];
  /** The hub listed only the first orgs the device serves. */
  readonly org_ids_truncated?: boolean;
  readonly online: boolean;
  readonly last_seen_at: string | null;
  readonly agent_version: string;
  readonly capacity: Capacity;
  readonly capacity_low: boolean;
  /** What the hub found short (`capacityReasons`, CAPACITY-STATE; null from an older hub). */
  readonly capacity_reasons: readonly CapacityReason[] | null;
  readonly name_hint?: string;
  readonly latest: MetricSample | null;
  /** The sample before `latest` from an earlier read (`carryFleet`), for the network rate. */
  readonly previous: MetricSample | null;
  readonly stale: boolean;
}

export type VmKind = 'agent' | 'pool' | 'work' | 'ci';

export interface VmSize {
  readonly cpus: number | null;
  readonly memory_bytes: number | null;
  readonly disk_bytes: number | null;
}

export interface FleetVm {
  readonly vm_id: string;
  readonly device_id: string;
  readonly kind: VmKind;
  readonly state: string;
  readonly broken: boolean;
  readonly size: VmSize;
  readonly org_id: string | null;
  readonly wg_id: string | null;
  readonly sessions: number | null;
  readonly session_id: string | null;
  readonly latest: MetricSample | null;
  readonly previous: MetricSample | null;
  readonly stale: boolean;
}

export interface FleetOrg {
  readonly org_id: string;
  readonly private: boolean;
  readonly owner_id: string | null;
}

export interface Fleet {
  readonly devices: readonly FleetDevice[];
  readonly vms: readonly FleetVm[];
  readonly orgs: readonly FleetOrg[];
  readonly devices_truncated?: boolean;
  readonly vms_truncated?: boolean;
  /** The hub cut the orgs it describes: an org it did not describe is shown as a team (its ID). */
  readonly orgs_truncated?: boolean;
}

const isText = (value: unknown): value is string => typeof value === 'string';
const isTextOrNull = (value: unknown): value is string | null => value === null || isText(value);
const isCountOrNull = (value: unknown): value is number | null =>
  value === null || (Number.isSafeInteger(value) && (value as number) >= 0);
const KINDS: readonly string[] = ['agent', 'pool', 'work', 'ci'];
const latestOf = (value: unknown): MetricSample | null | undefined =>
  value === null ? null : isSample(value) ? value : undefined;

function device(item: unknown): FleetDevice | null {
  if (!isRecord(item) || !isText(item.device_id) || (item.kind !== 'platform' && item.kind !== 'org')) return null;
  if (!isText(item.state) || !isTextOrNull(item.owner_org) || !Array.isArray(item.org_ids)) return null;
  if (!item.org_ids.every(isText) || typeof item.online !== 'boolean' || !isTextOrNull(item.last_seen_at)) return null;
  if (!isText(item.agent_version) || !isCapacity(item.capacity) || typeof item.capacity_low !== 'boolean') return null;
  const latest = latestOf(item.latest);
  if (latest === undefined) return null;
  return {
    device_id: item.device_id,
    kind: item.kind,
    state: item.state,
    owner_org: item.owner_org,
    org_ids: item.org_ids,
    ...(item.org_ids_truncated === true && { org_ids_truncated: true }),
    online: item.online,
    last_seen_at: item.last_seen_at,
    agent_version: item.agent_version,
    capacity: item.capacity,
    capacity_low: item.capacity_low,
    capacity_reasons: capacityReasons(item.capacity_reasons),
    ...withNameHint(item.name_hint),
    latest,
    previous: null,
    stale: item.stale === true || latest === null,
  };
}

function size(value: unknown): VmSize | null {
  if (!isRecord(value) || !isCountOrNull(value.cpus)) return null;
  if (!isCountOrNull(value.memory_bytes) || !isCountOrNull(value.disk_bytes)) return null;
  return { cpus: value.cpus, memory_bytes: value.memory_bytes, disk_bytes: value.disk_bytes };
}

function vm(item: unknown): FleetVm | null {
  if (!isRecord(item) || !isText(item.vm_id) || !isText(item.device_id) || !KINDS.includes(item.kind as string)) {
    return null;
  }
  if (!isText(item.state) || typeof item.broken !== 'boolean' || !isTextOrNull(item.org_id)) return null;
  if (!isTextOrNull(item.wg_id) || !isCountOrNull(item.sessions) || !isTextOrNull(item.session_id)) return null;
  const found = size(item.size);
  const latest = latestOf(item.latest);
  if (found === null || latest === undefined) return null;
  return {
    vm_id: item.vm_id,
    device_id: item.device_id,
    kind: item.kind as VmKind,
    state: item.state,
    broken: item.broken,
    size: found,
    org_id: item.org_id,
    wg_id: item.wg_id,
    sessions: item.sessions,
    session_id: item.session_id,
    latest,
    previous: null,
    stale: item.stale === true || latest === null,
  };
}

function org(item: unknown): FleetOrg | null {
  if (!isRecord(item) || !isText(item.org_id) || typeof item.private !== 'boolean') return null;
  return isTextOrNull(item.owner_id) ? { org_id: item.org_id, private: item.private, owner_id: item.owner_id } : null;
}

function items<T>(value: unknown, parse: (item: unknown) => T | null): T[] {
  if (!Array.isArray(value)) throw new HubError('unavailable', 200);
  return value.map(parse).filter((item): item is T => item !== null);
}

/** The body of `GET /v1/platform/fleet`; malformed items are left out, a malformed body is `unavailable`. */
export function parseFleet(body: unknown): Fleet {
  if (!isRecord(body)) throw new HubError('unavailable', 200);
  return {
    devices: items(body.devices, device),
    vms: items(body.vms, vm),
    orgs: items(body.orgs, org),
    ...(body.devices_truncated === true && { devices_truncated: true }),
    ...(body.vms_truncated === true && { vms_truncated: true }),
    ...(body.orgs_truncated === true && { orgs_truncated: true }),
  };
}

/** `GET /v1/platform/fleet` (`forbidden` for anyone but a platform admin). */
export async function readFleet(client: Client): Promise<Fleet> {
  return parseFleet(await client.request('GET', '/v1/platform/fleet'));
}

const tsOf = (sample: MetricSample): number => Date.parse(sample.ts);

function carry<T extends FleetDevice | FleetVm>(old: T | undefined, item: T): T {
  if (old === undefined || old.latest === null || item.latest === null) return item;
  const now = tsOf(item.latest);
  const before = tsOf(old.latest);
  if (now > before) return { ...item, previous: old.latest };
  return now === before ? { ...item, previous: old.previous } : item;
}

/**
 * A new read with the sample before each entity's newest one from the previous read (the screen reads the overview
 * every few seconds; two consecutive samples give the network rate, `netRates`).
 */
export function carryFleet(previous: Fleet | null, next: Fleet): Fleet {
  if (previous === null) return next;
  const devices = new Map(previous.devices.map((item) => [item.device_id, item]));
  const vms = new Map(previous.vms.map((item) => [item.vm_id, item]));
  return {
    ...next,
    devices: next.devices.map((item) => carry(devices.get(item.device_id), item)),
    vms: next.vms.map((item) => carry(vms.get(item.vm_id), item)),
  };
}

// --- groups ---

/** The groups of a device's VMs, in display order. */
export const GROUPS = ['agent', 'pool', 'work', 'ci', 'stopped', 'broken'] as const;
export type VmGroup = (typeof GROUPS)[number];

const STOPPED: ReadonlySet<string> = new Set(['stopping', 'stopped', 'deleting']);

/** A VM set aside after a failed restart is `broken`, a stopping or stopped one `stopped`, any other its kind. */
export function groupOf(item: FleetVm): VmGroup {
  if (item.broken) return 'broken';
  return STOPPED.has(item.state) ? 'stopped' : item.kind;
}

export interface VmGroupEntry {
  readonly group: VmGroup;
  readonly vms: readonly FleetVm[];
}

/** The VMs of one device in their groups (every group, empty ones too), each in the hub's order. */
export function groupsOf(fleet: Fleet, deviceId: string): VmGroupEntry[] {
  const mine = fleet.vms.filter((item) => item.device_id === deviceId);
  return GROUPS.map((group) => ({ group, vms: mine.filter((item) => groupOf(item) === group) }));
}

/** The number of VMs of a device per group. */
export function groupCounts(fleet: Fleet, deviceId: string): Record<VmGroup, number> {
  const counts = Object.fromEntries(GROUPS.map((group) => [group, 0])) as Record<VmGroup, number>;
  for (const item of fleet.vms) if (item.device_id === deviceId) counts[groupOf(item)] += 1;
  return counts;
}

// --- names ---

/** What the admin's own client knows: per org of the admin, the decrypted names (06-web.md section 7.6). */
export interface KnownNames {
  /** Org ID → the org's decrypted name. */
  readonly orgs: ReadonlyMap<string, string>;
  /** Workgroup ID → the workgroup's decrypted name. */
  readonly workgroups: ReadonlyMap<string, string>;
  /** User ID → the name the admin sees for that member in an org they share. */
  readonly members: ReadonlyMap<string, string>;
  /** Device ID → the decrypted label. */
  readonly devices: ReadonlyMap<string, string>;
}

/** How an org is named: by the admin's own name for it, as the private org of a known member, or by its ID. */
export type OrgName =
  | { readonly kind: 'named'; readonly name: string }
  | { readonly kind: 'private-of'; readonly member: string }
  | { readonly kind: 'private'; readonly id: string }
  | { readonly kind: 'team'; readonly id: string };

/** The name of an org for the admin (module comment); an org the hub did not describe counts as a team. */
export function orgName(fleet: Fleet, names: KnownNames, orgId: string): OrgName {
  const own = names.orgs.get(orgId);
  if (own !== undefined) return { kind: 'named', name: own };
  const found = fleet.orgs.find((item) => item.org_id === orgId);
  if (found?.private !== true) return { kind: 'team', id: orgId };
  const member = found.owner_id === null ? undefined : names.members.get(found.owner_id);
  return member === undefined ? { kind: 'private', id: orgId } : { kind: 'private-of', member };
}

/** Merges the names of several orgs of the admin (a later map wins only where an earlier one has no name). */
export function mergeNames(parts: readonly KnownNames[]): KnownNames {
  const merge = (pick: (part: KnownNames) => ReadonlyMap<string, string>) => {
    const out = new Map<string, string>();
    for (const part of parts) for (const [key, value] of pick(part)) if (!out.has(key)) out.set(key, value);
    return out;
  };
  return {
    orgs: merge((part) => part.orgs),
    workgroups: merge((part) => part.workgroups),
    members: merge((part) => part.members),
    devices: merge((part) => part.devices),
  };
}

export const NO_NAMES: KnownNames = { orgs: new Map(), workgroups: new Map(), members: new Map(), devices: new Map() };

// --- values ---

/** CPU in use as a share of the device's CPUs (`cpu_ratio` 1.0 = one core), null without both or above 100 %. */
export function cpuShare(item: FleetDevice): number | null {
  const ratio = item.latest?.cpu_ratio ?? null;
  const cpus = item.capacity.cpus ?? null;
  if (ratio === null || cpus === null || cpus <= 0 || ratio > cpus) return null;
  return ratio / cpus;
}
