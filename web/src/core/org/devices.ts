// Devices of an org (06-web.md section 7.3; 03-api.md sections 4.5, 4.6.2; 04-crypto.md sections 5.8-5.10, 6.2;
// ADR-007, ADR-023, ADR-026).
//
// The list is the verified log's: every active device member of the org (newest first) with its kind (platform
// devices carry the `platform_seq` of their certification), its assigned workgroups and – for platform devices – whether
// the verified platform log still certifies it. The hub's device list (`GET /v1/orgs/{org}/devices`) only adds what the
// hub may know in plaintext: presence, last seen, agent version, capacity (`capacity_low`, 03-api.md section
// 4.6.2) and the hardware name the device's runner proposed (`name_hint`, `name-hint.ts`); a device the hub lists but
// the log does not know is not shown. The hub's list is read page by page
// (`pages.ts`); while older pages are not read the rows end with the last device they name (`listedRows`). Labels come from the newest verified
// `device.profile` event of each device (org scope, `ref` = device, written by an admin).
//
// Changes (admin only: `device_assign`, `device_unassign` and `remove` are admin entries of the log, 04-crypto.md
// section 4.7; in a private org the single member is the admin):
// - assign a device to a workgroup: one batch `device_assign` (platform devices with `platform_seq`, only with platform
//   access, ADR-026) + the wraps of the current `WK` and `OK` the user holds for the device (built by `buildBatch`,
//   ADR-007; the transition rule of ADR-058 withholds a `WK` the user reads only as admin, catch-up delivers it), then the
//   wrap of the user's own `CK` (`wrapCredentialKey`, best effort like the first-task flow);
// - platform candidates (`GET /v1/workgroups/{wg}/device-candidates`) are offered only when the verified platform log
//   certifies them with the listed keys (compiled root key);
// - assign a device to the whole organization (ADR-075 section 5): one batch `device_assign_org` (platform devices
//   with `platform_seq`) + the wraps of the current `OK` and of every current `WK` the admin holds (`buildBatch` wraps
//   every held key of a scope the device newly reads), then the wrap of the admin's own `CK`; the other keys reach
//   the device by catch-up from their holders;
// - unassign (`device_unassign`), remove from the organization (`device_unassign_org`) and unpair (`remove` of the
//   device): `submitBatch` adds the rotation of R with the new keys for every remaining recipient (04-crypto.md
//   section 5.10);
// - rename: a new `device.profile` event sealed with the current `OK`.
import { uuid7 } from '../encoding/ids';
import { bodyJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { newHeader, sealEvent } from '../crypto/event';
import type { LogFields } from '../log/entries';
import type { PlatformState } from '../log/platform';
import { DEVICE, ORG, type OrgState, pairKey } from '../log/state';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { memoize } from '../store/selectors';
import type { ScopeEvents } from '../store/slices/events';
import type { StoreState } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { certified, wrapCredentialKey } from '../tasks/send';
import {
  actorOf,
  keyRing,
  type Planner,
  refuse,
  submitBatch,
  type Submitted,
  type SubmitProgress,
  verifiedPlatform,
} from './batch';
import { type Capacity, type CapacityReason, capacityReasons, count, isCapacity, isCapacityReasons } from './capacity';
import { workgroupOrder } from './members';
import { withNameHint } from './name-hint';
import { LIMIT, LIMIT_MAX, type ListPage, readHubPage } from './pages';

export const DEVICE_PROFILE = 'device.profile';
/** Device labels are 1–100 characters after trimming (`contracts/events/objects.json`, `body_device_profile`). */
export const LABEL_MAX = 100;
/** The enrollment command shown with a new org device invitation (06-web.md section 7.3). */
export const enrollCommand = (origin: string, code: string): string =>
  `agent-runner enroll --hub ${origin} --code ${code}`;

/** The trimmed label, or null if it is empty, longer than `LABEL_MAX` code points or not a single line. */
export function deviceLabel(input: string): string | null {
  const label = input.trim();
  const length = [...label].length;
  return length >= 1 && length <= LABEL_MAX && !/[\r\n]/.test(label) ? label : null;
}

// --- the hub's view ---

export { type Capacity, isCapacity } from './capacity';

/** The optional details of a capacity report that are present and well-formed, in display order. */
export const DETAIL_FIELDS = [
  'cpus',
  'memory_total_mib',
  'disk_free_mib',
  'vms_running',
  'sessions_active',
  'sessions_per_vm',
  'vms_max',
  // the stock of dedicated Macs of the device (ADR-325 section 9), only when it has one
  'macs_total',
  'macs_free',
  'macs_assigned',
  'macs_erasing',
] as const;
export type DetailField = (typeof DETAIL_FIELDS)[number];

/** `[field, value]` of every reported detail (malformed values are left out); the cores only while there is no CPU bar
 *  (`cpuUse`), which names them (one presentation per piece of information, 06-web.md section 12.3b). */
export function capacityDetails(capacity: Capacity): [DetailField, number][] {
  const record = capacity as unknown as Record<string, unknown>;
  const shown = cpuUse(capacity) === null ? DETAIL_FIELDS : DETAIL_FIELDS.filter((field) => field !== 'cpus');
  return shown.flatMap((field): [DetailField, number][] => (count(record[field]) ? [[field, record[field]]] : []));
}

/** A live VM of a workgroup on a device with its occupying sessions (`GET /v1/orgs/{org}/devices`, `vms`). */
export interface DeviceVm {
  readonly vm_id: string;
  readonly wg_id: string;
  readonly state: string;
  readonly sessions: number;
}

const isDeviceVm = (value: unknown): value is DeviceVm =>
  isRecord(value) &&
  typeof value.vm_id === 'string' &&
  typeof value.wg_id === 'string' &&
  typeof value.state === 'string' &&
  count(value.sessions);

/** The session limit per VM a device reports (null: none reported or no limit). */
export function sessionsPerVm(capacity: Capacity | null): number | null {
  const limit = capacity?.sessions_per_vm;
  return count(limit) && limit > 0 ? limit : null;
}

/** One row of `GET /v1/orgs/{org}/devices`. */
export interface HubDevice {
  readonly device_id: string;
  readonly kind: 'org' | 'platform';
  readonly state: string;
  readonly online: boolean;
  readonly last_seen_at: string | null;
  readonly agent_version: string;
  readonly capacity: Capacity;
  readonly capacity_low: boolean;
  /** What the hub found short (CAPACITY-STATE; absent from an older hub): read it with `capacityReasons`. */
  readonly capacity_reasons?: readonly string[];
  readonly assigned_wgs: readonly string[];
  /** Assigned to the whole organization (display data, ADR-075 section 5). */
  readonly assigned_org?: boolean;
  /** Live VMs of the workgroups the user may read, with their sessions. */
  readonly vms?: readonly DeviceVm[];
  /** The hardware name the device's runner proposed (`name-hint.ts`), absent while none is known. */
  readonly name_hint?: string;
  /** Platform devices (ADR-471, E-50): whom the device serves and how much runs on it (counts only). */
  readonly serves?: DeviceServes;
}

/** `serves` of a platform device: organizations served, joined this one by itself, sessions and VMs on it. */
export interface DeviceServes {
  readonly orgs: number;
  readonly joined_by_itself: boolean;
  readonly sessions: number;
  readonly vms: number;
}

const isDeviceServes = (value: unknown): value is DeviceServes =>
  isRecord(value) &&
  count(value.orgs) &&
  typeof value.joined_by_itself === 'boolean' &&
  count(value.sessions) &&
  count(value.vms);

/** The row with its proposal checked: a malformed `name_hint` is dropped, never the row. */
function hubDevice(row: HubDevice): HubDevice {
  const { name_hint: hint, ...rest } = row as HubDevice & { readonly name_hint?: unknown };
  return { ...rest, ...withNameHint(hint) };
}

const isHubDevice = (value: unknown): value is HubDevice =>
  isRecord(value) &&
  typeof value.device_id === 'string' &&
  (value.kind === 'org' || value.kind === 'platform') &&
  typeof value.state === 'string' &&
  typeof value.online === 'boolean' &&
  (value.last_seen_at === null || typeof value.last_seen_at === 'string') &&
  typeof value.agent_version === 'string' &&
  isCapacity(value.capacity) &&
  typeof value.capacity_low === 'boolean' &&
  isCapacityReasons(value.capacity_reasons) &&
  Array.isArray(value.assigned_wgs) &&
  value.assigned_wgs.every((wg) => typeof wg === 'string') &&
  (value.assigned_org === undefined || typeof value.assigned_org === 'boolean') &&
  (value.vms === undefined || (Array.isArray(value.vms) && value.vms.every(isDeviceVm))) &&
  (value.serves === undefined || isDeviceServes(value.serves));

/**
 * One page of `GET /v1/orgs/{org}/devices` below `before` (null: the newest enrolments; `pages.ts`), pages of
 * `LIMIT_MAX` (`unavailable` for a malformed answer).
 */
export async function loadOrgDevices(
  context: Pick<TasksContext, 'client'>,
  org: string,
  before: string | null = null,
): Promise<ListPage<HubDevice>> {
  const path = `/v1/orgs/${encodeURIComponent(org)}/devices`;
  const page = await readHubPage(context.client, path, 'devices', before, LIMIT_MAX);
  if (!page.items.every(isHubDevice)) throw new HubError('unavailable', 200);
  return { rows: page.items.map(hubDevice), nextBefore: page.nextBefore, truncated: page.truncated };
}

/** Memory the host really uses and the memory above its reserve, in whole GiB, and the used share (0 for a device
 * without memory). No count of VM slots (ADR-364): the real host is the only limit. */
export function capacityUse(capacity: Capacity): { readonly used: number; readonly total: number; share: number } {
  const budget = capacity.vm_memory_budget_mib;
  const used = Math.min(budget, Math.max(0, capacity.vm_memory_used_mib));
  return { used: Math.round(used / 1024), total: Math.round(budget / 1024), share: budget === 0 ? 0 : used / budget };
}

/** The CPU load of a device as its runner reports it (contracts/changes/DEVICE-CPU.md). */
export interface CpuLoad {
  /** The 1-minute load per core and the admission's bound for it, in whole percent. */
  readonly loadPct: number;
  readonly boundPct: number;
  /** The load is over the bound: the device admits no VM now (the runner's and the hub's rule). */
  readonly short: boolean;
}

/** The reported load and bound, over the bound exactly when `cpu_load_pct > cpu_load_max_pct` (the hub's
 *  `Capacity.cpu_short`, which needs no cores); null while the runner does not report both. */
export function cpuLoad(capacity: Capacity): CpuLoad | null {
  const { cpu_load_pct: loadPct, cpu_load_max_pct: boundPct } = capacity;
  if (!count(loadPct) || !count(boundPct)) return null;
  return { loadPct, boundPct, short: loadPct > boundPct };
}

/** The CPU load in cores, as the CPU bar shows it. */
export interface CpuUse extends CpuLoad {
  /** The 1-minute load and the admission's bound for it, in cores. */
  readonly load: number;
  readonly bound: number;
  readonly cores: number;
  /** The busy share of the cores (at most 1). */
  readonly share: number;
  /** The decimals both figures are shown with (`cpuDigits`). */
  readonly digits: number;
}

/** The decimals of the load and the bound in cores: none from a load of 10 cores on, else one, and more (at most two)
 *  while two different figures would print alike – "load 34 of 36 cores · limit 34" in red would not say why. */
export function cpuDigits(load: number, bound: number): number {
  let digits = load >= 10 ? 0 : 1;
  const shown = (value: number) => Math.round(value * 10 ** digits);
  while (digits < 2 && load !== bound && shown(load) === shown(bound)) digits += 1;
  return digits;
}

/** The device's CPU load and the admission's bound in cores (`cpuLoad` with the reported cores); null without them. */
export function cpuUse(capacity: Capacity): CpuUse | null {
  const found = cpuLoad(capacity);
  const cores = capacity.cpus;
  if (found === null || !count(cores) || cores === 0) return null;
  const load = (found.loadPct * cores) / 100;
  const bound = (found.boundPct * cores) / 100;
  return { ...found, load, bound, cores, share: Math.min(found.loadPct / 100, 1), digits: cpuDigits(load, bound) };
}

/** The share of the RAM above the reserve under which a memory figure is short (the hub's `LOW_DIVISOR`), for the
 *  threshold the (i) of the warning names; whether a figure is short the hub says (`capacity_reasons`). */
export const LOW_DIVISOR = 10;

/** The memory figures of the device card beside the measured use (CAPACITY-STATE), in MiB, each null while the runner
 *  does not report it: the RAM really free, the one free figure of a runner before CAPACITY-STATE (the room less its
 *  queue, `roomFree`, only without `measuredFree`), the memory promised to the VMs and how much may be promised with the
 *  RAM free for a new VM after the promise, and the VMs waiting in the device's queue. */
export interface MemoryFigures {
  readonly measuredFree: number | null;
  readonly roomFree: number | null;
  readonly promised: { readonly used: number; readonly max: number; readonly free: number } | null;
  readonly queued: { readonly vms: number; readonly memory: number } | null;
}

const reported = (value: unknown): number | null => (count(value) ? value : null);

export function memoryFigures(capacity: Capacity): MemoryFigures {
  const used = reported(capacity.memory_promised_mib);
  const max = reported(capacity.memory_promise_max_mib);
  const free = reported(capacity.memory_free_mib);
  const vms = reported(capacity.vms_queued);
  const memory = reported(capacity.memory_queued_mib);
  const measuredFree = reported(capacity.memory_measured_free_mib);
  return {
    measuredFree,
    roomFree: measuredFree === null ? free : null,
    promised: used === null || max === null || free === null ? null : { used, max, free },
    queued: vms === null || memory === null ? null : { vms, memory },
  };
}

// --- rows ---

/** One row of the device list. */
export interface DeviceRow {
  readonly id: string;
  /** From the newest verified `device.profile`, null if none was read. */
  readonly label: string | null;
  readonly kind: 'org' | 'platform';
  readonly platformSeq: number | null;
  /** A platform device whose certification (the one its keys come from) has ended. */
  readonly decertified: boolean;
  /** Assigned workgroups from the verified log (explicitly or through the organization), in the order of
   *  `workgroupOrder`. */
  readonly workgroups: readonly string[];
  /** Assigned to the whole organization by the verified log (ADR-075 section 5). */
  readonly org: boolean;
  /** A platform device that joined the organization by itself (verified log, ADR-471): ending only its assignment
   *  would not keep it out (it joins again), so the list offers it "Unpair" alone. */
  readonly selfJoined: boolean;
  /** The explicit per-workgroup assignments (they remain after the organization assignment ends). */
  readonly explicit: readonly string[];
  /** What the hub reports (null while its list does not name the device). */
  readonly hub: HubDevice | null;
}

/**
 * The rows a device list shows while the hub's list is read only in part (`more`: older pages exist): the devices the
 * loaded pages name. Both orders are newest first, so the rows end where the loaded pages end and "Load more" (at the
 * window's end) reads the presence of the next ones. Once the hub's list is complete every row of the log is shown –
 * a device the hub does not name with presence unknown.
 */
export function listedRows(rows: readonly DeviceRow[], more: boolean): readonly DeviceRow[] {
  return more ? rows.filter((row) => row.hub !== null) : rows;
}

/** Active devices of the org, newest member first (then by ID), with the hub's presence and capacity. */
export function deviceRows(
  state: OrgState,
  platform: PlatformState | null,
  hub: readonly HubDevice[],
  labels: ReadonlyMap<string, string>,
): DeviceRow[] {
  // display only: without a verified platform log no device is shown as decertified
  const excluded = new Set(platform === null ? [] : platform.excluded(state));
  const byId = new Map(hub.map((row) => [row.device_id, row]));
  const order = workgroupOrder(state);
  return [...state.principals.values()]
    .filter((p) => p.kind === DEVICE && p.removedSeq === null)
    .sort((a, b) => b.joinedSeq - a.joinedSeq || Number(a.id > b.id) - Number(a.id < b.id))
    .map((p) => ({
      id: p.id,
      label: labels.get(p.id) ?? null,
      kind: p.platformSeq === null ? 'org' : 'platform',
      platformSeq: p.platformSeq,
      decertified: excluded.has(p.id),
      workgroups: order.filter((wg) => state.assigned(p.id, wg)),
      org: state.orgAssigned(p.id),
      selfJoined: p.selfJoined === true,
      explicit: order.filter((wg) => state.assignments.has(pairKey(p.id, wg))),
      hub: byId.get(p.id) ?? null,
    }));
}

const labelsOf = memoize((scope: ScopeEvents): ReadonlyMap<string, string> => {
  const labels = new Map<string, string>();
  const verified = [...scope.entries.values()]
    .filter((entry) => entry.status === 'verified' && entry.header!.kind === DEVICE_PROFILE)
    .sort((a, b) => a.scopeSeq - b.scopeSeq);
  for (const entry of verified) {
    const label = isRecord(entry.body) && typeof entry.body.label === 'string' ? entry.body.label : null;
    if (label !== null) labels.set(entry.header!.ref as string, label);
  }
  return labels;
});

const NO_LABELS: ReadonlyMap<string, string> = new Map();

/** Device ID → label from the verified `device.profile` events of the org scope. */
export const selectDeviceLabels =
  (org: string) =>
  (state: StoreState): ReadonlyMap<string, string> => {
    const scope = state.events[org];
    return scope === undefined ? NO_LABELS : labelsOf(scope);
  };

// --- rights ---

/** Device management (add, assign, unassign, unpair, rename) is rendered only for admins (06-web.md section 1.2). */
export function canManageDevices(state: OrgState, me: string): boolean {
  return state.isAdmin(me);
}

/** ADR-026: a private org has platform access; any other org once the verified platform log grants it. */
export function hasPlatformAccess(state: OrgState, platform: PlatformState | null): boolean {
  return state.private || (platform?.platformAccess(state.org, false) ?? false);
}

/**
 * Workgroups a device can be assigned to: every workgroup that is not archived, in the order of `workgroupOrder`. The
 * batch wraps the keys the user holds for the device; the other key holders deliver the rest by catch-up (ADR-058).
 */
export function assignableWorkgroups(state: OrgState): string[] {
  return workgroupOrder(state).filter((wg) => state.writable(wg));
}

/** The whole organization is a choice when the user holds the current `OK` (the batch wraps it for the device). */
export function canAssignToOrg(state: OrgState, held: ReturnType<typeof keyRing>): boolean {
  return held(ORG, state.org, state.epoch(ORG, state.org)) !== null;
}

// --- platform candidates ---

/** A platform candidate of `GET /v1/workgroups/{wg}/device-candidates`, and whether the platform log certifies it. */
export interface CandidateRow {
  readonly device_id: string;
  readonly platform_seq: number;
  readonly pub: { readonly kem: string; readonly sig: string };
  readonly online: boolean;
  readonly capacity: Capacity | null;
  readonly capacity_low: boolean;
  /** What the hub found short (`capacityReasons`; null from an older hub). */
  readonly capacity_reasons: readonly CapacityReason[] | null;
  readonly verified: boolean;
}

/** A candidate as the hub offers it: its reasons not read yet (`capacityReasons`). */
type Offered = Omit<CandidateRow, 'verified' | 'capacity_reasons'> & { readonly capacity_reasons?: unknown };

const isCandidate = (value: unknown): value is Offered =>
  isRecord(value) &&
  typeof value.device_id === 'string' &&
  Number.isSafeInteger(value.platform_seq) &&
  isRecord(value.pub) &&
  typeof value.pub.kem === 'string' &&
  typeof value.pub.sig === 'string';

const UNVERIFIABLE: Omit<CandidateRow, 'device_id'> = {
  platform_seq: -1,
  pub: { kem: '', sig: '' },
  online: false,
  capacity: null,
  capacity_low: false,
  capacity_reasons: null,
  verified: false,
};

function candidateRow(item: Offered, platform: PlatformState | null): CandidateRow {
  return {
    device_id: item.device_id,
    platform_seq: item.platform_seq,
    pub: { kem: item.pub.kem, sig: item.pub.sig },
    online: item.online === true,
    capacity: isCapacity(item.capacity) ? item.capacity : null,
    capacity_low: item.capacity_low === true,
    capacity_reasons: capacityReasons(item.capacity_reasons),
    verified: platform !== null && certified(platform, item),
  };
}

/**
 * One page of the platform candidates of a workgroup below `before` (null: the first page; `pages.ts`) in the hub's
 * order (a page: newest enrolment first; an old hub's whole list: online, most free capacity first), each checked
 * against the verified platform log (`verified` false: not certified, decertified, or other keys than certified).
 * Refreshes the platform log once if a candidate is not verified (a certification newer than the stored log).
 */
export async function loadCandidates(
  context: TasksContext,
  org: string,
  wg: string,
  before: string | null = null,
): Promise<ListPage<CandidateRow>> {
  const path = `/v1/workgroups/${encodeURIComponent(wg)}/device-candidates`;
  const page = await readHubPage(context.client, path, 'candidates', before, LIMIT);
  const offered = page.items;
  // a malformed candidate is listed as an unverifiable row, never dropped (06-web.md section 1.1)
  const check = (platform: PlatformState | null) =>
    offered.map((value, index): CandidateRow => {
      if (!isCandidate(value)) {
        const id = isRecord(value) && typeof value.device_id === 'string' ? value.device_id : `#${index + 1}`;
        return { ...UNVERIFIABLE, device_id: id };
      }
      return candidateRow(value, platform);
    });
  let rows = check(verifiedPlatform(context.store));
  if (rows.some((row) => !row.verified)) {
    await context.refreshLog(org);
    rows = check(verifiedPlatform(context.store));
  }
  return { rows, nextBefore: page.nextBefore, truncated: page.truncated };
}

// --- planners ---

function requireAdmin(state: OrgState, me: string): void {
  if (!state.isAdmin(me)) refuse('forbidden');
}

/** `device_assign` of `device` to `wg` (`platformSeq` for a platform device); null once it is assigned. */
export function assignPlan(device: string, wg: string, platformSeq: number | null): Planner {
  return (log, me) => {
    const state = log.state;
    requireAdmin(state, me);
    if (!state.writable(wg)) refuse('forbidden');
    if (state.assigned(device, wg)) return null;
    const found = state.member(device);
    if (platformSeq === null) {
      if (found?.kind !== DEVICE || found.platformSeq !== null) refuse('not_found');
      return { entries: [{ type: 'device_assign', device, wg }] };
    }
    if (found !== null && found.platformSeq !== platformSeq) refuse('log_rights');
    return { entries: [{ type: 'device_assign', device, wg, platform_seq: platformSeq }] };
  };
}

/** `device_unassign` (+ R: the workgroup, and the org once the device has no workgroup left); null once done. */
export function unassignPlan(device: string, wg: string): Planner {
  return (log, me) => {
    const state = log.state;
    requireAdmin(state, me);
    if (!state.assigned(device, wg)) return null;
    return { entries: [{ type: 'device_unassign', device, wg }] };
  };
}

/** `device_assign_org` of `device` (`platformSeq` for a platform device); null once it is assigned to the org. */
export function assignOrgPlan(device: string, platformSeq: number | null): Planner {
  return (log, me) => {
    const state = log.state;
    requireAdmin(state, me);
    if (state.orgAssigned(device)) return null;
    const found = state.member(device);
    if (platformSeq === null) {
      if (found?.kind !== DEVICE || found.platformSeq !== null) refuse('not_found');
      return { entries: [{ type: 'device_assign_org', device }] };
    }
    if (found !== null && found.platformSeq !== platformSeq) refuse('log_rights');
    return { entries: [{ type: 'device_assign_org', device, platform_seq: platformSeq }] };
  };
}

/** `device_unassign_org` (+ R: every workgroup without an explicit assignment, and the org once nothing is left);
 *  null once done. */
export function unassignOrgPlan(device: string): Planner {
  return (log, me) => {
    const state = log.state;
    requireAdmin(state, me);
    if (!state.orgAssigned(device)) return null;
    return { entries: [{ type: 'device_unassign_org', device }] };
  };
}

/** Unpair: `remove` of the device (+ R: every workgroup it was assigned to and the org); null once it is gone. */
export function unpairPlan(device: string): Planner {
  return (log, me) => {
    const state = log.state;
    requireAdmin(state, me);
    const found = state.member(device);
    if (found === null) return null;
    if (found.kind !== DEVICE) refuse('forbidden');
    return { entries: [{ type: 'remove', subject: device } satisfies LogFields] };
  };
}

/** What `assignDevice` assigns: an org device of the log, or a verified platform candidate. */
export type AssignTarget =
  | { readonly kind: 'org'; readonly device: string }
  | { readonly kind: 'platform'; readonly device: string; readonly platformSeq: number };

/** The scope value of "the whole organization" next to workgroup IDs (never a UUID). */
export const WHOLE_ORG = 'org';

/**
 * Assigns a device to a workgroup (the batch with `WK` and `OK` for the device) – or with `wg` = `WHOLE_ORG` to the
 * whole organization (the batch with `OK` and every `WK` the user holds) – then wraps the user's own `CK` for it.
 * Platform devices need platform access (`platform_access_denied`, ADR-026) and a valid certification in the verified
 * platform log with the device's keys.
 */
export async function assignDevice(
  context: TasksContext,
  org: string,
  wg: string,
  target: AssignTarget,
  progress?: (step: SubmitProgress) => void,
): Promise<Submitted> {
  const actor = actorOf(context.store, org);
  const platform = verifiedPlatform(context.store);
  let kem: string;
  let platformSeq: number | null = null;
  if (target.kind === 'platform') {
    if (!hasPlatformAccess(actor.log.state, platform)) refuse('platform_access_denied');
    const cert = platform?.certification(target.platformSeq) ?? null;
    if (cert === null || cert.device !== target.device || !platform!.valid(target.platformSeq)) refuse('log_rights');
    kem = cert.kem;
    platformSeq = target.platformSeq;
  } else {
    kem = actor.log.state.member(target.device)?.kem ?? refuse('not_found');
  }
  const plan =
    wg === WHOLE_ORG ? assignOrgPlan(target.device, platformSeq) : assignPlan(target.device, wg, platformSeq);
  const submitted = await submitBatch(context, org, plan, progress);
  if (submitted.built !== null) {
    await wrapCredentialKey(context, { userId: actor.userId, identity: actor.identity }, { id: target.device, kem });
  }
  return submitted;
}

/** Renames a device: a new `device.profile` event (org scope, `ref` = device), read into the store at once. */
export async function renameDevice(context: TasksContext, org: string, device: string, input: string): Promise<void> {
  const label = deviceLabel(input) ?? refuse('params_invalid');
  const actor = actorOf(context.store, org);
  const state = actor.log.state;
  requireAdmin(state, actor.userId);
  if (state.member(device)?.kind !== DEVICE) refuse('not_found');
  const epoch = state.epoch(ORG, org);
  const orgKey = keyRing(context.store, org)(ORG, org, epoch) ?? refuse('epoch_stale');
  const now = context.now();
  const header = newHeader({
    id: uuid7(now),
    org,
    scope: ORG,
    scope_id: org,
    epoch,
    author: actor.userId,
    kind: DEVICE_PROFILE,
    ts: formatTime(now),
    lh: actor.log.head.seq,
    ref: device,
  });
  const event = await sealEvent(orgKey, header, bodyJson({ label }), actor.identity.sig.privateKey);
  const answer = await context.client.request('POST', '/v1/events', { body: { events: [{ event }] } });
  const result = isRecord(answer) && Array.isArray(answer.results) ? answer.results[0] : null;
  if (!isRecord(result) || result.scope_id !== org || !Number.isSafeInteger(result.scope_seq)) {
    throw new HubError('unavailable', 200);
  }
  await context.ingest(org, org, [{ scope_seq: result.scope_seq as number, received_at: null, event }]);
}
