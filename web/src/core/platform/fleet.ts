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
// The VMs of a device are shown in the groups the hub gives them (`group`): agent VMs, the pool (reserve), work VMs, CI
// VMs (the work VMs the hub knows as CI VMs of 16-ci-runners.md, never also under work VMs), stopped VMs and the VMs
// set aside after a failed restart (`broken`). The hub also counts them per device (`group_counts`), gives each device
// its CPU share (`cpu_share`), each VM the share of its RAM its footprint takes (`memory_share`), every sample its
// shares of memory and disk, and sums up the whole platform before any cap (`summary`); the client computes none of
// them.
//
// Inventory and work are apart: `group_counts` and `summary.vms` count every VM the hub lists (pool, stopped and set
// aside ones too); `active` of a device and `summary.active_vms` / `active_sessions` count only the VMs that carry work
// now by the hub's rule (a fresh sample, neither set aside nor stopped, an agent VM with an occupying session or a
// running work or CI VM). A device closed for new sessions carries its `pause`; `online` stays its presence. An older
// hub that sends none of them reads as null ("not known"), never as zero.
//
// The hub keeps its answer ready and builds a new one with every read. It names the hub time the answer was built for
// (`built_at`) and marks an answer more than 5 s older than the request (`outdated`); until it stored its first answer
// it refuses with `503 unavailable` and `Retry-After` (`ui/screens/platform-fleet/useFleet.ts` reads that as "being
// built", not as a failure). An older hub sends neither field.
import { type HubView, readViewed } from '../lists/view';
import { isSample, type MetricSample } from '../monitoring/overview';
import { HubError, type SignedClient } from '../net/signedFetch';
import {
  type Capacity,
  type CapacityFigures,
  capacityFigures,
  type CapacityReason,
  capacityReasons,
  count,
  isCapacity,
} from '../org/capacity';
import { type DeviceFeatureDifference, isDeviceFeatureDifference } from '../org/feature-difference';
import { type DeviceOperationsWaiting, isDeviceOperationsWaiting } from '../org/operations-waiting';
import { type StorageNotice, storageNoticeOf } from '../org/storage-notice';
import { countedTotal, LIMIT, type ListPage, pageTotal, PREVIEW } from '../org/pages';
import { type DeviceRunnerVersion, isDeviceRunnerVersion } from '../org/runner-version';
import { type DeviceStartFailures, isDeviceStartFailures } from '../org/start-failures';
import { withHostName, withNameHint } from '../org/name-hint';
import { type DeviceRetirement, isDeviceRetirement } from '../org/retirement';
import { isRecord } from '../registry';
import {
  type DeviceStatus,
  type LoadUse,
  loadUseOf,
  type PlatformFree,
  platformFreeOf,
  type Resource,
  RESOURCES,
  type StateCounts,
  stateCountsOf,
  statusOf,
} from './fleet-status';
import { QUEUE_KINDS, QUEUE_REASONS, type QueueKind, type QueueReason } from './vm-queue';
import { parseWorkStarts, type WorkStartsState } from './work-starts';

type Client = Pick<SignedClient, 'request'>;

/** The platform admin right (`admin.ts`, kept apart from this module for the first load). */
export { ADMIN_ROLES, isPlatformAdmin, isPlatformOperator, OPERATOR_ROLE } from './admin';

/** The groups of a device's VMs, in display order. */
export const GROUPS = ['agent', 'pool', 'work', 'ci', 'test_run', 'stopped', 'broken'] as const;
export type VmGroup = (typeof GROUPS)[number];

/** The kinds of the test VMs (ADR-1836): `ci` ("Test-VM · CI", the VM of one CI check) and `test_run` ("Test-VM ·
 *  Testlauf", the test VM of one `test.run`), counted apart from the ordinary work VMs (`work`). */
export const TEST_KINDS = ['ci', 'test_run'] as const;
export type TestKind = (typeof TEST_KINDS)[number];

/** The groups an older hub does not send yet: it lists no VM in them, so they count 0. */
const NEWER_GROUPS: readonly VmGroup[] = ['test_run'];

export interface FleetDevice extends CapacityFigures {
  readonly device_id: string;
  readonly kind: 'platform' | 'org';
  readonly state: string;
  readonly owner_org: string | null;
  readonly org_ids: readonly string[];
  /** The hub listed only the first orgs the device serves. */
  readonly org_ids_truncated?: boolean;
  /** Every org it is an active member of, as the hub counted them; absent from an answer of an older hub. */
  readonly orgs_total?: number;
  readonly online: boolean;
  readonly last_seen_at: string | null;
  readonly agent_version: string;
  readonly capacity: Capacity;
  readonly capacity_low: boolean;
  /** What the hub found short (`capacityReasons`, CAPACITY-STATE; null from an older hub). */
  readonly capacity_reasons: readonly CapacityReason[] | null;
  readonly name_hint?: string;
  /** The host name of a platform device (ADR-3033), absent while the hub knows none. */
  readonly host_name?: string;
  readonly latest: MetricSample | null;
  readonly stale: boolean;
  /** CPU in use as a share of the device's CPUs (the hub's), null without both or above 100 %. */
  readonly cpu_share: number | null;
  /** What used the device's CPU, in cores (the hub's `cpu_split`, HOST-CPU-SPLIT): null while the hub has no such figure
   *  (an older runner, its first round, a sample that is no longer current); null or absent from an older hub. Shown as
   *  "not measured", never as 0. */
  readonly cpu_split?: CpuSplit | null;
  /** The free space of the volume the device's VMs write to (the hub's `disk_free_bytes`, FLEET-HARDWARE): null when
   *  the hub has none for it (no positive size, no sample) or an older hub sent none - shown as a dash, never "full". */
  readonly disk_free_bytes: number | null;
  /** The listed VMs of the device per group (the hub's). */
  readonly group_counts: Readonly<Record<VmGroup, number>>;
  /** The work the device's listed VMs carry now (the hub's), null from an older hub. */
  readonly active: ActiveWork | null;
  /** The device is closed for new sessions (the hub's `pause`), null while it is open or from an older hub. */
  readonly pause: DevicePause | null;
  /** The central work starts that wait for the device (`work-starts.ts`, WORK-DISK): scheduling, not a value of the
   *  host; null when the hub did not report them (an older hub), never zero. */
  readonly work_starts: WorkStartsState;
  /** The running and the minimum runner version as the hub judged them (KONZEPT E-89, ADR-1299): the state
   *  `below_minimum_version` means the hub gives the device no new work ("outdated"); null when an older hub sent none
   *  or the value is malformed (shown as "not known", never as current). The client judges nothing of its own. */
  readonly runner_version: DeviceRunnerVersion | null;
  /** The starts that wait on the device for a VM, with their reasons (the hub's); null when not known. */
  readonly vm_queue: FleetVmQueue | null;
  /** The start failures the hub counted and whether they take the device out of the placement (rule E-78 point 6,
   *  task 01a29cae); null or absent when an older hub sent none or the value is malformed. */
  readonly start_failures?: DeviceStartFailures | null;
  /** The operations that wait for their start; null or absent when an older hub sent none or the value is malformed. */
  readonly operations_waiting?: DeviceOperationsWaiting | null;
  /** The one state of the device with its reasons (`fleet-status.ts`, the hub's `status`); null or absent from an older
   *  hub ("not known", never a state of the page's own). */
  readonly status?: DeviceStatus | null;
  /** The free share of the resource of which least is free on the host (`fleet-status.ts`, the hub's `load_use`); null
   *  or absent when the hub has no figure or is older. */
  readonly load_use?: LoadUse | null;
  /** The free part (0-1) of the CPU, memory and disk of the newest sample (the hub's `free_shares`), each null where the
   *  hub has none; null or absent from an older hub. */
  readonly free_shares?: FreeShares | null;
  /** The features by which the device differs from the other runner devices (rule E-78); null or absent when it does
   *  not differ, is not compared, or an older hub sent none. */
  readonly feature_difference?: DeviceFeatureDifference | null;
  /** What fills the device's disk (the hub's `storage_notice`); null or absent when there is nothing to say or an older
   *  hub sent none. */
  readonly storage_notice?: StorageNotice | null;
  /** The device's number among the listed devices of the same name the hub knows (its host name, else its hardware
   *  name), the oldest enrolment first; null while that name is its own, absent from an older hub. */
  readonly name_number?: number | null;
}

/** What used the CPU of a device over the interval of its newest sample, in cores: the processes of its VMs, those of the
 *  platform itself and the rest of the host. */
export interface CpuSplit {
  readonly vms: number;
  readonly platform: number;
  readonly rest: number;
}

/** The free part (0-1) of each resource of a device, null where the hub has no figure. */
export type FreeShares = Readonly<Record<Resource, number | null>>;

/** The runner version of a device when the hub judged it below the minimum (the badge "Outdated"), else null. */
export const runnerOutdated = (device: FleetDevice): DeviceRunnerVersion | null =>
  device.runner_version?.state === 'below_minimum_version' ? device.runner_version : null;

/** The work a device carries now (the hub's `active`): occupying sessions of its active agent VMs, its active agent
 *  and ordinary work VMs, and apart its active test VMs (null from an older hub). */
export interface ActiveWork {
  readonly sessions: number;
  readonly vms: number;
  readonly tests: number | null;
}

/** Test VMs per kind (ADR-1836). */
export type TestCounts = Readonly<Record<TestKind, number>>;

/** Since when and why a platform operator closed a device for new sessions (the operator's ID is left out). */
export interface DevicePause {
  readonly at: string;
  readonly reason: string;
}

export type VmKind = 'agent' | 'pool' | 'work' | TestKind;

export interface VmSize {
  readonly cpus: number | null;
  readonly memory_bytes: number | null;
  readonly disk_bytes: number | null;
}

/** What a work, CI or test VM does now (FLEET-ASSIGNMENT, the hub's `activity`). */
export const ACTIVITIES = ['starting', 'executing', 'idle', 'unknown'] as const;
export type VmActivity = (typeof ACTIVITIES)[number];
export const ROLES = ['task', 'session', 'run', 'ci', 'browser', 'login'] as const;
export type VmRole = (typeof ROLES)[number];

/** The CI check a CI VM carries now (only while the hub's report is fresh). */
export interface VmCheck {
  readonly check: string;
  readonly check_id: string;
}

/** The head and pull request of a CI VM's check, which the hub sends only for the reader's own organizations
 *  (`ci_pulls`; repository and number from the hub's own records, null while it has none). */
export interface CiPull {
  readonly vm_id: string;
  /** With `vm_id` the key of its VM: a random VM ID may repeat, so the hub names the pair. */
  readonly session_id: string;
  readonly sha: string | null;
  readonly repo: string | null;
  readonly number: number | null;
}

/** What a work, CI or test VM is assigned to (the hub's `assignment`, FLEET-ASSIGNMENT). */
export interface VmAssignment {
  readonly role: VmRole | null;
  readonly image: string | null;
  readonly activity: VmActivity;
  readonly reported_at: string | null;
  readonly ci: VmCheck | null;
  /** The hub's cap of the cores of an ordinary work VM where it holds for the VM's role, else null. */
  readonly cpus_max: number | null;
}

/** The starts that wait on a device for a VM (the hub's `vm_queue` of the fleet); null: not known, never zero. */
export interface FleetVmQueue {
  readonly waiting: Readonly<Record<QueueKind, number>>;
  readonly reasons: Readonly<Partial<Record<QueueReason | 'none', number>>>;
  readonly oldest_since: string | null;
  readonly reported_at: string;
}

export type ActivityCounts = Readonly<Record<VmActivity, number>>;

/** The hub's `work_state` over the listed devices and VMs; a test VM is counted under its own kind, never as work. */
export interface WorkState {
  readonly queued: number;
  readonly waiting_for_vm: Readonly<Record<QueueKind, number>>;
  readonly queues_unknown: number;
  readonly vms: Readonly<Record<'work' | TestKind, ActivityCounts>>;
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
  readonly stale: boolean;
  /** The VM's host footprint as a share of its configured RAM (the hub's), null without both or above 100 %. */
  readonly memory_share: number | null;
  /** The group the hub gives the VM: `broken`, `stopped` for a stopping or stopped one, else its kind. */
  readonly group: VmGroup;
  /** A work, CI or test VM: the task of its session (an ID); null for an agent or pool VM or from an older hub. */
  readonly task_id: string | null;
  /** A work, CI or test VM: what it carries and does now; null for an agent or pool VM or from an older hub. */
  readonly assignment: VmAssignment | null;
}

export interface FleetOrg {
  readonly org_id: string;
  readonly private: boolean;
  readonly owner_id: string | null;
}

/** The whole platform as the hub counts it, before any cap. */
export interface FleetSummary {
  readonly devices: number;
  readonly online: number;
  readonly vms: number;
  /** VMs whose fresh memory sample raised an alarm (08-monitoring.md section 1.1). */
  readonly memory_alarms: number;
  /** Devices closed for new sessions, online or not; null from an older hub. */
  readonly paused: number | null;
  /** VMs that carry work now (`ActiveWork`); null from an older hub. */
  readonly active_vms: number | null;
  /** Occupying sessions of the active agent VMs; null from an older hub. */
  readonly active_sessions: number | null;
  /** The test VMs of the inventory per kind (part of `vms`, each once); null from an older hub. */
  readonly test_vms: TestCounts | null;
  /** The active test VMs per kind, apart from `active_vms`; null from an older hub. */
  readonly active_test_vms: TestCounts | null;
  /** The devices per state (`fleet-status.ts`), adding up to `devices`; null or absent from an older hub. */
  readonly states?: StateCounts | null;
  /** FLEET-SUMMARY-TOTALS: the devices the hub flags as low on capacity, whatever their state (no count of the
   *  restricted ones); absent from an older hub. */
  readonly capacity_low?: number;
  /** FLEET-SUMMARY-TOTALS: the test VMs of both kinds together, the hub's figure; absent from an older hub. */
  readonly test_vms_total?: number;
  /** FLEET-FREE-CAPACITY: the devices usable by their state alone (online, or restricted by low capacity alone; one
   *  whose starts keep failing still counts), the hub's figure; absent from an older hub. */
  readonly usable?: number;
}

/** The hardware of the listed devices as the hub sums it (`hardware_total`): the logical CPUs and the installed RAM,
 *  each over the devices that reported it; a sum is null while none did. Sums only, never a share. */
export interface HardwareTotal {
  /** The listed devices. */
  readonly devices: number;
  readonly cpus: number | null;
  readonly cpus_devices: number;
  readonly memory_total_mib: number | null;
  readonly memory_devices: number;
  /** The ready warm pool VMs of the listed devices; null from an older hub. */
  readonly pool_ready: number | null;
  /** FLEET-HARDWARE: the sums of the volume size and of the free space over the `disk_devices`, the online devices with
   *  a fresh free space (the hub's); null while none has one. */
  readonly disk_total_bytes: number | null;
  readonly disk_free_bytes: number | null;
  /** The listed online devices with a fresh free space; null from an older hub, which sends no disk sums (no disk
   *  total shown). */
  readonly disk_devices: number | null;
  /** HOST-CPU-SPLIT: the hub's sums of the parts of the devices' `cpu_split` over the `cpu_split_devices`; null while no
   *  device counts. */
  readonly cpu_split: CpuSplit | null;
  /** The listed online devices with a fresh `cpu_split`; null from an older hub, which sends no such sums (none
   *  shown). */
  readonly cpu_split_devices: number | null;
}

export interface Fleet {
  readonly devices: readonly FleetDevice[];
  readonly vms: readonly FleetVm[];
  readonly orgs: readonly FleetOrg[];
  readonly summary: FleetSummary;
  /** The free capacity of the whole platform (`fleet-status.ts`, the hub's `free`); null while the hub has no current
   *  figure, from an older hub or when malformed (shown as "no measurement", never as 0 %). */
  readonly free: PlatformFree | null;
  /** The hub's `hardware_total`; null from an older hub or when malformed (shown as "not known"). */
  readonly hardware_total: HardwareTotal | null;
  /** The hub's `work_state`; null from an older hub or when malformed (shown as "not known"). */
  readonly work_state: WorkState | null;
  /** The head and pull request of the CI checks of the reader's own organizations, by VM and session
   *  (`ciPullKey`); empty for any other. */
  readonly ci_pulls: ReadonlyMap<string, CiPull>;
  readonly devices_truncated?: boolean;
  readonly vms_truncated?: boolean;
  /** The hub cut the orgs it describes: an org it did not describe is shown as a team (its ID). */
  readonly orgs_truncated?: boolean;
  /** The hub time the answer was built for (`built_at`); absent from an older hub or when malformed. */
  readonly built_at?: string;
  /** The hub built the answer more than 5 s before the request (`outdated`) and is building a fresh one: the data is
   *  shown, but not as live, with its `built_at`. Absent while it is fresh, from an older hub, or without a valid
   *  `built_at` (nothing to name); the client judges no age of its own. */
  readonly outdated?: true;
  /** Only in a part of the overview (`overviewTarget`, `deviceTarget`): the hub's number of all listed devices. */
  readonly devices_total?: number;
  /** Only on the first page (`overviewTarget`): what the hub counts beside the few devices it names. */
  readonly first?: FirstDevices;
  /** Only on the page of one device (`deviceTarget`): the hub's word on each group of its VMs. */
  readonly groups?: Readonly<Record<VmGroup, GroupWord>>;
}

/** The first page of the overview: the number of the devices under its filters, and the first devices that central
 *  work starts wait for, the oldest wait first, with the number of all of those. */
export interface FirstDevices {
  readonly total: number;
  readonly waiting: readonly FleetDevice[];
  readonly waitingTotal: number;
}

/** A group of a device's VMs: their number in the state asked for, and whether one of them needs attention, whatever
 *  its state. */
export interface GroupWord {
  readonly total: number;
  readonly attention: boolean;
}

/** An answer the hub marked outdated, with the time it was built for. */
export type OutdatedFleet = Fleet & { readonly built_at: string; readonly outdated: true };

/** The shown answer is one the hub marked outdated (`parseFleet` keeps the mark only with its `built_at`). */
export const isOutdated = (fleet: Fleet | null): fleet is OutdatedFleet =>
  fleet?.outdated === true && fleet.built_at !== undefined;

const isText = (value: unknown): value is string => typeof value === 'string';
const isTextOrNull = (value: unknown): value is string | null => value === null || isText(value);
/** A time of the hub that the client can show (`Date.parse` reads it). */
const isTime = (value: unknown): value is string => isText(value) && !Number.isNaN(Date.parse(value));
const isCountOrNull = (value: unknown): value is number | null =>
  value === null || (Number.isSafeInteger(value) && (value as number) >= 0);
const KINDS: readonly string[] = ['agent', 'pool', 'work', ...TEST_KINDS];
const latestOf = (value: unknown): MetricSample | null | undefined =>
  value === null ? null : isSample(value) ? value : undefined;

const isShareOrNull = (value: unknown): value is number | null =>
  value === null || (typeof value === 'number' && value >= 0 && value <= 1);

const isCores = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0;

/** The three parts of a CPU figure in cores; null while the hub has none, from an older hub or when one is malformed (no
 *  part is shown without the others). */
function cpuSplitOf(vms: unknown, platform: unknown, rest: unknown): CpuSplit | null {
  return isCores(vms) && isCores(platform) && isCores(rest) ? { vms, platform, rest } : null;
}

/** The hub's `free_shares` of a device; null from an older hub or when malformed (no share is shown). */
function freeSharesOf(value: unknown): FreeShares | null {
  if (!isRecord(value) || !RESOURCES.every((resource) => isShareOrNull(value[resource]))) return null;
  return { cpu: value.cpu as number | null, memory: value.memory as number | null, disk: value.disk as number | null };
}

function groupCountsOf(value: unknown): Record<VmGroup, number> | null {
  if (!isRecord(value)) return null;
  const sent = (group: VmGroup): boolean =>
    count(value[group]) || (NEWER_GROUPS.includes(group) && value[group] === undefined);
  if (!GROUPS.every(sent)) return null;
  return Object.fromEntries(GROUPS.map((group) => [group, value[group] ?? 0])) as Record<VmGroup, number>;
}

/** The hub's `active` of a device; null when it sent none or a malformed one (shown as "not known"). */
function activeOf(value: unknown): ActiveWork | null {
  if (!isRecord(value) || !count(value.sessions) || !count(value.vms)) return null;
  return { sessions: value.sessions, vms: value.vms, tests: countOrNull(value.tests) };
}

/** The hub's test VMs per kind; null from an older hub or when malformed (shown as "not known"). */
function testCountsOf(value: unknown): TestCounts | null {
  if (!isRecord(value) || !TEST_KINDS.every((kind) => count(value[kind]))) return null;
  return { ci: value.ci as number, test_run: value.test_run as number };
}

/** The hub's `pause` of a device; null while it is open, from an older hub, or for a malformed one. */
function pauseOf(value: unknown): DevicePause | null {
  if (!isRecord(value) || !isText(value.at) || !isText(value.reason)) return null;
  return { at: value.at, reason: value.reason };
}

/** A count of the summary the hub may not send yet (an older hub): null then. */
const countOrNull = (value: unknown): number | null => (count(value) ? value : null);

const isPositiveOrNull = (value: unknown): value is number | null =>
  value === null || (Number.isSafeInteger(value) && (value as number) >= 1);

function checkOf(value: unknown): VmCheck | null | undefined {
  if (value === null) return null;
  if (!isRecord(value) || !isText(value.check) || !isText(value.check_id)) return undefined;
  return { check: value.check, check_id: value.check_id };
}

/** The key of a CI VM's entry in `ci_pulls`: its VM and session, as the hub keys an assignment (a random VM ID may
 *  repeat); null for a VM without a session, which has no entry. */
export const ciPullKey = (vmId: string, sessionId: string | null): string | null =>
  sessionId === null ? null : `${vmId} ${sessionId}`;

/** The hub's `ci_pulls` by VM and session (`ciPullKey`); malformed entries are left out, and so is an entry without
 *  its session (a hub before the follow-up of #1888): it is not matched, never shown on another VM of the same ID. */
export function ciPullsOf(value: unknown): ReadonlyMap<string, CiPull> {
  const found = new Map<string, CiPull>();
  if (!Array.isArray(value)) return found;
  for (const item of value) {
    if (!isRecord(item) || !isText(item.vm_id) || !isText(item.session_id)) continue;
    if (!isTextOrNull(item.sha) || !isTextOrNull(item.repo) || !isPositiveOrNull(item.number)) continue;
    found.set(`${item.vm_id} ${item.session_id}`, {
      vm_id: item.vm_id,
      session_id: item.session_id,
      sha: item.sha,
      repo: item.repo,
      number: item.number,
    });
  }
  return found;
}

/** The hub's cap of the cores of an ordinary work VM and the roles it holds for (`assignment_cap`), stated once. */
export interface AssignmentCap {
  readonly cpus_max: number;
  readonly roles: readonly VmRole[];
}

/** What the answer states once for all its VMs (`images`, `assignment_cap`); an older hub sends neither. */
export interface AssignmentShared {
  readonly images: readonly string[];
  readonly cap: AssignmentCap | null;
}

export const NO_SHARED: AssignmentShared = { images: [], cap: null };

/** The answer's `images` and `assignment_cap`; empty and null when absent or malformed. */
export function sharedOf(images: unknown, cap: unknown): AssignmentShared {
  const names = Array.isArray(images) && images.every(isText) ? images : [];
  const capped =
    isRecord(cap) &&
    Number.isSafeInteger(cap.cpus_max) &&
    (cap.cpus_max as number) >= 1 &&
    Array.isArray(cap.roles) &&
    cap.roles.every((role) => (ROLES as readonly unknown[]).includes(role))
      ? { cpus_max: cap.cpus_max as number, roles: cap.roles as VmRole[] }
      : null;
  return { images: names, cap: capped };
}

/** The hub's `assignment` of a VM with what the answer states once resolved (its image's name from `images`, its
 *  core cap from `assignment_cap`, its report time from the newest sample `sampledAt` where the hub sent none because
 *  they are the same); null when it sent none (an agent or pool VM, an older hub) or a malformed one. */
export function assignmentOf(
  value: unknown,
  shared: AssignmentShared = NO_SHARED,
  sampledAt: string | null = null,
): VmAssignment | null {
  if (!isRecord(value) || !(ACTIVITIES as readonly unknown[]).includes(value.activity)) return null;
  const role = value.role;
  if (role !== null && !(ROLES as readonly unknown[]).includes(role)) return null;
  const image = value.image;
  if (image !== null && !(Number.isSafeInteger(image) && (image as number) >= 0)) return null;
  if (image !== null && (image as number) >= shared.images.length) return null;
  if (!isTextOrNull(value.reported_at)) return null;
  const ci = checkOf(value.ci);
  if (ci === undefined) return null;
  const known = role as VmRole | null;
  return {
    role: known,
    // within `images` (checked above)
    image: image === null ? null : (shared.images[image as number] as string),
    activity: value.activity as VmActivity,
    reported_at: value.reported_at ?? (known === null ? null : sampledAt),
    ci,
    cpus_max: known !== null && shared.cap !== null && shared.cap.roles.includes(known) ? shared.cap.cpus_max : null,
  };
}

const queueCountsOf = (value: unknown): Record<QueueKind, number> | null =>
  isRecord(value) && QUEUE_KINDS.every((kind) => count(value[kind]))
    ? { work: value.work as number, session: value.session as number, ci: value.ci as number }
    : null;

/** The hub's `vm_queue` of a device; null when it sent none (not known, an older hub) or a malformed one. */
export function fleetQueueOf(value: unknown): FleetVmQueue | null {
  if (!isRecord(value) || !isText(value.reported_at) || !isTextOrNull(value.oldest_since)) return null;
  const waiting = queueCountsOf(value.waiting);
  if (waiting === null || !isRecord(value.reasons)) return null;
  const reasons: Partial<Record<QueueReason | 'none', number>> = {};
  for (const [reason, found] of Object.entries(value.reasons)) {
    if (!(reason === 'none' || (QUEUE_REASONS as readonly string[]).includes(reason)) || !count(found)) return null;
    reasons[reason as QueueReason | 'none'] = found;
  }
  return { waiting, reasons, oldest_since: value.oldest_since, reported_at: value.reported_at };
}

function activityCountsOf(value: unknown): ActivityCounts | null {
  if (!isRecord(value) || !ACTIVITIES.every((name) => count(value[name]))) return null;
  return Object.fromEntries(ACTIVITIES.map((name) => [name, value[name]])) as Record<VmActivity, number>;
}

/** The hub's `work_state`; null when it sent none (an older hub) or a malformed one. */
export function workStateOf(value: unknown): WorkState | null {
  if (!isRecord(value) || !count(value.queued) || !count(value.queues_unknown) || !isRecord(value.vms)) return null;
  const waiting = queueCountsOf(value.waiting_for_vm);
  const work = activityCountsOf(value.vms.work);
  const ci = activityCountsOf(value.vms.ci);
  const testRun = activityCountsOf(value.vms.test_run);
  if (waiting === null || work === null || ci === null || testRun === null) return null;
  return {
    queued: value.queued,
    waiting_for_vm: waiting,
    queues_unknown: value.queues_unknown,
    vms: { work, ci, test_run: testRun },
  };
}

function device(item: unknown): FleetDevice | null {
  if (!isRecord(item) || !isText(item.device_id) || (item.kind !== 'platform' && item.kind !== 'org')) return null;
  if (!isText(item.state) || !isTextOrNull(item.owner_org) || !Array.isArray(item.org_ids)) return null;
  if (!item.org_ids.every(isText) || typeof item.online !== 'boolean' || !isTextOrNull(item.last_seen_at)) return null;
  if (!isText(item.agent_version) || !isCapacity(item.capacity) || typeof item.capacity_low !== 'boolean') return null;
  const latest = latestOf(item.latest);
  const figures = capacityFigures(item);
  const counts = groupCountsOf(item.group_counts);
  if (latest === undefined || figures === null || counts === null || !isShareOrNull(item.cpu_share)) return null;
  const split = isRecord(item.cpu_split) ? item.cpu_split : {};
  return {
    device_id: item.device_id,
    kind: item.kind,
    state: item.state,
    owner_org: item.owner_org,
    org_ids: item.org_ids,
    ...(item.org_ids_truncated === true && { org_ids_truncated: true }),
    ...(countedTotal(item.orgs_total) !== null && { orgs_total: item.orgs_total as number }),
    online: item.online,
    last_seen_at: item.last_seen_at,
    agent_version: item.agent_version,
    capacity: item.capacity,
    capacity_low: item.capacity_low,
    ...figures,
    capacity_reasons: capacityReasons(item.capacity_reasons),
    ...withNameHint(item.name_hint),
    ...withHostName(item.host_name),
    latest,
    stale: item.stale === true || latest === null,
    cpu_share: item.cpu_share,
    cpu_split: cpuSplitOf(split.vms, split.platform, split.rest),
    disk_free_bytes: countOrNull(item.disk_free_bytes),
    group_counts: counts,
    active: activeOf(item.active),
    pause: pauseOf(item.pause),
    work_starts: parseWorkStarts(item.work_starts),
    runner_version: isDeviceRunnerVersion(item.runner_version) ? item.runner_version : null,
    vm_queue: fleetQueueOf(item.vm_queue),
    start_failures: isDeviceStartFailures(item.start_failures) ? item.start_failures : null,
    operations_waiting: isDeviceOperationsWaiting(item.operations_waiting) ? item.operations_waiting : null,
    status: statusOf(item.status),
    load_use: loadUseOf(item.load_use),
    free_shares: freeSharesOf(item.free_shares),
    feature_difference: isDeviceFeatureDifference(item.feature_difference) ? item.feature_difference : null,
    storage_notice: storageNoticeOf(item.storage_notice),
    ...((item.name_number === null || (count(item.name_number) && item.name_number > 0)) && {
      name_number: item.name_number,
    }),
  };
}

function size(value: unknown): VmSize | null {
  if (!isRecord(value) || !isCountOrNull(value.cpus)) return null;
  if (!isCountOrNull(value.memory_bytes) || !isCountOrNull(value.disk_bytes)) return null;
  return { cpus: value.cpus, memory_bytes: value.memory_bytes, disk_bytes: value.disk_bytes };
}

function vm(item: unknown, shared: AssignmentShared = NO_SHARED): FleetVm | null {
  if (!isRecord(item) || !isText(item.vm_id) || !isText(item.device_id) || !KINDS.includes(item.kind as string)) {
    return null;
  }
  if (!isText(item.state) || typeof item.broken !== 'boolean' || !isTextOrNull(item.org_id)) return null;
  if (!isTextOrNull(item.wg_id) || !isCountOrNull(item.sessions) || !isTextOrNull(item.session_id)) return null;
  if (!GROUPS.includes(item.group as VmGroup) || !isShareOrNull(item.memory_share)) return null;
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
    stale: item.stale === true || latest === null,
    memory_share: item.memory_share,
    group: item.group as VmGroup,
    task_id: isText(item.task_id) ? item.task_id : null,
    assignment: assignmentOf(item.assignment, shared, latest?.ts ?? null),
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

function summaryOf(value: unknown): FleetSummary | null {
  if (!isRecord(value) || !count(value.devices) || !count(value.online) || !count(value.vms)) return null;
  if (!count(value.memory_alarms)) return null;
  return {
    devices: value.devices,
    online: value.online,
    vms: value.vms,
    memory_alarms: value.memory_alarms,
    paused: countOrNull(value.paused),
    active_vms: countOrNull(value.active_vms),
    active_sessions: countOrNull(value.active_sessions),
    test_vms: testCountsOf(value.test_vms),
    active_test_vms: testCountsOf(value.active_test_vms),
    states: stateCountsOf(value.states),
    // FLEET-SUMMARY-TOTALS: only where the hub sends them; absent from an older hub or when malformed
    ...(countOrNull(value.capacity_low) !== null && { capacity_low: countOrNull(value.capacity_low)! }),
    ...(countOrNull(value.test_vms_total) !== null && { test_vms_total: countOrNull(value.test_vms_total)! }),
    ...(countOrNull(value.usable) !== null && { usable: countOrNull(value.usable)! }),
  };
}

/** The hub's `hardware_total`; null when it sent none (an older hub) or a malformed one. */
function hardwareTotalOf(value: unknown): HardwareTotal | null {
  if (!isRecord(value) || !count(value.devices) || !count(value.cpus_devices) || !count(value.memory_devices)) {
    return null;
  }
  if (!isCountOrNull(value.cpus) || !isCountOrNull(value.memory_total_mib)) return null;
  const disk = diskTotalOf(value);
  return {
    devices: value.devices,
    cpus: value.cpus,
    cpus_devices: value.cpus_devices,
    memory_total_mib: value.memory_total_mib,
    memory_devices: value.memory_devices,
    pool_ready: countOrNull(value.pool_ready),
    ...disk,
    cpu_split: cpuSplitOf(value.cpu_vms_cores, value.cpu_platform_cores, value.cpu_rest_cores),
    cpu_split_devices: countOrNull(value.cpu_split_devices),
  };
}

/** The disk sums of `hardware_total` (FLEET-HARDWARE); all null when the hub sent none (an older hub) or a malformed
 *  part, so no disk total is shown. */
function diskTotalOf(
  value: Record<string, unknown>,
): Pick<HardwareTotal, 'disk_total_bytes' | 'disk_free_bytes' | 'disk_devices'> {
  if (!count(value.disk_devices) || !isCountOrNull(value.disk_total_bytes) || !isCountOrNull(value.disk_free_bytes)) {
    return { disk_total_bytes: null, disk_free_bytes: null, disk_devices: null };
  }
  return {
    disk_total_bytes: value.disk_total_bytes,
    disk_free_bytes: value.disk_free_bytes,
    disk_devices: value.disk_devices,
  };
}

/** What only a part of the overview names (`Fleet`); a malformed member makes the body `unavailable`. */
function partOf(body: Record<string, unknown>): Pick<Fleet, 'devices_total' | 'first' | 'groups'> {
  if (body.part === undefined) return {};
  const { devices_total: listed, total, waiting_total: waitingTotal, groups } = body;
  if (!count(listed)) throw new HubError('unavailable', 200);
  if (body.part === 'overview') {
    if (!count(total) || !count(waitingTotal)) throw new HubError('unavailable', 200);
    return { devices_total: listed, first: { total, waiting: items(body.waiting, device), waitingTotal } };
  }
  const word = (group: VmGroup): GroupWord => {
    const found = isRecord(groups) ? groups[group] : null;
    if (!isRecord(found) || !count(found.total)) throw new HubError('unavailable', 200);
    return { total: found.total, attention: found.attention === true };
  };
  const words = Object.fromEntries(GROUPS.map((group) => [group, word(group)])) as Record<VmGroup, GroupWord>;
  return { devices_total: listed, groups: words };
}

/** The body of `GET /v1/platform/fleet`; malformed items are left out, a malformed body (also its `summary`) is
 *  `unavailable`. */
export function parseFleet(body: unknown): Fleet {
  if (!isRecord(body)) throw new HubError('unavailable', 200);
  const summary = summaryOf(body.summary);
  if (summary === null) throw new HubError('unavailable', 200);
  const shared = sharedOf(body.images, body.assignment_cap);
  return {
    devices: items(body.devices, device),
    vms: items(body.vms, (item) => vm(item, shared)),
    orgs: items(body.orgs, org),
    summary,
    free: platformFreeOf(body.free),
    hardware_total: hardwareTotalOf(body.hardware_total),
    work_state: workStateOf(body.work_state),
    ci_pulls: ciPullsOf(body.ci_pulls),
    ...(body.devices_truncated === true && { devices_truncated: true }),
    ...(body.vms_truncated === true && { vms_truncated: true }),
    ...(body.orgs_truncated === true && { orgs_truncated: true }),
    ...(isTime(body.built_at) && { built_at: body.built_at, ...(body.outdated === true && { outdated: true }) }),
    ...partOf(body),
  };
}

/** The VMs of one device as the list page of them asks the hub (`?part=vms`, LISTS-ADMIN): of a group and in a state,
 *  each '' for any. */
export interface FleetVmFilter {
  readonly device: string;
  readonly group: string;
  readonly state: string;
}

/** What the row of a VM reads beside the VM itself: the orgs and the CI pulls of the answer it came with. */
export type VmSource = Pick<Fleet, 'orgs' | 'ci_pulls'>;

export interface FleetVmRow {
  readonly vm: FleetVm;
  readonly source: VmSource;
}

/** The orders of the VMs of a device: the hub's own one by kind and ID, and the most of its memory in use first. */
export type FleetVmSort = 'kind' | 'memory';

/** One page of a device's VMs, by kind and ID or as `sort` asks (`readViewed`: an older hub knows no order), with the
 *  hub's number of them under the filter. */
export function readFleetVms(
  client: Client,
  filter: FleetVmFilter,
  before: string | null,
  sort?: FleetVmSort,
): Promise<ListPage<FleetVmRow>> {
  const view = sort === undefined ? undefined : { sort, text: '' };
  return readViewed(client, `${WHOLE_FLEET}?part=vms`, view, before, (asked) =>
    vmsPage(client, filter, before, asked?.sort),
  );
}

async function vmsPage(
  client: Client,
  filter: FleetVmFilter,
  before: string | null,
  sort: FleetVmSort | undefined,
): Promise<ListPage<FleetVmRow>> {
  const params = new URLSearchParams({ part: 'vms', device: filter.device, limit: String(LIMIT) });
  if (filter.group !== '') params.set('group', filter.group);
  if (filter.state !== '') params.set('state', filter.state);
  if (before !== null) params.set('before', before);
  if (sort !== undefined) params.set('sort', sort);
  if (sort === 'memory') params.set('dir', 'desc');
  const body = await client.request('GET', `/v1/platform/fleet?${params.toString()}`);
  if (!isRecord(body) || !(body.next_before === null || isText(body.next_before))) {
    throw new HubError('unavailable', 200);
  }
  const shared = sharedOf(body.images, body.assignment_cap);
  const source: VmSource = { orgs: items(body.orgs, org), ci_pulls: ciPullsOf(body.ci_pulls) };
  return {
    rows: items(body.vms, (item) => vm(item, shared)).map((found) => ({ vm: found, source })),
    nextBefore: body.next_before,
    truncated: false,
    ...pageTotal(body),
  };
}

/** One page of the organizations a device serves (`?part=orgs`, LISTS-ADMIN), by ID - the oldest first - or as
 *  `view` asks, with the hub's number of them. */
export function readFleetOrgs(
  client: Client,
  device: string,
  before: string | null,
  view?: HubView,
): Promise<ListPage<FleetOrg>> {
  return readViewed(client, `${WHOLE_FLEET}?part=orgs`, view, before, async (asked) => {
    const params = new URLSearchParams({ part: 'orgs', device, limit: String(LIMIT) });
    if (before !== null) params.set('before', before);
    if (asked !== null) params.set('sort', asked.sort);
    const body = await client.request('GET', `/v1/platform/fleet?${params.toString()}`);
    if (!isRecord(body) || !Array.isArray(body.orgs) || !(body.next_before === null || isText(body.next_before)))
      throw new HubError('unavailable', 200);
    return { rows: items(body.orgs, org), nextBefore: body.next_before, truncated: false, ...pageTotal(body) };
  });
}

/** The whole overview, for the pages whose one purpose is a list of every device. */
export const WHOLE_FLEET = '/v1/platform/fleet';

/** What the first page of the overview shows of the devices: those of one state and one kind ('' for any), in the order
 *  of a column (null: the newest enrolment first). */
export interface FirstFilter {
  readonly state: string;
  readonly kind: string;
  readonly sort: { readonly column: string; readonly direction: 'asc' | 'desc' } | null;
}

/** The first page of the overview (`part=overview`, LISTS-ADMIN): the figures of the platform and at most `PREVIEW`
 *  devices of each of its two lists. The one state of a device is the hub's order `status`; its order `load` is by the
 *  use, so the free capacity the page shows is that order turned round: the least free first is the most used first. */
export function overviewTarget({ state, kind, sort }: FirstFilter): string {
  const params = new URLSearchParams({ part: 'overview', limit: String(PREVIEW) });
  if (state !== '') params.set('state', state);
  if (kind !== '') params.set('kind', kind);
  if (sort !== null) {
    params.set('sort', sort.column === 'state' ? 'status' : sort.column);
    const turned = sort.direction === 'asc' ? 'desc' : 'asc';
    params.set('dir', sort.column === 'load' ? turned : sort.direction);
  }
  return `${WHOLE_FLEET}?${params.toString()}`;
}

/** The page of one device (`part=device`): the device and the first `limit` VMs of each group in `state` ('' for
 *  any). */
export function deviceTarget(device: string, state: string, limit: number): string {
  const params = new URLSearchParams({ part: 'device', device, limit: String(limit) });
  if (state !== '') params.set('state', state);
  return `${WHOLE_FLEET}?${params.toString()}`;
}

/** `GET /v1/platform/fleet`, whole or the part of `target` (`forbidden` for anyone but a platform admin). */
export async function readFleet(client: Client, target: string = WHOLE_FLEET): Promise<Fleet> {
  return parseFleet(await client.request('GET', target));
}

// --- groups ---

export interface VmGroupEntry {
  readonly group: VmGroup;
  /** The hub's count of the device's VMs in the group. */
  readonly count: number;
  /** The hub's number of them in the state asked for. */
  readonly total: number;
  /** One of them needs attention, whatever its state (the hub's word). */
  readonly attention: boolean;
  /** The first ones, as many as the page asked for. */
  readonly vms: readonly FleetVm[];
}

/** The groups of one device's VMs as its page reads them (`deviceTarget`; every group, empty ones too), each with its
 *  first VMs in the hub's order. */
export function groupsOf(fleet: Fleet, device: FleetDevice): VmGroupEntry[] {
  const mine = fleet.vms.filter((item) => item.device_id === device.device_id);
  return GROUPS.map((group) => ({
    group,
    count: device.group_counts[group],
    total: fleet.groups?.[group].total ?? device.group_counts[group],
    attention: fleet.groups?.[group].attention ?? false,
    vms: mine.filter((item) => item.group === group),
  }));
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
export function orgName(fleet: Pick<Fleet, 'orgs'>, names: KnownNames, orgId: string): OrgName {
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

// --- retirement (ADR-1006) ---
//
// A platform operator retires a device that will never return: `POST /v1/platform/devices/{device}/retire` with the
// reason and the device ID again as `confirm`. Only an offline device can be retired (`409 conflict` with the reason
// `device_online`, read here as the code `device_online`). The answer names what the hub cannot sign itself (`owed`):
// the platform root's decertification of a platform device, or the removal of an org device by an admin of its org.

/** The feature switch of the retirement (`GET /v1/config`, `features`). */
export const DEVICE_RETIREMENT = 'device_retirement';

/** The reason is one line of at most this many characters (the hub's rule of the pause reason). */
export const RETIRE_REASON_MAX = 200;

// one line without control characters and with at least one character that is not a space (`REASON_PATTERN` of the
// hub, `common.json#/$defs/placement_pause_reason`)
// eslint-disable-next-line no-control-regex -- control characters are exactly what the hub refuses
const REASON = /^[^\u0000-\u001f\u007f]*[^\u0000- \u007f][^\u0000-\u001f\u007f]*$/u;

/** The reason passes the hub's rule: 1 to `RETIRE_REASON_MAX` characters (code points), one line, not only spaces. */
export function retireReasonValid(input: string): boolean {
  const length = [...input].length;
  return length >= 1 && length <= RETIRE_REASON_MAX && REASON.test(input);
}

/** What the hub cannot do itself and names in its answer. */
export interface RetireOwed {
  /** The platform root must still append `device_decertify` for this platform device. */
  readonly platform_decertify: boolean;
  /** The organizations whose admin must still remove this org device. */
  readonly org_removal: readonly string[];
}

/** The answer of the retirement (the same form for a first retirement and a repeat, `changed` false). */
export interface Retired {
  readonly device_id: string;
  readonly changed: boolean;
  readonly retired: DeviceRetirement;
  readonly kind: 'platform' | 'org';
  readonly owner_org: string | null;
  readonly owed: RetireOwed;
}

function owedOf(value: unknown): RetireOwed | null {
  if (!isRecord(value) || typeof value.platform_decertify !== 'boolean') return null;
  if (!Array.isArray(value.org_removal) || !value.org_removal.every(isText)) return null;
  return { platform_decertify: value.platform_decertify, org_removal: value.org_removal };
}

/** The answer of the retirement when it is well-formed, else null. */
export function readRetired(body: unknown): Retired | null {
  if (!isRecord(body) || !isText(body.device_id) || typeof body.changed !== 'boolean') return null;
  if (!isDeviceRetirement(body.retired) || (body.kind !== 'platform' && body.kind !== 'org')) return null;
  const owed = owedOf(body.owed);
  if (!isTextOrNull(body.owner_org) || owed === null) return null;
  return {
    device_id: body.device_id,
    changed: body.changed,
    retired: { at: body.retired.at, by: body.retired.by, reason: body.retired.reason },
    kind: body.kind,
    owner_org: body.owner_org,
    owed,
  };
}

/**
 * Retires `device` for good with the operator's reason; the hub's answer. A refusal keeps its code (`forbidden`,
 * `not_found`, `request_invalid`), an online device is `device_online`, an answer that is malformed or names another
 * device is `unavailable`.
 */
export async function retireDevice(client: Client, device: string, reason: string): Promise<Retired> {
  let body: unknown;
  try {
    body = await client.request('POST', `/v1/platform/devices/${encodeURIComponent(device)}/retire`, {
      body: { reason, confirm: device },
    });
  } catch (error) {
    if (
      error instanceof HubError &&
      error.code === 'conflict' &&
      isRecord(error.detail) &&
      error.detail.reason === 'device_online'
    ) {
      throw new HubError('device_online', error.status, error.detail);
    }
    throw error;
  }
  const retired = readRetired(body);
  if (retired === null || retired.device_id !== device) throw new HubError('unavailable', 200);
  return retired;
}

/** The platform root's command that decertifies a retired platform device (runbooks/device-certification.md). */
export const decertifyCommand = (hub: string, device: string): string =>
  `agent-hub platform decertify --key-file <root-key-file> --hub ${hub} --device ${device}`;
