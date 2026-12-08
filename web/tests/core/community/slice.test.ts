// The `community` slice (14-community.md section 6): the hub's reader figures taken as they are (older ones left out),
// message order, removal (by frame `delete`, by ID) that never brings content or actions back, and the frame handlers.
import { describe, expect, it } from 'vitest';
import { createStore } from '../../../src/core/store';
import {
  applyFigures,
  type CommunityMessage,
  frameData,
  frames,
  onCommunityFrame,
  patchCommunity,
  putMessages,
  removeMessage,
} from '../../../src/core/store/slices/community';

const message = (seq: number, author = 'other', extra: Partial<CommunityMessage> = {}): CommunityMessage => ({
  seq,
  id: `id-${seq}`,
  author,
  at: seq,
  removed: false,
  status: 'verified',
  name: 'N',
  text: `t${seq}`,
  moderator: false,
  actions: ['remove', 'mute'],
  ...extra,
});

describe('reader figures', () => {
  it('shows the hub count as it is, whatever is loaded, and leaves older figures out', () => {
    const store = createStore();
    putMessages(store, [message(2), message(3), message(4)]);
    applyFigures(store, { unread: 7, head: 4, lastRead: 1, posted: false });
    expect(store.getState().community).toMatchObject({ unread: 7, head: 4, lastRead: 1, posted: false });
    removeMessage(store, { seq: 3 });
    expect(store.getState().community.unread).toBe(7); // the hub counts, not the removal
    applyFigures(store, { unread: 1, head: 4, lastRead: 3, posted: true });
    expect(store.getState().community).toMatchObject({ unread: 1, lastRead: 3, posted: true });
    const held = store.getState().community;
    applyFigures(store, { unread: 5, head: 4, lastRead: 2, posted: true }); // an answer to an earlier read
    applyFigures(store, { unread: 5, head: 3, lastRead: 3, posted: true }); // an answer from before a post
    expect(store.getState().community).toBe(held);
    applyFigures(store, { unread: 0, head: 4, lastRead: 3, posted: true }); // a deletion: same position, new count
    expect(store.getState().community.unread).toBe(0);
    patchCommunity(store, { muted: true });
    expect(store.getState().community).toMatchObject({ muted: true, unread: 0 });
  });

  it('keeps the order by seq, ignores unknown removals and never restores a removed message', () => {
    const store = createStore();
    putMessages(store, [message(3), message(1)], { loaded: true });
    expect(store.getState().community.messages.map((m) => m.seq)).toEqual([1, 3]);
    const before = store.getState().community;
    removeMessage(store, { seq: 9 });
    removeMessage(store, { id: 'x' });
    expect(store.getState().community).toBe(before);
    removeMessage(store, { seq: 3 });
    removeMessage(store, { seq: 3 });
    putMessages(store, [message(3), message(2)]);
    expect(store.getState().community.messages).toMatchObject([
      { seq: 1, text: 't1' },
      { seq: 2, text: 't2' },
      { seq: 3, removed: true, text: null, name: null, status: 'verified', actions: [] },
    ]);
    patchCommunity(store, { loaded: true });
  });
});

describe('frames', () => {
  it('parses frame data', () => {
    expect(frameData({ change: 'message', seq: 3 })).toEqual({ change: 'message', seq: 3 });
    expect(frameData(null)).toBeNull();
    expect(frameData({ change: 1, seq: 3 })).toBeNull();
    expect(frameData({ change: 'x', seq: 1.5 })).toBeNull();
  });

  it('drops a deleted message at once and hands frames to the registered engine', () => {
    const store = createStore();
    frames.community(store, { change: 'message', seq: 1 });
    frames.hello(store);
    frames.resync(store);
    const seen: string[] = [];
    onCommunityFrame(store, (frame) => seen.push(`${frame.change}:${frame.seq}`));
    putMessages(store, [message(1)]);
    frames.community(store, { change: 'delete', seq: 1 });
    frames.community(store, { change: 'message' });
    frames.hello(store);
    frames.resync(store);
    expect(store.getState().community.messages[0]!.removed).toBe(true);
    expect(seen).toEqual(['delete:1', 'hello:0', 'hello:0']);
  });
});
