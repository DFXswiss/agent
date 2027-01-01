// U-WEB-device-waiting-slice (task 01a2cba7): the live frame `device_waiting` replaces the operations a device has
// waiting for their start; a malformed one changes nothing, and of a list and a frame the newer one is shown.
import { describe, expect, it } from 'vitest';
import frame from '../../../../contracts/fixtures/ws/sse/frame/valid/device-waiting.json';
import { applyFrame } from '../../../src/core/net/frames';
import { newerWaiting } from '../../../src/core/org/operations-waiting';
import { createStore } from '../../../src/core/store';

const EARLY = '2026-12-31T10:06:00.000Z';
const LATE = '2026-12-31T10:07:00.000Z';
const late = (count: number, at?: string) => ({
  count,
  oldest_seconds: count === 0 ? null : 600,
  limit_seconds: 120,
  ...(at !== undefined && { at }),
});

describe('the operations a device has waiting', () => {
  it('keeps the newest value per device, as the frame of the contract brings it', () => {
    const store = createStore();
    expect(store.getState().deviceWaiting).toEqual({});
    const { data } = frame as { data: { device_id: string; operations_waiting: unknown } };
    expect(applyFrame(store, 'device_waiting', data, 0)).toBe(1);
    expect(store.getState().deviceWaiting).toEqual({ [data.device_id]: data.operations_waiting });
    applyFrame(store, 'device_waiting', { device_id: 'other', operations_waiting: late(3, EARLY) }, 0);
    applyFrame(store, 'device_waiting', { device_id: 'other', operations_waiting: late(0, LATE) }, 0);
    expect(store.getState().deviceWaiting).toEqual({
      [data.device_id]: data.operations_waiting,
      other: late(0, LATE),
    });
  });

  it('changes nothing for a malformed frame', () => {
    const store = createStore();
    for (const data of [
      null,
      { operations_waiting: late(3, EARLY) },
      { device_id: 'd' },
      { device_id: 'd', operations_waiting: { ...late(3, EARLY), oldest_seconds: null } },
      { device_id: 'd', operations_waiting: { ...late(0, EARLY), oldest_seconds: 600 } },
    ]) {
      applyFrame(store, 'device_waiting', data, 0);
    }
    expect(store.getState().deviceWaiting).toEqual({});
  });

  it('takes the newer of the list and the frame', () => {
    expect(newerWaiting(undefined, undefined)).toBeNull();
    expect(newerWaiting(null, late(3, EARLY))).toEqual(late(3, EARLY));
    expect(newerWaiting(late(2), late(3, EARLY))).toEqual(late(3, EARLY));
    expect(newerWaiting(late(2, EARLY), undefined)).toEqual(late(2, EARLY));
    expect(newerWaiting(late(2, EARLY), late(3, LATE))).toEqual(late(3, LATE));
    expect(newerWaiting(late(2, LATE), late(3, EARLY))).toEqual(late(2, LATE));
    // a frame without its time cannot be placed: the list stays
    expect(newerWaiting(late(2, EARLY), late(3))).toEqual(late(2, EARLY));
  });
});
