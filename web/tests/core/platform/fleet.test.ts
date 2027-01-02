// U-WEB-core-platform-fleet: the platform overview of devices and VMs (06-web.md section 7.6) – the admin right from the
// verified platform log, the parsing of `GET /v1/platform/fleet` with the hub's groups, counts, CPU shares and summary,
// and the names an admin decrypts itself.
import { describe, expect, it } from 'vitest';
import figures from '../../../../contracts/fixtures/api/platform-fleet.response/valid/figures.json';
import oneDevice from '../../../../contracts/fixtures/api/platform-fleet.response/valid/device.json';
import gone from '../../../../contracts/fixtures/api/platform-fleet.response/valid/device-gone.json';
import firstPage from '../../../../contracts/fixtures/api/platform-fleet.response/valid/overview.json';
import pageOrgs from '../../../../contracts/fixtures/api/platform-fleet.response/valid/page-orgs.json';
import pageVms from '../../../../contracts/fixtures/api/platform-fleet.response/valid/page-vms.json';
import { VerifiedPlatformLog } from '../../../src/core/log/platform';
import { pairKey } from '../../../src/core/log/state';
import { netRates } from '../../../src/core/monitoring/overview';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  assignmentOf,
  ciPullKey,
  ciPullsOf,
  deviceTarget,
  fleetQueueOf,
  groupsOf,
  isOutdated,
  isPlatformAdmin,
  type KnownNames,
  mergeNames,
  NO_NAMES,
  orgName,
  overviewTarget,
  parseFleet,
  readFleet,
  readFleetOrgs,
  readFleetVms,
  runnerOutdated,
  sharedOf,
  workStateOf,
} from '../../../src/core/platform/fleet';
import { selectKnownNames } from '../../../src/core/platform/fleet-names';
import { putEvents } from '../../../src/core/store/slices/events';
import { orgWorld } from '../org/world';
import { names as putNames } from '../../ui/org-world';
import { DEVICE, deviceJson, FLEET_SUMMARY, NO_GROUPS, OLDER_SUMMARY, ORG, vmJson } from './fleet-fixtures';

const OTHER_DEVICE = '01930014-0000-7000-8000-000000000015';
const PRIVATE = '01930001-0000-7000-8000-000000000002';
const TEAM = '01930001-0000-7000-8000-000000000003';
const OWNER = '01930003-0000-7000-8000-000000000001';
const STRANGER = '01930003-0000-7000-8000-000000000002';

const body = (): Record<string, unknown> => ({
  devices: [
    deviceJson({ group_counts: { agent: 1, pool: 1, work: 1, ci: 1, stopped: 2, broken: 1 } }),
    deviceJson({
      device_id: OTHER_DEVICE,
      kind: 'org',
      owner_org: ORG,
      latest: null,
      cpu_share: null,
      group_counts: { ...NO_GROUPS, agent: 1 },
    }),
  ],
  vms: [
    vmJson('vm-00000001'),
    vmJson('vm-00000002', { kind: 'pool', org_id: null, wg_id: null, sessions: 0, state: 'pool', group: 'pool' }),
    vmJson('wvm-00000003', { kind: 'work', sessions: null, session_id: OWNER, group: 'work' }),
    vmJson('wvm-00000004', { kind: 'work', state: 'stopped', sessions: null, session_id: OWNER, group: 'stopped' }),
    vmJson('vm-00000005', { state: 'stopped', broken: true, group: 'broken' }),
    vmJson('vm-00000006', { state: 'stopping', group: 'stopped' }),
    vmJson('vm-00000007', { kind: 'ci', group: 'ci' }),
    vmJson('vm-00000008', { device_id: OTHER_DEVICE }),
  ],
  orgs: [
    { org_id: ORG, private: false, owner_id: null },
    { org_id: PRIVATE, private: true, owner_id: OWNER },
    { org_id: TEAM, private: false, owner_id: null },
    { org_id: '01930001-0000-7000-8000-000000000009', private: true, owner_id: null },
  ],
  summary: FLEET_SUMMARY,
});

describe('the platform admin right', () => {
  it('is the role operator or inviter of the verified platform log', async () => {
    const w = await orgWorld();
    const current = w.store.getState().orgs.platform!;
    const withRole = (role: string) =>
      new VerifiedPlatformLog(current.entries, [
        ...current.states,
        current.state.with({ roles: new Map([[pairKey(w.me.id, role), 1]]) }),
      ]).state;
    expect(isPlatformAdmin(null, w.me.id)).toBe(false);
    expect(isPlatformAdmin(current.state, null)).toBe(false);
    expect(isPlatformAdmin(current.state, w.me.id)).toBe(false);
    expect(isPlatformAdmin(withRole('operator'), w.me.id)).toBe(true);
    expect(isPlatformAdmin(withRole('inviter'), w.me.id)).toBe(true);
    expect(isPlatformAdmin(withRole('support'), w.me.id)).toBe(false);
  });
});

describe('parseFleet', () => {
  it('reads devices, VMs and orgs and leaves malformed items out', () => {
    const raw = body();
    (raw.devices as unknown[]).push(
      null,
      deviceJson({ device_id: 1 }),
      deviceJson({ kind: 'other' }),
      deviceJson({ state: 1 }),
      deviceJson({ owner_org: 1 }),
      deviceJson({ org_ids: 'x' }),
      deviceJson({ org_ids: [1] }),
      deviceJson({ online: 'yes' }),
      deviceJson({ last_seen_at: 5 }),
      deviceJson({ agent_version: null }),
      deviceJson({ capacity: {} }),
      deviceJson({ capacity_low: null }),
      deviceJson({ latest: { ts: 'x' } }),
      deviceJson({ memory_use: null }),
      deviceJson({ cpu_share: 1.5 }),
      deviceJson({ cpu_share: undefined }),
      deviceJson({ group_counts: { ...NO_GROUPS, ci: -1 } }),
      deviceJson({ group_counts: null }),
    );
    (raw.vms as unknown[]).push(
      7,
      vmJson('vm-x', { vm_id: 1 }),
      vmJson('vm-x', { kind: 'other' }),
      vmJson('vm-x', { device_id: null }),
      vmJson('vm-x', { state: null }),
      vmJson('vm-x', { broken: 'no' }),
      vmJson('vm-x', { org_id: 3 }),
      vmJson('vm-x', { wg_id: 3 }),
      vmJson('vm-x', { sessions: -1 }),
      vmJson('vm-x', { session_id: 3 }),
      vmJson('vm-x', { size: null }),
      vmJson('vm-x', { size: { cpus: 'x', memory_bytes: 1, disk_bytes: 1 } }),
      vmJson('vm-x', { size: { cpus: 1, memory_bytes: -1, disk_bytes: 1 } }),
      vmJson('vm-x', { size: { cpus: 1, memory_bytes: 1, disk_bytes: 1.5 } }),
      vmJson('vm-x', { latest: { ts: 'x' } }),
      vmJson('vm-x', { group: 'other' }),
      vmJson('vm-x', { group: undefined }),
    );
    (raw.orgs as unknown[]).push(null, { org_id: 1, private: true, owner_id: null }, { org_id: ORG, private: 'x' });
    (raw.orgs as unknown[]).push({ org_id: ORG, private: true, owner_id: 1 });
    const fleet = parseFleet(raw);
    expect(fleet.devices.map((item) => item.device_id)).toEqual([DEVICE, OTHER_DEVICE]);
    expect(fleet.devices[0]).toMatchObject({ name_hint: 'Mac Studio M5 Ultra', cpu_share: 1.5 / 24, stale: false });
    expect(fleet.devices[1]).toMatchObject({ stale: true, cpu_share: null }); // no sample
    expect(fleet.vms).toHaveLength(8);
    expect(fleet.vms[0]).toMatchObject({ kind: 'agent', group: 'agent', size: { cpus: 4 } });
    expect(fleet.orgs).toHaveLength(4);
    expect(fleet.summary).toEqual(FLEET_SUMMARY);
    expect(fleet.devices_truncated).toBeUndefined();
    const cut = parseFleet({ ...body(), devices_truncated: true, vms_truncated: true, orgs_truncated: true });
    expect([cut.devices_truncated, cut.vms_truncated, cut.orgs_truncated]).toEqual([true, true, true]);
    expect(fleet.devices[0]!.org_ids_truncated).toBeUndefined();
    const many = parseFleet({ ...body(), devices: [deviceJson({ org_ids_truncated: true })] });
    expect(many.devices[0]!.org_ids_truncated).toBe(true);
    expect(parseFleet({ ...body(), devices: [deviceJson({ stale: true })] }).devices[0]!.stale).toBe(true);
    expect(parseFleet({ ...body(), vms: [vmJson('vm-1', { latest: null })] }).vms[0]!.stale).toBe(true);
  });

  it('reads the active work and the pause of a device, and "not known" where an older hub sends none', () => {
    const pause = { at: '2026-12-16T08:00:00.000Z', by: OWNER, reason: 'firmware update' };
    const fleet = parseFleet({
      ...body(),
      devices: [
        deviceJson({ active: { sessions: 3, vms: 2 }, pause }),
        deviceJson({ device_id: OTHER_DEVICE, active: { sessions: 0, vms: 0 }, pause: null }),
      ],
    });
    // the operator's ID is left out: the page names no person
    // `tests`: an older hub sends none (null, not known), never a zero the hub did not count
    expect(fleet.devices.map((item) => [item.active, item.pause])).toEqual([
      [
        { sessions: 3, vms: 2, tests: null },
        { at: pause.at, reason: 'firmware update' },
      ],
      [{ sessions: 0, vms: 0, tests: null }, null],
    ]);
    // an older hub: no active work, no pause and none of the new figures - never a zero the hub did not count
    const older = parseFleet({ ...body(), summary: OLDER_SUMMARY });
    expect(older.devices.map((item) => [item.active, item.pause])).toEqual([
      [null, null],
      [null, null],
    ]);
    expect(older.summary).toEqual({
      ...OLDER_SUMMARY,
      paused: null,
      active_vms: null,
      active_sessions: null,
      test_vms: null,
      active_test_vms: null,
      // ADR-3035: and no devices per state, which an older hub does not send
      states: null,
    });
    // malformed values read as not known, the device stays
    for (const active of [null, {}, { sessions: -1, vms: 0 }, { sessions: 1, vms: 1.5 }, 'x']) {
      expect(parseFleet({ ...body(), devices: [deviceJson({ active })] }).devices[0]!.active).toBeNull();
    }
    for (const bad of [{ at: 1, reason: 'x' }, { at: pause.at }, 'x']) {
      expect(parseFleet({ ...body(), devices: [deviceJson({ pause: bad })] }).devices[0]!.pause).toBeNull();
    }
    const odd = { ...FLEET_SUMMARY, paused: -1, active_vms: '3', active_sessions: 1.5 };
    expect(parseFleet({ ...body(), summary: odd }).summary).toMatchObject({
      paused: null,
      active_vms: null,
      active_sessions: null,
    });
  });

  it('reads the start failures the hub judged (rule E-78 point 6) and drops none or a malformed value', () => {
    const judged = (start_failures: unknown) =>
      parseFleet({ ...body(), devices: [deviceJson({ start_failures })] }).devices[0]!;
    const failing = { count: 17, failing: true, threshold: 3, window_seconds: 1800 };
    const calm = { count: 0, failing: false, threshold: 3, window_seconds: 1800 };
    expect(judged(failing).start_failures).toEqual(failing);
    expect(judged(calm).start_failures).toEqual(calm);
    for (const bad of [
      undefined,
      null,
      { count: 17, failing: 'yes', threshold: 3, window_seconds: 1800 },
      { count: -1, failing: true, threshold: 3, window_seconds: 1800 },
      { count: 17, failing: true, threshold: 0, window_seconds: 1800 },
      { count: 17, failing: true, threshold: 3 },
    ]) {
      const device = judged(bad);
      expect(device.device_id, JSON.stringify(bad)).toBe(DEVICE);
      expect(device.start_failures, JSON.stringify(bad)).toBeNull();
    }
  });

  it('reads the operations that wait for their start and drops none or a malformed value', () => {
    const read = (operations_waiting: unknown) =>
      parseFleet({ ...body(), devices: [deviceJson({ operations_waiting })] }).devices[0]!.operations_waiting;
    const late = { count: 57, oldest_seconds: 610, limit_seconds: 120 };
    const calm = { count: 0, oldest_seconds: null, limit_seconds: 120 };
    expect(read(late)).toEqual(late);
    expect(read(calm)).toEqual(calm);
    expect(read({ ...late, at: '2026-12-31T10:06:00.000Z' })).toEqual({ ...late, at: '2026-12-31T10:06:00.000Z' });
    for (const bad of [
      undefined,
      null,
      { count: -1, oldest_seconds: 610, limit_seconds: 120 },
      { count: 57, oldest_seconds: '610', limit_seconds: 120 },
      { count: 57, oldest_seconds: 610, limit_seconds: 0 },
      { count: 57, oldest_seconds: 610 },
      // a number without an age and an age without a number contradict themselves
      { count: 57, oldest_seconds: null, limit_seconds: 120 },
      { count: 0, oldest_seconds: 610, limit_seconds: 120 },
      { ...late, at: 'yesterday' },
    ]) {
      expect(read(bad), JSON.stringify(bad)).toBeNull();
    }
  });

  it('reads the features by which a device differs (rule E-78) and drops none, an empty or a malformed value', () => {
    const judged = (feature_difference: unknown) =>
      parseFleet({ ...body(), devices: [deviceJson({ feature_difference })] }).devices[0]!;
    for (const difference of [
      { extra: ['ci.checks'], missing: [] },
      { extra: [], missing: ['vnc'] },
    ]) {
      expect(judged(difference).feature_difference).toEqual(difference);
    }
    for (const bad of [
      undefined,
      null,
      { extra: [], missing: [] },
      { extra: ['ci.checks'] },
      { extra: 'ci.checks', missing: [] },
      { extra: [''], missing: [] },
      { extra: [1], missing: [] },
    ]) {
      const device = judged(bad);
      expect(device.device_id, JSON.stringify(bad)).toBe(DEVICE);
      expect(device.feature_difference, JSON.stringify(bad)).toBeNull();
    }
  });

  it('reads what fills a disk (STORAGE-NOTICE) and drops none, an empty or a malformed value', () => {
    const judged = (storage_notice: unknown) =>
      parseFleet({ ...body(), devices: [deviceJson({ storage_notice })] }).devices[0]!;
    const reason = { reason: 'subagent', count: 3, since: '2026-11-27T08:00:00.000Z' };
    const held = { count: 3, bytes: 5, after_seconds: 86400, reasons: [reason] };
    const low = { need: 'build', free_bytes: 1, needed_bytes: 2 };
    const shown = { count: 3, bytes: 5, reasons: [reason] };
    expect(judged({ held_vms: held, low_disk: low }).storage_notice).toEqual({ held_vms: shown, low_disk: low });
    expect(judged({ held_vms: null, low_disk: low }).storage_notice).toEqual({ held_vms: null, low_disk: low });
    // an older hub names no need: a VM start
    const older = { free_bytes: 1, needed_bytes: 2 };
    expect(judged({ held_vms: null, low_disk: older }).storage_notice?.low_disk).toEqual({ need: 'start', ...older });
    // two causes this client does not know are one, a malformed one is dropped, and no measured size
    const oldest = '2026-11-20T08:00:00.000Z';
    const reasons = [
      { ...reason, reason: 'later' },
      reason,
      { reason: 'newest', count: 2, since: oldest },
      { reason: 'subagent' },
    ];
    expect(judged({ held_vms: { ...held, bytes: null, reasons }, low_disk: null }).storage_notice).toEqual({
      held_vms: { count: 3, bytes: null, reasons: [{ reason: 'unknown', count: 5, since: oldest }, reason] },
      low_disk: null,
    });
    // whichever of them the hub names first
    expect(judged({ held_vms: { ...held, reasons: reasons.toReversed() }, low_disk: null }).storage_notice).toEqual({
      held_vms: { ...shown, reasons: [{ reason: 'unknown', count: 5, since: oldest }, reason] },
      low_disk: null,
    });
    for (const bad of [
      undefined,
      null,
      'full',
      { held_vms: null, low_disk: null },
      { held_vms: { ...held, count: 0 }, low_disk: { free_bytes: -1, needed_bytes: 2 } },
    ]) {
      const device = judged(bad);
      expect(device.device_id, JSON.stringify(bad)).toBe(DEVICE);
      expect(device.storage_notice, JSON.stringify(bad)).toBeNull();
    }
  });

  it('reads the runner version the hub judged (KONZEPT E-89) and "not known" for none or a malformed one', () => {
    const judged = (runner_version: unknown) =>
      parseFleet({ ...body(), devices: [deviceJson({ runner_version })] }).devices[0]!;
    const lower = { state: 'below_minimum_version', running: 4, expected: 5 };
    const unknown = { state: 'below_minimum_version', running: null, expected: 5 };
    const equal = { state: 'ok', running: 5, expected: 5 };
    const greater = { state: 'ok', running: 6, expected: 5 };
    expect(judged(lower).runner_version).toEqual(lower);
    expect(runnerOutdated(judged(lower))).toEqual(lower);
    expect(runnerOutdated(judged(unknown))).toEqual(unknown);
    for (const meets of [equal, greater]) {
      expect(judged(meets).runner_version).toEqual(meets);
      expect(runnerOutdated(judged(meets))).toBeNull();
    }
    // the client follows the hub's state and compares no numbers of its own
    const odd = { state: 'ok', running: 1, expected: 5 };
    expect(runnerOutdated(judged(odd))).toBeNull();
    // an older hub sends none, and a malformed value is dropped: "not known", the device stays and is not outdated
    for (const bad of [
      undefined,
      null,
      'below_minimum_version',
      { state: 'unknown', running: 4, expected: 5 },
      { state: 'ok', running: '5', expected: 5 },
      // a runner that named no version is always below the minimum (ADR-1299 section 2): "ok" without one is malformed
      { state: 'ok', running: null, expected: 5 },
      { state: 'ok', running: 0, expected: 5 },
      { state: 'ok', running: 4.5, expected: 5 },
      { state: 'ok', running: 2 ** 31, expected: 5 },
      { state: 'ok', running: 5 },
      { state: 'ok', running: 5, expected: 0 },
      { state: 'ok', running: 5, expected: '5' },
    ]) {
      const device = judged(bad);
      expect(device.device_id, JSON.stringify(bad)).toBe(DEVICE);
      expect(device.runner_version, JSON.stringify(bad)).toBeNull();
      expect(runnerOutdated(device)).toBeNull();
    }
  });

  it('refuses a malformed body, also one without the hub’s summary', () => {
    const lists = { devices: [], vms: [], orgs: [] };
    for (const bad of [
      null,
      [],
      { devices: [], vms: [], summary: FLEET_SUMMARY },
      { devices: {}, vms: [], orgs: [], summary: FLEET_SUMMARY },
      lists,
      { ...lists, summary: { ...FLEET_SUMMARY, devices: -1 } },
      { ...lists, summary: { ...FLEET_SUMMARY, online: '1' } },
      { ...lists, summary: { ...FLEET_SUMMARY, vms: 1.5 } },
      { ...lists, summary: { ...FLEET_SUMMARY, memory_alarms: null } },
    ]) {
      expect(() => parseFleet(bad), JSON.stringify(bad)).toThrow(HubError);
    }
  });

  it('takes the hub’s figures of the shared fixture as they came', () => {
    // contracts/fixtures/api/platform-fleet.response/valid/figures.json: the hub tests produce it, the agent tool
    // prints it
    const fleet = parseFleet(figures);
    expect(fleet.summary).toEqual({
      devices: 3,
      online: 2,
      paused: 0,
      vms: 7,
      memory_alarms: 1,
      active_vms: 1,
      active_sessions: 2,
      test_vms: { ci: 0, test_run: 0 },
      active_test_vms: { ci: 0, test_run: 0 },
      // ADR-3035: the fixture predates the devices per state, which a hub without them leaves out
      states: null,
    });
    // the agent VM with its two sessions is the device's active work; the pool, stopped, set aside and stale work VM
    // are inventory only
    expect(fleet.devices[0]!.active).toEqual({ sessions: 2, vms: 1, tests: 0 });
    // the pause of a production release: its time and reason, without the release's own fields
    expect(fleet.devices[0]!.pause).toEqual({
      at: '2026-12-04T11:00:00.000Z',
      reason: 'Production release 0123456789ab',
    });
    expect(fleet.vms.map((item) => item.group)).toEqual(['agent', 'pool', 'stopped', 'broken', 'work']);
    const device = fleet.devices[0]!;
    // its CPU fully in use is its load score and no reason of the capacity warning (ADR-819)
    expect(device).toMatchObject({
      cpu_share: 0.25,
      capacity_reasons: [],
      load: { score_pct: 100, cpu_pct: 100, memory_pct: 47, fresh: true },
    });
    expect(netRates(device)).toEqual({ rx: 1000, tx: 2000 });
    expect(device.latest).toMatchObject({ mem_share: 0.25, disk_share: 0.25, guest_mem_available_share: null });
    const vm = fleet.vms[0]!;
    expect(vm.memory_share).toBe(0.5);
    expect(vm.latest).toMatchObject({ mem_share: 0.5, disk_share: 0.25, guest_mem_available_share: 0.125 });
    expect(groupsOf(fleet, device).map((entry) => [entry.group, entry.count, entry.vms.length])).toEqual([
      ['agent', 1, 1],
      ['pool', 1, 1],
      ['work', 1, 1],
      ['ci', 0, 0],
      ['test_run', 0, 0],
      ['stopped', 1, 1],
      ['broken', 1, 1],
    ]);
    // the hub's sums of the listed devices' hardware: its one device reported 36 CPUs and no RAM
    expect(fleet.hardware_total).toEqual({
      devices: 1,
      cpus: 36,
      cpus_devices: 1,
      memory_total_mib: null,
      memory_devices: 0,
      pool_ready: 0,
      // FLEET-HARDWARE: the size and free space of its disk (8000 - 2000 of its sample)
      disk_total_bytes: 8000,
      disk_free_bytes: 6000,
      disk_devices: 1,
      // HOST-CPU-SPLIT: the sums of the parts of its CPU in use
      cpu_split: { vms: 4.5, platform: 2, rest: 2.5 },
      cpu_split_devices: 1,
    });
    expect(device.disk_free_bytes).toBe(6000);
    expect(device.cpu_split).toEqual({ vms: 4.5, platform: 2, rest: 2.5 });
  });

  it('takes the hub’s split of a device’s CPU as it came, and "not measured" for none or a malformed one', () => {
    const split = (value: unknown) =>
      parseFleet({ ...body(), devices: [deviceJson({ cpu_split: value })] }).devices[0]!.cpu_split;
    const measured = { vms: 3.2, platform: 0.4, rest: 0 };
    expect(split(measured)).toEqual(measured);
    for (const bad of [null, undefined, 4, { ...measured, vms: null }, { ...measured, rest: -1 }, { vms: 1 }]) {
      expect(split(bad), JSON.stringify(bad)).toBeNull();
    }
  });

  it('takes the hub’s sums of the CPU split as they came, and none from an older hub', () => {
    const total = { devices: 3, cpus: 48, cpus_devices: 2, memory_total_mib: 1, memory_devices: 3 };
    const sums = (extra: Record<string, unknown>) =>
      parseFleet({ ...body(), hardware_total: { ...total, ...extra } }).hardware_total;
    const cores = { cpu_vms_cores: 4.5, cpu_platform_cores: 2, cpu_rest_cores: 2.5 };
    expect(sums({ ...cores, cpu_split_devices: 2 })).toMatchObject({
      cpu_split: { vms: 4.5, platform: 2, rest: 2.5 },
      cpu_split_devices: 2,
    });
    const none = { cpu_vms_cores: null, cpu_platform_cores: null, cpu_rest_cores: null, cpu_split_devices: 0 };
    expect(sums(none)).toMatchObject({ cpu_split: null, cpu_split_devices: 0 });
    expect(sums({})).toMatchObject({ cpu_split: null, cpu_split_devices: null });
  });

  it('takes the hub’s free disk of a device as it came, and "not known" for none or a malformed one', () => {
    const free = (value: unknown) =>
      parseFleet({ ...body(), devices: [deviceJson({ disk_free_bytes: value })] }).devices[0]!.disk_free_bytes;
    expect(free(90 * 2 ** 30)).toBe(90 * 2 ** 30);
    expect(free(0)).toBe(0); // really full
    for (const bad of [null, undefined, -1, 1.5, '90']) expect(free(bad), String(bad)).toBeNull();
  });

  it('takes the hub’s disk sums as they came, and none from an older hub or a malformed part', () => {
    const noSplit = { cpu_split: null, cpu_split_devices: null };
    const total = {
      devices: 9,
      cpus: 212,
      cpus_devices: 9,
      memory_total_mib: 1376 * 1024,
      memory_devices: 9,
      pool_ready: 3,
    };
    const disk = { disk_total_bytes: 4 * 2 ** 40, disk_free_bytes: 2 ** 40, disk_devices: 8 };
    expect(parseFleet({ ...body(), hardware_total: { ...total, ...disk } }).hardware_total).toEqual({
      ...total,
      ...disk,
      ...noSplit,
    });
    const none = { disk_total_bytes: null, disk_free_bytes: null, disk_devices: 0 };
    expect(parseFleet({ ...body(), hardware_total: { ...total, ...none } }).hardware_total).toEqual({
      ...total,
      ...none,
      ...noSplit,
    });
    const unknown = { disk_total_bytes: null, disk_free_bytes: null, disk_devices: null };
    for (const bad of [
      {},
      { ...disk, disk_devices: -1 },
      { ...disk, disk_total_bytes: '4' },
      { ...disk, disk_free_bytes: 1.5 },
    ]) {
      expect(
        parseFleet({ ...body(), hardware_total: { ...total, ...bad } }).hardware_total,
        JSON.stringify(bad),
      ).toEqual({ ...total, ...unknown, ...noSplit });
    }
  });

  it('takes the hub’s hardware total as it came, and none from an older hub or a malformed one', () => {
    const total = { devices: 9, cpus: 212, cpus_devices: 9, memory_total_mib: 1376 * 1024, memory_devices: 9 };
    // an older hub sends neither the warm pool total nor the sums of the disk and the CPU split: not known, never zero
    const unknown = {
      pool_ready: null,
      disk_total_bytes: null,
      disk_free_bytes: null,
      disk_devices: null,
      cpu_split: null,
      cpu_split_devices: null,
    };
    expect(parseFleet({ ...body(), hardware_total: total }).hardware_total).toEqual({ ...total, ...unknown });
    const warm = { ...total, pool_ready: 4 };
    expect(parseFleet({ ...body(), hardware_total: warm }).hardware_total).toEqual({
      ...warm,
      ...unknown,
      pool_ready: 4,
    });
    expect(parseFleet(body()).hardware_total).toBeNull();
    for (const bad of [
      null,
      [],
      { ...total, devices: -1 },
      { ...total, cpus: '212' },
      { ...total, cpus_devices: null },
      { ...total, memory_total_mib: 1.5 },
      { ...total, memory_devices: undefined },
    ]) {
      expect(parseFleet({ ...body(), hardware_total: bad }).hardware_total, JSON.stringify(bad)).toBeNull();
    }
  });

  it('reads what each VM carries, why work waits and the work state; "not known" where an older hub sends none', () => {
    // as the hub sends it: the image an index into `images`, the cap stated once in `assignment_cap`
    const assignment = {
      role: 'ci',
      image: 1,
      activity: 'executing',
      reported_at: '2026-12-21T09:00:00.000Z',
      ci: { check: 'light', check_id: 'ck-0123456789ab' },
    };
    const images = ['work-2026.12.19', 'work-2026.12.20'];
    const cap = { cpus_max: 1, roles: ['browser', 'session', 'task'] };
    // as the client reads it: every detail resolved
    const read = { ...assignment, image: 'work-2026.12.20', cpus_max: null };
    const pull = {
      vm_id: 'wvm-c1000001',
      session_id: OWNER,
      sha: 'c'.repeat(40),
      repo: 'dfxswiss/agent',
      number: 1888,
    };
    const queue = {
      waiting: { session: 0, work: 2, ci: 1 },
      reasons: { memory: 1, cpu: 1, none: 1 },
      oldest_since: '2026-12-21T08:57:00.000Z',
      reported_at: '2026-12-21T09:00:00.000Z',
    };
    const counts = { starting: 0, executing: 1, idle: 0, unknown: 0 };
    const workState = {
      queued: 3,
      waiting_for_vm: { session: 0, work: 2, ci: 1 },
      queues_unknown: 1,
      vms: { work: { ...counts, idle: 2 }, ci: counts, test_run: counts },
    };
    const fleet = parseFleet({
      ...body(),
      devices: [deviceJson({ vm_queue: queue }), deviceJson({ device_id: OTHER_DEVICE, vm_queue: null })],
      vms: [
        vmJson('wvm-c1000001', { kind: 'ci', group: 'ci', task_id: OWNER, assignment }),
        vmJson('vm-1'),
        vmJson('wvm-c1000003', {
          kind: 'work',
          group: 'work',
          task_id: OWNER,
          // reported with the newest sample: the hub sends no time of its own
          assignment: { ...assignment, role: 'task', ci: null, image: 0, reported_at: null, activity: 'idle' },
        }),
      ],
      work_state: workState,
      images,
      assignment_cap: cap,
      ci_pulls: [pull, { ...pull, vm_id: 'wvm-c1000009', number: 0 }, null],
    });
    expect(fleet.vms[0]).toMatchObject({ task_id: OWNER, assignment: read });
    expect(fleet.vms[1]).toMatchObject({ task_id: null, assignment: null });
    // the cap holds for the task VM's role; its report time is its newest sample's
    expect(fleet.vms[2]!.assignment).toMatchObject({
      role: 'task',
      image: 'work-2026.12.19',
      cpus_max: 1,
      reported_at: fleet.vms[2]!.latest?.ts ?? null,
    });
    expect(fleet.devices.map((item) => item.vm_queue)).toEqual([queue, null]);
    expect(fleet.work_state).toEqual(workState);
    // the pull requests of the reader's own organizations, by VM; a malformed entry is left out
    expect([...fleet.ci_pulls.values()]).toEqual([pull]);
    // an older hub: none of them, read as not known
    const older = parseFleet(body());
    expect([older.work_state, older.devices[0]!.vm_queue, older.vms[0]!.assignment]).toEqual([null, null, null]);
    expect(older.ci_pulls.size).toBe(0);
    const key = ciPullKey(pull.vm_id, pull.session_id)!;
    expect(ciPullsOf([{ ...pull, repo: null, number: null }]).get(key)).toEqual({
      ...pull,
      repo: null,
      number: null,
    });
    // keyed by VM and session: a VM of another session that drew the same ID gets no entry of this one
    const repeated = ciPullsOf([pull, { ...pull, session_id: OTHER_DEVICE, number: 7 }]);
    expect(repeated.get(key)?.number).toBe(1888);
    expect(repeated.get(ciPullKey(pull.vm_id, OTHER_DEVICE)!)?.number).toBe(7);
    expect(ciPullKey(pull.vm_id, null)).toBeNull();
    // an entry without its session (a hub before the follow-up of #1888) is not matched, never put on a VM
    const { session_id: _session, ...unkeyed } = pull;
    expect(ciPullsOf([unkeyed]).size).toBe(0);
    // a malformed one is not known, never a guess
    const shared = sharedOf(images, cap);
    for (const bad of [
      { ...assignment, activity: 'busy' },
      { ...assignment, role: 'other' },
      { ...assignment, image: 2 }, // no such image
      { ...assignment, image: 'work-2026.12.20' }, // a name instead of its index
      { ...assignment, ci: { check: 'light' } },
      { ...assignment, reported_at: 5 }, // a time that is no text
    ]) {
      expect(assignmentOf(bad, shared), JSON.stringify(bad)).toBeNull();
    }
    // no image named; an older runner that reported no assignment: no role, and no report time either, whatever the
    // sample's time
    expect(assignmentOf({ ...assignment, image: null }, shared)?.image).toBeNull();
    expect(
      assignmentOf(
        { ...assignment, role: null, image: null, reported_at: null, ci: null },
        shared,
        '2026-12-22T10:00:00.000Z',
      ),
    ).toEqual({ role: null, image: null, activity: assignment.activity, reported_at: null, ci: null, cpus_max: null });
    // a malformed cap or image list counts as none sent
    expect(sharedOf([1], { cpus_max: 0, roles: ['task'] })).toEqual({ images: [], cap: null });
    expect(fleetQueueOf({ ...queue, reasons: { other: 1 } })).toBeNull();
    expect(fleetQueueOf({ ...queue, waiting: { work: 1 } })).toBeNull();
    expect(workStateOf({ ...workState, vms: { work: counts, ci: counts } })).toBeNull();
  });

  it('keeps the time the hub built the answer for and its mark "outdated" only with that time', () => {
    const BUILT = '2026-12-26T20:00:00.000Z';
    // an older hub sends neither: a current answer without a time
    const older = parseFleet(body());
    expect(older).not.toHaveProperty('built_at');
    expect(older).not.toHaveProperty('outdated');
    expect(isOutdated(older)).toBe(false);
    expect(isOutdated(null)).toBe(false);
    // a fresh answer: its time, no mark
    const fresh = parseFleet({ ...body(), built_at: BUILT, outdated: false });
    expect(fresh.built_at).toBe(BUILT);
    expect(fresh).not.toHaveProperty('outdated');
    expect(isOutdated(fresh)).toBe(false);
    // an outdated answer: both, read as outdated
    const old = parseFleet({ ...body(), built_at: BUILT, outdated: true });
    expect(old).toMatchObject({ built_at: BUILT, outdated: true });
    expect(isOutdated(old)).toBe(true);
    // a mark without a time to name, a time that is no time and a mark that is no boolean are left out
    for (const bad of [
      { outdated: true },
      { built_at: 'yesterday', outdated: true },
      { built_at: 5, outdated: true },
    ]) {
      const parsed = parseFleet({ ...body(), ...bad });
      expect(parsed, JSON.stringify(bad)).not.toHaveProperty('built_at');
      expect(parsed, JSON.stringify(bad)).not.toHaveProperty('outdated');
    }
    expect(parseFleet({ ...body(), built_at: BUILT, outdated: 'yes' })).not.toHaveProperty('outdated');
    // a hand-made answer with the mark but no time is not read as outdated either
    expect(isOutdated({ ...older, outdated: true })).toBe(false);
  });

  it('is read with GET /v1/platform/fleet', async () => {
    const calls: string[] = [];
    const client = {
      request: async (method: string, target: string) => {
        calls.push(`${method} ${target}`);
        return body();
      },
    };
    expect((await readFleet(client as never)).devices).toHaveLength(2);
    expect(calls).toEqual(['GET /v1/platform/fleet']);
  });

  it('asks for ten devices of each list, and on the page of a device for the first VMs of each group', async () => {
    expect(overviewTarget({ state: '', kind: '', sort: null })).toBe('/v1/platform/fleet?part=overview&limit=10');
    // the one state of a device is the hub's order `status`
    expect(overviewTarget({ state: 'paused', kind: 'org', sort: { column: 'state', direction: 'asc' } })).toBe(
      '/v1/platform/fleet?part=overview&limit=10&state=paused&kind=org&sort=status&dir=asc',
    );
    // the least free first is the hub's most used first
    expect(overviewTarget({ state: '', kind: '', sort: { column: 'load', direction: 'asc' } })).toBe(
      '/v1/platform/fleet?part=overview&limit=10&sort=load&dir=desc',
    );
    expect(overviewTarget({ state: '', kind: '', sort: { column: 'load', direction: 'desc' } })).toBe(
      '/v1/platform/fleet?part=overview&limit=10&sort=load&dir=asc',
    );
    expect(deviceTarget('d-1', '', 3)).toBe('/v1/platform/fleet?part=device&device=d-1&limit=3');
    const calls: string[] = [];
    const client = {
      request: async (_method: string, target: string) => {
        calls.push(target);
        return oneDevice;
      },
    };
    await readFleet(client as never, deviceTarget('d-1', 'running', 3));
    expect(calls).toEqual(['/v1/platform/fleet?part=device&device=d-1&limit=3&state=running']);
  });

  it('takes what the hub counts beside the first rows of a part, and refuses a part without it', () => {
    const fleet = parseFleet(firstPage);
    expect(fleet.devices_total).toBe(firstPage.devices_total);
    expect(fleet.first).toMatchObject({ total: firstPage.total, waitingTotal: firstPage.waiting_total });
    expect(fleet.first!.waiting.map((device) => device.device_id)).toEqual(
      firstPage.waiting.map((device) => device.device_id),
    );
    expect(fleet.groups).toBeUndefined();
    const single = parseFleet(oneDevice);
    expect(single.first).toBeUndefined();
    expect(single.devices).toHaveLength(1);
    const entries = groupsOf(single, single.devices[0]!);
    expect(Object.fromEntries(entries.map(({ group, total, attention }) => [group, { total, attention }]))).toEqual(
      oneDevice.groups,
    );
    // a device the hub does not list: no device, and the groups hold nothing
    expect(parseFleet(gone).devices).toEqual([]);
    // the whole overview names none of it
    const whole = parseFleet(body());
    expect([whole.devices_total, whole.first, whole.groups]).toEqual([undefined, undefined, undefined]);
    for (const bad of [
      { ...firstPage, devices_total: null },
      { ...firstPage, total: -1 },
      { ...firstPage, waiting_total: undefined },
      { ...oneDevice, groups: null },
      { ...oneDevice, groups: { ...oneDevice.groups, pool: { attention: true } } },
      { ...oneDevice, groups: { ...oneDevice.groups, pool: null } },
    ])
      expect(() => parseFleet(bad)).toThrow(expect.objectContaining({ code: 'unavailable' }));
  });

  it('takes the number of a device among those of its name only as the hub counts it', () => {
    const number = (value: unknown) =>
      parseFleet({ ...body(), devices: [deviceJson({ name_number: value })] }).devices[0]!.name_number;
    expect([2, null].map(number)).toEqual([2, null]);
    for (const malformed of [0, 1.5, 'x', undefined]) expect(number(malformed)).toBeUndefined();
  });

  it('reads one page of a device’s VMs with what their rows name, and refuses a malformed one', async () => {
    let answer: unknown = pageVms;
    const calls: string[] = [];
    const client = {
      request: async (_method: string, target: string) => {
        calls.push(target);
        return answer;
      },
    };
    const page = await readFleetVms(client as never, { device: 'd-1', group: '', state: '' }, null);
    expect(page.rows.map((row) => row.vm.vm_id)).toEqual(['vm-39b49870', 'wvm-0a1b2c3d']);
    expect(page.rows[0]!.source.orgs).toHaveLength(2);
    expect(page.nextBefore).toBe(pageVms.next_before);
    expect(page.total).toBe(30);
    await readFleetVms(client as never, { device: 'd-1', group: 'work', state: 'running' }, 'x');
    expect(calls).toEqual([
      '/v1/platform/fleet?part=vms&device=d-1&limit=100',
      '/v1/platform/fleet?part=vms&device=d-1&limit=100&group=work&state=running&before=x',
    ]);
    for (const bad of [null, { ...pageVms, next_before: 5 }, { ...pageVms, vms: null }]) {
      answer = bad;
      await expect(readFleetVms(client as never, { device: 'd-1', group: '', state: '' }, null)).rejects.toMatchObject({
        code: 'unavailable',
      });
    }
  });

  it('names the order of the VMs and the organizations; an older hub gives both lists without one', async () => {
    const filter = { device: 'd-1', group: '', state: '' };
    const oldest = { sort: 'oldest', text: '', filters: {} } as const;
    const calls: string[] = [];
    const hub = (knows: boolean) => ({
      request: async (_method: string, target: string) => {
        calls.push(target);
        // the hub of before names the first parameter the part does not take
        if (!knows && target.includes('sort=')) throw new HubError('request_invalid', 400, { pointers: ['/sort'] });
        return target.includes('part=vms') ? pageVms : pageOrgs;
      },
    });
    const client = hub(true) as never;
    expect(await readFleetVms(client, filter, null, 'kind')).toMatchObject({ viewed: true, total: 30 });
    expect(await readFleetVms(client, filter, 'x', 'memory')).toMatchObject({ viewed: true });
    expect(await readFleetOrgs(client, 'd-1', null, oldest)).toMatchObject({ viewed: true, total: 120 });
    // the VMs' own order has one direction, the memory the most used first
    expect(calls).toEqual([
      '/v1/platform/fleet?part=vms&device=d-1&limit=100&sort=kind',
      '/v1/platform/fleet?part=vms&device=d-1&limit=100&before=x&sort=memory&dir=desc',
      '/v1/platform/fleet?part=orgs&device=d-1&limit=100&sort=oldest',
    ]);
    calls.length = 0;
    const old = hub(false) as never;
    expect(await readFleetVms(old, filter, null, 'memory')).toMatchObject({ viewed: false, total: 30 });
    expect(await readFleetOrgs(old, 'd-1', null, oldest)).toMatchObject({ viewed: false, total: 120 });
    expect(calls.map((target) => target.includes('sort='))).toEqual([true, false, true, false]);
  });

  it('reads the organizations a device serves page by page, and refuses a malformed page', async () => {
    let answer: unknown = pageOrgs;
    const calls: string[] = [];
    const client = {
      request: async (_method: string, target: string) => {
        calls.push(target);
        return answer;
      },
    };
    expect(await readFleetOrgs(client as never, 'd-1', null)).toEqual({
      rows: pageOrgs.orgs,
      nextBefore: pageOrgs.next_before,
      truncated: false,
      total: 120,
    });
    answer = { ...pageOrgs, orgs: [{ org_id: 5 }, pageOrgs.orgs[1]], next_before: null };
    // a malformed row is left out
    expect(await readFleetOrgs(client as never, 'd-1', 'x')).toMatchObject({
      rows: [pageOrgs.orgs[1]],
      nextBefore: null,
    });
    expect(calls).toEqual([
      '/v1/platform/fleet?part=orgs&device=d-1&limit=100',
      '/v1/platform/fleet?part=orgs&device=d-1&limit=100&before=x',
    ]);
    for (const bad of [null, { ...pageOrgs, next_before: 5 }, { ...pageOrgs, orgs: null }]) {
      answer = bad;
      await expect(readFleetOrgs(client as never, 'd-1', null)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });
});

describe('groups', () => {
  it('shows the VMs of a device in the groups the hub gave them, with the hub’s counts', () => {
    const fleet = parseFleet(body());
    const groups = groupsOf(fleet, fleet.devices[0]!);
    expect(groups.map((entry) => [entry.group, entry.count, entry.vms.map((item) => item.vm_id)])).toEqual([
      ['agent', 1, ['vm-00000001']],
      ['pool', 1, ['vm-00000002']],
      ['work', 1, ['wvm-00000003']],
      ['ci', 1, ['vm-00000007']],
      ['test_run', 0, []],
      ['stopped', 2, ['wvm-00000004', 'vm-00000006']],
      ['broken', 1, ['vm-00000005']],
    ]);
    expect(groupsOf(fleet, fleet.devices[1]!).map((entry) => entry.count)).toEqual([1, 0, 0, 0, 0, 0, 0]);
    expect(fleet.devices[0]!.device_id).toBe(DEVICE);
  });
});

describe('names', () => {
  const known: KnownNames = {
    orgs: new Map([[ORG, 'DFX']]),
    workgroups: new Map(),
    members: new Map([[OWNER, 'Grace']]),
    devices: new Map(),
  };

  it('shows a name only where the admin decrypts it, else the ID with private or team', () => {
    const fleet = parseFleet(body());
    expect(orgName(fleet, known, ORG)).toEqual({ kind: 'named', name: 'DFX' });
    expect(orgName(fleet, known, PRIVATE)).toEqual({ kind: 'private-of', member: 'Grace' });
    expect(orgName(fleet, NO_NAMES, PRIVATE)).toEqual({ kind: 'private', id: PRIVATE });
    expect(orgName(fleet, known, '01930001-0000-7000-8000-000000000009')).toEqual({
      kind: 'private',
      id: '01930001-0000-7000-8000-000000000009',
    });
    expect(orgName(fleet, known, TEAM)).toEqual({ kind: 'team', id: TEAM });
    expect(orgName(fleet, known, STRANGER)).toEqual({ kind: 'team', id: STRANGER }); // not described by the hub
  });

  it('merges the names of several orgs, the first one wins', () => {
    const merged = mergeNames([
      known,
      {
        ...NO_NAMES,
        members: new Map([
          [OWNER, 'Other'],
          [STRANGER, 'Ada'],
        ]),
      },
    ]);
    expect([...merged.members]).toEqual([
      [OWNER, 'Grace'],
      [STRANGER, 'Ada'],
    ]);
    expect(merged.orgs.get(ORG)).toBe('DFX');
  });

  it('selects what the admin decrypts in its own orgs, stable while nothing changes', async () => {
    const w = await orgWorld();
    const select = selectKnownNames([w.org]);
    const first = select(w.store.getState());
    expect(first.orgs.size).toBe(0);
    expect(select(w.store.getState())).toBe(first);
    putNames(w, { [OWNER]: 'Grace' }, { [w.org]: 'Research' });
    putEvents(w.store, w.org, [
      {
        org: w.org,
        scopeId: w.org,
        scopeSeq: 100,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { kind: 'org.profile', ref: '', author: w.me.id, wg: '', id: 'org-name' },
        body: { name: 'DFX' },
      },
    ]);
    const named = select(w.store.getState());
    expect(named).not.toBe(first);
    expect(named.members.get(OWNER)).toBe('Grace');
    expect(named.workgroups.get(w.org)).toBe('Research');
    expect(named.orgs.get(w.org)).toBe('DFX');
    expect(selectKnownNames([])(w.store.getState())).toBe(NO_NAMES);
  });
});
