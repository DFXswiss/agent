// Choosing device and VM (06-web.md sections 4.1, 4.4, 7.3; 03-api.md sections 4.5, 4.6; ADR-075 sections 6, 7).
//
// - `loadWorkgroupDevices`: `GET /v1/workgroups/{wg}` – the devices assigned to the workgroup (directly or through
//   the organization) with presence, capacity and the workgroup's live VMs, and `default_stale` (`stale`): a default
//   device stored before rule E-78, which the hub no longer applies (KONZEPT E-58: this client never re-checks it).
//   Display data only: no client chooses a device (rules E-78 and E-79; only a platform operator places a single task,
//   with the agent tool); keys are never derived from it. With `outdated` the hub names the first outdated VMs of the
//   workgroup alone, on their devices, and the number of all (LISTS-ADMIN): what a row of the workgroups shows.
// - `setWorkgroupPlacement`: `PUT /v1/workgroups/{wg}/placement` (writers; `null` = automatic, the only value the hub
//   accepts), with the test workgroup's "a VM of its own per task" (`vm_per_task`, ADR-112) when given.
// - `setTaskPlacement`: `PUT /v1/tasks/{task}/placement` – "Choose automatically" of a task that still waits for a
//   device chosen before rule E-78 (`placement_full`, `placement_offline`); the answered task row enters the `tasks`
//   slice.
// Which waiting task offers "Choose automatically" the hub says on the task row (`waiting_action`, contracts/changes/
// ATTENTION-STATE.md); the client derives it from no reason.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { isTaskRow, putTasks, type SessionRow, type TaskRow } from '../store/slices/tasks';
import { type Capacity, isCapacity } from '../org/devices';
import { withNameHint } from '../org/name-hint';
import type { TasksContext } from './pull';
import { upgradeOf, type VmUpgrade } from './vmswitch';
import { checkVmSize } from '../vmsize';

/** A chosen device and optionally one of its VMs (`null` VM = any VM of the device). */
export interface Placement {
  readonly device_id: string;
  readonly vm_id: string | null;
}

/** A live VM of the workgroup on a device with its occupying sessions (`vm_load`); `upgrade` only while the device
 * reports it outdated (ADR-093 section 3). */
export interface VmLoad {
  readonly vm_id: string;
  readonly state: string;
  readonly sessions: number;
  readonly upgrade?: VmUpgrade;
}

/** A device of the workgroup (`device_ref`). */
export interface WorkgroupDevice {
  readonly device_id: string;
  readonly kind: string;
  readonly online: boolean;
  readonly capacity: Capacity | null;
  readonly assigned_via: 'workgroup' | 'org';
  readonly vms: readonly VmLoad[];
  /** The hardware name the device's runner proposed (`nameHint`), absent while none is known. */
  readonly name_hint?: string;
}

/** What `GET /v1/workgroups/{wg}` says about the workgroup's devices; `effective`: the hub's `effective_placement`, the
 * placement new tasks get (null: automatic, always since rule E-78; shown as the hub serves it, never derived);
 * `stale`: the hub's `default_stale`, a default device stored before rule E-78 that it no longer applies (the client
 * decides nothing of it, KONZEPT E-58); `vmPerTask`: a test workgroup whose every task runs in a fresh VM of its own
 * (ADR-112; false from an older hub). */
export interface WorkgroupDevices {
  readonly devices: readonly WorkgroupDevice[];
  readonly effective: Placement | null;
  readonly stale: boolean;
  readonly vmPerTask: boolean;
  /** The cores of the workgroup's session VM (`session_vm_cpus`, ADR-1085 D5) as the hub sends them; null from an
   *  older hub or for a malformed value. */
  readonly sessionVmCpus: number | null;
  /** How many outdated VMs the workgroup has as the hub says it in an answer to `outdated`, more than `devices` names;
   *  null in any other answer: this client counts nothing (KONZEPT E-101). */
  readonly outdatedTotal: number | null;
  /** Whether the workgroup has more outdated VMs than `devices` names, as the hub says it in an answer to `outdated`,
   *  also while it names no number; false in any other answer. */
  readonly outdatedMore: boolean;
}

const count = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

/** A well-formed placement, else null. */
export function placementOf(value: unknown): Placement | null {
  if (!isRecord(value) || typeof value.device_id !== 'string') return null;
  const vm = typeof value.vm_id === 'string' ? value.vm_id : null;
  return { device_id: value.device_id, vm_id: vm };
}

const vmOf = (value: unknown): VmLoad | null => {
  if (!isRecord(value) || typeof value.vm_id !== 'string' || typeof value.state !== 'string') return null;
  if (!count(value.sessions)) return null;
  const upgrade = upgradeOf(value.upgrade);
  return {
    vm_id: value.vm_id,
    state: value.state,
    sessions: value.sessions,
    ...(upgrade === null ? {} : { upgrade }),
  };
};

const deviceOf = (value: unknown): WorkgroupDevice | null => {
  if (!isRecord(value) || typeof value.device_id !== 'string') return null;
  const vms = Array.isArray(value.vms) ? value.vms.map(vmOf).filter((vm) => vm !== null) : [];
  return {
    device_id: value.device_id,
    kind: typeof value.kind === 'string' ? value.kind : 'org',
    online: value.online === true,
    capacity: isCapacity(value.capacity) ? value.capacity : null,
    assigned_via: value.assigned_via === 'org' ? 'org' : 'workgroup',
    vms: vms.sort((a, b) => Number(a.vm_id > b.vm_id) - Number(a.vm_id < b.vm_id)),
    ...withNameHint(value.name_hint),
  };
};

/** `GET /v1/workgroups/{wg}`: the devices (malformed rows dropped), `effective_placement`, `default_stale` and
 * `vm_per_task`; with `outdated` only that many outdated VMs. */
export async function loadWorkgroupDevices(
  context: Pick<TasksContext, 'client'>,
  wg: string,
  outdated?: number,
): Promise<WorkgroupDevices> {
  const path = `/v1/workgroups/${encodeURIComponent(wg)}`;
  const body = await context.client.request('GET', outdated === undefined ? path : `${path}?outdated=${outdated}`);
  if (!isRecord(body) || !Array.isArray(body.devices)) throw new HubError('unavailable', 200);
  const devices = body.devices.map(deviceOf).filter((device) => device !== null);
  return {
    devices,
    effective: placementOf(body.effective_placement),
    stale: body.default_stale === true,
    vmPerTask: body.vm_per_task === true,
    sessionVmCpus: count(body.session_vm_cpus) && body.session_vm_cpus > 0 ? body.session_vm_cpus : null,
    outdatedTotal: count(body.outdated_total) ? body.outdated_total : null,
    outdatedMore: body.outdated_more === true,
  };
}

/** The request body of the `PUT …/placement` routes (`null` = automatic). */
export const placementBody = (placement: Placement | null) => ({
  device_id: placement?.device_id ?? null,
  vm_id: placement?.vm_id ?? null,
});

/** `PUT /v1/workgroups/{wg}/placement` with no device (the only form the hub accepts, rule E-78; it clears a default
 * stored before); returns the stored default. `vmPerTask` (ADR-112) and `sessionVmCpus` (ADR-1085 D5, admins of the
 * organization; a size off the list is refused `vm_size_invalid` before anything is sent) are sent only when given. */
export async function setWorkgroupPlacement(
  context: Pick<TasksContext, 'client'>,
  wg: string,
  vmPerTask?: boolean,
  sessionVmCpus?: number,
): Promise<Placement | null> {
  let size: Record<string, number> = {};
  if (sessionVmCpus !== undefined) {
    const checked = checkVmSize(sessionVmCpus);
    if (!checked.ok) throw new HubError(checked.code, 400);
    size = { session_vm_cpus: checked.cpus };
  }
  const answer = await context.client.request('PUT', `/v1/workgroups/${encodeURIComponent(wg)}/placement`, {
    body: { ...placementBody(null), ...(vmPerTask === undefined ? {} : { vm_per_task: vmPerTask }), ...size },
  });
  if (!isRecord(answer) || !Object.hasOwn(answer, 'placement')) throw new HubError('unavailable', 200);
  return placementOf(answer.placement);
}

/** `PUT /v1/tasks/{task}/placement`; the answered task row enters the store (not after a sign-out). */
export async function setTaskPlacement(
  context: Pick<TasksContext, 'client' | 'store'>,
  task: string,
  placement: Placement | null,
): Promise<TaskRow> {
  const generation = context.store.generation;
  const answer = await context.client.request('PUT', `/v1/tasks/${encodeURIComponent(task)}/placement`, {
    body: placementBody(placement),
  });
  if (!isRecord(answer) || !isTaskRow(answer.task)) throw new HubError('unavailable', 200);
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation !== generation) return answer.task;
  putTasks(context.store, [answer.task]);
  return answer.task;
}

/** The chosen device and VM of a task row (absent or malformed: null). */
export const taskPlacement = (task: TaskRow): Placement | null => placementOf(task.placement);

/** The VM of a session row (null before `vm_ready` or from an older hub). */
export const sessionVm = (row: SessionRow): string | null => (typeof row.vm_id === 'string' ? row.vm_id : null);
