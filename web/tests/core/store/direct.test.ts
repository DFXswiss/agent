// U-WEB-direct-slice (ADR-1050 C6): the live frame `direct_message` is a content-free signal; the slice counts it per
// conversation and per organization, keeps nothing of a message, ignores a malformed frame and starts empty again
// after a sign-out.
import { describe, expect, it } from 'vitest';
import { applyFrame } from '../../../src/core/net/frames';
import { createStore } from '../../../src/core/store';
import { conversationKey, frameData, frames, pulse } from '../../../src/core/store/slices/direct';

describe('the signal of direct messages', () => {
  it('counts the frames per conversation and per organization', () => {
    const store = createStore();
    expect(store.getState().direct).toEqual({ pulses: {}, orgs: {} });
    frames.direct_message(store, { org: 'o1', id: 'm1', with: 'bob' });
    frames.direct_message(store, { org: 'o1', id: 'm2', with: 'bob' });
    pulse(store, 'o1', 'carol');
    expect(applyFrame(store, 'direct_message', { org: 'o2', id: 'm3', with: 'bob' }, 0)).toBe(1);
    expect(store.getState().direct).toEqual({
      pulses: { [conversationKey('o1', 'bob')]: 2, [conversationKey('o1', 'carol')]: 1, 'o2 bob': 1 },
      orgs: { o1: 3, o2: 1 },
    });
  });

  it('ignores a frame out of form', () => {
    const store = createStore();
    for (const data of [
      null,
      'x',
      { org: 'o1', id: 'm1' },
      { org: '', id: 'm1', with: 'bob' },
      { org: 'o1', id: 5, with: 'b' },
    ]) {
      expect(frameData(data)).toBeNull();
      frames.direct_message(store, data);
    }
    expect(store.getState().direct).toEqual({ pulses: {}, orgs: {} });
    expect(frameData({ org: 'o1', id: 'm1', with: 'bob', extra: 1 })).toEqual({ org: 'o1', id: 'm1', with: 'bob' });
  });
});
