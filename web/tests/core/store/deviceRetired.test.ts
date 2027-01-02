// U-WEB-device-retired-slice (ADR-5845): the live frame `device_retired` is a signal to read the device lists again; the
// slice counts it, keeps nothing of what a frame carries and starts empty again after a sign-out.
import { describe, expect, it } from 'vitest';
import frame from '../../../../contracts/fixtures/ws/sse/frame/valid/device-retired.json';
import { applyFrame } from '../../../src/core/net/frames';
import { createStore } from '../../../src/core/store';

describe('the signal of a retired device', () => {
  it('counts the frames and keeps nothing else', () => {
    const store = createStore();
    expect(store.getState().deviceRetired).toEqual({ pulse: 0 });
    expect(applyFrame(store, frame.event, frame.data, 0)).toBe(1);
    expect(applyFrame(store, 'device_retired', { device_id: 'other' }, 0)).toBe(1);
    expect(store.getState().deviceRetired).toEqual({ pulse: 2 });
    store.reset();
    expect(store.getState().deviceRetired).toEqual({ pulse: 0 });
  });
});
