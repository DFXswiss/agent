// U-WEB-platform-fleet (calm pages, ADR-796): how the platform overview is presented – the catalog key of a VM's
// state, what makes a VM, a group or a device need attention, the figures the page opens with (the hub's counts) and
// the orders of the devices.
import { describe, expect, it } from 'vitest';
import { type FleetDevice, groupsOf, parseFleet } from '../../../src/core/platform/fleet';
import {
  DEVICE_SORTS,
  deviceNeedsAttention,
  deviceOrder,
  fleetCounts,
  groupNeedsAttention,
  NUMERIC_SORTS,
  VM_STATES,
  vmCount,
  vmNeedsAttention,
  vmStateKey,
} from '../../../src/core/platform/fleet-view';
import { DEVICE, deviceJson, GIB, NO_GROUPS, sample, vmJson } from './fleet-fixtures';

const OTHER = '01930014-0000-7000-8000-000000000015';
const THIRD = '01930014-0000-7000-8000-000000000016';

const pressed = {
  ...sample('2026-12-01T10:00:00.000Z'),
  guest_mem_total_bytes: 8 * GIB,
  guest_mem_available_bytes: GIB,
  guest_mem_available_share: 0.125,
  mem_reserve_bytes: 820 * 2 ** 20,
  swap_total_bytes: 0,
  mem_psi_some_avg10: 0.42,
  mem_psi_some_avg60: 0.13,
  mem_psi_full_avg10: 0,
  mem_psi_full_avg60: 0,
  oom_kills: 0,
  mem_state: 'tight',
  mem_alarms: ['pressure'],
};

const fleet = parseFleet({
  devices: [
    deviceJson({ group_counts: { ...NO_GROUPS, agent: 2, pool: 1, broken: 1 } }),
    deviceJson({
      device_id: OTHER,
      online: false,
      capacity_low: true,
      cpu_share: null,
      latest: null,
      group_counts: { ...NO_GROUPS, broken: 2 },
    }),
    deviceJson({ device_id: THIRD, cpu_share: 0.5, latest: sample('2026-12-01T10:00:00.000Z', { mem_share: 0.2 }) }),
  ],
  vms: [
    vmJson('vm-1', { latest: pressed }),
    vmJson('vm-2'),
    vmJson('vm-3', { kind: 'pool', state: 'pool', group: 'pool' }),
    vmJson('vm-4', { state: 'stopped', broken: true, group: 'broken' }),
  ],
  orgs: [],
  summary: { devices: 12, online: 11, vms: 40, memory_alarms: 3 },
});
const [first, second, third] = fleet.devices as [FleetDevice, FleetDevice, FleetDevice];

describe('the state of a VM in words', () => {
  it('takes the names of the monitoring for the states it knows and one word for every other', () => {
    expect(VM_STATES.map(vmStateKey)).toEqual(VM_STATES.map((state) => `monitoring.vm-state.${state}`));
    expect(vmStateKey('running')).toBe('monitoring.vm-state.running');
    expect(vmStateKey('hibernating')).toBe('platform-fleet.vm.state.other');
  });
});

describe('what needs attention', () => {
  it('a VM that was set aside or whose memory raised an alarm', () => {
    expect(fleet.vms.map(vmNeedsAttention)).toEqual([true, false, false, true]);
  });

  it('a group that holds a VM set aside by the hub’s count, or a listed VM that needs attention', () => {
    const groups = groupsOf(fleet, first);
    expect(groups.map((entry) => [entry.group, groupNeedsAttention(entry)])).toEqual([
      ['agent', true],
      ['pool', false],
      ['work', false],
      ['ci', false],
      ['stopped', false],
      ['broken', true],
    ]);
    // the hub counts VMs set aside it did not list (a cut answer): the group still needs attention
    expect(groupNeedsAttention(groupsOf(fleet, second).at(-1)!)).toBe(true);
    expect(groupsOf(fleet, third).some(groupNeedsAttention)).toBe(false);
  });

  it('a device that is offline, not active, unreachable, low on capacity or holds a VM set aside', () => {
    expect(fleet.devices.map(deviceNeedsAttention)).toEqual([true, true, false]);
    const device = (extra: Record<string, unknown>) =>
      parseFleet({ ...EMPTY, devices: [deviceJson(extra)] }).devices[0]!;
    expect(deviceNeedsAttention(device({}))).toBe(false);
    expect(deviceNeedsAttention(device({ online: false }))).toBe(true);
    expect(deviceNeedsAttention(device({ state: 'decertified' }))).toBe(true);
    expect(deviceNeedsAttention(device({ capacity_low: true }))).toBe(true);
    expect(deviceNeedsAttention(device({ latest: sample('2026-12-01T10:00:00.000Z', { reachable: false }) }))).toBe(
      true,
    );
    expect(deviceNeedsAttention(device({ latest: null }))).toBe(false);
  });
});

const EMPTY = { devices: [], vms: [], orgs: [], summary: { devices: 0, online: 0, vms: 0, memory_alarms: 0 } };

describe('the figures of the page', () => {
  it("are the hub's counts: the whole platform, the memory alarms and the VMs set aside on the listed devices", () => {
    expect(fleetCounts(fleet)).toEqual({
      devices: 12,
      online: 11,
      vms: 40,
      alarms: 3,
      broken: 3,
      attention: 6,
      low: 1,
    });
    expect(fleetCounts(parseFleet(EMPTY))).toEqual({
      devices: 0,
      online: 0,
      vms: 0,
      alarms: 0,
      broken: 0,
      attention: 0,
      low: 0,
    });
    expect(fleet.devices.map(vmCount)).toEqual([4, 2, 0]);
  });
});

describe('the orders of the devices', () => {
  const name = (device: FleetDevice) => ({ [DEVICE]: 'beta', [OTHER]: 'Alpha', [THIRD]: 'gamma' })[device.device_id]!;
  const order = (column: (typeof DEVICE_SORTS)[number]) =>
    [...fleet.devices].sort(deviceOrder(column, name, 'en')).map((device) => device.device_id);

  it('are ascending: by name, by state with the ones that need attention first, by VMs and by the shares', () => {
    expect(order('name')).toEqual([OTHER, DEVICE, THIRD]);
    // both need attention: the online one before the offline one, then the one that is fine
    expect(order('state')).toEqual([DEVICE, OTHER, THIRD]);
    expect(order('vms')).toEqual([THIRD, OTHER, DEVICE]);
    // a device without a share before every other
    expect(order('cpu')).toEqual([OTHER, DEVICE, THIRD]);
    expect(order('memory')).toEqual([OTHER, THIRD, DEVICE]);
    expect(first.cpu_share).toBeCloseTo(0.0625);
    expect(second.latest).toBeNull();
    expect(third.latest?.mem_share).toBe(0.2);
  });

  it('names the columns that hold a number', () => {
    expect(DEVICE_SORTS).toEqual(['name', 'state', 'vms', 'cpu', 'memory']);
    expect(NUMERIC_SORTS).toEqual(['vms', 'cpu', 'memory']);
  });
});
