// U-WEB-core-platform-fleet-status: the one state, the figures of the free capacity and the state counts of the platform overview
// (06-web.md section 7.6) as the hub sends them - read as they came, an older hub's missing field and a malformed one
// as null, never a state, a count or a figure of the client's own (rule E-58).
import { describe, expect, it } from 'vitest';
import statusFixture from '../../../../contracts/fixtures/api/platform-fleet.response/valid/status.json';
import { parseFleet } from '../../../src/core/platform/fleet';
import {
  loadUseOf,
  platformFreeOf,
  RESOURCES,
  stateCountsOf,
  statePlace,
  STATES,
  statusOf,
} from '../../../src/core/platform/fleet-status';
import { deviceJson, FLEET_SUMMARY, freeJson, loadJson, statusJson } from './fleet-fixtures';

describe('the one state of a device', () => {
  it('reads every state with its reasons in the hub order, since when where it names it', () => {
    for (const state of STATES) {
      expect(statusOf(statusJson(state))).toEqual({ state, reasons: [] });
    }
    const reasons = ['offline', { code: 'paused', since: '2026-12-16T08:00:00.000Z' }, 'below_minimum_version'];
    expect(statusOf(statusJson('offline', reasons))).toEqual({
      state: 'offline',
      reasons: [
        { code: 'offline', since: null },
        { code: 'paused', since: '2026-12-16T08:00:00.000Z' },
        { code: 'below_minimum_version', since: null },
      ],
    });
  });

  it('reads a missing or malformed status as not known and leaves a malformed reason out', () => {
    for (const value of [undefined, null, 'online', {}, { state: 'busy' }, { state: 'ONLINE', reasons: [] }]) {
      expect(statusOf(value)).toBeNull();
    }
    expect(statusOf({ state: 'restricted' })).toEqual({ state: 'restricted', reasons: [] });
    expect(
      statusOf({ state: 'restricted', reasons: [{ code: '' }, 'stale', { code: 'stale', since: 'yesterday' }, null] }),
    ).toEqual({ state: 'restricted', reasons: [{ code: 'stale', since: null }] });
  });

  it('orders the states by the hub precedence, a device without a state last', () => {
    expect(STATES).toEqual(['offline', 'paused', 'restricted', 'online']);
    expect(STATES.map((state) => statePlace({ state, reasons: [] }))).toEqual([0, 1, 2, 3]);
    expect(statePlace(null)).toBe(4);
    expect(statePlace(undefined)).toBe(4);
  });
});

describe('the one figure of the free capacity of a device', () => {
  it('reads the free share, the resource that binds, the time and whether it is fresh', () => {
    for (const binding of RESOURCES) {
      expect(loadUseOf(loadJson(42.5, binding))).toEqual({
        free_pct: 57.5,
        binding,
        measured_at: '2026-12-01T10:00:00.000Z',
        fresh: true,
      });
    }
    expect(loadUseOf(loadJson(0, 'disk', { fresh: false }))?.fresh).toBe(false);
    expect(loadUseOf(loadJson(100))?.free_pct).toBe(0);
  });

  it('reads no figure, an older hub and a malformed figure as null, never as zero', () => {
    for (const value of [
      undefined,
      null,
      {},
      loadJson(-1),
      loadJson(101),
      loadJson(Number.NaN),
      { ...loadJson(50), binding: 'network' },
      { ...loadJson(50), measured_at: 'now' },
      { ...loadJson(50), fresh: 'yes' },
      { ...loadJson(50), free_pct: '50' },
      // a hub before FLEET-FREE-CAPACITY sends the use alone: no figure, never one the client takes from 100
      loadJson(50, 'cpu', { free_pct: undefined }),
    ]) {
      expect(loadUseOf(value)).toBeNull();
    }
  });
});

describe('the free capacity of the platform', () => {
  it('reads the share, the step and the devices behind it, and a step nobody was measured in as no share', () => {
    const step = { ts: '2026-12-01T10:00:00.000Z', devices: 3, measured: 2 };
    expect(platformFreeOf(freeJson(38.1))).toEqual({ pct: 38.1, ...step });
    expect(platformFreeOf(freeJson(0))?.pct).toBe(0);
    expect(platformFreeOf(freeJson(null, { measured: 0 }))).toEqual({ ...step, pct: null, measured: 0 });
  });

  it('reads no step, an older hub and a malformed one as null, never as zero', () => {
    for (const value of [
      undefined,
      null,
      38.1,
      {},
      freeJson(-1),
      freeJson(100.1),
      freeJson(38.1, { pct: '38.1' }),
      freeJson(38.1, { ts: 'now' }),
      freeJson(38.1, { devices: -1 }),
      freeJson(38.1, { measured: undefined }),
    ]) {
      expect(platformFreeOf(value)).toBeNull();
    }
  });

  it('comes through the overview with the usable devices and the free shares of each device', () => {
    const answer = {
      devices: [
        deviceJson({ free_shares: { cpu: 0.9, memory: null, disk: 0 } }),
        deviceJson({
          device_id: '01930014-0000-7000-8000-000000000015',
          free_shares: { cpu: 1.2, memory: 1, disk: 1 },
        }),
        deviceJson({ device_id: '01930014-0000-7000-8000-000000000016', free_shares: undefined }),
      ],
      vms: [],
      orgs: [],
      summary: { ...FLEET_SUMMARY, usable: 1 },
      free: freeJson(38.1),
    };
    const fleet = parseFleet(answer);
    expect(fleet.free).toEqual(platformFreeOf(freeJson(38.1)));
    expect(fleet.summary.usable).toBe(1);
    // malformed shares and an older hub's missing ones: none, never the counterpart of the use
    expect(fleet.devices.map((device) => device.free_shares)).toEqual([
      { cpu: 0.9, memory: null, disk: 0 },
      null,
      null,
    ]);
    const older = parseFleet({ ...answer, summary: { ...FLEET_SUMMARY, usable: 'all' }, free: undefined });
    expect(older.free).toBeNull();
    expect(older.summary).not.toHaveProperty('usable');
  });
});

describe('the devices per state', () => {
  it('reads the four counts, which add up to the devices', () => {
    const counts = stateCountsOf({ offline: 1, paused: 2, restricted: 3, online: 4 });
    expect(counts).toEqual({ offline: 1, paused: 2, restricted: 3, online: 4 });
    expect(Object.values(counts!).reduce((sum, count) => sum + count, 0)).toBe(10);
  });

  it('reads a missing or incomplete count as not known', () => {
    for (const value of [
      undefined,
      null,
      {},
      { offline: 1, paused: 2, restricted: 3 },
      { offline: 1, paused: 2, restricted: 3, online: -1 },
      { offline: 1, paused: 2, restricted: 3, online: 1.5 },
    ]) {
      expect(stateCountsOf(value)).toBeNull();
    }
  });

  it('carries the state, the free capacity and the counts through the overview, and nothing for an older hub', () => {
    const fleet = parseFleet({
      devices: [
        deviceJson(),
        deviceJson({ device_id: '01930014-0000-7000-8000-000000000015', status: undefined, load_use: undefined }),
      ],
      vms: [],
      orgs: [],
      summary: FLEET_SUMMARY,
    });
    expect(fleet.devices[0]!.status).toEqual({ state: 'online', reasons: [] });
    expect(fleet.devices[0]!.load_use).toEqual(loadUseOf(loadJson(75)));
    expect(fleet.devices[1]!.status).toBeNull();
    expect(fleet.devices[1]!.load_use).toBeNull();
    expect(fleet.summary.states).toEqual({ online: 1, paused: 1, restricted: 0, offline: 0 });
    const older = parseFleet({ devices: [], vms: [], orgs: [], summary: { ...FLEET_SUMMARY, states: undefined } });
    expect(older.summary.states).toBeNull();
  });

  it("reads the contract's answer with the states, their reasons and the free capacity", () => {
    const fleet = parseFleet(statusFixture);
    expect(fleet.devices.map((device) => device.status)).toEqual([
      {
        state: 'offline',
        reasons: [
          { code: 'offline', since: '2026-12-01T21:22:00.000Z' },
          { code: 'paused', since: '2026-12-01T20:00:00.000Z' },
        ],
      },
      { state: 'restricted', reasons: [{ code: 'capacity_low', since: null }] },
    ]);
    expect(fleet.devices.map((device) => device.load_use)).toEqual([
      null,
      { free_pct: 7, binding: 'memory', measured_at: '2026-12-01T21:21:55.000Z', fresh: true },
    ]);
    expect(fleet.summary.states).toEqual({ online: 0, paused: 0, restricted: 1, offline: 1 });
    // restricted by its low capacity alone: it still takes new work
    expect(fleet.summary.usable).toBe(1);
    expect(fleet.free).toEqual({ pct: 7, ts: '2026-12-01T21:15:00.000Z', devices: 1, measured: 1 });
  });
});
