// One live stream per browser profile (06-web.md sections 1.3 and 12.5, 03-api.md section 5). Every tab used to open
// its own `GET /v1/stream`; a person with several tabs, windows, browsers and devices reached the hub's bound of open
// streams per user, and the next tab was refused (`429 rate_limited`) and looped in "Reconnecting…". Now the tabs of
// one browser profile share one stream per user and stream query:
//
// - The leader is the tab that holds the Web Lock of the query (`navigator.locks`, exclusive). It reads the real
//   stream and relays every frame and heartbeat over a BroadcastChannel of the same name. The other tabs (followers)
//   wait in the lock's queue; their channel reads a stream made of the relayed frames, so `LiveChannel` runs unchanged
//   in every tab: each tab keeps its own cursors, pulls its own gaps and loads its own data from the hub (push is a
//   hint, pull is the truth) – only the frames travel between the tabs, never a hub answer.
// - A follower's stream asks the leader for its newest `hello` (`join`) and, like a stream of the hub, reads no frame
//   before its `hello` (`Member.greeted`): frames relayed between the `join` and the answer are left out (the tab
//   pulls or reloads them on its `hello`), only heartbeats and the leader's wait reach it. The answer, to that tab
//   only, is a replay of that `hello` (`replayHello`): its heads raised by every `event` frame relayed since, its `hub_time` moved forward
//   by the time since the leader got it (so the joining tab's hub clock offset is the leader's). A relayed or
//   replayed `hello` can still name a head below a cursor that came from a pull to the hub head (seqs never sent as
//   `event` frames, frames dropped before a `resync`, or another tab's pull: the profile's tabs share the stored
//   cursors); `LiveChannel` then asks the hub before it moves a cursor back, so only a restored hub resets one. With
//   it the follower pulls what it lacks and is live. The leader's channel state reaches every follower (`report`):
//   while the leader waits to reconnect, every follower's stream ends with the same code and the time of the leader's
//   next attempt (`down`), so all tabs show the same state: "too many open windows or devices" only for a refused
//   stream request (`STREAM_LIMITED`), an ordinary "Reconnecting" for every other failure, a pull's `429` included.
// - Hand-over: the lock is released when the leader's channel stops (sign-out, org switch, another query) or stops for
//   good (a fatal code such as an expired key: never relayed, `report`), when its page unloads or crashes, and when its
//   page is frozen (`freeze`: a frozen tab would hold the lock without reading; until `resume` it asks for no lock and
//   opens no stream). A follower whose channel stops for good leaves the lock's queue as well. The next tab in the
//   queue gets the lock: its relayed stream ends with `Handover` and its channel reconnects at once as the leader, with
//   its own key; a channel that waits to reconnect ends its wait (`onLead`, `LiveChannel.retryNow`) – except the wait
//   of a stream request the hub refused (`STREAM_LIMITED`): its `Retry-After` holds for the new leader too, which
//   passes that wait on to its followers and to every tab that joins before it is over (`#hold`).
// - The key is the user and the stream query without `cursors` (org, watched browsers with their bandwidth, the
//   monitoring flag, the account flag): a tab that needs other frames holds a stream of its own, never one that carries
//   frames it would have to filter. Lock and channel names carry a protocol version, so tabs of two builds never relay
//   to each other.
// - Without Web Locks or BroadcastChannel (`browserShare` gives null) every tab opens its own stream, as before.
import { Handover, type LiveState, type SseItem, SseParser } from './sse';
import { HubError, type SignedClient } from './signedFetch';

/** The protocol of lock and channel names (a new relay format takes a new version). */
export const SHARE_PROTOCOL = 'agent-live.v2';

/** What the shared stream needs of `navigator.locks`. */
export interface ShareLocks {
  request(
    name: string,
    options: { readonly ifAvailable?: boolean; readonly signal?: AbortSignal },
    callback: (lock: unknown) => Promise<void> | undefined,
  ): Promise<unknown>;
}

/** What the shared stream needs of a `BroadcastChannel`. */
export interface ShareChannel {
  postMessage(message: unknown): void;
  close(): void;
  onmessage: ((event: MessageEvent) => void) | null;
}

/** The page's `freeze` and `resume` events (Page Lifecycle). */
export interface PageLifecycle {
  addEventListener(type: 'freeze' | 'resume', listener: () => void): void;
  removeEventListener(type: 'freeze' | 'resume', listener: () => void): void;
}

/** The browser profile's means of sharing: Web Locks, BroadcastChannel and the page's lifecycle. */
export interface LiveShare {
  readonly locks: ShareLocks;
  readonly channel: (name: string) => ShareChannel;
  readonly lifecycle: PageLifecycle | null;
}

/** The parts of `window` that `browserShare` reads. */
export interface ShareWindow {
  readonly navigator: { readonly locks?: ShareLocks | undefined };
  readonly BroadcastChannel?: (new (name: string) => ShareChannel) | undefined;
  readonly document?: PageLifecycle | undefined;
}

/** The sharing of a page; null where Web Locks or BroadcastChannel are missing (each tab then streams on its own). */
export function browserShare(page: ShareWindow): LiveShare | null {
  const locks = page.navigator.locks;
  const Channel = page.BroadcastChannel;
  if (locks === undefined || Channel === undefined) return null;
  return { locks, channel: (name) => new Channel(name), lifecycle: page.document ?? null };
}

/** The lock and channel name of a stream query of `user` (`cursors` left out, the rest in a fixed order). */
export function shareName(user: string, target: string): string {
  const url = new URL(target, 'https://hub.invalid');
  url.searchParams.delete('cursors');
  url.searchParams.sort();
  return `${SHARE_PROTOCOL}|${user}|${url.pathname}?${url.searchParams.toString()}`;
}

/** A relayed frame as `text/event-stream` (data split into lines as the parser joins them). */
export function frameText(event: string, data: string): string {
  return `event: ${event}\n${data
    .split('\n')
    .map((line) => `data: ${line}\n`)
    .join('')}\n`;
}

interface Down {
  readonly code: string | null;
  /** Unix ms of the leader's next attempt; null when it does not try again. */
  readonly retryAt: number | null;
}

type Message =
  | { readonly kind: 'frame'; readonly event: string; readonly data: string; readonly to?: string }
  | { readonly kind: 'comment'; readonly to?: string }
  | ({ readonly kind: 'down'; readonly to?: string } & Down)
  | { readonly kind: 'join'; readonly from: string };

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);
const isNullable = (value: unknown, type: 'string' | 'number'): boolean => value === null || typeof value === type;

const isSeq = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

function parsed(text: string): unknown {
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return undefined;
  }
}

/** A `hello` frame's data with its well-formed heads; null for data that is no JSON object (the channel ignores it). */
export function helloOf(text: string): { data: Record<string, unknown>; heads: Record<string, number> } | null {
  const data = parsed(text);
  if (!isRecord(data)) return null;
  const heads: Record<string, number> = {};
  if (isRecord(data.heads))
    for (const [scope, head] of Object.entries(data.heads)) if (isSeq(head)) heads[scope] = head;
  return { data, heads };
}

/** A `hello` the leader got at `at` (ms of its clock), with the heads raised since. */
export interface KeptHello {
  readonly data: Record<string, unknown>;
  readonly heads: Record<string, number>;
  readonly at: number;
}

/**
 * The replay of a kept `hello` for a tab that joins at `now`: the current heads and a `hub_time` moved forward by the
 * time since the leader got the `hello`, so the joining tab's hub clock offset is the leader's (a `hub_time` that is
 * no time stays as it is). Its heads can still be below a cursor the tab pulled to the hub head; the channel then asks
 * the hub before it moves a cursor back (`LiveChannel`).
 */
export function replayHello(hello: KeptHello, now: number): string {
  const hubTime = typeof hello.data.hub_time === 'string' ? Date.parse(hello.data.hub_time) : Number.NaN;
  const moved = Number.isFinite(hubTime) ? { hub_time: new Date(hubTime + now - hello.at).toISOString() } : {};
  return JSON.stringify({ ...hello.data, heads: hello.heads, ...moved });
}

/** Raises the head of an `event` frame's scope to its `scope_seq` (a malformed frame changes nothing). */
export function raiseHead(heads: Record<string, number>, text: string): void {
  const data = parsed(text);
  if (!isRecord(data) || typeof data.scope_id !== 'string' || !isSeq(data.scope_seq)) return;
  heads[data.scope_id] = Math.max(heads[data.scope_id] ?? 0, data.scope_seq);
}

/** A relay message; null for anything else (another protocol, a malformed message). */
export function messageOf(value: unknown): Message | null {
  if (!isRecord(value) || (value.to !== undefined && typeof value.to !== 'string')) return null;
  if (value.kind === 'frame')
    return typeof value.event === 'string' && typeof value.data === 'string' ? (value as Message) : null;
  if (value.kind === 'comment') return value as Message;
  if (value.kind === 'down') {
    return isNullable(value.code, 'string') && isNullable(value.retryAt, 'number') ? (value as Message) : null;
  }
  if (value.kind === 'join') return typeof value.from === 'string' ? (value as Message) : null;
  return null;
}

/** This tab's part in the shared stream of one name. */
interface Member {
  readonly name: string;
  readonly channel: ShareChannel;
  /** Ends the wait in the lock's queue. */
  readonly quit: AbortController;
  /** Releases a held lock. */
  readonly release: () => void;
  readonly held: Promise<void>;
  /** Settled once the first lock request answered (leader or follower). */
  readonly ready: Promise<void>;
  leader: boolean;
  left: boolean;
  /** The open streams this tab's channel reads (relayed frames, or the leader's own copy of the real stream). */
  readonly bodies: Set<ReadableStreamDefaultController<Uint8Array>>;
  /**
   * Follower: the relayed streams that got their `hello` (the replay for their `join`, or a live `hello`). A stream
   * reads no frame before it, as a stream of the hub begins with `hello`: an `event` frame first would give a new
   * scope the cursor 0, and the `hello` after it would then pull up to `MAX_BACKFILL` old events instead of starting
   * at the head. What a stream misses before its `hello` it pulls (the replay's heads are raised by every relayed
   * event) or reloads (views read again on `hello`). Heartbeats and the leader's wait reach every stream.
   */
  readonly greeted: WeakSet<ReadableStreamDefaultController<Uint8Array>>;
  /** The leader's requests of the real stream. */
  readonly streams: Set<AbortController>;
  /**
   * Leader: the newest `hello` of the open stream, when it came, its `heads` raised by every relayed `event` frame
   * since; a tab that joins gets its replay (`replayHello`).
   */
  hello: KeptHello | null;
  /** Leader: its channel waits to reconnect (a channel that stopped for good leaves the share instead). */
  down: Down | null;
}

export interface SharedOptions {
  readonly client: Pick<SignedClient, 'stream'>;
  readonly share: LiveShare | null;
  /** The signed-in user: tabs of two users never share a stream. */
  readonly user: string;
  /** This tab's ID in the answers to `join` (default: random). */
  readonly id?: string;
  readonly now?: () => number;
  /** This tab became the leader: its channel ends a waiting backoff (`LiveChannel.retryNow`). */
  readonly onLead?: () => void;
}

/** The stream of one tab's live channel: its own (`share` null) or the browser profile's shared one (module comment). */
export class SharedStream {
  readonly #client: Pick<SignedClient, 'stream'>;
  readonly #share: LiveShare | null;
  readonly #user: string;
  readonly #id: string;
  readonly #now: () => number;
  readonly #encoder = new TextEncoder();
  readonly #onLead: () => void;
  #member: Member | null = null;
  #closed = false;
  /** The channel's current wait to reconnect (`report`), whatever this tab's role; null while it is not waiting. */
  #wait: Down | null = null;
  /** Set while the page is frozen: no stream (and no lock request) until `resume` settles it. */
  #thaw: { readonly promise: Promise<void>; readonly resolve: () => void } | null = null;
  readonly #frozen = (): void => {
    if (this.#thaw === null) {
      let resolve!: () => void;
      const promise = new Promise<void>((settle) => {
        resolve = settle;
      });
      this.#thaw = { promise, resolve };
    }
    this.#leave();
  };
  readonly #resumed = (): void => {
    const thaw = this.#thaw;
    this.#thaw = null;
    thaw?.resolve();
  };

  constructor(options: SharedOptions) {
    this.#client = options.client;
    this.#share = options.share;
    this.#user = options.user;
    this.#id = options.id ?? crypto.randomUUID();
    this.#now = options.now ?? Date.now;
    this.#onLead = options.onLead ?? (() => undefined);
    options.share?.lifecycle?.addEventListener('freeze', this.#frozen);
    options.share?.lifecycle?.addEventListener('resume', this.#resumed);
  }

  /** Whether this tab reads the real stream of its query now. */
  get leading(): boolean {
    return this.#member?.leader === true;
  }

  /** The stream for `target` (`SignedClient.stream`): the real one of the leader, else the relayed frames. */
  async stream(target: string, signal: AbortSignal): Promise<Response> {
    // a frozen page asks for no lock: a lock it got now would stay held while it cannot read (the next tab would wait)
    const thaw = this.#thaw;
    if (thaw !== null) {
      await new Promise<void>((resolve, reject) => {
        void thaw.promise.then(resolve);
        signal.addEventListener('abort', () => reject(signal.reason as Error), { once: true });
      });
    }
    if (this.#closed) throw new HubError('unavailable', 0);
    const share = this.#share;
    if (share === null) return this.#client.stream(target, signal);
    const member = this.#join(share, shareName(this.#user, target));
    await member.ready;
    signal.throwIfAborted();
    // the query changed or the page froze meanwhile: the channel asks again at once
    if (member.left) throw new Handover();
    return member.leader ? this.#lead(member, target, signal) : this.#follow(member, signal);
  }

  /**
   * The state of this tab's channel. A channel that stopped for good (a fatal code: an expired or revoked key, a
   * forbidden or unknown org) leaves the share – leader or follower – and never relays the code: the lock goes to the
   * next tab, which streams with its own key and meets its own refusal (and renewal notice) if that key is no better;
   * a stopped tab never keeps the lock or a place in its queue. The channel's wait to reconnect is kept whatever the
   * tab's role (`#wait`): while it leads, it reaches every follower with its next attempt, and a tab that becomes the
   * leader during a wait it keeps (a refused stream request, `LiveChannel.retryNow`) announces it (`#hold`).
   */
  report(state: LiveState): void {
    if (state.status === 'stopped' && state.error !== null) {
      this.#leave();
      return;
    }
    this.#wait = state.status === 'reconnecting' ? { code: state.error, retryAt: state.retryAt } : null;
    const member = this.#member;
    if (member !== null && member.leader) this.#announce(member);
  }

  /** The leader's wait (or none) as the share's state: posted to the followers, answered to every tab that joins. */
  #announce(member: Member): void {
    member.down = this.#wait;
    if (member.down === null) return;
    member.hello = null;
    member.channel.postMessage({ kind: 'down', ...member.down } satisfies Message);
  }

  /** Ends this tab's part for good (the channel stops): a held lock goes to the next tab. */
  close(): void {
    this.#closed = true;
    this.#share?.lifecycle?.removeEventListener('freeze', this.#frozen);
    this.#share?.lifecycle?.removeEventListener('resume', this.#resumed);
    // a stream waiting for `resume` ends now (as closed)
    this.#resumed();
    this.#leave();
  }

  #leave(): void {
    const member = this.#member;
    if (member === null) return;
    this.#member = null;
    member.left = true;
    member.quit.abort();
    member.release();
    member.channel.close();
    for (const stream of member.streams) stream.abort();
    this.#end(member, new Handover());
  }

  /** Ends every open stream of this tab's channel with `error`. */
  #end(member: Member, error: Error): void {
    for (const body of member.bodies) body.error(error);
    member.bodies.clear();
  }

  #join(share: LiveShare, name: string): Member {
    const current = this.#member;
    if (current?.name === name) return current;
    this.#leave();
    let release!: () => void;
    let ready!: () => void;
    const member: Member = {
      name,
      channel: share.channel(name),
      quit: new AbortController(),
      release: () => release(),
      held: new Promise<void>((resolve) => {
        release = resolve;
      }),
      ready: new Promise<void>((resolve) => {
        ready = resolve;
      }),
      leader: false,
      left: false,
      bodies: new Set(),
      greeted: new WeakSet(),
      streams: new Set(),
      hello: null,
      down: null,
    };
    member.channel.onmessage = (event) => this.#receive(member, event.data);
    this.#member = member;
    share.locks
      .request(name, { ifAvailable: true }, (lock) => {
        ready();
        if (lock !== null) return this.#hold(member);
        // another tab leads: wait in the queue until every tab before this one gave the lock up
        share.locks.request(name, { signal: member.quit.signal }, () => this.#hold(member)).catch(() => undefined);
        return undefined;
      })
      .catch(() => {
        // the page refuses Web Locks (before any grant): this tab streams on its own, as without them
        member.leader = true;
        ready();
      });
    return member;
  }

  /** This tab got the lock: it leads (and holds the lock) until it leaves. */
  #hold(member: Member): Promise<void> | undefined {
    if (member.left) return undefined;
    member.leader = true;
    // a relayed stream ends: the channel reconnects at once, now with the real stream; a channel without an open
    // stream (waiting to reconnect) ends its wait, unless the hub refused the stream (`LiveChannel.retryNow`)
    this.#end(member, new Handover());
    this.#onLead();
    // a wait the channel keeps (a refused stream request) is the share's state now: followers and tabs that join see
    // it with its remaining time, instead of waiting for a `hello` that comes only after it (a channel that connects
    // at once reported `connecting` meanwhile, which cleared the wait)
    this.#announce(member);
    return member.held;
  }

  #follow(member: Member, signal: AbortSignal): Response {
    const body = new ReadableStream<Uint8Array>({
      start: (controller) => {
        member.bodies.add(controller);
        signal.addEventListener(
          'abort',
          () => {
            if (member.bodies.delete(controller)) controller.error(signal.reason);
          },
          { once: true },
        );
      },
    });
    member.channel.postMessage({ kind: 'join', from: this.#id } satisfies Message);
    return new Response(body, { status: 200, headers: { 'content-type': 'text/event-stream' } });
  }

  async #lead(member: Member, target: string, signal: AbortSignal): Promise<Response> {
    const abort = new AbortController();
    signal.addEventListener('abort', () => abort.abort(signal.reason), { once: true });
    member.streams.add(abort);
    member.hello = null;
    let response: Response;
    try {
      response = await this.#client.stream(target, abort.signal);
    } catch (error) {
      member.streams.delete(abort);
      throw error;
    }
    if (member.left) {
      abort.abort();
      throw new Handover();
    }
    let own!: ReadableStreamDefaultController<Uint8Array>;
    const body = new ReadableStream<Uint8Array>({
      start: (controller) => {
        own = controller;
        member.bodies.add(controller);
      },
    });
    void this.#pump(member, response, own, abort);
    return new Response(body, { status: response.status, headers: response.headers });
  }

  /** Copies the real stream into the leader's own and relays its frames and heartbeats to the followers. */
  async #pump(
    member: Member,
    response: Response,
    own: ReadableStreamDefaultController<Uint8Array>,
    abort: AbortController,
  ): Promise<void> {
    const parser = new SseParser();
    const decoder = new TextDecoder();
    let failure: unknown = null;
    try {
      const reader = response.body?.getReader();
      for (;;) {
        const chunk = await reader?.read();
        if (chunk === undefined || chunk.done) break;
        own.enqueue(chunk.value);
        for (const item of parser.push(decoder.decode(chunk.value, { stream: true }))) this.#relay(member, item);
      }
    } catch (error) {
      failure = error;
    }
    member.streams.delete(abort);
    // a tab that left ended its own stream already (`Handover`)
    if (member.left) return;
    member.bodies.delete(own);
    if (failure === null) own.close();
    else own.error(failure);
  }

  #relay(member: Member, item: SseItem): void {
    if (item.kind === 'comment') {
      member.channel.postMessage({ kind: 'comment' } satisfies Message);
      return;
    }
    if (item.event === 'hello') {
      const hello = helloOf(item.data);
      member.hello = hello === null ? null : { ...hello, at: this.#now() };
    } else if (item.event === 'event' && member.hello !== null) raiseHead(member.hello.heads, item.data);
    member.channel.postMessage({ kind: 'frame', event: item.event, data: item.data } satisfies Message);
  }

  #receive(member: Member, data: unknown): void {
    const message = messageOf(data);
    if (message === null) return;
    if (message.kind === 'join') {
      if (member.leader) this.#answer(member, message.from);
      return;
    }
    // the leader reads its own stream; an answer to another tab's `join` is not for this one
    if (member.leader || (message.to !== undefined && message.to !== this.#id)) return;
    if (message.kind === 'down') {
      const wait = message.retryAt === null ? null : Math.max(0, Math.ceil((message.retryAt - this.#now()) / 1000));
      this.#end(member, new HubError(message.code ?? 'unavailable', 0, null, wait));
      return;
    }
    const bytes = this.#encoder.encode(message.kind === 'comment' ? ':\n' : frameText(message.event, message.data));
    const hello = message.kind === 'frame' && message.event === 'hello';
    for (const body of member.bodies) {
      // no frame before the stream's `hello` (`Member.greeted`); a heartbeat keeps a waiting stream alive
      if (message.kind === 'frame' && !hello && !member.greeted.has(body)) continue;
      if (hello) member.greeted.add(body);
      body.enqueue(bytes);
    }
  }

  /** A tab joined: it gets the replay of the open stream's newest `hello` (`replayHello`), or the leader's wait. */
  #answer(member: Member, to: string): void {
    if (member.hello !== null) {
      const data = replayHello(member.hello, this.#now());
      member.channel.postMessage({ kind: 'frame', event: 'hello', data, to } satisfies Message);
    } else if (member.down !== null) {
      member.channel.postMessage({ kind: 'down', ...member.down, to } satisfies Message);
    }
  }
}
