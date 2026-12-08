// How the platform overview of devices and VMs (`fleet.ts`, 06-web.md section 7.6) is presented as a calm page
// (ADR-796): the figures the page opens with, what makes a device, a VM or a group of VMs need attention, the catalog
// key of a VM's state, and the orders of the devices. Only presentation: every count, share and group is the hub's;
// what is added up here are the hub's own counts.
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

/** The figures the page opens with: the hub's counts of the whole platform, and the VMs that need attention – the
 *  hub's count of memory alarms and its counts of the VMs set aside on the listed devices. */
export interface FleetCounts {
  readonly devices: number;
  readonly online: number;
  readonly vms: number;
  readonly alarms: number;
  readonly broken: number;
  readonly attention: number;
  /** The listed devices whose capacity is low. */
  readonly low: number;
}

export function fleetCounts(fleet: Fleet): FleetCounts {
  const broken = fleet.devices.reduce((sum, device) => sum + device.group_counts.broken, 0);
  const { devices, online, vms, memory_alarms: alarms } = fleet.summary;
  return {
    devices,
    online,
    vms,
    alarms,
    broken,
    attention: alarms + broken,
    low: fleet.devices.filter((device) => device.capacity_low).length,
  };
}

/** The columns the device list may be ordered by. */
export const DEVICE_SORTS = ['name', 'state', 'vms', 'cpu', 'memory'] as const;
export type DeviceSort = (typeof DEVICE_SORTS)[number];

/** The columns that hold a number: a person orders them with the most first. */
export const NUMERIC_SORTS: readonly DeviceSort[] = ['vms', 'cpu', 'memory'];

/** The ascending order of the devices by a column: by name as the page shows it, by state (the ones that need
 *  attention first, then online before offline), by their VMs, and by the hub's shares of CPU and memory (a device
 *  without a share before every other). */
export function deviceOrder(
  column: DeviceSort,
  name: (device: FleetDevice) => string,
  locale: string,
): (a: FleetDevice, b: FleetDevice) => number {
  const share = (value: number | null | undefined) => value ?? -1;
  const state = (device: FleetDevice) => (deviceNeedsAttention(device) ? 0 : 1) * 2 + (device.online ? 0 : 1);
  const orders: Readonly<Record<DeviceSort, (a: FleetDevice, b: FleetDevice) => number>> = {
    name: (a, b) => name(a).localeCompare(name(b), locale),
    state: (a, b) => state(a) - state(b),
    vms: (a, b) => vmCount(a) - vmCount(b),
    cpu: (a, b) => share(a.cpu_share) - share(b.cpu_share),
    memory: (a, b) => share(a.latest?.mem_share) - share(b.latest?.mem_share),
  };
  return orders[column];
}
