// U-WEB-ops-sources-slice (ADR-4755): the live frame `platform_ops_sources` is a content-free signal; the slice counts
// it and keeps nothing it may carry.
import { expect, it } from 'vitest';
import { applyFrame } from '../../../src/core/net/frames';
import { createStore } from '../../../src/core/store';

it('counts the frames of the operations sources and nothing else', () => {
  const store = createStore();
  expect(store.getState().opsSources).toEqual({ pulses: 0 });
  expect(applyFrame(store, 'platform_ops_sources', {}, 0)).toBe(1);
  expect(applyFrame(store, 'platform_ops_sources', { name: 'hub-env-a' }, 0)).toBe(1);
  expect(store.getState().opsSources).toEqual({ pulses: 2 });
});
