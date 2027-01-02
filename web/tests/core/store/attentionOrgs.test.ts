// U-WEB-attention-orgs-slice (LISTS-ELSEWHERE): the live frame `attention_orgs` is a content-free signal; the slice counts
// it and keeps nothing it may carry.
import { expect, it } from 'vitest';
import { applyFrame } from '../../../src/core/net/frames';
import { createStore } from '../../../src/core/store';

it('counts the frames of the other organizations and nothing else', () => {
  const store = createStore();
  expect(store.getState().attentionOrgs).toEqual({ pulses: 0 });
  expect(applyFrame(store, 'attention_orgs', {}, 0)).toBe(1);
  expect(applyFrame(store, 'attention_orgs', { org_id: 'x' }, 0)).toBe(1);
  expect(store.getState().attentionOrgs).toEqual({ pulses: 2 });
});
