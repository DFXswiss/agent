// The live wiring: cursors restored and saved (throttled), events to the reader, state to the store, `log` frames to
// the log job only when the head changed, `wraps` frames to the wrap job, other frames to `onFrame`.
import { describe, expect, it } from 'vitest';
import { announcesChange, connectLive, SAVE_INTERVAL_MS } from '../../../src/core/net/live';
import type { CursorMap } from '../../../src/core/net/cursors';
import { STREAM_LIMITED, type StoredEvent } from '../../../src/core/net/sse';
import { createStore } from '../../../src/core/store';
import { setLog } from '../../../src/core/store/slices/orgs';
import type { VerifiedLog } from '../../../src/core/log/verify';
import { setConfig } from '../../../src/core/store/slices/config';
import older from '../../../../contracts/fixtures/api/config.response/valid/basic.json';
import off from '../../../../contracts/fixtures/api/config.response/valid/features-off.json';
import on from '../../../../contracts/fixtures/api/config.response/valid/features-on.json';
import kinds from '../../../../contracts/vectors/features/kinds.json';
import { HubError } from '../../../src/core/net/signedFetch';
import { banner } from '../../../src/core/store/slices/connection';
import { shareName } from '../../../src/core/net/shared';
import { FakeBus, FakeLocks } from './share';
import { FakeLiveClient, ManualTimers, settle, stored } from './stream';

const ORG = '01930000-0000-7000-8000-0000000000aa';
const SCOPE = '01930000-0000-7000-8000-00000000000a';

function setup(initial: CursorMap = {}) {
  const store = createStore();
  const client = new FakeLiveClient();
  const timers = new ManualTimers();
  const saved: CursorMap[] = [];
  const triggers: string[] = [];
  const ingested: [string, StoredEvent[]][] = [];
  const frames: [string, unknown][] = [];
  let failSave = false;
  const wiring = {
    store,
    client,
    timers,
    org: ORG,
    random: () => 0.5,
    now: () => timers.now,
    runner: { trigger: async (trigger: string, org: string) => triggers.push(`${trigger} ${org}`) > 0 },
    reader: {
      ingest: async (_org: string, scope: string, items: readonly StoredEvent[]) =>
        void ingested.push([scope, [...items]]),
    },
    persist: {
      loadCursors: async () => initial,
      saveCursors: async (_org: string, cursors: CursorMap) => {
        if (failSave) throw new Error('quota');
        saved.push(cursors);
      },
    },
    onFrame: (type: string, data: unknown) => void frames.push([type, data]),
  };
  return { store, client, timers, saved, triggers, ingested, frames, wiring, failSaves: () => (failSave = true) };
}

describe('live wiring', () => {
  it('connects with the stored cursors and routes events, frames and state', async () => {
    const t = setup({ [SCOPE]: 1 });
    const { channel } = await connectLive({
      ...t.wiring,
      browsers: ['b'],
      browserKbps: 3000,
      monitoring: true,
    });
    await settle();
    expect(t.client.last.target).toContain('browser=b');
    expect(t.client.last.target).toContain('browser_kbps=3000');
    expect(t.client.last.target).toContain(`cursors=${SCOPE}%3A1`);
    expect(t.client.last.target).not.toContain('terminal');
    expect(t.client.last.target).toContain('monitoring=1');
    const c = t.client.last;
    c.frame('hello', { stream_id: ORG, heads: { [SCOPE]: 1 }, hub_time: '' });
    c.frame('event', { scope_id: SCOPE, ...stored(2) });
    c.frame('wraps', {});
    c.frame('notification', { id: 'n' });
    await settle();
    expect(t.store.getState().connection.status).toBe('live');
    expect(t.ingested.map(([scope, items]) => [scope, items.map((i) => i.scope_seq)])).toEqual([[SCOPE, [2]]]);
    expect(t.triggers).toEqual([`wraps ${ORG}`]);
    // `hello` reaches the slices after the channel processed it (the hub clock, WEB-04)
    expect(t.frames).toEqual([
      ['hello', { stream_id: ORG, heads: { [SCOPE]: 1 }, hub_time: '' }],
      ['notification', { id: 'n' }],
    ]);
    channel.stop();
    expect(t.store.getState().connection.status).toBe('stopped');
  });

  it('pulls after resync only the kinds the hub serves: none of a feature it has switched off', async () => {
    // the hub refuses a read that names a kind of a switched-off feature like one that names an unknown kind
    const t = setup({ [SCOPE]: 1 });
    await connectLive(t.wiring);
    await settle();
    const c = t.client.last;
    c.frame('hello', { stream_id: ORG, heads: { [SCOPE]: 1 }, hub_time: '' });
    await settle();
    const pulled = async (): Promise<string> => {
      t.client.pulls.length = 0;
      c.frame('resync', { reason: 'buffer_overflow' });
      await settle();
      expect(t.client.pulls).toHaveLength(1);
      return t.client.pulls[0]!;
    };
    // before the configuration is read, with a hub that publishes no features, and with the feature off
    expect(await pulled()).toBe(`${SCOPE}:1:${kinds.resync.off.join(',')}`);
    for (const config of [older, off]) {
      setConfig(t.store, config);
      expect(await pulled()).toBe(`${SCOPE}:1:${kinds.resync.off.join(',')}`);
    }
    // the list is asked at every resync: once the hub publishes the feature as on, its kinds are named
    setConfig(t.store, on);
    expect(await pulled()).toBe(`${SCOPE}:1:${kinds.resync.on.join(',')}`);
    expect(kinds.resync.on).toContain('filter.profile');
    expect(kinds.resync.off).not.toContain('filter.profile');
    expect(t.store.getState().connection.status).toBe('live');
  });

  it('saves cursors at most every SAVE_INTERVAL_MS and survives a failed save', async () => {
    const t = setup();
    await connectLive(t.wiring);
    await settle();
    const c = t.client.last;
    c.frame('hello', { stream_id: ORG, heads: { [SCOPE]: 0 }, hub_time: '' });
    c.frame('event', { scope_id: SCOPE, ...stored(1) });
    c.frame('event', { scope_id: SCOPE, ...stored(2) });
    await settle();
    expect(t.saved).toEqual([]);
    t.timers.advance(SAVE_INTERVAL_MS);
    await settle();
    expect(t.saved).toEqual([{ [SCOPE]: 2 }]);
    t.failSaves();
    c.frame('event', { scope_id: SCOPE, ...stored(3) });
    await settle();
    t.timers.advance(SAVE_INTERVAL_MS);
    await settle();
    expect(t.saved).toHaveLength(1);
  });

  it('stops persisting cursors on stop', async () => {
    const t = setup();
    const live = await connectLive(t.wiring);
    await settle();
    t.client.last.frame('hello', { stream_id: ORG, heads: { [SCOPE]: 0 }, hub_time: '' });
    t.client.last.frame('event', { scope_id: SCOPE, ...stored(1) });
    await settle();
    live.stop();
    t.timers.advance(SAVE_INTERVAL_MS);
    await settle();
    expect(t.saved).toEqual([]);
    live.stop();
  });

  it('triggers the log job only for a changed head', async () => {
    const t = setup();
    setLog(t.store, ORG, { head: { seq: 3, hash: 'h3' } } as unknown as VerifiedLog);
    await connectLive(t.wiring);
    await settle();
    const c = t.client.last;
    c.frame('log', { org_id: ORG, head: { seq: 3, hash: 'h3' } });
    c.frame('log', { org_id: ORG, head: { seq: 3, hash: 'other' } });
    c.frame('log', { org_id: ORG, head: { seq: 4, hash: 'h4' } });
    c.frame('log', { org_id: 'o2', head: { seq: 0, hash: 'x' } });
    c.frame('log', { org_id: ORG });
    c.frame('log', 'x');
    await settle();
    expect(t.triggers).toEqual([`log ${ORG}`, `log ${ORG}`, 'log o2']);
    expect(announcesChange(t.store, { org_id: 7, head: {} })).toBeNull();
  });

  it('shares one stream among the tabs of a browser profile: frames, state and the hand-over', async () => {
    const locks = new FakeLocks();
    const bus = new FakeBus();
    const share = { locks, channel: bus.channel, lifecycle: null };
    const a = setup({ [SCOPE]: 1 });
    const b = setup({ [SCOPE]: 1 });
    const leader = await connectLive({ ...a.wiring, share, user: 'u' });
    await settle();
    const follower = await connectLive({ ...b.wiring, share, user: 'u' });
    await settle();
    expect([a.client.connections.length, b.client.connections.length]).toEqual([1, 0]);
    const c = a.client.last;
    c.frame('hello', { stream_id: ORG, heads: { [SCOPE]: 1 }, hub_time: '' });
    c.frame('event', { scope_id: SCOPE, ...stored(2) });
    c.frame('notification', { id: 'n' });
    await settle();
    // every tab ingests the event and is live; each pulls its own data (here: nothing to pull)
    for (const tab of [a, b]) {
      expect(tab.store.getState().connection.status).toBe('live');
      expect(tab.ingested.map(([scope, items]) => [scope, items.map((i) => i.scope_seq)])).toEqual([[SCOPE, [2]]]);
      expect(tab.frames.map(([type]) => type)).toEqual(['hello', 'notification']);
    }
    // the stream ends: both tabs wait for the leader's next attempt
    c.end();
    await settle();
    expect(a.store.getState().connection).toMatchObject({
      status: 'reconnecting',
      error: 'unavailable',
      retryAt: 1000,
    });
    expect(b.store.getState().connection).toMatchObject({
      status: 'reconnecting',
      error: 'unavailable',
      retryAt: 1000,
    });
    // the hub refuses the leader's next stream: the follower that joins then says so too and waits the hub's time
    a.client.refuse = new HubError('rate_limited', 429, null, 15);
    a.timers.advance(1000);
    await settle();
    expect(a.store.getState().connection).toMatchObject({ status: 'reconnecting', error: STREAM_LIMITED });
    expect(banner(a.store.getState().connection, a.timers.now).kind).toBe('limited');
    b.timers.advance(1000);
    await settle();
    expect(b.store.getState().connection).toMatchObject({ status: 'reconnecting', error: STREAM_LIMITED });
    expect(banner(b.store.getState().connection, b.timers.now)).toEqual({ kind: 'limited', seconds: 15 });
    expect(b.store.getState().connection.retryAt).toBe(16_000);
    expect(b.client.connections).toHaveLength(0);
    // the leader's tab closes: the other tab leads, but the hub's Retry-After holds for it too
    leader.stop();
    await settle();
    expect(b.client.connections).toHaveLength(0);
    b.timers.advance(15_000);
    await settle();
    expect(b.client.connections).toHaveLength(1);
    expect(b.client.last.target).toBe(`/v1/stream?org=${ORG}&cursors=${encodeURIComponent(`${SCOPE}:2`)}&account=1`);
    follower.stop();
  });

  it("a leader's pull refused with 429 is an ordinary Reconnecting in every tab, and a waiting tab leads at once", async () => {
    const locks = new FakeLocks();
    const bus = new FakeBus();
    const share = { locks, channel: bus.channel, lifecycle: null };
    const a = setup({ [SCOPE]: 1 });
    const b = setup({ [SCOPE]: 1 });
    const leader = await connectLive({ ...a.wiring, share, user: 'u' });
    await settle();
    const follower = await connectLive({ ...b.wiring, share, user: 'u' });
    await settle();
    // the session key's request limit refuses the leader's pull after `hello`
    a.client.pull = () => {
      throw new HubError('rate_limited', 429, null, 5);
    };
    a.client.last.frame('hello', { stream_id: ORG, heads: { [SCOPE]: 3 }, hub_time: '' });
    await settle();
    for (const tab of [a, b]) {
      const connection = tab.store.getState().connection;
      expect(connection).toMatchObject({ status: 'reconnecting', error: 'rate_limited', retryAt: 5000 });
      expect(banner(connection, tab.timers.now)).toEqual({ kind: 'reconnecting', seconds: 5 });
    }
    // no stream place is waited for: the next tab leads at once
    leader.stop();
    await settle();
    expect(b.client.connections).toHaveLength(1);
    follower.stop();
  });

  it('a leader whose key expired hands the stream to a tab with a valid key, which goes live with one stream', async () => {
    const locks = new FakeLocks();
    const bus = new FakeBus();
    const share = { locks, channel: bus.channel, lifecycle: null };
    const a = setup({ [SCOPE]: 1 });
    const b = setup({ [SCOPE]: 1 });
    await connectLive({ ...a.wiring, share, user: 'u' });
    await settle();
    const follower = await connectLive({ ...b.wiring, share, user: 'u' });
    await settle();
    // A's session key expires (tabs can hold different keys): its stream ends, the next request is refused
    a.client.refuse = new HubError('session_expired', 401);
    a.client.last.end();
    await settle();
    a.timers.advance(1000);
    await settle();
    expect(a.store.getState().connection).toMatchObject({ status: 'stopped', error: 'session_expired' });
    // B never sees A's code: it leads at once with its own key and is live; one stream in the browser
    expect(b.store.getState().connection.error).not.toBe('session_expired');
    expect(b.client.connections).toHaveLength(1);
    b.client.last.frame('hello', { stream_id: ORG, heads: { [SCOPE]: 1 }, hub_time: '' });
    await settle();
    expect(b.store.getState().connection.status).toBe('live');
    expect(banner(b.store.getState().connection, b.timers.now).kind).toBe('live');
    // A opened nothing after its ended stream (the refused request makes no connection); B holds the one stream
    expect([a.client.connections.length, b.client.connections.length]).toEqual([1, 1]);
    expect(locks.holds(shareName('u', b.client.last.target))).toBe(true);
    follower.stop();
  });

  it('a tab whose own key is invalid too meets its own refusal and frees the lock for the next tab', async () => {
    const locks = new FakeLocks();
    const bus = new FakeBus();
    const share = { locks, channel: bus.channel, lifecycle: null };
    const a = setup({ [SCOPE]: 1 });
    const b = setup({ [SCOPE]: 1 });
    const c = setup({ [SCOPE]: 1 });
    await connectLive({ ...a.wiring, share, user: 'u' });
    await settle();
    await connectLive({ ...b.wiring, share, user: 'u' });
    await settle();
    const third = await connectLive({ ...c.wiring, share, user: 'u' });
    await settle();
    // A and B hold expired keys; C holds a valid one
    a.client.refuse = new HubError('session_expired', 401);
    b.client.refuse = new HubError('session_expired', 401);
    a.client.last.end();
    await settle();
    a.timers.advance(1000);
    await settle();
    // B leads with its own key and gets its own 401: its client's notice drives its renewal prompt (`SignedClient`)
    expect(b.store.getState().connection).toMatchObject({ status: 'stopped', error: 'session_expired' });
    expect(b.client.connections).toHaveLength(0);
    // and gives the lock up in turn: C leads and is live
    expect(c.client.connections).toHaveLength(1);
    c.client.last.frame('hello', { stream_id: ORG, heads: { [SCOPE]: 1 }, hub_time: '' });
    await settle();
    expect(c.store.getState().connection.status).toBe('live');
    third.stop();
    await settle();
    expect(locks.holds(shareName('u', c.client.last.target))).toBe(false);
  });

  it("the next leader passes a refused stream request's wait on: a tab that joins shows it and goes live after it", async () => {
    const locks = new FakeLocks();
    const bus = new FakeBus();
    const share = { locks, channel: bus.channel, lifecycle: null };
    const a = setup({ [SCOPE]: 1 });
    const b = setup({ [SCOPE]: 1 });
    const c = setup({ [SCOPE]: 1 });
    const leader = await connectLive({ ...a.wiring, share, user: 'u' });
    await settle();
    await connectLive({ ...b.wiring, share, user: 'u' });
    await settle();
    // A's stream ends and its next request is refused for the bound of open streams (Retry-After 15)
    a.client.refuse = new HubError('rate_limited', 429, null, 15);
    a.client.last.end();
    await settle();
    a.timers.advance(1000);
    b.timers.advance(1000);
    await settle();
    expect(banner(b.store.getState().connection, b.timers.now)).toEqual({ kind: 'limited', seconds: 15 });
    // A closes during the wait: B leads, keeps the wait and opens no stream before it is over
    leader.stop();
    await settle();
    expect(b.client.connections).toHaveLength(0);
    // C opens 5 s later and shows the same wait with B's remaining time (not "Connecting…")
    c.timers.advance(6000);
    const third = await connectLive({ ...c.wiring, share, user: 'u' });
    await settle();
    expect(banner(c.store.getState().connection, c.timers.now)).toEqual({ kind: 'limited', seconds: 10 });
    // B's wait is over: one stream, and C goes live after its own wait
    b.timers.advance(15_000);
    await settle();
    expect(b.client.connections).toHaveLength(1);
    b.client.last.frame('hello', { stream_id: ORG, heads: { [SCOPE]: 1 }, hub_time: '' });
    await settle();
    c.timers.advance(10_000);
    await settle();
    expect(c.store.getState().connection.status).toBe('live');
    expect(c.client.connections).toHaveLength(0);
    third.stop();
  });

  it('a tab waiting to reconnect leads at once when the leader closes', async () => {
    const locks = new FakeLocks();
    const bus = new FakeBus();
    const share = { locks, channel: bus.channel, lifecycle: null };
    const a = setup({ [SCOPE]: 1 });
    const b = setup({ [SCOPE]: 1 });
    const leader = await connectLive({ ...a.wiring, share, user: 'u' });
    await settle();
    const follower = await connectLive({ ...b.wiring, share, user: 'u' });
    await settle();
    a.client.last.end();
    await settle();
    expect(b.store.getState().connection).toMatchObject({ status: 'reconnecting', retryAt: 1000 });
    leader.stop();
    await settle();
    // no timer moved: the new leader connects at once
    expect(b.client.connections).toHaveLength(1);
    expect(b.store.getState().connection.status).toBe('connecting');
    follower.stop();
  });

  it('a tab that joins with cursors newer than the first hello keeps them (no re-fetch, no duplicates)', async () => {
    const locks = new FakeLocks();
    const bus = new FakeBus();
    const share = { locks, channel: bus.channel, lifecycle: null };
    const a = setup({ [SCOPE]: 1 });
    const leader = await connectLive({ ...a.wiring, share, user: 'u' });
    await settle();
    const c = a.client.last;
    c.frame('hello', { stream_id: ORG, heads: { [SCOPE]: 1 }, hub_time: '' });
    for (const seq of [2, 3, 4, 5]) c.frame('event', { scope_id: SCOPE, ...stored(seq) });
    await settle();
    // a new tab whose stored cursor (5) is newer than the stream's first hello (1)
    const b = setup({ [SCOPE]: 5 });
    const late = await connectLive({ ...b.wiring, share, user: 'u' });
    await settle();
    expect(b.store.getState().connection.status).toBe('live');
    expect(b.client.pulls).toEqual([]);
    expect(b.ingested).toEqual([]);
    c.frame('event', { scope_id: SCOPE, ...stored(6) });
    await settle();
    expect(b.ingested.map(([scope, items]) => [scope, items.map((i) => i.scope_seq)])).toEqual([[SCOPE, [6]]]);
    b.timers.advance(SAVE_INTERVAL_MS);
    await settle();
    expect(b.saved).toEqual([{ [SCOPE]: 6 }]);
    late.stop();
    leader.stop();
  });

  it('a tab whose cursor came from its own pull beyond the last relayed event keeps it when it joins', async () => {
    const locks = new FakeLocks();
    const bus = new FakeBus();
    const share = { locks, channel: bus.channel, lifecycle: null };
    const a = setup({ [SCOPE]: 1 });
    const leader = await connectLive({ ...a.wiring, share, user: 'u' });
    await settle();
    const c = a.client.last;
    c.frame('hello', { stream_id: ORG, heads: { [SCOPE]: 1 }, hub_time: '' });
    for (const seq of [2, 3]) c.frame('event', { scope_id: SCOPE, ...stored(seq) });
    await settle();
    // seqs 4-7 are `browser.action` events (never sent as `event` frames); the new tab's stored cursor 7 came from a
    // pull to the hub head (the browser profile's IndexedDB is shared), above every head the leader saw
    const b = setup({ [SCOPE]: 7 });
    const late = await connectLive({ ...b.wiring, share, user: 'u' });
    await settle();
    expect(b.store.getState().connection.status).toBe('live');
    // the replay's head (3) is below the cursor: one pull from the cursor asks the hub, whose head is 7 - kept
    expect(b.client.pulls).toEqual([`${SCOPE}:7`]);
    expect(b.ingested).toEqual([]);
    c.frame('event', { scope_id: SCOPE, ...stored(8) });
    await settle();
    expect(b.ingested.map(([scope, items]) => [scope, items.map((i) => i.scope_seq)])).toEqual([[SCOPE, [8]]]);
    b.timers.advance(SAVE_INTERVAL_MS);
    await settle();
    expect(b.saved).toEqual([{ [SCOPE]: 8 }]);
    late.stop();
    leader.stop();
  });

  it('works with the defaults (system timers, no frame listener)', async () => {
    const t = setup();
    const { timers: _timers, onFrame: _onFrame, random: _random, now: _now, ...wiring } = t.wiring;
    const { channel } = await connectLive(wiring);
    await settle();
    t.client.last.frame('task', {});
    t.client.last.frame('hello', { stream_id: ORG, heads: { [SCOPE]: 4 }, hub_time: '' });
    await settle();
    expect(t.store.getState().connection.status).toBe('live');
    channel.stop();
  });
});
