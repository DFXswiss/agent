// U-WEB-platform-fleet (calm pages, ADR-796): how the platform overview is presented – the catalog key of a VM's
// state, what makes a VM, a group or a device need attention, the figures the page opens with (the hub's counts) and
// the orders of the devices.
import { describe, expect, it } from 'vitest';
import { type FleetDevice, groupsOf, parseFleet } from '../../../src/core/platform/fleet';
import {
  DEVICE_SORTS,
  deviceNames,
  deviceNeedsAttention,
  ID_TAIL_MIN,
  idTail,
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
  summary: { devices: 12, online: 11, paused: 2, vms: 40, memory_alarms: 3, active_vms: 9, active_sessions: 14 },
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
  it("are the hub's (rule E-58): its summary, and the listed devices it flags as low on capacity – no sum", () => {
    // three VMs are set aside on the listed devices: they are not added to the hub's count of memory alarms
    expect(fleetCounts(fleet)).toEqual({
      devices: 12,
      online: 11,
      paused: 2,
      vms: 40,
      activeVms: 9,
      activeSessions: 14,
      alarms: 3,
      low: 1,
    });
    // an older hub counts no paused devices and no active work: not known, never zero
    expect(fleetCounts(parseFleet(EMPTY))).toEqual({
      devices: 0,
      online: 0,
      paused: null,
      vms: 0,
      activeVms: null,
      activeSessions: null,
      alarms: 0,
      low: 0,
    });
    expect(fleet.devices.map(vmCount)).toEqual([4, 2, 0]);
  });

  it('keep the inventory apart from the work: stopped, pool and set aside VMs are counted in the VMs only', () => {
    // the owner's case: a device with 1 busy agent VM, 5 in the reserve, 3 stopped and 2 set aside
    const counted = parseFleet({
      ...EMPTY,
      devices: [
        deviceJson({
          group_counts: { ...NO_GROUPS, agent: 1, pool: 5, stopped: 3, broken: 2 },
          active: { sessions: 2, vms: 1 },
        }),
      ],
      summary: { devices: 1, online: 1, paused: 0, vms: 11, memory_alarms: 0, active_vms: 1, active_sessions: 2 },
    });
    expect(vmCount(counted.devices[0]!)).toBe(11);
    expect(counted.devices[0]!.active).toEqual({ sessions: 2, vms: 1 });
    expect(fleetCounts(counted)).toMatchObject({ vms: 11, activeVms: 1, activeSessions: 2 });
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
    expect(DEVICE_SORTS).toEqual(['name', 'state', 'active', 'vms', 'cpu', 'memory']);
    expect(NUMERIC_SORTS).toEqual(['active', 'vms', 'cpu', 'memory']);
  });

  it('orders by the active work – sessions, then VMs, a device without the hub’s figure first – and a paused device after an open one', () => {
    const pause = { at: '2026-12-16T08:00:00.000Z', by: DEVICE, reason: 'maintenance' };
    const listed = parseFleet({
      ...EMPTY,
      devices: [
        deviceJson({ active: { sessions: 2, vms: 2 }, pause }),
        deviceJson({ device_id: OTHER, active: { sessions: 2, vms: 1 } }),
        deviceJson({ device_id: THIRD }),
      ],
    }).devices;
    const sorted = (column: (typeof DEVICE_SORTS)[number]) =>
      [...listed].sort(deviceOrder(column, () => '', 'en')).map((device) => device.device_id);
    expect(sorted('active')).toEqual([THIRD, OTHER, DEVICE]);
    // all three are fine and online: the open ones before the paused one
    expect(sorted('state')).toEqual([OTHER, THIRD, DEVICE]);
  });
});

describe('the name of a device', () => {
  const ids = [DEVICE, OTHER, THIRD, '01930014-0000-7000-8000-000000010014'];
  const listed = (extra: Record<string, unknown>[]) =>
    parseFleet({ ...EMPTY, devices: extra.map((item, index) => deviceJson({ device_id: ids[index], ...item })) })
      .devices;

  it('is the label the admin decrypts, alone while no other listed device shows the same', () => {
    const devices = listed([{}, { name_hint: 'Mac mini M4' }]);
    const shown = deviceNames(devices, new Map([[DEVICE, ' Office studio ']]));
    expect(shown.get(DEVICE)).toEqual({ base: 'Office studio', source: 'label', tail: null });
    expect(shown.get(OTHER)).toEqual({ base: 'Mac mini M4', source: 'hint', tail: null });
  });

  it('carries the shortest end of its ID where the hardware name or a label repeats, without regard to case', () => {
    // the owner's case: several devices of one model read the same hardware name
    const devices = listed([{ name_hint: 'Mac mini M4' }, { name_hint: 'mac mini m4 ' }, {}, {}]);
    const labels = new Map([
      [THIRD, 'Rack A'],
      [ids[3]!, 'rack a'],
    ]);
    const shown = deviceNames(devices, labels);
    expect([...shown.values()].map((name) => [name.source, name.tail])).toEqual([
      // the first and the fourth device end alike for four characters: one more tells them apart
      ['hint', '00014'],
      ['hint', '0015'],
      ['label', '0016'],
      ['label', '10014'],
    ]);
    // a label that changes so that it no longer repeats loses the tail, and its twin with it
    const renamed = deviceNames(devices, new Map([...labels, [ids[3]!, 'Rack B']]));
    expect([renamed.get(THIRD)!.tail, renamed.get(ids[3]!)]).toEqual([
      null,
      { base: 'Rack B', source: 'label', tail: null },
    ]);
  });

  it('carries the end of its ID when the admin reads no name at all, also for a single device', () => {
    const devices = listed([{ name_hint: undefined }, { name_hint: '  ' }]);
    const shown = deviceNames(devices, new Map([[OTHER, '   ']]));
    expect(shown.get(DEVICE)).toEqual({ base: null, source: 'none', tail: '0014' });
    expect(shown.get(OTHER)).toEqual({ base: null, source: 'none', tail: '0015' });
    expect(deviceNames(listed([{ name_hint: undefined }]), new Map()).get(DEVICE)!.tail).toBe('0014');
  });

  it('takes the end of the ID, never its start, which devices enrolled together share', () => {
    expect(idTail('0193aaaa-0000-7000-8000-00000000abcd', ['0193aaaa-0000-7000-8000-00000000abcd'])).toBe('abcd');
    expect(idTail('0193AAAA-0000-7000-8000-0000000ABCDE', ['0193aaaa-0000-7000-8000-0000000fbcde'])).toBe('abcde');
    // an ID shorter than the least tail is the tail; an ID every other one ends with is shown whole
    expect(idTail('ab', ['xab'])).toBe('ab');
    expect(idTail('dcba', ['abcdcba'])).toBe('dcba');
    expect(idTail('xdcba', ['zxdcba'])).toBe('xdcba');
    expect(ID_TAIL_MIN).toBe(4);
  });
});
