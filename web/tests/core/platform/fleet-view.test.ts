// U-WEB-platform-fleet (calm pages, ADR-796): how the platform overview is presented – the catalog key of a VM's
// state, what makes a VM, a group or a device need attention, the figures the page opens with (the hub's counts) and
// the orders of the devices.
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { type FleetDevice, groupsOf, parseFleet } from '../../../src/core/platform/fleet';
import {
  DEVICE_SORTS,
  deviceNames,
  deviceNeedsAttention,
  deviceOrder,
  fleetCounts,
  FULL_LIST_SORTS,
  groupNeedsAttention,
  hardwareHint,
  hardwareOf,
  hardwareTotals,
  hostValues,
  LANDING_SORTS,
  NOT_MEASURED,
  NUMERIC_SORTS,
  shortLabel,
  VM_STATES,
  vmCount,
  vmNeedsAttention,
  vmStateKey,
} from '../../../src/core/platform/fleet-view';
import { DEVICE, deviceJson, GIB, loadJson, NO_GROUPS, sample, statusJson, vmJson } from './fleet-fixtures';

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
      status: statusJson('offline', [{ code: 'offline' }, { code: 'capacity_low' }]),
      load_use: null,
      group_counts: { ...NO_GROUPS, broken: 2 },
    }),
    deviceJson({
      device_id: THIRD,
      cpu_share: 0.5,
      latest: sample('2026-12-01T10:00:00.000Z', { mem_share: 0.2 }),
      load_use: loadJson(20, 'cpu'),
    }),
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
      ['test_run', false],
      ['stopped', false],
      ['broken', true],
    ]);
    // the hub counts VMs set aside it did not list (a cut answer): the group still needs attention
    expect(groupNeedsAttention(groupsOf(fleet, second).at(-1)!)).toBe(true);
    expect(groupsOf(fleet, third).some(groupNeedsAttention)).toBe(false);
    // the hub says that a VM of the group needs attention which the page did not read
    const entry = groupsOf(fleet, third)[0]!;
    expect(groupNeedsAttention({ ...entry, attention: true })).toBe(true);
  });

  it('a device only for its host: offline, not active, unreachable, low on capacity or its runner outdated', () => {
    // the first device holds a VM set aside and a VM with a memory alarm: VM monitoring, not its device's attention
    expect(fleet.devices.map(deviceNeedsAttention)).toEqual([false, true, false]);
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
    // KONZEPT E-89: a runner the hub judged below the minimum runner version, also an unknown one while online
    const version = (state: string, running: number | null) => ({ runner_version: { state, running, expected: 5 } });
    expect(deviceNeedsAttention(device(version('below_minimum_version', 4)))).toBe(true);
    expect(deviceNeedsAttention(device(version('below_minimum_version', null)))).toBe(true);
    expect(deviceNeedsAttention(device(version('ok', 5)))).toBe(false);
    expect(deviceNeedsAttention(device(version('ok', 6)))).toBe(false);
  });

  it('never for its VMs (08-monitoring.md section 1.2): a VM set aside or alarming leaves a healthy host calm', () => {
    const healthyHost = parseFleet({
      ...EMPTY,
      devices: [deviceJson({ group_counts: { ...NO_GROUPS, agent: 1, broken: 3 } })],
      vms: [vmJson('vm-1', { latest: pressed }), vmJson('vm-2', { state: 'stopped', broken: true, group: 'broken' })],
      summary: { devices: 1, online: 1, vms: 4, memory_alarms: 1 },
    });
    const host = healthyHost.devices[0]!;
    expect(deviceNeedsAttention(host)).toBe(false);
    // the VM drill-down still names them: both groups open on the device's page
    expect(groupsOf(healthyHost, host).map((entry) => [entry.group, groupNeedsAttention(entry)])).toEqual([
      ['agent', true],
      ['pool', false],
      ['work', false],
      ['ci', false],
      ['test_run', false],
      ['stopped', false],
      ['broken', true],
    ]);
    // a host under pressure with calm VMs: the host's own flag decides
    const pressedHost = parseFleet({
      ...EMPTY,
      devices: [deviceJson({ capacity_low: true, capacity_reasons: ['memory'] })],
      vms: [vmJson('vm-1')],
    }).devices[0]!;
    expect(deviceNeedsAttention(pressedHost)).toBe(true);
  });
});

describe('the values of the host', () => {
  const device = (capacity: Record<string, unknown>, extra: Record<string, unknown> = { latest: null }) =>
    parseFleet({ ...EMPTY, devices: [deviceJson({ capacity: { ...CAPACITY, ...capacity }, ...extra })] }).devices[0]!;

  it('take the free disk the runner reports and name pressure and swap as not measured', () => {
    expect(hostValues(device({ disk_free_mib: 2048 }))).toEqual({
      diskFreeBytes: 2 * GIB,
      pressure: NOT_MEASURED,
      swap: NOT_MEASURED,
    });
  });

  it('give the free disk only while the sample names no disk: the page shows the volume once (06-web.md §12.3b)', () => {
    const sampled = { latest: sample('2026-12-01T10:00:00.000Z') };
    expect(hostValues(device({ disk_free_mib: 2048 }, sampled)).diskFreeBytes).toBeNull();
    const noDisk = { latest: sample('2026-12-01T10:00:00.000Z', { disk_used_bytes: null, disk_limit_bytes: null }) };
    expect(hostValues(device({ disk_free_mib: 2048 }, noDisk)).diskFreeBytes).toBe(2 * GIB);
  });

  it('says "last report" in German', async () => {
    await import('../../../src/core/i18n/lazy/platform-fleet');
    expect(createI18n('de').t('platform-fleet.host.last-report')).toBe('(letzte Meldung)');
    expect(createI18n('en').t('platform-fleet.host.last-report')).toBe('(last report)');
  });

  it('show nothing an older runner did not report', () => {
    expect(hostValues(device({}))).toEqual({ diskFreeBytes: null, pressure: NOT_MEASURED, swap: NOT_MEASURED });
  });
});

const EMPTY = { devices: [], vms: [], orgs: [], summary: { devices: 0, online: 0, vms: 0, memory_alarms: 0 } };
/** The three base counters of a capacity, without any optional figure. */
const CAPACITY = { vm_memory_budget_mib: 1, vm_memory_used_mib: 0, pool_ready: 1 };

describe('the figures of the page', () => {
  it("are the hub's (rule E-58): its summary with its devices per state – no sum, no count of the page's own", () => {
    // the hub's count of VMs with a memory alarm (3) is VM monitoring: no figure of the device lists (08-monitoring.md
    // section 1.2); the three VMs set aside count in the VMs only
    expect(fleetCounts(fleet)).toEqual({
      devices: 12,
      online: 11,
      paused: 2,
      vms: 40,
      activeVms: 9,
      activeSessions: 14,
      // ADR-1836: this hub sends no test VMs per kind - not known, never zero
      testVms: null,
      activeTestVms: null,
      // this hub sends no devices per state: not known, never counted from the rows
      states: null,
      // nor the devices low on capacity and the test VMs together (FLEET-SUMMARY-TOTALS): not known, never counted
      capacityLow: null,
      testVmsTotal: null,
      // nor the devices usable by their state (FLEET-FREE-CAPACITY)
      usable: null,
    });
    // a hub that counts the devices per state: its counts as they came
    const counted = parseFleet({
      ...EMPTY,
      summary: { ...EMPTY.summary, devices: 7, states: { online: 3, paused: 1, restricted: 2, offline: 1 } },
    });
    expect(fleetCounts(counted).states).toEqual({ online: 3, paused: 1, restricted: 2, offline: 1 });
    // FLEET-SUMMARY-TOTALS: the hub's devices low on capacity (more than the restricted ones here: a paused device is
    // low as well) and its test VMs together, as they came; a malformed figure reads as not known
    const totals = (extra: Record<string, unknown>) =>
      fleetCounts(parseFleet({ ...EMPTY, summary: { ...EMPTY.summary, ...extra } }));
    expect(totals({ capacity_low: 3, test_vms_total: 5 })).toMatchObject({ capacityLow: 3, testVmsTotal: 5 });
    expect(totals({ capacity_low: -1, test_vms_total: 'many' })).toMatchObject({
      capacityLow: null,
      testVmsTotal: null,
    });
    // the hub's devices usable by their state, as it counts them
    expect(totals({ usable: 4 }).usable).toBe(4);
    // an older hub counts no paused devices, no active work and no test VMs: not known, never zero
    expect(fleetCounts(parseFleet(EMPTY))).toEqual({
      devices: 0,
      online: 0,
      paused: null,
      vms: 0,
      activeVms: null,
      activeSessions: null,
      testVms: null,
      activeTestVms: null,
      states: null,
      capacityLow: null,
      testVmsTotal: null,
      usable: null,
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
    expect(counted.devices[0]!.group_counts).toMatchObject({ agent: 1, pool: 5, stopped: 3, broken: 2 });
    // ADR-1836: a hub that names no active test VMs of the device - not known, never zero
    expect(counted.devices[0]!.active).toEqual({ sessions: 2, vms: 1, tests: null });
    expect(fleetCounts(counted)).toMatchObject({ vms: 11, activeVms: 1, activeSessions: 2 });
    // a hub of ADR-1836 counts the test VMs apart, per kind
    const tested = parseFleet({
      ...EMPTY,
      summary: {
        devices: 0,
        online: 0,
        paused: 0,
        vms: 3,
        memory_alarms: 0,
        active_vms: 0,
        active_sessions: 0,
        test_vms: { ci: 2, test_run: 1 },
        active_test_vms: { ci: 1, test_run: 0 },
      },
    });
    expect(fleetCounts(tested)).toMatchObject({
      testVms: { ci: 2, test_run: 1 },
      activeTestVms: { ci: 1, test_run: 0 },
    });
  });
});

describe('the orders of the devices', () => {
  const name = (device: FleetDevice) => ({ [DEVICE]: 'beta', [OTHER]: 'Alpha', [THIRD]: 'gamma' })[device.device_id]!;
  const order = (column: (typeof DEVICE_SORTS)[number]) =>
    [...fleet.devices].sort(deviceOrder(column, name, 'en')).map((device) => device.device_id);

  it("are ascending: by name, by the hub's state in its precedence, by VMs and by the hub's free capacity", () => {
    expect(order('name')).toEqual([OTHER, DEVICE, THIRD]);
    // the offline host first; the device with a VM set aside and a VM's memory alarm is online like the device that is
    // fine (08-monitoring.md section 1.2), both in the hub's order
    expect(order('state')).toEqual([OTHER, DEVICE, THIRD]);
    expect(order('vms')).toEqual([THIRD, OTHER, DEVICE]);
    // the least free first, a device without a figure after every other; the shares of CPU and memory order nothing
    expect(order('load')).toEqual([DEVICE, THIRD, OTHER]);
    expect(first.load_use?.free_pct).toBe(25);
    expect(second.load_use).toBeNull();
    expect(third.load_use).toMatchObject({ free_pct: 80, binding: 'cpu' });
  });

  it('orders by the state in the precedence offline, paused, restricted, online, an unknown state last', () => {
    const FOURTH = '01930014-0000-7000-8000-000000000017';
    const FIFTH = '01930014-0000-7000-8000-000000000018';
    const listed = parseFleet({
      ...EMPTY,
      devices: [
        deviceJson({ status: statusJson('online') }),
        deviceJson({ device_id: OTHER, status: statusJson('restricted', [{ code: 'below_minimum_version' }]) }),
        // an older hub sent no state for this device
        deviceJson({ device_id: THIRD, status: undefined }),
        deviceJson({ device_id: FOURTH, status: statusJson('paused', [{ code: 'paused' }]) }),
        deviceJson({ device_id: FIFTH, status: statusJson('offline', [{ code: 'not_reachable' }]) }),
      ],
    }).devices;
    expect([...listed].sort(deviceOrder('state', () => '', 'en')).map((device) => device.device_id)).toEqual([
      FIFTH,
      FOURTH,
      OTHER,
      DEVICE,
      THIRD,
    ]);
  });

  it('names the columns of the rows, the further orders of the full list and those that hold a number', () => {
    // the landing page's table: its columns only, no hardware, CPU, memory or disk column, and not the name, which the
    // hub cannot order by
    expect(LANDING_SORTS).toEqual(['state', 'load', 'active', 'vms']);
    // the rows of the full list, whose labels the client opened
    expect(DEVICE_SORTS).toEqual(['name', 'state', 'load', 'active', 'vms']);
    // the full list: those, then the orders it had before the one state, under their old address values
    expect(FULL_LIST_SORTS).toEqual([
      ...DEVICE_SORTS,
      'type',
      'model',
      'chip',
      'variant',
      'cores',
      'ram',
      'disk',
      'cpu',
      'memory',
      'disk_use',
    ]);
    // the most first; the free capacity and the free shares are ascending: the least free first
    expect(NUMERIC_SORTS).toEqual(['active', 'vms', 'cores', 'ram', 'disk']);
  });

  it('orders the full list by the hardware, a device without the value first', () => {
    const at = '2026-12-01T10:00:00.000Z';
    const base = deviceJson().capacity as Record<string, unknown>;
    const capacity = (cpus: number, memory?: number) => ({ ...base, cpus, memory_total_mib: memory });
    const listed = parseFleet({
      ...EMPTY,
      devices: [
        deviceJson({
          name_hint: 'Mac Studio M10 Ultra',
          capacity: capacity(32, 262_144),
          latest: sample(at, { disk_limit_bytes: 2000 * GIB }),
        }),
        deviceJson({
          device_id: OTHER,
          name_hint: 'MacBook Air M3',
          capacity: capacity(8, 16_384),
          latest: sample(at, { disk_limit_bytes: 500 * GIB }),
        }),
        // a name not of a Mac's form, no figures and no sample: before every other in each order of a value
        deviceJson({ device_id: THIRD, name_hint: 'Linux box', capacity: capacity(0), latest: null }),
      ],
    }).devices;
    const sorted = (column: (typeof FULL_LIST_SORTS)[number]) =>
      [...listed].sort(deviceOrder(column, () => '', 'en')).map((device) => device.device_id);
    expect(sorted('type')).toEqual([THIRD, DEVICE, OTHER]);
    // the model of a Mac's name, a name of another form whole
    expect(sorted('model')).toEqual([OTHER, THIRD, DEVICE]);
    // the chips by their number: M3 before M10
    expect(sorted('chip')).toEqual([THIRD, OTHER, DEVICE]);
    // two devices without a variant keep the hub's order
    expect(sorted('variant')).toEqual([OTHER, THIRD, DEVICE]);
    expect(sorted('cores')).toEqual([THIRD, OTHER, DEVICE]);
    expect(sorted('ram')).toEqual([THIRD, OTHER, DEVICE]);
    expect(sorted('disk')).toEqual([THIRD, OTHER, DEVICE]);
  });

  it('orders the full list by what the hub says is free of CPU, memory and disk, a device without a figure last', () => {
    const at = '2026-12-01T10:00:00.000Z';
    const FOURTH = '01930014-0000-7000-8000-000000000017';
    const listed = (shares: boolean) =>
      parseFleet({
        ...EMPTY,
        devices: [
          // its sample carries the shares of the use
          deviceJson({
            cpu_share: 0.1,
            latest: sample(at, { mem_share: 0.6, disk_share: 0.2 }),
            free_shares: shares ? { cpu: 0.9, memory: 0.4, disk: 0.8 } : undefined,
          }),
          // a sample without CPU: the free share comes from the load measurement, and it is the scarcest of all
          deviceJson({
            device_id: OTHER,
            cpu_share: null,
            latest: sample(at, { mem_share: 0.2, disk_share: 0.9 }),
            free_shares: shares ? { cpu: 0.01, memory: 0.8, disk: 0.1 } : undefined,
          }),
          // no figure at all
          deviceJson({
            device_id: THIRD,
            cpu_share: null,
            latest: null,
            free_shares: shares ? { cpu: null, memory: null, disk: null } : undefined,
          }),
          // nothing free is a figure, before every other
          deviceJson({
            device_id: FOURTH,
            cpu_share: 0.5,
            latest: sample(at, { mem_share: 1, disk_share: 0.5 }),
            free_shares: shares ? { cpu: 0.5, memory: 0, disk: 0.5 } : undefined,
          }),
        ],
      }).devices;
    const sorted = (column: (typeof FULL_LIST_SORTS)[number], shares = true) =>
      [...listed(shares)].sort(deviceOrder(column, () => '', 'en')).map((device) => device.device_id);
    expect(sorted('cpu')).toEqual([OTHER, FOURTH, DEVICE, THIRD]);
    expect(sorted('memory')).toEqual([FOURTH, DEVICE, OTHER, THIRD]);
    expect(sorted('disk_use')).toEqual([OTHER, FOURTH, DEVICE, THIRD]);
    // an older hub sends no free share: its order stays, nothing is worked out from the use
    expect(sorted('cpu', false)).toEqual([DEVICE, OTHER, THIRD, FOURTH]);
  });

  it('orders a device without a model or a figure before every other, in both directions of the comparison', () => {
    const base = deviceJson().capacity as Record<string, unknown>;
    const at = '2026-12-01T10:00:00.000Z';
    const [known, chipOnly, unnamed] = parseFleet({
      ...EMPTY,
      devices: [
        deviceJson({
          name_hint: 'Mac mini M4',
          capacity: { ...base, cpus: 10, memory_total_mib: 16_384 },
          latest: sample(at, { disk_limit_bytes: 500 * GIB }),
        }),
        // a Mac's name without a model, and a device without any hardware name: both without a model
        deviceJson({ device_id: OTHER, name_hint: 'iMac M4', capacity: { ...base, cpus: 0 }, latest: null }),
        deviceJson({ device_id: THIRD, name_hint: undefined, capacity: { ...base, cpus: 0 }, latest: null }),
      ],
    }).devices as [FleetDevice, FleetDevice, FleetDevice];
    const model = deviceOrder('model', () => '', 'en');
    expect(model(chipOnly, unnamed)).toBe(0);
    expect(model(unnamed, known)).toBeLessThan(0);
    expect(model(known, chipOnly)).toBeGreaterThan(0);
    for (const column of ['cores', 'disk'] as const) {
      const compare = deviceOrder(column, () => '', 'en');
      expect(compare(chipOnly, unnamed)).toBe(0);
      expect(compare(unnamed, known)).toBeLessThan(0);
      expect(compare(known, unnamed)).toBeGreaterThan(0);
    }
  });

  it('orders by the active work – sessions, then VMs, a device without the hub’s figure first – and a paused device after an open one', () => {
    const pause = { at: '2026-12-16T08:00:00.000Z', by: DEVICE, reason: 'maintenance' };
    const listed = parseFleet({
      ...EMPTY,
      devices: [
        deviceJson({ active: { sessions: 2, vms: 2 }, pause, status: statusJson('paused', [{ code: 'paused' }]) }),
        deviceJson({ device_id: OTHER, active: { sessions: 2, vms: 1 } }),
        deviceJson({ device_id: THIRD }),
      ],
    }).devices;
    const sorted = (column: (typeof DEVICE_SORTS)[number]) =>
      [...listed].sort(deviceOrder(column, () => '', 'en')).map((device) => device.device_id);
    expect(sorted('active')).toEqual([THIRD, OTHER, DEVICE]);
    // the hub's precedence: the paused device before the two online ones, which keep the hub's order
    expect(sorted('state')).toEqual([DEVICE, OTHER, THIRD]);
    // two devices of an older hub, without the figure: equal to each other, both before every device with one, in
    // both directions of the comparison
    const FOURTH = '01930014-0000-7000-8000-000000000017';
    const older = parseFleet({
      ...EMPTY,
      devices: [
        deviceJson({ device_id: THIRD }),
        deviceJson({ device_id: OTHER, active: { sessions: 0, vms: 0 } }),
        deviceJson({ device_id: FOURTH }),
      ],
    }).devices;
    const compare = deviceOrder('active', () => '', 'en');
    expect(compare(older[0]!, older[2]!)).toBe(0);
    expect(compare(older[2]!, older[0]!)).toBe(0);
    expect(compare(older[0]!, older[1]!)).toBeLessThan(0);
    expect(compare(older[1]!, older[2]!)).toBeGreaterThan(0);
    expect([...older].sort(compare).map((device) => device.device_id)).toEqual([THIRD, FOURTH, OTHER]);
  });
});

describe('the name of a device', () => {
  const ids = [DEVICE, OTHER, THIRD, '01930014-0000-7000-8000-000000010014'];
  // in the hub's order: the newest enrolment first
  const listed = (extra: Record<string, unknown>[]) =>
    parseFleet({ ...EMPTY, devices: extra.map((item, index) => deviceJson({ device_id: ids[index], ...item })) })
      .devices;
  const shownText = (shown: ReadonlyMap<string, unknown>) => JSON.stringify([...shown.values()]);

  it('is the label the admin decrypts, alone while no other listed device shows the same', () => {
    const devices = listed([{}, { name_hint: 'Mac mini M4' }]);
    const shown = deviceNames(devices, new Map([[DEVICE, ' Office studio ']]));
    expect(shown.get(DEVICE)).toEqual({ base: 'Office studio', source: 'label', number: null });
    expect(shown.get(OTHER)).toEqual({ base: 'Mac mini M4', source: 'hint', number: null });
  });

  it('numbers the devices of a repeated hardware name or label in the order of their enrolment, never by an ID', () => {
    // the owner's case: several devices of one model read the same hardware name
    const devices = listed([{ name_hint: 'Mac mini M4' }, { name_hint: 'mac mini m4 ' }, {}, {}]);
    const labels = new Map([
      [THIRD, 'Rack A'],
      [ids[3]!, 'rack a'],
    ]);
    const shown = deviceNames(devices, labels);
    // the oldest enrolment (the last of the hub's order) is no. 1, without regard to case and spaces
    expect([...shown.values()].map((name) => [name.source, name.number])).toEqual([
      ['hint', 2],
      ['hint', 1],
      ['label', 2],
      ['label', 1],
    ]);
    // no part of an ID (calm pages C9)
    for (const id of ids) expect(shownText(shown)).not.toContain(id.slice(-4));
    // a label that changes so that it no longer repeats loses its number, and its twin with it
    const renamed = deviceNames(devices, new Map([...labels, [ids[3]!, 'Rack B']]));
    expect([renamed.get(THIRD)!.number, renamed.get(ids[3]!)]).toEqual([
      null,
      { base: 'Rack B', source: 'label', number: null },
    ]);
  });

  it('takes the number the hub gives a name it knows, and numbers the labels itself', () => {
    // a page that read two of many devices: the hub's numbers tell them apart from the ones it did not read
    const devices = listed([
      { name_hint: 'Mac mini M4', name_number: 12 },
      { name_hint: 'Mac mini M4', name_number: 11 },
      { name_hint: 'Mac mini M4', name_number: 10 },
      { host_name: 'runner-07', name_number: null },
    ]);
    const shown = deviceNames(devices, new Map([[THIRD, 'Rack A']]));
    expect([...shown.values()].map((name) => [name.source, name.number])).toEqual([
      ['hint', 12],
      ['hint', 11],
      ['label', null],
      ['host', null],
    ]);
  });

  it('gives a device whose label is its hardware name the number of the hub, whatever the order of the page', () => {
    const devices = listed([
      { name_hint: 'Mac mini M4', name_number: 1 },
      { name_hint: 'Mac mini M4', name_number: 2 },
    ]);
    const labels = new Map([[devices[1]!.device_id, 'mac mini m4']]);
    for (const order of [devices, [...devices].reverse()]) {
      const shown = deviceNames(order, labels);
      expect(devices.map((device) => shown.get(device.device_id)!.number)).toEqual([1, 2]);
    }
  });

  it('keeps the numbers of the devices when a newer one of the same name is enrolled', () => {
    const before = deviceNames(listed([{ name_hint: 'Mac mini M4' }, { name_hint: 'Mac mini M4' }]), new Map());
    expect([before.get(DEVICE)!.number, before.get(OTHER)!.number]).toEqual([2, 1]);
    const newer = parseFleet({
      ...EMPTY,
      devices: [
        deviceJson({ device_id: THIRD, name_hint: 'Mac mini M4' }),
        deviceJson({ device_id: DEVICE, name_hint: 'Mac mini M4' }),
        deviceJson({ device_id: OTHER, name_hint: 'Mac mini M4' }),
      ],
    }).devices;
    const after = deviceNames(newer, new Map());
    expect([after.get(THIRD)!.number, after.get(DEVICE)!.number, after.get(OTHER)!.number]).toEqual([3, 2, 1]);
  });

  it('orders ten and more devices of one name by their number, no. 2 before no. 10', () => {
    const many = Array.from({ length: 11 }, (_, index) =>
      deviceJson({
        device_id: `01930014-0000-7000-8000-0000000002${String(index).padStart(2, '0')}`,
        name_hint: 'Mac mini M4',
      }),
    );
    const devices = parseFleet({ ...EMPTY, devices: many }).devices;
    const shown = deviceNames(devices, new Map());
    const name = (device: FleetDevice) => `Mac mini M4 · no. ${shown.get(device.device_id)!.number!}`;
    const sorted = [...devices].sort(deviceOrder('name', name, 'en')).map(name);
    expect(sorted.slice(0, 3)).toEqual(['Mac mini M4 · no. 1', 'Mac mini M4 · no. 2', 'Mac mini M4 · no. 3']);
    expect(sorted.at(-1)).toBe('Mac mini M4 · no. 11');
    expect(sorted.indexOf('Mac mini M4 · no. 2')).toBeLessThan(sorted.indexOf('Mac mini M4 · no. 10'));
  });

  it('numbers the devices the admin reads no name of, also a single one, apart from the named ones', () => {
    const devices = listed([{ name_hint: undefined }, { name_hint: '  ' }, { name_hint: 'Mac mini M4' }]);
    const shown = deviceNames(devices, new Map([[OTHER, '   ']]));
    expect(shown.get(DEVICE)).toEqual({ base: null, source: 'none', number: 2 });
    expect(shown.get(OTHER)).toEqual({ base: null, source: 'none', number: 1 });
    expect(shown.get(THIRD)).toEqual({ base: 'Mac mini M4', source: 'hint', number: null });
    expect(deviceNames(listed([{ name_hint: undefined }]), new Map()).get(DEVICE)!.number).toBe(1);
  });

  it('shows a label without the hardware it also writes, keeps the whole label and tells repeated names apart', () => {
    const devices = listed([
      { name_hint: 'Mac Studio M3 Ultra' },
      { name_hint: 'Mac Studio M3 Ultra' },
      { name_hint: 'Mac Studio M3 Ultra' },
      { name_hint: 'Mac mini M4' },
    ]);
    const shown = deviceNames(
      devices,
      new Map([
        [DEVICE, 'dfx02 Mac Studio M3 Ultra'],
        [OTHER, 'Mac Studio M3 Ultra'],
        [ids[3]!, 'dfx02 (Mac mini M4)'],
      ]),
    );
    expect(shown.get(DEVICE)).toEqual({ base: 'dfx02', source: 'label', number: 2, full: 'dfx02 Mac Studio M3 Ultra' });
    // a label that is only the hardware name stays whole, beside the device without a label of that name
    expect(shown.get(OTHER)).toEqual({ base: 'Mac Studio M3 Ultra', source: 'label', number: 2 });
    expect(shown.get(THIRD)).toEqual({ base: 'Mac Studio M3 Ultra', source: 'hint', number: 1 });
    // two labels of one short name are told apart by their numbers, the whole labels stay
    expect(shown.get(ids[3]!)).toEqual({ base: 'dfx02', source: 'label', number: 1, full: 'dfx02 (Mac mini M4)' });
  });

  it('is the host name the hub knows while the label is missing or only hardware (ADR-3033)', () => {
    const mini = { kind: 'platform', name_hint: 'Mac mini M4' };
    const devices = listed([
      { ...mini, host_name: 'runner-07' },
      { ...mini, host_name: 'runner-08' },
      { ...mini, host_name: 'runner-09' },
      { ...mini, host_name: 'runner-10' },
    ]);
    const shown = deviceNames(
      devices,
      new Map([
        [OTHER, 'Mac mini M4'],
        [THIRD, 'runner-09 · Mac mini M4'],
        [ids[3]!, 'Build machine'],
      ]),
    );
    // five devices of one model read apart by their own names, without a number
    expect(shown.get(DEVICE)).toEqual({ base: 'runner-07', source: 'host', number: null });
    expect(shown.get(OTHER)).toEqual({ base: 'runner-08', source: 'host', number: null, full: 'Mac mini M4' });
    // a label named the new way reads by its host part, a person's label stays
    expect(shown.get(THIRD)).toEqual({
      base: 'runner-09',
      source: 'label',
      number: null,
      full: 'runner-09 · Mac mini M4',
    });
    expect(shown.get(ids[3]!)).toEqual({ base: 'Build machine', source: 'label', number: null });
  });

  it('names a device without a model once, never its host name again as hardware', () => {
    const devices = listed([
      { kind: 'platform', name_hint: 'runner-07', host_name: 'runner-07' },
      { kind: 'platform', name_hint: 'Runner-08.example.org', host_name: 'runner-08' },
      { kind: 'platform', name_hint: 'Mac mini M4', host_name: 'runner-09' },
    ]);
    const shown = deviceNames(devices, new Map([[OTHER, 'runner-08']]));
    expect(shown.get(DEVICE)).toEqual({ base: 'runner-07', source: 'host', number: null });
    expect(shown.get(OTHER)).toEqual({ base: 'runner-08', source: 'label', number: null });
    expect(devices.map(hardwareHint)).toEqual([undefined, undefined, 'Mac mini M4']);
    expect(hardwareHint({ name_hint: 'runner-07' })).toBe('runner-07');
  });

  it('numbers devices of one host name and keeps the hardware name while no host name is known', () => {
    const devices = listed([
      { kind: 'platform', name_hint: 'Mac mini M4', host_name: 'runner-07' },
      { kind: 'platform', name_hint: 'Mac mini M4', host_name: 'RUNNER-07' },
      { kind: 'platform', name_hint: 'Mac mini M4', host_name: 'runner-07.example.org' },
    ]);
    const shown = deviceNames(devices, new Map());
    expect([...shown.values()].map((name) => [name.base, name.source, name.number])).toEqual([
      ['runner-07', 'host', 2],
      ['RUNNER-07', 'host', 1],
      ['Mac mini M4', 'hint', null],
    ]);
    expect(devices.map((device) => device.host_name)).toEqual(['runner-07', 'RUNNER-07', undefined]);
  });

  it('judges a label of one word or of a device of unknown hardware by the hardware name alone', () => {
    const devices = listed([
      { kind: 'platform', name_hint: 'Workstation', host_name: 'runner-11' },
      { kind: 'platform', name_hint: 'Mac mini M4', host_name: 'runner-12' },
      { kind: 'platform', name_hint: undefined, host_name: 'runner-13' },
      { kind: 'platform', name_hint: 'Mac mini M4', host_name: 'runner-14' },
    ]);
    const shown = deviceNames(
      devices,
      new Map([
        [DEVICE, ' workstation '],
        [OTHER, 'imac'],
        [THIRD, 'Mac mini M4'],
        [ids[3]!, 'Mac mini M4 · 64 GB'],
      ]),
    );
    // a hardware name of one word the label repeats whole is only hardware: the host name names the device
    expect(shown.get(DEVICE)).toEqual({ base: 'runner-11', source: 'host', number: null, full: 'workstation' });
    // a label of one word that is not the hardware name is the device's own name, also where it reads like hardware
    expect(shown.get(OTHER)).toEqual({ base: 'imac', source: 'label', number: null });
    // without a hardware name nothing tells the label is hardware: it stays
    expect(shown.get(THIRD)).toEqual({ base: 'Mac mini M4', source: 'label', number: null });
    // a label of several words that is nothing but hardware still reads by the host name
    expect(shown.get(ids[3]!)).toEqual({
      base: 'runner-14',
      source: 'host',
      number: null,
      full: 'Mac mini M4 · 64 GB',
    });
  });
});

describe('the short name of a label', () => {
  it('leaves only the device identifier of the composite names in use', () => {
    // the real forms: the identifier before, after or between the hardware, with any separator
    const cases: readonly (readonly [string, string | undefined, string])[] = [
      ['dfx02 Mac Studio M3 Ultra', 'Mac Studio M3 Ultra', 'dfx02'],
      ['dfx03 · Mac Studio M3 Ultra · 96 GB', 'Mac Studio M3 Ultra', 'dfx03'],
      ['Mac mini M4 Pro (dfx256)', 'Mac mini M4 Pro', 'dfx256'],
      ['dfx04 - Mac mini M4 Pro - 18 cores - 64 GB RAM', 'Mac mini M4 Pro', 'dfx04'],
      ['DFX05 | mac studio m4 max', 'Mac Studio M4 Max', 'DFX05'],
      ['dfx06, Apple Mac Studio M2 Ultra, 2 TB SSD', undefined, 'dfx06'],
      ['dfx07 [M4 Pro, 24-Kerne, 48 GiB]', 'Mac mini M4 Pro', 'dfx07'],
      ['dfx08 / MacBook Pro M4 Max / 36 GB unified memory', 'MacBook Pro M4 Max', 'dfx08'],
      ['builder Dell PowerEdge R640', 'Dell PowerEdge R640', 'builder'],
      ['Rack A · dfx09 · Mac mini M4', 'Mac mini M4', 'Rack A · dfx09'],
    ];
    for (const [label, hint, short] of cases) expect(shortLabel(label, hint), label).toBe(short);
  });

  it('never cuts into a name and gives nothing for a label that is only hardware', () => {
    // no hardware in it: the label as it is
    expect(shortLabel('dfx02', 'Mac Studio M3 Ultra')).toBe('dfx02');
    expect(shortLabel('Office studio', 'Mac Studio M3 Ultra')).toBe('Office studio');
    // a hardware word inside a word or joined by a hyphen stays
    expect(shortLabel('dfx-m4', 'Mac mini M4')).toBe('dfx-m4');
    expect(shortLabel('macmini2', 'Mac mini M4')).toBe('macmini2');
    expect(shortLabel('studio-03', undefined)).toBe('studio-03');
    // only hardware: nothing left, the caller keeps the label whole
    expect(shortLabel('Mac Studio M3 Ultra', 'Mac Studio M3 Ultra')).toBeNull();
    expect(shortLabel(' Mac mini M4 (16 GB) ', undefined)).toBeNull();
    // a hardware name of no Mac's form is only known as the device's own: a label of nothing else stays whole
    expect(shortLabel('Dell PowerEdge R640', 'Dell PowerEdge R640')).toBe('Dell PowerEdge R640');
    // a host name as hardware name that is the label's own name is no hardware to remove
    expect(shortLabel('dfx02 Mac Studio M3 Ultra', 'dfx02')).toBe('dfx02');
    expect(shortLabel('dfx02', 'dfx02')).toBe('dfx02');
    // a hardware name of one word is the host name of a computer without a model: never removed from the label
    expect(shortLabel('dfx02 GPU box', 'dfx02')).toBe('dfx02 GPU box');
    expect(shortLabel('hz-ci-01 Hetzner AX102', 'hz-ci-01')).toBe('hz-ci-01 Hetzner AX102');
    expect(shortLabel('dfx02 (Zurich office)', 'dfx02')).toBe('dfx02 (Zurich office)');
    // a bracket goes only where it wraps all that is left or lost its partner
    expect(shortLabel('(dfx09 Mac mini M4)', 'Mac mini M4')).toBe('dfx09');
    expect(shortLabel('(dfx10 · Mac mini M4', 'Mac mini M4')).toBe('dfx10');
    expect(shortLabel('dfx11) Mac mini M4', 'Mac mini M4')).toBe('dfx11');
    expect(shortLabel('dfx12 (Mac mini M4', 'Mac mini M4')).toBe('dfx12');
    expect(shortLabel('Mac mini M4) dfx13', 'Mac mini M4')).toBe('dfx13');
    expect(shortLabel('Mac mini M4 - rack (A)', 'Mac mini M4')).toBe('rack (A)');
  });
});

describe('the hardware of a device', () => {
  it('splits the name a Mac reports into type, model, chip and variant', () => {
    // the owner's example: dfx05 | Mac | Studio | M3 | Ultra
    expect(hardwareOf('Mac Studio M3 Ultra')).toEqual({ type: 'Mac', model: 'Studio', chip: 'M3', variant: 'Ultra' });
    expect(hardwareOf('MacBook Pro M4 Max')).toEqual({ type: 'MacBook', model: 'Pro', chip: 'M4', variant: 'Max' });
    expect(hardwareOf('Mac mini M4 Pro')).toEqual({ type: 'Mac', model: 'mini', chip: 'M4', variant: 'Pro' });
    // a base chip has no variant, an iMac no model, a model of two words stays whole
    expect(hardwareOf('Mac mini M4')).toEqual({ type: 'Mac', model: 'mini', chip: 'M4', variant: null });
    expect(hardwareOf('iMac M3')).toEqual({ type: 'iMac', model: null, chip: 'M3', variant: null });
    expect(hardwareOf(' MacBook  Air 15 M2 ')).toEqual({ type: 'MacBook', model: 'Air 15', chip: 'M2', variant: null });
    expect(hardwareOf('Mac Pro M2 Ultra')).toEqual({ type: 'Mac', model: 'Pro', chip: 'M2', variant: 'Ultra' });
    // an Intel Mac reports its model alone: no chip, no variant – nothing guessed
    expect(hardwareOf('Mac mini')).toEqual({ type: 'Mac', model: 'mini', chip: null, variant: null });
    expect(hardwareOf('MacBook Pro')).toEqual({ type: 'MacBook', model: 'Pro', chip: null, variant: null });
  });

  it('leaves every other name whole: a Linux model, a host name, a virtual Mac, extra words, none', () => {
    for (const name of [
      'Dell PowerEdge R640',
      'dfx05',
      'Apple Virtual Machine 1 M1 (Virtual)',
      'Mac Studio M3 Ultra (2025)',
      'Mac Studio M3 Turbo',
      'Mac Studio M3Ultra',
      'Macintosh',
      // a host name in another case is no name the profiler writes
      'imac',
      'macbook',
      'mac mini M4',
      'Mac Studio M3 ultra',
      '   ',
      '',
      undefined,
    ])
      expect(hardwareOf(name)).toBeNull();
  });

  it('takes the figures the device reported, never a missing, malformed or zero one', () => {
    const device = (capacity: Record<string, unknown>, latest: unknown = sample('2026-12-01T10:00:00.000Z')) =>
      parseFleet({ ...EMPTY, devices: [deviceJson({ capacity: { ...CAPACITY, ...capacity }, latest })] }).devices[0]!;
    expect(hardwareTotals(device({ cpus: 28, memory_total_mib: 98_304 }))).toEqual({
      cores: 28,
      memoryBytes: 96 * GIB,
      diskBytes: 100 * GIB,
    });
    expect(hardwareTotals(device({}, null))).toEqual({ cores: null, memoryBytes: null, diskBytes: null });
    expect(
      hardwareTotals(
        device({ cpus: 0, memory_total_mib: 1.5 }, sample('2026-12-01T10:00:00.000Z', { disk_limit_bytes: null })),
      ),
    ).toEqual({ cores: null, memoryBytes: null, diskBytes: null });
    expect(hardwareTotals(device({ cpus: '8', memory_total_mib: -1 })).cores).toBeNull();
  });
});
