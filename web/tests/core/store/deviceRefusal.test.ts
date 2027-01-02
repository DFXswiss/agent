// U-WEB-device-refusal-slice (ADR-5880): the live frame `device_refusal` replaces the newest refusal of a device; a
// malformed one changes nothing, and of a list and a frame the newer one is shown while it stands.
import { describe, expect, it } from 'vitest';
import frame from '../../../../contracts/fixtures/ws/sse/frame/valid/device-refusal.json';
import { applyFrame } from '../../../src/core/net/frames';
import { type DeviceVmRefusal, standingRefusal } from '../../../src/core/org/vm-refusal';
import { createStore } from '../../../src/core/store';

const EARLY = '2027-01-02T10:00:00.000Z';
const LATE = '2027-01-02T10:01:00.000Z';
const refused = (refused_at: string, changed_at: string | null = null): DeviceVmRefusal => ({
  resource: 'memory',
  need_mib: 8400,
  free_mib: 900,
  refused_at,
  changed_at,
});

describe('the newest VM start a device refused', () => {
  it('keeps the newest value per device, as the frame of the contract brings it', () => {
    const store = createStore();
    expect(store.getState().deviceRefusal).toEqual({});
    const { data } = frame as { data: { device_id: string; vm_refusal: unknown } };
    expect(applyFrame(store, 'device_refusal', data, 0)).toBe(1);
    applyFrame(store, 'device_refusal', { device_id: 'other', vm_refusal: refused(EARLY) }, 0);
    applyFrame(store, 'device_refusal', { device_id: 'other', vm_refusal: refused(EARLY, LATE) }, 0);
    expect(store.getState().deviceRefusal).toEqual({
      [data.device_id]: data.vm_refusal,
      other: refused(EARLY, LATE),
    });
  });

  it('changes nothing for a malformed frame', () => {
    const store = createStore();
    for (const data of [
      null,
      { vm_refusal: refused(EARLY) },
      { device_id: 'd' },
      { device_id: 'd', vm_refusal: { ...refused(EARLY), resource: 'cpu' } },
      { device_id: 'd', vm_refusal: refused('soon') },
    ]) {
      applyFrame(store, 'device_refusal', data, 0);
    }
    expect(store.getState().deviceRefusal).toEqual({});
  });

  it('shows the newer of the list and the frame while it stands', () => {
    expect(standingRefusal(undefined, undefined)).toBeNull();
    expect(standingRefusal(refused(EARLY), undefined)).toEqual(refused(EARLY));
    expect(standingRefusal(undefined, refused(EARLY))).toEqual(refused(EARLY));
    expect(standingRefusal(refused(EARLY, LATE), undefined)).toBeNull();
    // the same refusal: whichever says that it ended is the newer
    expect(standingRefusal(refused(EARLY), refused(EARLY, LATE))).toBeNull();
    expect(standingRefusal(refused(EARLY, LATE), refused(EARLY))).toBeNull();
    // another refusal: the later one
    expect(standingRefusal(refused(EARLY, LATE), refused(LATE))).toEqual(refused(LATE));
    expect(standingRefusal(refused(LATE), refused(EARLY, LATE))).toEqual(refused(LATE));
  });
});
