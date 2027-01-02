// Devices of an org (06-web.md section 7.3; 03-api.md sections 4.5, 4.6.2; 04-crypto.md sections 5.8-5.10, 6.2;
// ADR-007, ADR-023, ADR-026).
//
// The list is the verified log's: every active device member of the org (newest first) with its kind (platform
// devices carry the `platform_seq` of their certification), its assigned workgroups and – for platform devices – whether
// the verified platform log still certifies it. The hub's device list (`GET /v1/orgs/{org}/devices`) only adds what the
// hub may know in plaintext: presence, last seen, agent version, capacity with the hub's figures of it (`capacity_low`
// and its reasons, the memory use, the load score; 03-api.md sections 4.5 and 4.6.2 – the client
// judges none of them itself) and the hardware name the device's runner proposed (`name_hint`, `name-hint.ts`); a device the hub lists but
// the log does not know is not shown. The hub's list is read page by page
// (`pages.ts`); while older pages are not read the rows end with the last device they name (`listedRows`). Labels come from the newest verified
// `device.profile` event of each device (org scope, `ref` = device, written by an admin).
//
// A device a platform operator retired (ADR-1006) carries the mark `retired` in the hub's row: it leaves the list, its
// counts and its choices (`deviceRows`), and the admins see each retired org device that is still a member as the
// removal they owe (`retiredOrgDevices`). Display only: the key recipients still come from the verified log.
//
// Changes (admin only: `device_assign`, `device_unassign` and `remove` are admin entries of the log, 04-crypto.md
// section 4.7; in a private org the single member is the admin):
// - assign a device to a workgroup: one batch `device_assign` (platform devices with `platform_seq`, only with platform
//   access, ADR-026) + the wraps of the current `WK` and `OK` the user holds for the device (built by `buildBatch`,
//   ADR-007; the transition rule of ADR-058 withholds a `WK` the user reads only as admin, catch-up delivers it), then the
//   wrap of the user's own `CK` (`wrapCredentialKey`, named to the person where it fails);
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
import {
  type Capacity,
  type CapacityFigures,
  capacityFigures,
  type CapacityReason,
  capacityReasons,
  count,
  isCapacity,
  isCapacityReasons,
  type MemoryUse,
} from './capacity';
import { workgroupOrder } from './members';
import { withHostName, withNameHint } from './name-hint';
import { type DeviceOperationsWaiting, isDeviceOperationsWaiting } from './operations-waiting';
import { LIMIT_MAX, type ListPage, pageTotal, PREVIEW, readHubPage } from './pages';
import { type DeviceRetirement, isDeviceRetirement } from './retirement';
import { type DeviceRunnerVersion, isDeviceRunnerVersion } from './runner-version';
import { type DeviceStartFailures, isDeviceStartFailures } from './start-failures';
import { type DeviceVmRefusal, isDeviceVmRefusal } from './vm-refusal';

export type { DeviceRunnerVersion } from './runner-version';
export type { DeviceStartFailures } from './start-failures';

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

export { type Capacity, type CapacityFigures, type DeviceLoad, isCapacity, type MemoryUse } from './capacity';

/** The optional details of a capacity report that are present and well-formed, in display order (the installed memory
 *  is none: it always stands beside the memory bar, `CapacityBars`, ADR-760). */
export const DETAIL_FIELDS = [
  'cpus',
  'disk_free_mib',
  'vms_running',
  'sessions_active',
  // the stock of dedicated Macs of the device (ADR-325 section 9), only when it has one
  'macs_total',
  'macs_free',
  'macs_assigned',
  'macs_erasing',
] as const;
export type DetailField = (typeof DETAIL_FIELDS)[number];

/** `[field, value]` of every reported detail (malformed values are left out), each only where no bar of the device
 *  card names it (one presentation per piece of information, 06-web.md section 12.3b, ADR-760): the free disk only
 *  while there is no disk bar (`diskBar`, the measured use of the same volume). The cores are always among them: the
 *  CPU bar of the card shows the use of the whole device in percent and names no cores (ADR-819). */
export function capacityDetails(hub: Pick<HubDevice, 'capacity'>, diskBar = false): [DetailField, number][] {
  const record = hub.capacity as unknown as Record<string, unknown>;
  const shown = DETAIL_FIELDS.filter((field) => !(field === 'disk_free_mib' && diskBar));
  return shown.flatMap((field): [DetailField, number][] => (count(record[field]) ? [[field, record[field]]] : []));
}

/** One row of `GET /v1/orgs/{org}/devices`: what the device reports and the hub's figures of it (`CapacityFigures`). */
export interface HubDevice extends CapacityFigures {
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
  // the row's `vms` is not read here: the VMs of a device are the drill-down of its card, from the monitoring overview
  // (ADR-760); the agent tool's `device list` still shows them
  /** The hardware name the device's runner proposed (`name-hint.ts`), absent while none is known. */
  readonly name_hint?: string;
  /** The host name of a platform device (ADR-3033, `name-hint.ts`), absent while none is known and for an org
   *  device. */
  readonly host_name?: string;
  /** Platform devices (ADR-471, E-50): whom the device serves and how much runs on it (counts only). */
  readonly serves?: DeviceServes;
  /** The retirement mark (ADR-1006 C6): null or absent (an older hub) for a device that is not retired. */
  readonly retired?: DeviceRetirement | null;
  /** KONZEPT E-89: the runner version the hub judged (absent from an older hub, and dropped when malformed). */
  readonly runner_version?: DeviceRunnerVersion;
  /** Rule E-78 point 6: the start failures the hub counted and whether they take the device out of the placement
   *  (absent from an older hub, and dropped when malformed). */
  readonly start_failures?: DeviceStartFailures;
  /** ADR-5880: the newest VM start the device refused (absent while there is none and from an older hub, and dropped
   *  when malformed). */
  readonly vm_refusal?: DeviceVmRefusal;
  /** The operations that wait for their start (absent from an older hub, and dropped when malformed). */
  readonly operations_waiting?: DeviceOperationsWaiting;
}

/** The runner version of a hub row when it is below the minimum (the card's badge), else null. */
export function runnerBelow(hub: HubDevice): DeviceRunnerVersion | null {
  const found = hub.runner_version;
  return found !== undefined && found.state === 'below_minimum_version' ? found : null;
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

/** The row with its proposal, its host name, its runner version, its start failures, its refused VM start and its waiting
 *  operations checked: a malformed one of them is dropped, never the row. */
function hubDevice(row: HubDevice): HubDevice {
  const {
    name_hint: hint,
    host_name: host,
    runner_version: version,
    start_failures: failures,
    vm_refusal: refusal,
    operations_waiting: waiting,
    ...rest
  } = row as HubDevice & {
    readonly name_hint?: unknown;
    readonly host_name?: unknown;
    readonly runner_version?: unknown;
    readonly start_failures?: unknown;
    readonly vm_refusal?: unknown;
    readonly operations_waiting?: unknown;
  };
  return {
    ...rest,
    ...withNameHint(hint),
    ...withHostName(host),
    ...(isDeviceRunnerVersion(version) && { runner_version: version }),
    ...(isDeviceStartFailures(failures) && { start_failures: failures }),
    ...(isDeviceVmRefusal(refusal) && { vm_refusal: refusal }),
    ...(isDeviceOperationsWaiting(waiting) && { operations_waiting: waiting }),
  };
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
  capacityFigures(value) !== null &&
  isCapacityReasons(value.capacity_reasons) &&
  Array.isArray(value.assigned_wgs) &&
  value.assigned_wgs.every((wg) => typeof wg === 'string') &&
  (value.assigned_org === undefined || typeof value.assigned_org === 'boolean') &&
  (value.serves === undefined || isDeviceServes(value.serves)) &&
  (value.retired === undefined || value.retired === null || isDeviceRetirement(value.retired));

/** Which devices of the hub's list a read asks for, and how many. */
export interface DeviceQuery {
  /** `none`: only the devices nobody retired; `only`: only the retired ones; absent: both (ADR-1006). */
  readonly retired?: 'none' | 'only';
  /** Only the organization's own devices, or only the platform's; absent: both. */
  readonly kind?: 'org' | 'platform';
  /** Only the device of this ID. */
  readonly device?: string;
  readonly limit?: number;
}

/**
 * One page of `GET /v1/orgs/{org}/devices` below `before` (null: the newest enrolments; `pages.ts`), pages of
 * `LIMIT_MAX` unless `query` asks for fewer (`unavailable` for a malformed answer). A row the query did not ask for,
 * from a hub that does not know its parameter, is left out.
 */
export async function loadOrgDevices(
  context: Pick<TasksContext, 'client'>,
  org: string,
  before: string | null = null,
  query: DeviceQuery = {},
): Promise<ListPage<HubDevice>> {
  const path = `/v1/orgs/${encodeURIComponent(org)}/devices`;
  const { retired, kind, device, limit = LIMIT_MAX } = query;
  const filters: Readonly<Record<string, string>> = {
    ...(retired !== undefined && { retired }),
    ...(kind !== undefined && { kind }),
    ...(device !== undefined && { device }),
  };
  const page = await readHubPage(context.client, path, 'devices', before, limit, filters);
  if (!page.items.every(isHubDevice)) throw new HubError('unavailable', 200);
  const asked = (row: HubDevice) =>
    (retired === undefined || ((row.retired ?? null) !== null) === (retired === 'only')) &&
    (kind === undefined || row.kind === kind) &&
    (device === undefined || row.device_id === device);
  return {
    rows: page.items.map(hubDevice).filter(asked),
    nextBefore: page.nextBefore,
    truncated: page.truncated,
    ...pageTotal(page.body),
  };
}

/** Pages of the hub's device list `retiredDeviceIds` reads at most: the hub's cap of the list (10 000) in pages of
 *  `LIMIT_MAX`. */
export const RETIRED_MAX_PAGES = 10_000 / LIMIT_MAX;

/**
 * The IDs of the org's devices whose hub row carries a retirement mark (ADR-1006 C6), read page by page until the list
 * ends or `RETIRED_MAX_PAGES` were read: the screens that build device choices or counts from the verified log (the
 * workgroups) leave them out. Display only: the key recipients still come from the log.
 */
export async function retiredDeviceIds(
  context: Pick<TasksContext, 'client'>,
  org: string,
): Promise<ReadonlySet<string>> {
  const found = new Set<string>();
  let before: string | null = null;
  for (let pages = 0; pages < RETIRED_MAX_PAGES; pages += 1) {
    const page = await loadOrgDevices(context, org, before);
    for (const row of page.rows) if ((row.retired ?? null) !== null) found.add(row.device_id);
    if (page.nextBefore === null) break;
    before = page.nextBefore;
  }
  return found;
}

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
 * loaded pages name. Both orders are newest first, so the rows end where the loaded pages end and reading on (at
 * the window's end) brings the presence of the next ones. Once the hub's list is complete every row of the log is shown
 * – a device the hub does not name with presence unknown.
 */
export function listedRows(rows: readonly DeviceRow[], more: boolean): readonly DeviceRow[] {
  return more ? rows.filter((row) => row.hub !== null) : rows;
}

/** Whether a platform device is a member of the org by its verified log. */
export const hasPlatformDevice = (state: OrgState): boolean =>
  [...state.principals.values()].some((p) => p.kind === DEVICE && p.removedSeq === null && p.platformSeq !== null);

/** The retirement mark the hub's row of a device carries (ADR-1006), null for a device that is not retired. */
const retirementOf = (row: DeviceRow): DeviceRetirement | null => row.hub?.retired ?? null;

/**
 * Active devices of the org, newest member first (then by ID), with the hub's presence and capacity. A device whose hub
 * row carries a retirement mark is left out (ADR-1006 C6): it is in no list, no count and no choice built from these
 * rows; the key recipients still come from the verified log.
 */
export function deviceRows(
  state: OrgState,
  platform: PlatformState | null,
  hub: readonly HubDevice[],
  labels: ReadonlyMap<string, string>,
): DeviceRow[] {
  return memberRows(state, platform, hub, labels).filter((row) => retirementOf(row) === null);
}

/** A retired org device that is still a member of the org: the removal its admins owe (ADR-1006 section 4). */
export interface RetiredDevice {
  readonly row: DeviceRow;
  readonly retired: DeviceRetirement;
}

/**
 * The org devices of the verified log whose hub row carries a retirement mark, in the order of `deviceRows`: an admin
 * of the org must still remove each one ("Remove from the organization", the unpair batch). A retired platform device
 * is not among them: the root's decertification takes it out of the log, and the rotation job unassigns it.
 */
export function retiredOrgDevices(
  state: OrgState,
  platform: PlatformState | null,
  hub: readonly HubDevice[],
  labels: ReadonlyMap<string, string>,
): RetiredDevice[] {
  return memberRows(state, platform, hub, labels).flatMap((row) => {
    const retired = retirementOf(row);
    return retired === null || row.kind !== 'org' ? [] : [{ row, retired }];
  });
}

/** Every active device member of the org as a row, retired or not. */
function memberRows(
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
  /** The hub's memory figures of the candidate (null when missing or malformed). */
  readonly memory_use: MemoryUse | null;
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
  memory_use: null,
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
    memory_use: capacityFigures(item as unknown as Record<string, unknown>)?.memory_use ?? null,
    capacity_reasons: capacityReasons(item.capacity_reasons),
    verified: platform !== null && certified(platform, item),
  };
}

/** The longest text the hub searches the candidates for. */
export const SEARCH_MAX = 64;

/**
 * The first ten platform candidates of a workgroup whose ID holds `search` (the hub searches, at most `SEARCH_MAX`
 * characters), newest enrolment first, with the hub's number of all of them; each checked
 * against the verified platform log (`verified` false: not certified, decertified, or other keys than certified).
 * Refreshes the platform log once if a candidate is not verified (a certification newer than the stored log).
 */
export async function loadCandidates(
  context: TasksContext,
  org: string,
  wg: string,
  search = '',
): Promise<ListPage<CandidateRow>> {
  const path = `/v1/workgroups/${encodeURIComponent(wg)}/device-candidates`;
  const page = await readHubPage(context.client, path, 'candidates', null, PREVIEW, search === '' ? {} : { search });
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
  return { rows, nextBefore: page.nextBefore, truncated: page.truncated, ...pageTotal(page.body) };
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
  let platformSeq: number | null = null;
  if (target.kind === 'platform') {
    if (!hasPlatformAccess(actor.log.state, platform)) refuse('platform_access_denied');
    const cert = platform?.certification(target.platformSeq) ?? null;
    if (cert === null || cert.device !== target.device || !platform!.valid(target.platformSeq)) refuse('log_rights');
    platformSeq = target.platformSeq;
  } else if (actor.log.state.member(target.device) === null) {
    refuse('not_found');
  }
  const plan =
    wg === WHOLE_ORG ? assignOrgPlan(target.device, platformSeq) : assignPlan(target.device, wg, platformSeq);
  const submitted = await submitBatch(context, org, plan, progress);
  if (submitted.built !== null) {
    await wrapCredentialKey(context, { userId: actor.userId, identity: actor.identity }, target.device);
  }
  return submitted;
}

/** Renames a device: a new `device.profile` event (org scope, `ref` = device), read into the store at once (not after
 *  a sign-out). */
export async function renameDevice(context: TasksContext, org: string, device: string, input: string): Promise<void> {
  const generation = context.store.generation;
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
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation !== generation) return;
  await context.ingest(org, org, [{ scope_seq: result.scope_seq as number, received_at: null, event }]);
}
