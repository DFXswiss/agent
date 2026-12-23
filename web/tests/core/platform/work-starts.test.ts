// U-WEB-core-platform-work-starts: the central work starts that wait for a device (WORK-DISK, 08-monitoring.md section
// 4.3) - the parsing of each device's `work_starts` of `GET /v1/platform/fleet` (an older hub's missing field is "not
// reported", never zero; the hub's null is "none waits"), the reasons in a fixed order with each unknown reason kept
// on its own by its word, and the rows of the section: the hub's figures of each device, the device's own queue apart,
// and no total or oldest the client makes up.
import { describe, expect, it } from 'vitest';
import figures from '../../../../contracts/fixtures/api/platform-fleet.response/valid/figures.json';
import { parseFleet } from '../../../src/core/platform/fleet';
import { localQueued, parseWorkStarts, workStartsView } from '../../../src/core/platform/work-starts';
import { DEVICE, deviceJson, FLEET_SUMMARY } from './fleet-fixtures';

const OTHER = '01930014-0000-7000-8000-000000000015';
const THIRD = '01930014-0000-7000-8000-000000000016';
const SINCE = '2026-12-18T03:40:00.000Z';

const waits = (waiting: number, oldest: number, reasons: Record<string, unknown>) => ({
  waiting,
  oldest_since: SINCE,
  oldest_seconds: oldest,
  reasons,
});

describe('the central work starts of a device', () => {
  it('reads the hub’s report, "none" for its null and "not reported" for an older hub or a malformed one', () => {
    expect(parseWorkStarts(waits(3, 240, { disk: 2, turn: 1 }))).toEqual({
      waiting: 3,
      oldest_since: SINCE,
      oldest_seconds: 240,
      reasons: [
        { reason: 'disk', code: 'disk', count: 2 },
        { reason: 'turn', code: 'turn', count: 1 },
      ],
    });
    expect(parseWorkStarts(null)).toBe('none');
    // a report of zero waits is none, not a row with 0
    expect(parseWorkStarts(waits(0, 0, {}))).toBe('none');
    // an older hub sends no field: not reported, never zero
    expect(parseWorkStarts(undefined)).toBeNull();
    for (const bad of [
      {},
      'many',
      waits(-1, 1, {}),
      waits(1.5, 1, {}),
      { ...waits(1, 1, { disk: 1 }), oldest_since: 'yesterday' },
      waits(1, -5, { disk: 1 }),
      waits(1, 5, { disk: -1 }),
      waits(1, 5, { disk: '1' }),
      { ...waits(1, 5, {}), reasons: [1] },
      { waiting: 1, oldest_since: SINCE, oldest_seconds: 5 },
    ]) {
      expect(parseWorkStarts(bad)).toBeNull();
    }
  });

  it('orders the reasons by their count, then in the page’s order, and keeps each unknown reason by its word', () => {
    const parsed = parseWorkStarts(
      waits(12, 600, {
        new: 1,
        ineligible: 1,
        refused: 1,
        quota: 2,
        moving: 1,
        busy: 1,
        turn: 3,
        disk: 0,
        cache: 1,
        zone: 1,
      }),
    );
    // `ineligible` (ADR-1776): a placed test run no device of its workgroup may take now, a reason of the hub
    expect(parsed !== null && parsed !== 'none' && parsed.reasons).toEqual([
      { reason: 'turn', code: 'turn', count: 3 },
      { reason: 'other', code: 'quota', count: 2 },
      { reason: 'busy', code: 'busy', count: 1 },
      { reason: 'moving', code: 'moving', count: 1 },
      { reason: 'refused', code: 'refused', count: 1 },
      { reason: 'ineligible', code: 'ineligible', count: 1 },
      { reason: 'new', code: 'new', count: 1 },
      { reason: 'other', code: 'cache', count: 1 },
      { reason: 'other', code: 'zone', count: 1 },
    ]);
  });

  it('reads the device’s own queue only where its runner reports a count', () => {
    expect(localQueued({ vms_queued: 0 })).toBe(0);
    expect(localQueued({ vms_queued: 4 })).toBe(4);
    expect(localQueued({})).toBeNull();
    expect(localQueued({ vms_queued: 1.5 })).toBeNull();
  });

  it('parses the field of every device of the fleet, and of the shared fixture as it came', () => {
    const fleet = parseFleet({
      devices: [
        deviceJson({ work_starts: waits(2, 30, { busy: 2 }) }),
        deviceJson({ device_id: OTHER, work_starts: null }),
        // an older hub: no field at all
        deviceJson({ device_id: THIRD }),
      ],
      vms: [],
      orgs: [],
      summary: FLEET_SUMMARY,
    });
    expect(fleet.devices.map((device) => device.work_starts)).toEqual([
      { waiting: 2, oldest_since: SINCE, oldest_seconds: 30, reasons: [{ reason: 'busy', code: 'busy', count: 2 }] },
      'none',
      null,
    ]);
    // a malformed report leaves the device listed, its waits "not reported"
    const malformed = parseFleet({
      devices: [deviceJson({ work_starts: { waiting: 'x' } })],
      vms: [],
      orgs: [],
      summary: FLEET_SUMMARY,
    });
    expect(malformed.devices).toHaveLength(1);
    expect(malformed.devices[0]!.work_starts).toBeNull();
    // the shared fixture of the contract: without WORK-DISK (#1602) it holds no field (not reported), with it the
    // hub's waits; never a row of zero waits
    const shared = parseFleet(figures).devices.map((device) => device.work_starts);
    expect(shared.length).toBeGreaterThan(0);
    for (const item of shared) expect(item === null || item === 'none' || item.waiting > 0).toBe(true);
  });
});

describe('the rows of the central waits', () => {
  const device = (id: string, starts: unknown, queued?: number) =>
    parseFleet({
      devices: [
        deviceJson({
          device_id: id,
          ...(starts !== undefined && { work_starts: starts }),
          capacity: {
            vm_memory_budget_mib: 1,
            vm_memory_used_mib: 0,
            vm_slots_total: 4,
            vm_slots_free: 4,
            pool_ready: 1,
            ...(queued !== undefined && { vms_queued: queued }),
          },
        }),
      ],
      vms: [],
      orgs: [],
      summary: FLEET_SUMMARY,
    }).devices[0]!;

  it('keeps the hub’s figures of each device, the oldest first, the device’s own queue apart and nothing summed', () => {
    const view = workStartsView([
      device(DEVICE, waits(3, 240, { disk: 2, turn: 1 }), 0),
      device(OTHER, waits(2, 900, { busy: 2 }), 5),
      device(THIRD, null, 7),
    ]);
    expect(view.reported).toBe(3);
    expect(view.unreported).toBe(0);
    // the rows as the hub sent them; the local queues (0, 5, 7) are never added to the central waits
    expect(view.devices.map((item) => [item.device.device_id, item.starts.waiting, item.ownQueue])).toEqual([
      [OTHER, 2, 5],
      [DEVICE, 3, 0],
    ]);
    // no figure of the client's own over the devices
    expect(Object.keys(view).sort()).toEqual(['devices', 'reported', 'unreported']);
  });

  it('tells "none" from "not reported", for an older hub too', () => {
    expect(workStartsView([device(DEVICE, null), device(OTHER, undefined)])).toMatchObject({
      reported: 1,
      unreported: 1,
      devices: [],
    });
    expect(workStartsView([device(DEVICE, undefined, 0), device(OTHER, undefined)])).toMatchObject({
      reported: 0,
      unreported: 2,
      devices: [],
    });
    expect(workStartsView([])).toMatchObject({ reported: 0, unreported: 0, devices: [] });
    // a device without its own queue reported keeps null, never 0
    expect(workStartsView([device(DEVICE, waits(1, 5, { new: 1 }))]).devices[0]!.ownQueue).toBeNull();
  });
});
