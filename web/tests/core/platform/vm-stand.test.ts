// U-WEB-vm-stand (VM-STAND): what keeps a VM on its device and the golden images of a device, read from the hub's shared
// fixture; an older hub or a malformed value is "not known", never none.
import { describe, expect, it } from 'vitest';
import fixture from '../../../../contracts/fixtures/api/platform-fleet.response/valid/vm-stand.json';
import { deviceGoldensOf, vmStandOf } from '../../../src/core/platform/vm-stand';

const stand = fixture.vms[0]!.stand;
const goldens = fixture.devices[0]!.goldens;

describe('the stand of a VM', () => {
  it('reads the shared fixture: the suspended sessions, the golden, the size and the holds', () => {
    expect(vmStandOf(stand)).toEqual({ ...stand, sessions: [['suspended', 3]] });
    expect(vmStandOf(fixture.vms[1]!.stand)).toMatchObject({ outdated: false, stopped_at: null, holds: [] });
  });

  it('gathers causes it does not know and reads nothing from an older hub or a malformed value', () => {
    const since = '2026-12-28T10:00:00.000Z';
    const later = [
      { reason: 'later', count: 1, since },
      { reason: 'newest', count: 2, since },
    ];
    expect(vmStandOf({ ...stand, holds: later })?.holds).toEqual([{ reason: 'unknown', count: 3, since }]);
    for (const bad of [
      undefined,
      null,
      {},
      { ...stand, outdated: 'yes' },
      { ...stand, sessions: { idle: -1 } },
      { ...stand, sessions: null },
      { ...stand, stopped_at: 'yesterday' },
      { ...stand, disk_used_bytes: -1 },
      { ...stand, holds: null },
    ]) {
      expect(vmStandOf(bad), JSON.stringify(bad)).toBeNull();
    }
  });
});

describe('the golden images of a device', () => {
  it('reads the shared fixture', () => {
    expect(deviceGoldensOf(goldens)).toEqual(goldens);
    expect(deviceGoldensOf({ ...goldens, items: [] })?.items).toEqual([]);
  });

  it('reads nothing from an older hub or a malformed value', () => {
    const item = goldens.items[0]!;
    for (const bad of [
      undefined,
      null,
      { ...goldens, reported_at: null },
      { ...goldens, items: null },
      { ...goldens, items: [{ ...item, state: 'later' }] },
      { ...goldens, items: [{ ...item, allocated_bytes: -1 }] },
      { ...goldens, items: [{ ...item, kept_by: [1] }] },
      { ...goldens, items: [{ ...item, kept_by_total: null }] },
      { ...goldens, items: [{ ...item, set_aside_total: null }] },
    ]) {
      expect(deviceGoldensOf(bad), JSON.stringify(bad)).toBeNull();
    }
  });
});
