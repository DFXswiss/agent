// U-WEB-core-platform-fleet: the platform overview of devices and VMs (06-web.md section 7.6) – the admin right from the
// verified platform log, the parsing of `GET /v1/platform/fleet`, the groups of a device's VMs, the network rate across
// reads, the names an admin decrypts itself and the shares only between values that fit together.
import { describe, expect, it } from 'vitest';
import { VerifiedPlatformLog } from '../../../src/core/log/platform';
import { pairKey } from '../../../src/core/log/state';
import { netRates } from '../../../src/core/monitoring/overview';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  carryFleet,
  cpuShare,
  type FleetDevice,
  groupCounts,
  groupOf,
  groupsOf,
  isPlatformAdmin,
  type KnownNames,
  mergeNames,
  NO_NAMES,
  orgName,
  parseFleet,
  readFleet,
} from '../../../src/core/platform/fleet';
import { selectKnownNames } from '../../../src/core/platform/fleet-names';
import { putEvents } from '../../../src/core/store/slices/events';
import { orgWorld } from '../org/world';
import { names as putNames } from '../../ui/org-world';
import { DEVICE, deviceJson, ORG, sample, vmJson } from './fleet-fixtures';

const OTHER_DEVICE = '01930014-0000-7000-8000-000000000015';
const PRIVATE = '01930001-0000-7000-8000-000000000002';
const TEAM = '01930001-0000-7000-8000-000000000003';
const OWNER = '01930003-0000-7000-8000-000000000001';
const STRANGER = '01930003-0000-7000-8000-000000000002';

const body = (): Record<string, unknown> => ({
  devices: [deviceJson(), deviceJson({ device_id: OTHER_DEVICE, kind: 'org', owner_org: ORG, latest: null })],
  vms: [
    vmJson('vm-00000001'),
    vmJson('vm-00000002', { kind: 'pool', org_id: null, wg_id: null, sessions: 0, state: 'pool' }),
    vmJson('wvm-00000003', { kind: 'work', sessions: null, session_id: OWNER }),
    vmJson('wvm-00000004', { kind: 'work', state: 'stopped', sessions: null, session_id: OWNER }),
    vmJson('vm-00000005', { state: 'stopped', broken: true }),
    vmJson('vm-00000006', { state: 'stopping' }),
    vmJson('vm-00000007', { kind: 'ci' }),
    vmJson('vm-00000008', { device_id: OTHER_DEVICE }),
  ],
  orgs: [
    { org_id: ORG, private: false, owner_id: null },
    { org_id: PRIVATE, private: true, owner_id: OWNER },
    { org_id: TEAM, private: false, owner_id: null },
    { org_id: '01930001-0000-7000-8000-000000000009', private: true, owner_id: null },
  ],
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
    );
    (raw.orgs as unknown[]).push(null, { org_id: 1, private: true, owner_id: null }, { org_id: ORG, private: 'x' });
    (raw.orgs as unknown[]).push({ org_id: ORG, private: true, owner_id: 1 });
    const fleet = parseFleet(raw);
    expect(fleet.devices.map((item) => item.device_id)).toEqual([DEVICE, OTHER_DEVICE]);
    expect(fleet.devices[0]).toMatchObject({ name_hint: 'Mac Studio M5 Ultra', previous: null, stale: false });
    expect(fleet.devices[1]!.stale).toBe(true); // no sample
    expect(fleet.vms).toHaveLength(8);
    expect(fleet.vms[0]).toMatchObject({ kind: 'agent', previous: null, size: { cpus: 4 } });
    expect(fleet.orgs).toHaveLength(4);
    expect(fleet.devices_truncated).toBeUndefined();
    const cut = parseFleet({ ...body(), devices_truncated: true, vms_truncated: true, orgs_truncated: true });
    expect([cut.devices_truncated, cut.vms_truncated, cut.orgs_truncated]).toEqual([true, true, true]);
    expect(fleet.devices[0]!.org_ids_truncated).toBeUndefined();
    const many = parseFleet({ ...body(), devices: [deviceJson({ org_ids_truncated: true })] });
    expect(many.devices[0]!.org_ids_truncated).toBe(true);
    expect(parseFleet({ ...body(), devices: [deviceJson({ stale: true })] }).devices[0]!.stale).toBe(true);
    expect(parseFleet({ ...body(), vms: [vmJson('vm-1', { latest: null })] }).vms[0]!.stale).toBe(true);
  });

  it('refuses a malformed body', () => {
    for (const bad of [null, [], { devices: [], vms: [] }, { devices: {}, vms: [], orgs: [] }]) {
      expect(() => parseFleet(bad)).toThrow(HubError);
    }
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
});

describe('groups', () => {
  it('sorts the VMs of a device into agent, pool, work, CI, stopped and set aside', () => {
    const fleet = parseFleet(body());
    const groups = groupsOf(fleet, DEVICE);
    expect(groups.map((entry) => [entry.group, entry.vms.map((item) => item.vm_id)])).toEqual([
      ['agent', ['vm-00000001']],
      ['pool', ['vm-00000002']],
      ['work', ['wvm-00000003']],
      ['ci', ['vm-00000007']],
      ['stopped', ['wvm-00000004', 'vm-00000006']],
      ['broken', ['vm-00000005']],
    ]);
    expect(groupCounts(fleet, OTHER_DEVICE)).toEqual({ agent: 1, pool: 0, work: 0, ci: 0, stopped: 0, broken: 0 });
    expect(groupOf({ ...fleet.vms[0]!, state: 'deleting' })).toBe('stopped');
  });
});

describe('carryFleet', () => {
  it('keeps the sample before the newest one for the network rate', () => {
    const first = parseFleet(body());
    expect(carryFleet(null, first)).toBe(first);
    const later = sample('2026-12-01T10:00:15.000Z', { net_rx_bytes: 16_000, net_tx_bytes: 2000 });
    const raw = body();
    (raw.devices as Record<string, unknown>[])[0]!.latest = later;
    (raw.vms as Record<string, unknown>[])[0]!.latest = later;
    const second = carryFleet(first, parseFleet(raw));
    expect(netRates(second.devices[0]!)).toEqual({ rx: 1000, tx: 0 });
    expect(netRates(second.vms[0]!)).toEqual({ rx: 1000, tx: 0 });
    // the same sample again keeps the earlier one; an older or missing one starts over
    const third = carryFleet(second, parseFleet(raw));
    expect(third.devices[0]!.previous).toEqual(first.devices[0]!.latest);
    const older = carryFleet(second, first);
    expect(older.devices[0]!.previous).toBeNull();
    expect(older.devices[1]!.previous).toBeNull(); // no sample
    const unknown = carryFleet(first, { ...first, devices: [{ ...first.devices[0]!, device_id: 'new' }] });
    expect(unknown.devices[0]!.previous).toBeNull();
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

describe('shares', () => {
  const fleet = parseFleet(body());
  const device = fleet.devices[0]!;

  it('gives the CPU share of the device CPUs only when both are known and fit together', () => {
    expect(cpuShare(device)).toBe(1.5 / 24);
    const { cpus: _cpus, ...without } = device.capacity;
    const withCpus = (cpus: number | undefined, ratio: number | null): FleetDevice => ({
      ...device,
      capacity: cpus === undefined ? without : { ...without, cpus },
      latest: device.latest === null ? null : { ...device.latest, cpu_ratio: ratio },
    });
    expect(cpuShare(withCpus(undefined, 1))).toBeNull();
    expect(cpuShare(withCpus(0, 1))).toBeNull();
    expect(cpuShare(withCpus(4, null))).toBeNull();
    expect(cpuShare(withCpus(4, 5))).toBeNull();
    expect(cpuShare(fleet.devices[1]!)).toBeNull();
  });
});
