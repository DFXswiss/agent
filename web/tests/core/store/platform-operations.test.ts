// U-WEB-platform-operations-slice (ADR-4753): the live frame `platform_operations` is a content-free signal; the slice
// counts it, keeps nothing of what a frame carries and starts empty again after a sign-out.
import { describe, expect, it } from 'vitest';
import { applyFrame } from '../../../src/core/net/frames';
import { createStore } from '../../../src/core/store';

describe('the signal of the operations page', () => {
  it('counts the frames and keeps nothing else', () => {
    const store = createStore();
    expect(store.getState().platformOperations).toEqual({ pulse: 0 });
    expect(applyFrame(store, 'platform_operations', {}, 0)).toBe(1);
    expect(applyFrame(store, 'platform_operations', { name: 'device-a' }, 0)).toBe(1);
    expect(store.getState().platformOperations).toEqual({ pulse: 2 });
    store.reset();
    expect(store.getState().platformOperations).toEqual({ pulse: 0 });
  });
});
