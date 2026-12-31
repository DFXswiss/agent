// U-WEB-ui-devices (core part): rows of the device list (verified log + the hub's presence and capacity), labels from
// `device.profile`, rights and platform access (ADR-026), platform candidates checked against the platform log, the
// batches of assign (WK/OK by the batch, CK afterwards), unassign and unpair with their rotation, and rename.
import { describe, expect, it } from 'vitest';
import { openEvent } from '../../../src/core/crypto/event';
import { CERTIFIED, type PlatformState, VerifiedPlatformLog } from '../../../src/core/log/platform';
import { ORG, WG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import { actionErrorCode, keyRing, submitBatch } from '../../../src/core/org/batch';
import {
  assignableWorkgroups,
  assignDevice,
  assignOrgPlan,
  assignPlan,
  canAssignToOrg,
  canManageDevices,
  capacityDetails,
  type Capacity,
  deviceLabel,
  deviceRows,
  enrollCommand,
  hasPlatformAccess,
  type HubDevice,
  LABEL_MAX,
  loadCandidates,
  listedRows,
  loadOrgDevices,
  memoryFigures,
  renameDevice,
  RETIRED_MAX_PAGES,
  retiredDeviceIds,
  retiredOrgDevices,
  selectDeviceLabels,
  unassignOrgPlan,
  unassignPlan,
  unpairPlan,
  WHOLE_ORG,
} from '../../../src/core/org/devices';
import { capacityFigures, capacityReasons, hostShort, isCapacityReasons } from '../../../src/core/org/capacity';
import { createStore } from '../../../src/core/store';
import { putEvents } from '../../../src/core/store/slices/events';
import { orgEntry, setPlatform } from '../../../src/core/store/slices/orgs';
import type { Store } from '../../../src/core/store/store';
import figures from '../../../../contracts/fixtures/api/org-devices.response/valid/capacity-figures.json';
import retiredFixture from '../../../../contracts/fixtures/api/org-devices.response/valid/retired.json';
import retiredWithoutReason from '../../../../contracts/fixtures/api/org-devices.response/invalid/retired-without-reason.json';
import type { Actor } from '../log/world';
import { idOf } from '../log/world';
import { holds, orgWorld, type OrgWorld } from './world';

/** The rows of the shared fixture (the hub tests produce them, the agent tool prints them). */
const FIGURE_ROWS = figures.devices as unknown as readonly HubDevice[];

const CAPACITY: Capacity = {
  vm_memory_budget_mib: 8192,
  vm_memory_used_mib: 0,
  pool_ready: 1,
};

/** The hub's figures of `CAPACITY`. */
const FIGURES = {
  capacity_reasons: [],
  memory_use: { used_mib: 0, budget_mib: 8192, share: 0, short: false, low_below_mib: 819.2 },
  load: null,
} as const;

/** The retirement mark of a device a platform operator retired (ADR-1006). */
const RETIRED = { at: '2026-12-12T10:15:30.123Z', by: '01930003-0000-7000-8000-000000000009', reason: 'broken' };

const hubRow = (id: string, extra: Partial<HubDevice> = {}): HubDevice => ({
  device_id: id,
  kind: 'org',
  state: 'active',
  online: true,
  last_seen_at: '2026-11-21T12:00:00.000Z',
  agent_version: '0.1.0',
  capacity: CAPACITY,
  capacity_low: false,
  ...FIGURES,
  assigned_wgs: [],
  ...extra,
});

/** ada (admin) with workgroup `one` (+ archived `old`), bob (member), org devices dev1 (one, default) and dev2
 *  (default), the platform device pdev certified (seq 2) and – in private orgs – assigned to the default workgroup. */
async function setup(options: { as?: 'ada' | 'bob'; private?: boolean; noPlatform?: boolean } = {}) {
  const one = await idOf('wg one');
  const old = await idOf('wg old');
  const w = await orgWorld({
    ...options,
    platformDevices: ['pdev'],
    setup: async (world, a) => {
      await world.batch(a.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
      await world.batch(a.ada, [{ type: 'wg_create', wg: old, epoch: 1 }]);
      await world.batch(a.ada, [{ type: 'wg_archive', wg: old }]);
      await world.admitUser(a.ada, a.bob, 'member', { [one]: 'read' });
      await world.admitDevice(a.ada, a.dev1, [world.defaultWg, one]);
      await world.admitDevice(a.ada, a.dev2, [world.defaultWg]);
      if (options.private) {
        await world.batch(a.ada, [{ type: 'device_assign', device: a.pdev.id, wg: world.defaultWg, platform_seq: 2 }]);
      }
    },
  });
  w.hub.platformAccess = options.private ?? false;
  return { w, a: w.others as Record<string, Actor>, one, old };
}

const candidates = (w: OrgWorld, wg: string, rows: unknown[]) =>
  w.client.on(`GET /v1/workgroups/${wg}/device-candidates`, () => ({ candidates: rows }));

const pdevCandidate = (a: Record<string, Actor>, extra: object = {}) => ({
  device_id: a.pdev!.id,
  platform_seq: 2,
  pub: a.pdev!.identity.public(),
  online: true,
  capacity: CAPACITY,
  capacity_low: false,
  ...FIGURES,
  ...extra,
});

/** Replaces the browser's verified platform state (as if the platform log said so). */
function believe(store: Store, state: PlatformState): void {
  const current = store.getState().orgs.platform!;
  setPlatform(store, new VerifiedPlatformLog(current.entries, [...current.states, state]));
}

const decertified = (state: PlatformState) =>
  state.with({
    certifications: new Map([...state.certifications].map(([seq, c]) => [seq, { ...c, decertifiedSeq: 9 }])),
  });

async function refusal(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return actionErrorCode(error);
  }
  throw new Error('not refused');
}

function refusalOf(run: () => unknown): string {
  try {
    run();
  } catch (error) {
    return actionErrorCode(error);
  }
  throw new Error('not refused');
}

describe('labels, the command and capacity', () => {
  it('accepts single-line labels of 1 to 100 characters after trimming', () => {
    expect(deviceLabel('  Mac Studio  ')).toBe('Mac Studio');
    expect(deviceLabel('   ')).toBeNull();
    expect(deviceLabel('x'.repeat(LABEL_MAX))).toBe('x'.repeat(LABEL_MAX));
    expect(deviceLabel('😀'.repeat(LABEL_MAX))).not.toBeNull();
    expect(deviceLabel('x'.repeat(LABEL_MAX + 1))).toBeNull();
    expect(deviceLabel('a\nb')).toBeNull();
    expect(deviceLabel('a\rb')).toBeNull();
  });

  it('builds the enrollment command', () => {
    expect(enrollCommand('https://hub.example', 'AAAAA-BBBBB')).toBe(
      'agent-runner enroll --hub https://hub.example --code AAAAA-BBBBB',
    );
  });

  it('lists the reported capacity details in order (ADR-075), the cores always among them', () => {
    expect(capacityDetails({ capacity: CAPACITY })).toEqual([]);
    const full = {
      ...CAPACITY,
      cpus: 8,
      memory_total_mib: 16384,
      disk_free_mib: -1,
      vms_running: 2,
      sessions_active: 3,
    } as Capacity;
    expect(capacityDetails({ capacity: full })).toEqual([
      ['cpus', 8],
      ['vms_running', 2],
      ['sessions_active', 3],
    ]);
    // the VM counters of an older hub are no detail: a device has no number of VM places (VM-SLOTS)
    const older = { ...full, vm_slots_total: 8, vm_slots_free: 7, sessions_per_vm: 16, vms_max: 0 } as Capacity;
    expect(capacityDetails({ capacity: older })).toEqual(capacityDetails({ capacity: full }));
    // the CPU bar of the card shows the use of the whole device in percent and names no cores (ADR-819), so the
    // cores of a device with a load are a detail as well
    const [busy] = FIGURE_ROWS;
    expect(busy!.load).not.toBeNull();
    expect(capacityDetails(busy!)).toContainEqual(['cpus', busy!.capacity.cpus]);
  });

  it('leaves out what a bar of the device card names: the installed memory always, the free disk with a disk bar', () => {
    const capacity = { ...CAPACITY, memory_total_mib: 32_768, disk_free_mib: 10_240 } as Capacity;
    // the memory bar names the installed 32 GiB beside itself (ADR-760): it is never a detail
    expect(capacityDetails({ capacity })).toEqual([['disk_free_mib', 10_240]]);
    expect(capacityDetails({ capacity }, true)).toEqual([]);
  });

  it('reads the hub’s figures of a device row and refuses malformed ones', () => {
    const [row] = FIGURE_ROWS;
    const figures = capacityFigures(row as unknown as Record<string, unknown>)!;
    expect(figures).toEqual({
      memory_use: row!.memory_use,
      load: row!.load,
    });
    expect(row!.load).toEqual({
      score_pct: 100,
      cpu_pct: 100,
      memory_pct: 47,
      measured_at: '2026-12-04T12:00:00.000Z',
      fresh: true,
      // the free figure of the same measurement (contracts/changes/FREE-FIGURE.md): none without disk figures
      free: null,
      free_binding: null,
      free_shares: { cpu: null, memory: null, disk: null },
    });
    const record = row as unknown as Record<string, unknown>;
    for (const broken of [
      { memory_use: null },
      { memory_use: { ...row!.memory_use, share: 1.5 } },
      { memory_use: { ...row!.memory_use, short: 'no' } },
      { memory_use: { ...row!.memory_use, low_below_mib: -1 } },
      { load: { ...row!.load, score_pct: 101 } },
      { load: { ...row!.load, score_pct: 62.5 } },
      { load: { ...row!.load, score_pct: null } },
      { load: { ...row!.load, cpu_pct: -1 } },
      { load: { ...row!.load, memory_pct: 'x' } },
      { load: { ...row!.load, measured_at: 0 } },
      { load: { ...row!.load, fresh: 1 } },
      { load: [] },
      { load: undefined },
    ]) {
      expect(capacityFigures({ ...record, ...broken }), JSON.stringify(broken)).toBeNull();
    }
    // the session limit of an older hub is read over
    expect(capacityFigures({ ...record, session_limit: 16 })).toEqual(figures);
    // a device that never reported a measurement: null; the figures of a score the hub cannot read: null each
    expect(capacityFigures({ ...record, load: null })!.load).toBeNull();
    const bare = { ...row!.load, cpu_pct: null, memory_pct: null };
    expect(capacityFigures({ ...record, load: bare })!.load).toEqual(bare);
    // a row that still carries the removed `cpu_use` is read without it: the client never shows it
    expect(capacityFigures({ ...record, cpu_use: { load_pct: 167 } })).not.toHaveProperty('cpu_use');
  });

  it('reads the memory figures beside the measured use and the reasons the hub names (CAPACITY-STATE)', () => {
    const m6: Capacity = {
      ...CAPACITY,
      vm_memory_budget_mib: 28_672,
      memory_free_mib: 11_818,
      memory_measured_free_mib: 11_818,
      memory_promised_mib: 16_800,
      memory_promise_max_mib: 57_344,
      memory_queued_mib: 16_384,
      vms_queued: 2,
    };
    expect(memoryFigures(m6)).toEqual({
      measuredFree: 11_818,
      roomFree: null,
      promised: { used: 16_800, max: 57_344, free: 11_818 },
      queued: { vms: 2, memory: 16_384 },
    });
    // a runner before CAPACITY-STATE: its one free figure, nothing promised or queued
    expect(memoryFigures({ ...CAPACITY, memory_free_mib: 0 })).toEqual({
      measuredFree: null,
      roomFree: 0,
      promised: null,
      queued: null,
    });
    // a figure missing or malformed leaves its group out
    const { memory_queued_mib: _queued, memory_promised_mib: _promised, memory_free_mib: _free, ...bare } = m6;
    expect(memoryFigures({ ...bare, memory_promised_mib: 16_800, memory_promise_max_mib: -1 })).toMatchObject({
      promised: null,
      queued: null,
    });
    expect(memoryFigures({ ...bare, memory_free_mib: 11_818, memory_queued_mib: 0, vms_queued: 1.5 })).toMatchObject({
      promised: null,
      queued: null,
    });
    expect(memoryFigures({ ...bare, memory_promised_mib: 16_800 })).toMatchObject({ promised: null, roomFree: null });
    expect(memoryFigures(CAPACITY)).toEqual({ measuredFree: null, roomFree: null, promised: null, queued: null });
    // the reasons the hub names, as they are: a newer hub's unknown reason is left out, no list is null
    expect(capacityReasons(['queued'])).toEqual(['queued']);
    // ... and so is the reason `cpu`, which ended with E-71
    expect(capacityReasons(['cpu', 'disk', 'memory', 3])).toEqual(['memory']);
    expect(capacityReasons(undefined)).toBeNull();
    expect(capacityReasons('memory')).toBeNull();
    expect(isCapacityReasons(undefined)).toBe(true);
    expect(isCapacityReasons(['promised'])).toBe(true);
    expect(isCapacityReasons([1])).toBe(false);
    expect(isCapacityReasons(null)).toBe(false);
    // red while the host itself is short or no reason is named; amber for the promise and the queue alone
    expect(hostShort(null)).toBe(true);
    expect(hostShort([])).toBe(true);
    expect(hostShort(['queued'])).toBe(false);
    expect(hostShort(['promised'])).toBe(false);
    // the reason `cpu` ended with E-71: a hub that still names it is read without it
    expect(capacityReasons(['cpu', 'queued'])).toEqual(['queued']);
    expect(hostShort(['memory', 'promised'])).toBe(true);
    // a runner that reports no free memory: nobody knows whether the host is short, so amber
    expect(capacityReasons(['unreported'])).toEqual(['unreported']);
    expect(hostShort(['unreported'])).toBe(false);
    // the reason `slots` ended with VM-SLOTS: a hub that still names it is read without it
    expect(capacityReasons(['slots'])).toEqual([]);
  });
});

describe('the hub list', () => {
  it('reads valid lists and refuses malformed ones', async () => {
    const { w } = await setup();
    const rows = [
      hubRow('d1', { assigned_org: true }),
      hubRow('d2', { kind: 'platform', last_seen_at: null }),
      // ADR-471: whom a platform device serves and how much runs on it
      hubRow('d3', { kind: 'platform', serves: { orgs: 3, joined_by_itself: true, sessions: 2, vms: 1 } }),
    ];
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: rows }));
    expect(await loadOrgDevices(w.context, w.org)).toEqual({ rows, nextBefore: null, truncated: false });
    // the row's `vms` is not read (the VMs of a card come from the monitoring overview, ADR-760): any value is accepted
    for (const vms of ['x', [{ vm_id: 1 }], [{ vm_id: 'vm-1a2b3c4d', wg_id: 'w', state: 'running', sessions: 2 }]]) {
      const listed = [{ ...hubRow('d4'), vms }];
      w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: listed }));
      expect((await loadOrgDevices(w.context, w.org)).rows.map((row) => row.device_id)).toEqual(['d4']);
    }
    const bad: unknown[] = [
      null,
      { devices: 'x' },
      { devices: [{ ...hubRow('d'), kind: 'other' }] },
      { devices: [{ ...hubRow('d'), capacity: { ...CAPACITY, pool_ready: -1 } }] },
      { devices: [{ ...hubRow('d'), capacity: null }] },
      { devices: [{ ...hubRow('d'), assigned_wgs: [1] }] },
      { devices: [{ ...hubRow('d'), assigned_wgs: 'x' }] },
      { devices: [{ ...hubRow('d'), last_seen_at: 1 }] },
      { devices: [{ ...hubRow('d'), device_id: 1 }] },
      { devices: [{ ...hubRow('d'), state: 1 }] },
      { devices: [{ ...hubRow('d'), online: 'yes' }] },
      { devices: [{ ...hubRow('d'), agent_version: null }] },
      { devices: [{ ...hubRow('d'), capacity_low: null }] },
      // the hub's figures belong to every row: an older form without them is refused
      { devices: [{ ...hubRow('d'), capacity_reasons: [1] }] },
      { devices: [{ ...hubRow('d'), memory_use: undefined }] },
      { devices: [{ ...hubRow('d'), assigned_org: 'yes' }] },
      { devices: [null] },
      { devices: [{ ...hubRow('d'), serves: null }] },
      { devices: [{ ...hubRow('d'), serves: { orgs: -1, joined_by_itself: true, sessions: 0, vms: 0 } }] },
      { devices: [{ ...hubRow('d'), serves: { orgs: 1, joined_by_itself: 'yes', sessions: 0, vms: 0 } }] },
      { devices: [{ ...hubRow('d'), serves: { orgs: 1, joined_by_itself: true, sessions: 'x', vms: 0 } }] },
      { devices: [{ ...hubRow('d'), serves: { orgs: 1, joined_by_itself: true, sessions: 0 } }] },
    ];
    for (const body of bad) {
      w.client.on(`GET /v1/orgs/${w.org}/devices`, () => body);
      expect(await refusal(loadOrgDevices(w.context, w.org))).toBe('unavailable');
    }
  });

  it('reads the retirement mark of a row (ADR-1006 C6) and refuses a malformed one', async () => {
    const { w } = await setup();
    const rows = [hubRow('d1', { retired: RETIRED }), hubRow('d2', { retired: null }), hubRow('d3')];
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: rows }));
    expect((await loadOrgDevices(w.context, w.org)).rows).toEqual(rows);
    for (const retired of ['yes', { ...RETIRED, at: 'yesterday' }, { ...RETIRED, by: null }]) {
      w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [{ ...hubRow('d'), retired }] }));
      expect(await refusal(loadOrgDevices(w.context, w.org))).toBe('unavailable');
    }
    // the shared fixtures of the contract (contracts/fixtures/api/org-devices.response)
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => retiredFixture);
    const read = (await loadOrgDevices(w.context, w.org)).rows;
    expect(read.map((row) => row.retired)).toEqual([retiredFixture.devices[0]!.retired, null]);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => retiredWithoutReason);
    expect(await refusal(loadOrgDevices(w.context, w.org))).toBe('unavailable');
  });

  it('collects the retired devices over every page, at most the pages of the hub cap (ADR-1006 C6)', async () => {
    const { w } = await setup();
    const pages: Record<string, unknown> = {
      first: { devices: [hubRow('d1', { retired: RETIRED }), hubRow('d2', { retired: null })], next_before: 'c1' },
      c1: { devices: [hubRow('d3'), hubRow('d4', { retired: RETIRED })] },
    };
    w.client.on(`GET /v1/orgs/${w.org}/devices`, (_body, target) => {
      const before = new URL(target, 'https://hub.example').searchParams.get('before');
      return pages[before ?? 'first'];
    });
    expect([...(await retiredDeviceIds(w.context, w.org))]).toEqual(['d1', 'd4']);
    expect(w.client.of(`GET /v1/orgs/${w.org}/devices`)).toHaveLength(2);
    // a list that never ends: the reads stop at the hub's cap
    const endless = await setup();
    endless.w.client.on(`GET /v1/orgs/${endless.w.org}/devices`, () => ({
      devices: [hubRow('d1', { retired: RETIRED })],
      next_before: 'again',
    }));
    expect([...(await retiredDeviceIds(endless.w.context, endless.w.org))]).toEqual(['d1']);
    expect(endless.w.client.of(`GET /v1/orgs/${endless.w.org}/devices`)).toHaveLength(RETIRED_MAX_PAGES);
    expect(RETIRED_MAX_PAGES).toBe(50);
  });

  it('reads pages of 200 below a cursor', async () => {
    const { w } = await setup();
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubRow('d3')], next_before: 'c2' }));
    expect(await loadOrgDevices(w.context, w.org, 'c1')).toEqual({
      rows: [hubRow('d3')],
      nextBefore: 'c2',
      truncated: false,
    });
    expect(w.client.of(`GET /v1/orgs/${w.org}/devices`)[0]!.target).toBe(
      `/v1/orgs/${w.org}/devices?before=c1&limit=200`,
    );
  });

  it('lists only the devices the loaded pages name while older pages exist', async () => {
    const { w, a } = await setup({ private: true });
    const rows = deviceRows(w.world.state, null, [hubRow(a.dev1!.id)], new Map());
    expect(listedRows(rows, true).map((row) => row.id)).toEqual([a.dev1!.id]);
    expect(listedRows(rows, false)).toBe(rows);
  });
});

describe('device rows', () => {
  it('lists the active devices of the log newest first with labels, kinds, workgroups and the hub view', async () => {
    const { w, a, one } = await setup({ private: true });
    const platform = w.hub.platform!.state;
    const rows = deviceRows(
      w.world.state,
      platform,
      [hubRow(a.dev1!.id, { capacity_low: true }), hubRow('not-in-the-log')],
      new Map([[a.dev2!.id, 'Studio']]),
    );
    expect(rows.map((row) => row.id)).toEqual([a.pdev!.id, a.dev2!.id, a.dev1!.id]);
    expect(rows[0]).toMatchObject({ kind: 'platform', platformSeq: 2, decertified: false, hub: null, label: null });
    expect(rows[0]!.workgroups).toEqual([w.world.defaultWg]);
    expect(rows[1]).toMatchObject({ kind: 'org', platformSeq: null, label: 'Studio', hub: null });
    expect(rows[2]!.workgroups).toEqual([w.world.defaultWg, one]);
    expect(rows[2]!.hub?.capacity_low).toBe(true);
    expect(platform.status(a.pdev!.id)).toBe(CERTIFIED);
  });

  it('marks decertified platform devices, orders equal joins by ID and skips removed devices', async () => {
    const { w, a } = await setup({ private: true });
    const platform = w.hub.platform!.state;
    expect(deviceRows(w.world.state, decertified(platform), [], new Map())[0]).toMatchObject({
      id: a.pdev!.id,
      decertified: true,
    });
    // without a platform state nothing is excluded
    expect(deviceRows(w.world.state, null, [], new Map())[0]!.decertified).toBe(false);
    await w.world.batch(w.me, [{ type: 'remove', subject: a.dev2!.id }]);
    const ids = deviceRows(w.world.state, platform, [], new Map()).map((row) => row.id);
    expect(ids).not.toContain(a.dev2!.id);
    // the same join seq (not possible in a real log): by ID
    const state = w.world.state;
    const principals = new Map(state.principals);
    for (const id of [a.dev1!.id, a.pdev!.id]) principals.set(id, { ...principals.get(id)!, joinedSeq: 1 });
    const same = deviceRows(state.with({ principals }), platform, [], new Map()).map((row) => row.id);
    expect(same).toEqual([a.dev1!.id, a.pdev!.id].sort());
  });

  it('leaves retired devices out and names the retired org devices that are still members (ADR-1006)', async () => {
    const { w, a } = await setup({ private: true });
    const platform = w.hub.platform!.state;
    const hub = [
      hubRow(a.dev1!.id, { retired: RETIRED }),
      hubRow(a.dev2!.id, { retired: null }),
      hubRow(a.pdev!.id, { kind: 'platform', retired: RETIRED }),
    ];
    const labels = new Map([[a.dev1!.id, 'Old Mac']]);
    // in no list, so in no count and no choice built from the rows
    expect(deviceRows(w.world.state, platform, hub, labels).map((row) => row.id)).toEqual([a.dev2!.id]);
    // the admins owe the removal of the org device only; a retired platform device is only left out
    const owed = retiredOrgDevices(w.world.state, platform, hub, labels);
    expect(owed.map((item) => item.row.id)).toEqual([a.dev1!.id]);
    expect(owed[0]).toMatchObject({ row: { label: 'Old Mac', kind: 'org' }, retired: RETIRED });
    // nothing retired: nothing owed, every device listed
    expect(retiredOrgDevices(w.world.state, platform, [], labels)).toEqual([]);
    expect(deviceRows(w.world.state, platform, [], labels)).toHaveLength(3);
  });

  it('reads labels from verified device.profile events, the newest winning', () => {
    const store = createStore();
    expect(selectDeviceLabels('org')(store.getState()).size).toBe(0);
    const entry = (seq: number, status: 'verified' | 'unverifiable', kind: string, ref: string, body: unknown) => ({
      org: 'org',
      scopeId: 'org',
      scopeSeq: seq,
      receivedAt: null,
      event: {},
      status,
      code: status === 'verified' ? null : 'event_signature',
      header: status === 'verified' ? { kind, ref, id: `e${seq}` } : null,
      body: status === 'verified' ? body : null,
    });
    putEvents(store, 'org', [
      entry(3, 'verified', 'device.profile', 'd1', { label: 'Newer' }),
      entry(1, 'verified', 'device.profile', 'd1', { label: 'Older' }),
      entry(2, 'verified', 'device.profile', 'd2', { other: 1 }),
      entry(4, 'unverifiable', 'device.profile', 'd2', null),
      entry(5, 'verified', 'wg.profile', 'd3', { label: 'not a device' }),
      entry(6, 'verified', 'device.profile', 'd4', null),
    ]);
    const labels = selectDeviceLabels('org')(store.getState());
    expect([...labels]).toEqual([['d1', 'Newer']]);
    expect(selectDeviceLabels('org')(store.getState())).toBe(labels);
  });
});

describe('rights and platform access', () => {
  it('lets only admins manage devices', async () => {
    const { w, a } = await setup();
    expect(canManageDevices(w.world.state, a.ada!.id)).toBe(true);
    expect(canManageDevices(w.world.state, a.bob!.id)).toBe(false);
  });

  it('grants platform access to private orgs and to orgs the platform log grants (ADR-026)', async () => {
    const priv = await setup({ private: true });
    expect(hasPlatformAccess(priv.w.world.state, null)).toBe(true);
    const { w } = await setup();
    const platform = w.hub.platform!.state;
    expect(hasPlatformAccess(w.world.state, null)).toBe(false);
    expect(hasPlatformAccess(w.world.state, platform)).toBe(false);
    expect(hasPlatformAccess(w.world.state, platform.with({ orgAccess: new Map([[w.org, true]]) }))).toBe(true);
    expect(hasPlatformAccess(w.world.state, platform.with({ orgAccess: new Map([[w.org, false]]) }))).toBe(false);
  });

  it('offers every writable workgroup, whatever keys the user holds (ADR-058)', async () => {
    const { w, one } = await setup({ as: 'bob' });
    expect(assignableWorkgroups(w.world.state)).toEqual([w.world.defaultWg, one]);
  });
});

describe('platform candidates', () => {
  it('checks every candidate against the verified platform log', async () => {
    const { w, a } = await setup({ private: true });
    const two = await idOf('wg two');
    candidates(w, two, [
      pdevCandidate(a),
      pdevCandidate(a, {
        pub: a.dev1!.identity.public(),
        capacity: 'x',
        online: 'yes',
        capacity_low: 'no',
        memory_use: 'x',
      }),
      { device_id: 'malformed' },
      'not a candidate',
    ]);
    const page = await loadCandidates(w.context, w.org, two);
    expect(page).toMatchObject({ nextBefore: null, truncated: false });
    const rows = page.rows;
    expect(rows).toHaveLength(4);
    // malformed candidates stay visible as unverifiable rows
    expect(rows[2]).toMatchObject({ device_id: 'malformed', verified: false, platform_seq: -1 });
    expect(rows[3]).toMatchObject({ device_id: '#4', verified: false });
    expect(rows[0]).toMatchObject({ device_id: a.pdev!.id, verified: true, online: true, capacity: CAPACITY });
    expect(rows[0]!.memory_use).toEqual(FIGURES.memory_use);
    expect(rows[1]).toMatchObject({ verified: false, online: false, capacity: null, capacity_low: false });
    expect(rows[1]!.memory_use).toBeNull(); // without the hub's figures: no memory figures
    // an unverified candidate refreshes the platform log once
    expect(w.context.refreshLog).toHaveBeenCalledTimes(1);
    candidates(w, two, [pdevCandidate(a)]);
    await loadCandidates(w.context, w.org, two);
    expect(w.context.refreshLog).toHaveBeenCalledTimes(1);
  });

  it('verifies nothing without a platform log and refuses malformed answers', async () => {
    const { w, a } = await setup({ noPlatform: true });
    candidates(w, 'wg', [pdevCandidate(a)]);
    expect((await loadCandidates(w.context, w.org, 'wg')).rows[0]!.verified).toBe(false);
    for (const body of [null, { candidates: 'x' }]) {
      w.client.on('GET /v1/workgroups/wg/device-candidates', () => body);
      expect(await refusal(loadCandidates(w.context, w.org, 'wg'))).toBe('unavailable');
    }
  });

  it('reads the first ten the hub finds and passes its number and the paging fields on', async () => {
    const { w, a } = await setup({ private: true });
    w.client.on('GET /v1/workgroups/wg/device-candidates', () => ({
      candidates: [pdevCandidate(a)],
      next_before: 'c1',
      total: 12,
    }));
    const page = await loadCandidates(w.context, w.org, 'wg', 'dev 1');
    expect(page).toMatchObject({ nextBefore: 'c1', truncated: false, total: 12 });
    await loadCandidates(w.context, w.org, 'wg');
    expect(page.rows.map((row) => row.device_id)).toEqual([a.pdev!.id]);
    expect(w.client.of('GET /v1/workgroups/wg/device-candidates').map((call) => call.target)).toEqual([
      '/v1/workgroups/wg/device-candidates?search=dev+1&limit=10',
      '/v1/workgroups/wg/device-candidates?limit=10',
    ]);
  });
});

describe('planners', () => {
  it('assign: admins only, not archived, null once assigned, org devices of the log, platform devices by seq', async () => {
    const { w, a, one, old } = await setup();
    const log = orgEntry(w.store.getState().orgs, w.org).log!;
    const me = a.ada!.id;
    expect(refusalOf(() => assignPlan(a.dev2!.id, one, null)(log, a.bob!.id))).toBe('forbidden');
    expect(refusalOf(() => assignPlan(a.dev2!.id, old, null)(log, me))).toBe('forbidden');
    expect(assignPlan(a.dev1!.id, one, null)(log, me)).toBeNull();
    expect(refusalOf(() => assignPlan(a.bob!.id, one, null)(log, me))).toBe('not_found');
    expect(refusalOf(() => assignPlan('unknown', one, null)(log, me))).toBe('not_found');
    expect(assignPlan(a.dev2!.id, one, null)(log, me)).toEqual({
      entries: [{ type: 'device_assign', device: a.dev2!.id, wg: one }],
    });
    expect(assignPlan(a.pdev!.id, one, 2)(log, me)).toEqual({
      entries: [{ type: 'device_assign', device: a.pdev!.id, wg: one, platform_seq: 2 }],
    });
    // an org device cannot be assigned as a platform device
    expect(refusalOf(() => assignPlan(a.dev2!.id, one, 2)(log, me))).toBe('log_rights');
  });

  it('assign: a platform device of the org keeps its certification; org-device assignment refuses it', async () => {
    const { w, a, one } = await setup({ private: true });
    const log = orgEntry(w.store.getState().orgs, w.org).log!;
    expect(assignPlan(a.pdev!.id, one, 2)(log, a.ada!.id)).not.toBeNull();
    expect(refusalOf(() => assignPlan(a.pdev!.id, one, 5)(log, a.ada!.id))).toBe('log_rights');
    expect(refusalOf(() => assignPlan(a.pdev!.id, one, null)(log, a.ada!.id))).toBe('not_found');
  });

  it('assign and unassign the whole organization: admins only, null once done, org devices or platform by seq', async () => {
    const { w, a } = await setup({ private: true });
    const log = orgEntry(w.store.getState().orgs, w.org).log!;
    const me = a.ada!.id;
    expect(refusalOf(() => assignOrgPlan(a.dev2!.id, null)(log, a.bob!.id))).toBe('forbidden');
    expect(refusalOf(() => assignOrgPlan('unknown', null)(log, me))).toBe('not_found');
    expect(refusalOf(() => assignOrgPlan(a.pdev!.id, null)(log, me))).toBe('not_found');
    expect(refusalOf(() => assignOrgPlan(a.pdev!.id, 5)(log, me))).toBe('log_rights');
    expect(assignOrgPlan(a.dev2!.id, null)(log, me)).toEqual({
      entries: [{ type: 'device_assign_org', device: a.dev2!.id }],
    });
    expect(assignOrgPlan(a.pdev!.id, 2)(log, me)).toEqual({
      entries: [{ type: 'device_assign_org', device: a.pdev!.id, platform_seq: 2 }],
    });
    expect(assignOrgPlan('new-platform-device', 3)(log, me)).toEqual({
      entries: [{ type: 'device_assign_org', device: 'new-platform-device', platform_seq: 3 }],
    });
    expect(refusalOf(() => unassignOrgPlan(a.dev2!.id)(log, a.bob!.id))).toBe('forbidden');
    expect(unassignOrgPlan(a.dev2!.id)(log, me)).toBeNull();
    await submitBatch(w.context, w.org, assignOrgPlan(a.dev2!.id, null));
    const after = orgEntry(w.store.getState().orgs, w.org).log!;
    expect(assignOrgPlan(a.dev2!.id, null)(after, me)).toBeNull();
    expect(unassignOrgPlan(a.dev2!.id)(after, me)).toEqual({
      entries: [{ type: 'device_unassign_org', device: a.dev2!.id }],
    });
  });

  it('unassign and unpair: admins only, null once done, never a user', async () => {
    const { w, a, one } = await setup();
    const log = orgEntry(w.store.getState().orgs, w.org).log!;
    const me = a.ada!.id;
    expect(refusalOf(() => unassignPlan(a.dev1!.id, one)(log, a.bob!.id))).toBe('forbidden');
    expect(unassignPlan(a.dev2!.id, one)(log, me)).toBeNull();
    expect(unassignPlan(a.dev1!.id, one)(log, me)).toEqual({
      entries: [{ type: 'device_unassign', device: a.dev1!.id, wg: one }],
    });
    expect(refusalOf(() => unpairPlan(a.dev1!.id)(log, a.bob!.id))).toBe('forbidden');
    expect(unpairPlan('unknown')(log, me)).toBeNull();
    expect(refusalOf(() => unpairPlan(a.bob!.id)(log, me))).toBe('forbidden');
    expect(unpairPlan(a.dev1!.id)(log, me)).toEqual({ entries: [{ type: 'remove', subject: a.dev1!.id }] });
  });
});

describe('assign, unassign, unpair', () => {
  it('assigns a platform device with WK and OK in the batch and wraps the own CK afterwards', async () => {
    const { w, a, one } = await setup();
    w.hub.platformAccess = true;
    believe(w.store, w.hub.platform!.state.with({ orgAccess: new Map([[w.org, true]]) }));
    const pdev = a.pdev!;
    w.world.add(pdev);
    const steps: string[] = [];
    const done = await assignDevice(w.context, w.org, one, { kind: 'platform', device: pdev.id, platformSeq: 2 }, (s) =>
      steps.push(s.step),
    );
    expect(done.built).not.toBeNull();
    // only a new attempt would be reported (key handling stays out of sight)
    expect(steps).toEqual([]);
    expect(w.world.state.assigned(pdev.id, one)).toBe(true);
    expect(holds(w, pdev, WG, one)).toBe(true);
    expect(holds(w, pdev, ORG, w.org)).toBe(true);
    // the CK wrap is attempted with the user's own cred wraps
    expect(w.client.of('GET /v1/wraps').length).toBe(1);
    // again: nothing to do, no CK wrap
    const again = await assignDevice(w.context, w.org, one, { kind: 'platform', device: pdev.id, platformSeq: 2 });
    expect(again.built).toBeNull();
    expect(w.client.of('GET /v1/wraps').length).toBe(1);
  });

  it('assigns an org device of the log to a further workgroup', async () => {
    const { w, a, one } = await setup();
    w.world.add(a.dev2!);
    await assignDevice(w.context, w.org, one, { kind: 'org', device: a.dev2!.id });
    expect(w.world.state.assigned(a.dev2!.id, one)).toBe(true);
    expect(holds(w, a.dev2!, WG, one)).toBe(true);
    expect(await refusal(assignDevice(w.context, w.org, one, { kind: 'org', device: 'unknown' }))).toBe('not_found');
  });

  it('names to the person that the assigned device did not get their key', async () => {
    // red on the old state: the assignment said nothing of it
    const { w, a, one } = await setup();
    w.world.add(a.dev2!);
    w.client.on('GET /v1/wraps', () => {
      throw new HubError('unavailable', 503);
    });
    const done = await assignDevice(w.context, w.org, one, { kind: 'org', device: a.dev2!.id });
    expect(done.built).not.toBeNull();
    expect(w.store.getState().followups.failed).toMatchObject([
      { id: `device-key ${a.dev2!.id}`, kind: 'device-key', code: 'unavailable' },
    ]);
  });

  it('refuses platform devices without platform access or a valid certification', async () => {
    const { w, a, one } = await setup();
    const target = { kind: 'platform' as const, device: a.pdev!.id, platformSeq: 2 };
    expect(await refusal(assignDevice(w.context, w.org, one, target))).toBe('platform_access_denied');
    // the hub refuses as well (its platform access is off) when the browser believes in a grant
    believe(w.store, w.hub.platform!.state.with({ orgAccess: new Map([[w.org, true]]) }));
    expect(await refusal(assignDevice(w.context, w.org, one, target))).toBe('log_rights');
    const priv = await setup({ private: true });
    const p = priv.a.pdev!.id;
    expect(
      await refusal(assignDevice(priv.w.context, priv.w.org, priv.one, { ...target, device: p, platformSeq: 1 })),
    ).toBe('log_rights');
    expect(
      await refusal(assignDevice(priv.w.context, priv.w.org, priv.one, { ...target, device: 'x', platformSeq: 2 })),
    ).toBe('log_rights');
    believe(priv.w.store, decertified(priv.w.hub.platform!.state));
    expect(await refusal(assignDevice(priv.w.context, priv.w.org, priv.one, { ...target, device: p }))).toBe(
      'log_rights',
    );
  });

  it('unassigns with the rotation of the workgroup and unpairs with the rotation of everything the device read', async () => {
    const { w, a, one } = await setup();
    const epochOne = w.world.state.epoch(WG, one);
    const epochOrg = w.world.state.epoch(ORG, w.org);
    await submitBatch(w.context, w.org, unassignPlan(a.dev1!.id, one));
    expect(w.world.state.assigned(a.dev1!.id, one)).toBe(false);
    expect(w.world.state.epoch(WG, one)).toBe(epochOne + 1);
    expect(w.world.state.epoch(ORG, w.org)).toBe(epochOrg);
    const epochDefault = w.world.state.epoch(WG, w.world.defaultWg);
    await submitBatch(w.context, w.org, unpairPlan(a.dev1!.id));
    expect(w.world.state.member(a.dev1!.id)).toBeNull();
    expect(w.world.state.epoch(WG, w.world.defaultWg)).toBe(epochDefault + 1);
    expect(w.world.state.epoch(ORG, w.org)).toBe(epochOrg + 1);
    expect(holds(w, a.dev1!, ORG, w.org)).toBe(false);
  });
});

describe('the whole organization (ADR-075)', () => {
  it('gives an org device to every workgroup with OK and the held WKs, then removes it with the rotation', async () => {
    const { w, a, one, old } = await setup();
    const dev2 = a.dev2!;
    w.world.add(dev2);
    expect(canAssignToOrg(w.world.state, keyRing(w.store, w.org))).toBe(true);
    const done = await assignDevice(w.context, w.org, WHOLE_ORG, { kind: 'org', device: dev2.id });
    expect(done.built!.body.entries.map((entry) => entry.body.type)).toEqual(['device_assign_org']);
    const state = w.world.state;
    expect(state.orgAssigned(dev2.id)).toBe(true);
    expect([one, old, w.world.defaultWg].every((wg) => state.assigned(dev2.id, wg))).toBe(true);
    expect(holds(w, dev2, ORG, w.org)).toBe(true);
    expect(holds(w, dev2, WG, one)).toBe(true);
    const rows = deviceRows(state, null, [], new Map());
    expect(rows.find((row) => row.id === dev2.id)).toMatchObject({ org: true, explicit: [w.world.defaultWg] });
    const epochOne = state.epoch(WG, one);
    const epochDefault = state.epoch(WG, w.world.defaultWg);
    await submitBatch(w.context, w.org, unassignOrgPlan(dev2.id));
    const after = w.world.state;
    expect(after.orgAssigned(dev2.id)).toBe(false);
    expect(after.assigned(dev2.id, w.world.defaultWg)).toBe(true);
    expect(after.epoch(WG, one)).toBe(epochOne + 1);
    expect(after.epoch(WG, w.world.defaultWg)).toBe(epochDefault);
  });

  it('gives a platform device to the organization and needs the current OK', async () => {
    const { w, a } = await setup({ private: true });
    const pdev = a.pdev!;
    w.world.add(pdev);
    await assignDevice(w.context, w.org, WHOLE_ORG, { kind: 'platform', device: pdev.id, platformSeq: 2 });
    expect(w.world.state.orgAssigned(pdev.id)).toBe(true);
    expect(canAssignToOrg(w.world.state, () => null)).toBe(false);
  });
});

describe('rename', () => {
  it('seals a device.profile event with the current OK and reads it in', async () => {
    const { w, a } = await setup();
    await renameDevice(w.context, w.org, a.dev1!.id, '  Studio  ');
    const event = w.hub.events.at(-1) as { header: Record<string, unknown> };
    expect(event.header).toMatchObject({ kind: 'device.profile', ref: a.dev1!.id, scope: ORG, scope_id: w.org });
    const key = keyRing(w.store, w.org)(ORG, w.org, w.world.state.epoch(ORG, w.org))!;
    const plain = await openEvent(key, event, a.ada!.identity.sigPublic());
    expect(JSON.parse(new TextDecoder().decode(plain))).toEqual({ label: 'Studio' });
    expect(w.ingested.at(-1)).toMatchObject({ org: w.org, scope: w.org });
    expect(w.ingested.at(-1)!.items[0]!.scope_seq).toBe(100);
  });

  it('reads nothing in when the hub answers after a sign-out', async () => {
    const { w, a } = await setup();
    w.client.on('POST /v1/events', () => {
      // a sign-out while the label is sent
      w.store.reset();
      return { results: [{ id: 'x', scope_id: w.org, scope_seq: 100, replayed: false }] };
    });
    await expect(renameDevice(w.context, w.org, a.dev1!.id, 'Studio')).resolves.toBeUndefined();
    expect(w.ingested).toEqual([]);
  });

  it('refuses bad labels, non-admins, unknown devices, a missing OK and malformed answers', async () => {
    const { w, a } = await setup();
    expect(await refusal(renameDevice(w.context, w.org, a.dev1!.id, ' '))).toBe('params_invalid');
    expect(await refusal(renameDevice(w.context, w.org, a.bob!.id, 'x'))).toBe('not_found');
    w.client.on('POST /v1/events', () => ({ results: [] }));
    expect(await refusal(renameDevice(w.context, w.org, a.dev1!.id, 'x'))).toBe('unavailable');
    w.client.on('POST /v1/events', () => null);
    expect(await refusal(renameDevice(w.context, w.org, a.dev1!.id, 'x'))).toBe('unavailable');
    w.client.on('POST /v1/events', () => ({ results: [{ scope_id: 'other', scope_seq: 1 }] }));
    expect(await refusal(renameDevice(w.context, w.org, a.dev1!.id, 'x'))).toBe('unavailable');
    w.client.on('POST /v1/events', () => ({ results: [{ scope_id: w.org, scope_seq: 'x' }] }));
    expect(await refusal(renameDevice(w.context, w.org, a.dev1!.id, 'x'))).toBe('unavailable');
    const bob = await setup({ as: 'bob' });
    expect(await refusal(renameDevice(bob.w.context, bob.w.org, bob.a.dev1!.id, 'x'))).toBe('forbidden');
    // no OK in memory
    const fresh = await setup();
    fresh.w.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [fresh.w.org]: { ...orgs.byId[fresh.w.org]!, keys: new Map() } },
    }));
    expect(await refusal(renameDevice(fresh.w.context, fresh.w.org, fresh.a.dev1!.id, 'x'))).toBe('epoch_stale');
  });
});
