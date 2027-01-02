// U-WEB-platform-fleet-slice (VM-STAND): the live frame `platform_fleet` is a content-free signal; the slice counts it
// and keeps nothing it may carry.
import { expect, it } from 'vitest';
import { applyFrame } from '../../../src/core/net/frames';
import { createStore } from '../../../src/core/store';

it('counts the frames of the platform overview and nothing else', () => {
  const store = createStore();
  expect(store.getState().platformFleet).toEqual({ pulses: 0 });
  expect(applyFrame(store, 'platform_fleet', {}, 0)).toBe(1);
  expect(applyFrame(store, 'platform_fleet', { device_id: 'named' }, 0)).toBe(1);
  expect(store.getState().platformFleet).toEqual({ pulses: 2 });
});
