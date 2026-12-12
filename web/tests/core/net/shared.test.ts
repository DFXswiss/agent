// One live stream per browser profile (`core/net/shared.ts`, 06-web.md section 12.5): the leader of a query reads the
// real stream and relays it, the followers read the relayed frames and get the newest `hello` when they join, the
// leader's wait reaches every follower, the hand-over on close, crash, freeze and another query, the races of a tab
// that leaves while it opens, the fallback without Web Locks or BroadcastChannel, and the relay messages.
import { describe, expect, it } from 'vitest';
import {
  browserShare,
  frameText,
  messageOf,
  SHARE_PROTOCOL,
  shareName,
  SharedStream,
} from '../../../src/core/net/shared';
import { Handover, type LiveState } from '../../../src/core/net/sse';
import { HubError } from '../../../src/core/net/signedFetch';
import { drain, FakeBus, FakeLifecycle, FakeLocks } from './share';
import { FakeLiveClient, settle } from './stream';

const USER = '01930000-0000-7000-8000-0000000000u1';
const TARGET = '/v1/stream?org=o1&cursors=a%3A1&account=1';
const NAME = shareName(USER, TARGET);
const NOW = 1_000_000;

const state = (patch: Partial<LiveState>): LiveState => ({
  status: 'reconnecting',
  retryAt: null,
  attempt: 1,
  error: null,
  ...patch,
});

function world() {
  const locks = new FakeLocks();
  const bus = new FakeBus();
  const tab = (id: string, lifecycle: FakeLifecycle | null = null) => {
    const client = new FakeLiveClient();
    const shared = new SharedStream({
      client,
      share: { locks, channel: bus.channel, lifecycle },
      user: USER,
      id,
      now: () => NOW,
    });
    const open = async (target = TARGET, abort = new AbortController()) => {
      const body = drain(await shared.stream(target, abort.signal));
      await settle();
      return Object.assign(body, { abort });
    };
    return { client, shared, open };
  };
  return { locks, bus, tab };
}

describe('names and messages', () => {
  it('keys a stream by user and query without its cursors, in a fixed order', () => {
    expect(NAME).toBe(`${SHARE_PROTOCOL}|${USER}|/v1/stream?account=1&org=o1`);
    expect(shareName(USER, '/v1/stream?account=1&cursors=b%3A9&org=o1')).toBe(NAME);
    expect(shareName(USER, '/v1/stream?org=o2&account=1')).not.toBe(NAME);
    expect(shareName('other', TARGET)).not.toBe(NAME);
    expect(shareName(USER, '/v1/stream?org=o1&account=1&monitoring=1')).not.toBe(NAME);
  });

  it('writes a relayed frame as the parser reads it', () => {
    expect(frameText('task', '{"a":1}')).toBe('event: task\ndata: {"a":1}\n\n');
    expect(frameText('x', 'one\ntwo')).toBe('event: x\ndata: one\ndata: two\n\n');
  });

  it('reads only well-formed relay messages', () => {
    const valid = [
      { kind: 'frame', event: 'e', data: 'd' },
      { kind: 'frame', event: 'e', data: 'd', to: 't' },
      { kind: 'comment' },
      { kind: 'down', code: 'rate_limited', retryAt: 5 },
      { kind: 'down', code: null, retryAt: null, to: 't' },
      { kind: 'join', from: 'f' },
    ];
    for (const message of valid) expect(messageOf(message)).toBe(message);
    const invalid = [
      null,
      'frame',
      [],
      { kind: 'frame', event: 'e', data: 'd', to: 7 },
      { kind: 'frame', event: 1, data: 'd' },
      { kind: 'frame', event: 'e', data: {} },
      { kind: 'down', code: 1, retryAt: null },
      { kind: 'down', code: null, retryAt: '5' },
      { kind: 'down', retryAt: null },
      { kind: 'join' },
      { kind: 'other' },
    ];
    for (const message of invalid) expect(messageOf(message)).toBeNull();
  });
});

describe('browser share', () => {
  class Channel {
    onmessage: ((event: MessageEvent) => void) | null = null;
    constructor(readonly name: string) {}
    postMessage(): void {}
    close(): void {}
  }

  it('needs Web Locks and BroadcastChannel, the lifecycle is optional', () => {
    const locks = new FakeLocks();
    expect(browserShare({ navigator: {} })).toBeNull();
    expect(browserShare({ navigator: { locks } })).toBeNull();
    expect(browserShare({ navigator: {}, BroadcastChannel: Channel })).toBeNull();
    const share = browserShare({ navigator: { locks }, BroadcastChannel: Channel })!;
    expect(share.locks).toBe(locks);
    expect(share.lifecycle).toBeNull();
    expect(share.channel('n')).toMatchObject({ name: 'n' });
    const document = new FakeLifecycle();
    expect(browserShare({ navigator: { locks }, BroadcastChannel: Channel, document })!.lifecycle).toBe(document);
  });
});

describe('shared stream', () => {
  it('without sharing streams on its own, and not at all once closed', async () => {
    const client = new FakeLiveClient();
    const shared = new SharedStream({ client, share: null, user: USER });
    const response = await shared.stream(TARGET, new AbortController().signal);
    expect(response).toBe(client.last.response);
    expect(shared.leading).toBe(false);
    shared.report(state({ error: 'rate_limited' }));
    shared.close();
    shared.close();
    await expect(shared.stream(TARGET, new AbortController().signal)).rejects.toMatchObject({ code: 'unavailable' });
    expect(client.connections).toHaveLength(1);
  });

  it('one tab leads and reads the real stream, the others read its frames, a late tab gets the newest hello', async () => {
    const w = world();
    const a = w.tab('a');
    const b = w.tab('b');
    const c = w.tab('c');
    const own = await a.open();
    expect(a.shared.leading).toBe(true);
    expect(w.locks.holds(NAME)).toBe(true);
    expect(a.client.last.target).toBe(TARGET);
    // another cursor of the same query: the same stream
    const relayed = await b.open('/v1/stream?org=o1&cursors=a%3A7&account=1');
    expect(b.shared.leading).toBe(false);
    expect(b.client.connections).toHaveLength(0);
    expect(w.locks.waiting(NAME)).toBe(1);
    const real = a.client.last;
    real.send(': hi\n\n');
    real.frame('hello', { heads: { s: 1 } });
    real.frame('task', { id: 't' });
    await settle();
    expect(own.text).toBe(': hi\n\nevent: hello\ndata: {"heads":{"s":1}}\n\nevent: task\ndata: {"id":"t"}\n\n');
    expect(relayed.text).toBe(':\n' + frameText('hello', '{"heads":{"s":1}}') + frameText('task', '{"id":"t"}'));
    const late = await c.open();
    expect(late.text).toBe(frameText('hello', '{"heads":{"s":1}}'));
    // the answer to the late tab's join is for it only
    expect(relayed.text).toBe(':\n' + frameText('hello', '{"heads":{"s":1}}') + frameText('task', '{"id":"t"}'));
    // a frame posted by another tab never reaches the leader's own stream
    w.bus.channel(NAME).postMessage({ kind: 'frame', event: 'task', data: '{}' });
    await settle();
    expect(own.text).not.toContain('event: task\ndata: {}');
    expect(late.text).toBe(frameText('hello', '{"heads":{"s":1}}') + frameText('task', '{}'));
    expect([a, b, c].map((tab) => tab.client.connections.length)).toEqual([1, 0, 0]);
  });

  it("the leader's wait reaches every follower with its time, also a tab that joins during it", async () => {
    const w = world();
    const a = w.tab('a');
    const b = w.tab('b');
    await a.open();
    const first = await b.open();
    a.shared.report(state({ retryAt: NOW + 3000, error: 'rate_limited' }));
    await settle();
    expect(first.error).toEqual(new HubError('rate_limited', 0, null, 3));
    expect((first.error as HubError).retryAfter).toBe(3);
    // its body ended already: a late abort changes nothing
    first.abort.abort();
    const during = await b.open();
    expect(during.error).toMatchObject({ code: 'rate_limited', retryAfter: 3 });
    // the leader connects again: a tab that joins waits for its hello
    a.shared.report(state({ status: 'connecting' }));
    const again = await b.open();
    expect([again.error, again.text, again.done]).toEqual([undefined, '', false]);
    // a stop without an error relays nothing, a fatal one ends the followers too
    a.shared.report(state({ status: 'stopped', error: null }));
    await settle();
    expect(again.error).toBeUndefined();
    a.shared.report(state({ status: 'stopped', error: 'session_expired' }));
    await settle();
    expect(again.error).toMatchObject({ code: 'session_expired', retryAfter: null });
    // a follower reports nothing
    const posted = w.bus.posted.length;
    b.shared.report(state({ error: 'unavailable' }));
    expect(w.bus.posted).toHaveLength(posted);
    // a wait whose time has passed: at once
    a.shared.report(state({ status: 'live' }));
    const late = await b.open();
    expect(late.error).toBeUndefined();
    w.bus.channel(NAME).postMessage({ kind: 'down', code: 'unavailable', retryAt: NOW - 5000 });
    await settle();
    expect(late.error).toMatchObject({ code: 'unavailable', retryAfter: 0 });
  });

  it('a follower reads only what is for it and leaves a message without a code as unavailable', async () => {
    const w = world();
    const a = w.tab('a');
    const b = w.tab('b');
    await a.open();
    const body = await b.open();
    const raw = w.bus.channel(NAME);
    raw.postMessage('noise');
    raw.postMessage({ kind: 'frame', event: 'x', data: '1', to: 'c' });
    raw.postMessage({ kind: 'frame', event: 'y', data: '2', to: 'b' });
    raw.postMessage({ kind: 'comment' });
    await settle();
    expect(body.text).toBe(frameText('y', '2') + ':\n');
    raw.postMessage({ kind: 'down', code: null, retryAt: null, to: 'b' });
    await settle();
    expect(body.error).toEqual(new HubError('unavailable', 0));
  });

  it('a follower whose channel gave its stream up gets no more frames', async () => {
    const w = world();
    const a = w.tab('a');
    const b = w.tab('b');
    await a.open();
    const body = await b.open();
    body.abort.abort(new Error('heartbeat'));
    await settle();
    expect(body.error).toEqual(new Error('heartbeat'));
    a.client.last.frame('task', {});
    await settle();
    expect(body.text).toBe('');
  });

  it('hands the stream over when the leader closes; the next tab in the queue leads at once', async () => {
    const w = world();
    const a = w.tab('a');
    const b = w.tab('b');
    const c = w.tab('c');
    const own = await a.open();
    const second = await b.open();
    const third = await c.open();
    a.shared.close();
    await settle();
    expect(own.error).toBeInstanceOf(Handover);
    expect(second.error).toBeInstanceOf(Handover);
    expect(b.shared.leading).toBe(true);
    expect(third.error).toBeUndefined();
    expect(a.client.last.signal.aborted).toBe(true);
    await expect(a.shared.stream(TARGET, new AbortController().signal)).rejects.toMatchObject({ code: 'unavailable' });
    const lead = await b.open();
    expect(b.client.connections).toHaveLength(1);
    b.client.last.frame('hello', { heads: {} });
    await settle();
    expect(lead.text).toBe('event: hello\ndata: {"heads":{}}\n\n');
    expect(third.text).toBe(frameText('hello', '{"heads":{}}'));
    // the last tab closes: nobody holds or waits for the lock
    b.shared.close();
    c.shared.close();
    await settle();
    expect([w.locks.holds(NAME), w.locks.waiting(NAME)]).toEqual([false, 0]);
  });

  it('hands the stream over when the leader page crashes, also to a tab that has no stream open', async () => {
    const w = world();
    const a = w.tab('a');
    const b = w.tab('b');
    await a.open();
    const body = await b.open();
    body.abort.abort();
    await settle();
    w.locks.drop(NAME);
    await settle();
    expect(b.shared.leading).toBe(true);
    await b.open();
    expect(b.client.connections).toHaveLength(1);
  });

  it('gives the lead up when its page freezes and joins again as a follower', async () => {
    const w = world();
    const lifecycle = new FakeLifecycle();
    const a = w.tab('a', lifecycle);
    const b = w.tab('b');
    const own = await a.open();
    const relayed = await b.open();
    expect(lifecycle.listeners.size).toBe(1);
    lifecycle.freeze();
    await settle();
    expect(own.error).toBeInstanceOf(Handover);
    expect(relayed.error).toBeInstanceOf(Handover);
    expect(b.shared.leading).toBe(true);
    // frozen again while not part of any stream: nothing to give up
    lifecycle.freeze();
    await b.open();
    await a.open();
    expect(a.shared.leading).toBe(false);
    expect(a.client.connections).toHaveLength(1);
    a.shared.close();
    expect(lifecycle.listeners.size).toBe(0);
  });

  it('another query leaves the old stream to the next tab and leads its own', async () => {
    const w = world();
    const a = w.tab('a');
    const b = w.tab('b');
    const own = await a.open();
    await b.open();
    const other = await a.open('/v1/stream?org=o2&account=1');
    expect(own.error).toBeInstanceOf(Handover);
    expect(a.shared.leading).toBe(true);
    expect(b.shared.leading).toBe(true);
    expect(other.error).toBeUndefined();
    expect(a.client.last.target).toBe('/v1/stream?org=o2&account=1');
  });

  it('a tab that leaves while it opens asks again, and gives an unused lock back', async () => {
    const w = world();
    const a = w.tab('a');
    // the query changes before the first lock answered
    const first = a.shared.stream(TARGET, new AbortController().signal);
    const second = a.shared.stream('/v1/stream?org=o2&account=1', new AbortController().signal);
    await expect(first).rejects.toBeInstanceOf(Handover);
    await second;
    await settle();
    expect(w.locks.holds(NAME)).toBe(false);
    expect(a.shared.leading).toBe(true);
    // the channel gave up before the lock answered
    const b = w.tab('b');
    const abort = new AbortController();
    const aborted = b.shared.stream(TARGET, abort.signal);
    abort.abort(new Error('stopped'));
    await expect(aborted).rejects.toEqual(new Error('stopped'));
    // closed before the lock answered
    const c = w.tab('c');
    const closing = c.shared.stream('/v1/stream?org=o3&account=1', new AbortController().signal);
    c.shared.close();
    await expect(closing).rejects.toBeInstanceOf(Handover);
    await settle();
    expect(w.locks.holds(shareName(USER, '/v1/stream?org=o3&account=1'))).toBe(false);
  });

  it('a leader that leaves while the hub answers drops the answer', async () => {
    const w = world();
    let answer: (response: Response) => void = () => undefined;
    const signals: AbortSignal[] = [];
    const client = {
      stream: (_target: string, signal: AbortSignal) => {
        signals.push(signal);
        return new Promise<Response>((resolve) => (answer = resolve));
      },
    };
    const shared = new SharedStream({
      client,
      share: { locks: w.locks, channel: w.bus.channel, lifecycle: null },
      user: USER,
    });
    const opening = shared.stream(TARGET, new AbortController().signal);
    await settle();
    shared.close();
    answer(new Response(': late\n\n'));
    await expect(opening).rejects.toBeInstanceOf(Handover);
    expect(signals[0]!.aborted).toBe(true);
  });

  it("passes the leader's refused stream on and ends its copy with the real stream", async () => {
    const w = world();
    const a = w.tab('a');
    a.client.refuse = new HubError('rate_limited', 429, null, 15);
    await expect(a.shared.stream(TARGET, new AbortController().signal)).rejects.toMatchObject({ retryAfter: 15 });
    const ended = await a.open();
    a.client.last.send(': x\n\n');
    a.client.last.end();
    await settle();
    expect([ended.text, ended.done]).toEqual([': x\n\n', true]);
    const failed = await a.open();
    failed.abort.abort();
    await settle();
    expect(failed.error).toMatchObject({ name: 'AbortError' });
    a.client.stream = async () => new Response(null, { status: 200 });
    const empty = await a.open();
    expect(empty.done).toBe(true);
  });

  it('streams on its own when the page refuses Web Locks', async () => {
    const w = world();
    w.locks.refuse = true;
    const a = w.tab('a');
    const b = w.tab('b');
    await a.open();
    await b.open();
    expect([a.shared.leading, b.shared.leading]).toEqual([true, true]);
    expect([a.client.connections.length, b.client.connections.length]).toEqual([1, 1]);
  });

  it('works with its own ID and the system clock', async () => {
    const w = world();
    const a = w.tab('a');
    await a.open();
    const shared = new SharedStream({
      client: new FakeLiveClient(),
      share: { locks: w.locks, channel: w.bus.channel, lifecycle: null },
      user: USER,
    });
    const body = drain(await shared.stream(TARGET, new AbortController().signal));
    await settle();
    const join = w.bus.posted.at(-1)![1] as { kind: string; from: string };
    expect(join.kind).toBe('join');
    expect(join.from).toMatch(/^[0-9a-f-]{36}$/);
    a.shared.report(state({ retryAt: Date.now() + 5000, error: 'unavailable' }));
    await settle();
    expect(body.error).toMatchObject({ code: 'unavailable', retryAfter: 5 });
  });
});
