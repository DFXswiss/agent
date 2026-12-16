// How the platform overview of devices and VMs (`fleet.ts`, 06-web.md section 7.6) is presented as a calm page
// (ADR-796): the figures the page opens with, what makes a device, a VM or a group of VMs need attention, the catalog
// key of a VM's state, and the orders of the devices. Only presentation: every count, share and group is the hub's
// (rule E-58).
import { vmMemory } from '../monitoring/memory';
import { type Fleet, type FleetDevice, type FleetVm, GROUPS, type VmGroupEntry } from './fleet';

/** The states of a VM the monitoring names (`monitoring.vm-state.*`); any other state is named as "another state",
 *  never shown as its code. */
export const VM_STATES = ['pool', 'assigning', 'running', 'stopping', 'stopped', 'deleted'] as const;

/** The catalog key of a VM's state in words. */
export const vmStateKey = (state: string): string =>
  (VM_STATES as readonly string[]).includes(state) ? `monitoring.vm-state.${state}` : 'platform-fleet.vm.state.other';

/** A VM needs attention: it was set aside after a failed restart, or its fresh memory sample raised an alarm (below
 *  the reserve, memory pressure, a process ended for lack of memory: 08-monitoring.md section 1.1). */
export const vmNeedsAttention = (vm: FleetVm): boolean => vm.broken || (vmMemory(vm.latest)?.alarms.length ?? 0) > 0;

/** A group of a device's VMs needs attention: it holds a VM set aside (the hub's count) or a listed VM that does. */
export const groupNeedsAttention = (entry: VmGroupEntry): boolean =>
  (entry.group === 'broken' && entry.count > 0) || entry.vms.some(vmNeedsAttention);

/** The listed VMs of a device as the hub counts them, over all groups. */
export const vmCount = (device: FleetDevice): number =>
  GROUPS.reduce((sum, group) => sum + device.group_counts[group], 0);

/** A device needs attention: it is offline or not certified, its hub cannot reach it, its capacity is low, or it
 *  holds a VM set aside. */
export const deviceNeedsAttention = (device: FleetDevice): boolean =>
  !device.online ||
  device.state !== 'active' ||
  device.latest?.reachable === false ||
  device.capacity_low ||
  device.group_counts.broken > 0;

/** The figures the page opens with (rule E-58: each a value of the hub or a number of its rows, no sum of the page's
 *  own): the hub's counts of the whole platform – the inventory of VMs (`vms`) apart from the work they carry now
 *  (`activeVms`, `activeSessions`) and the paused devices apart from the online ones –, its count of the VMs with a
 *  memory alarm (`summary.memory_alarms`, the figure "VMs that need attention" the page always showed), and the listed
 *  devices the hub flags as low on capacity. A figure an older hub does not send is null ("not known"). */
export interface FleetCounts {
  readonly devices: number;
  readonly online: number;
  readonly paused: number | null;
  readonly vms: number;
  readonly activeVms: number | null;
  readonly activeSessions: number | null;
  readonly alarms: number;
  /** The listed devices whose capacity is low (the hub's flag `capacity_low`). */
  readonly low: number;
}

export function fleetCounts(fleet: Fleet): FleetCounts {
  const { devices, online, paused, vms, memory_alarms: alarms } = fleet.summary;
  return {
    devices,
    online,
    paused,
    vms,
    activeVms: fleet.summary.active_vms,
    activeSessions: fleet.summary.active_sessions,
    alarms,
    low: fleet.devices.filter((device) => device.capacity_low).length,
  };
}

/** The columns the device list may be ordered by. */
export const DEVICE_SORTS = ['name', 'state', 'active', 'vms', 'cpu', 'memory'] as const;
export type DeviceSort = (typeof DEVICE_SORTS)[number];

/** The columns that hold a number: a person orders them with the most first. */
export const NUMERIC_SORTS: readonly DeviceSort[] = ['active', 'vms', 'cpu', 'memory'];

/** The ascending order of the devices by a column: by name as the page shows it, by state (the ones that need
 *  attention first, then online before offline, then open before paused), by the hub's active work (its sessions,
 *  then its VMs; a device whose work the hub did not send before every other), by their VMs, and by the hub's shares
 *  of CPU and memory (a device without a share before every other). */
export function deviceOrder(
  column: DeviceSort,
  name: (device: FleetDevice) => string,
  locale: string,
): (a: FleetDevice, b: FleetDevice) => number {
  const share = (value: number | null | undefined) => value ?? -1;
  const state = (device: FleetDevice) =>
    (deviceNeedsAttention(device) ? 0 : 1) * 4 + (device.online ? 0 : 1) * 2 + (device.pause === null ? 0 : 1);
  const active = (a: FleetDevice, b: FleetDevice) =>
    (a.active?.sessions ?? -1) - (b.active?.sessions ?? -1) || (a.active?.vms ?? -1) - (b.active?.vms ?? -1);
  const orders: Readonly<Record<DeviceSort, (a: FleetDevice, b: FleetDevice) => number>> = {
    name: (a, b) => name(a).localeCompare(name(b), locale),
    state: (a, b) => state(a) - state(b),
    active,
    vms: (a, b) => vmCount(a) - vmCount(b),
    cpu: (a, b) => share(a.cpu_share) - share(b.cpu_share),
    memory: (a, b) => share(a.latest?.mem_share) - share(b.latest?.mem_share),
  };
  return orders[column];
}

// --- the name of a device ---
//
// A device is named by the label its organization gave it (`device.profile`, decrypted by the admin's own client from
// verified events: `KnownNames.devices`), else by the hardware name the runner proposed (`name_hint`, the same for every
// device of one model), else it has none the admin may read. Several devices can then read the same ("Mac mini"), and
// a device without a name reads like every other one. So a name that is missing, or that more than one listed device
// shows (without regard to case and surrounding spaces), gets the shortest end of the device's ID that no other listed
// device's ID ends with (at least `ID_TAIL_MIN` characters): the same ID the copy control of the row hands out, never a
// name the hub or the admin does not know. The end of the ID, not its start: the start of a UUIDv7 is its time, which
// devices enrolled close together share.

/** Where the shown name of a device comes from. */
export type DeviceNameSource = 'label' | 'hint' | 'none';

export interface DeviceName {
  /** The label or the hardware name; null when the admin's client knows none. */
  readonly base: string | null;
  readonly source: DeviceNameSource;
  /** The end of the device's ID that tells it apart, null when its name alone does. */
  readonly tail: string | null;
}

/** The fewest characters of the end of an ID that tell a device apart. */
export const ID_TAIL_MIN = 4;

const compact = (id: string): string => id.replace(/-/g, '').toLowerCase();
const same = (name: string): string => name.trim().toLocaleLowerCase();

/** The shortest end of `id` (at least `ID_TAIL_MIN` characters, without dashes) that no other of `ids` ends with. */
export function idTail(id: string, ids: readonly string[]): string {
  const own = compact(id);
  const others = ids.map(compact).filter((other) => other !== own);
  for (let length = Math.min(ID_TAIL_MIN, own.length); length < own.length; length += 1) {
    const tail = own.slice(-length);
    if (!others.some((other) => other.endsWith(tail))) return tail;
  }
  return own;
}

/** The name of every listed device (module comment), by device ID. */
export function deviceNames(
  devices: readonly FleetDevice[],
  labels: ReadonlyMap<string, string>,
): ReadonlyMap<string, DeviceName> {
  const bases = devices.map((device): Omit<DeviceName, 'tail'> => {
    const label = labels.get(device.device_id)?.trim() ?? '';
    if (label !== '') return { base: label, source: 'label' };
    const hint = device.name_hint?.trim() ?? '';
    return hint === '' ? { base: null, source: 'none' } : { base: hint, source: 'hint' };
  });
  const seen = new Map<string, number>();
  for (const { base } of bases) if (base !== null) seen.set(same(base), (seen.get(same(base)) ?? 0) + 1);
  const ids = devices.map((device) => device.device_id);
  return new Map(
    devices.map((device, index) => {
      const { base, source } = bases[index]!;
      const ambiguous = base === null || (seen.get(same(base)) ?? 0) > 1;
      return [device.device_id, { base, source, tail: ambiguous ? idTail(device.device_id, ids) : null }];
    }),
  );
}
