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
// - A follower's stream asks the leader for its newest `hello` (`join`); with it the follower pulls what it lacks and
//   is live. The leader's channel state reaches every follower (`report`): while the leader waits to reconnect, every
//   follower's stream ends with the same code and the time of the leader's next attempt (`down`), so all tabs show
//   the same state, "too many open windows or devices" after `429 rate_limited` included.
// - Hand-over: the lock is released when the leader's channel stops (sign-out, org switch, another query), when its
//   page unloads or crashes, and when its page is frozen (`freeze`: a frozen tab would hold the lock without reading).
//   The next tab in the queue gets it, its stream ends with `Handover` and its channel reconnects at once as the leader.
// - The key is the user and the stream query without `cursors` (org, watched browsers with their bandwidth, the
//   monitoring flag, the account flag): a tab that needs other frames holds a stream of its own, never one that carries
//   frames it would have to filter. Lock and channel names carry a protocol version, so tabs of two builds never relay
//   to each other.
// - Without Web Locks or BroadcastChannel (`browserShare` gives null) every tab opens its own stream, as before.
import { Handover, type LiveState, type SseItem, SseParser } from './sse';
import { HubError, type SignedClient } from './signedFetch';

/** The protocol of lock and channel names (a new relay format takes a new version). */
export const SHARE_PROTOCOL = 'agent-live.v1';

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

/** The page's `freeze` event (Page Lifecycle). */
export interface PageLifecycle {
  addEventListener(type: 'freeze', listener: () => void): void;
  removeEventListener(type: 'freeze', listener: () => void): void;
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
  /** The leader's requests of the real stream. */
  readonly streams: Set<AbortController>;
  /** Leader: the data of the newest `hello` of the open stream. */
  hello: string | null;
  /** Leader: its channel waits to reconnect (or stopped for good). */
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
}

/** The stream of one tab's live channel: its own (`share` null) or the browser profile's shared one (module comment). */
export class SharedStream {
  readonly #client: Pick<SignedClient, 'stream'>;
  readonly #share: LiveShare | null;
  readonly #user: string;
  readonly #id: string;
  readonly #now: () => number;
  readonly #encoder = new TextEncoder();
  #member: Member | null = null;
  #closed = false;
  readonly #frozen = (): void => this.#leave();

  constructor(options: SharedOptions) {
    this.#client = options.client;
    this.#share = options.share;
    this.#user = options.user;
    this.#id = options.id ?? crypto.randomUUID();
    this.#now = options.now ?? Date.now;
    options.share?.lifecycle?.addEventListener('freeze', this.#frozen);
  }

  /** Whether this tab reads the real stream of its query now. */
  get leading(): boolean {
    return this.#member?.leader === true;
  }

  /** The stream for `target` (`SignedClient.stream`): the real one of the leader, else the relayed frames. */
  async stream(target: string, signal: AbortSignal): Promise<Response> {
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

  /** The state of this tab's channel: while it leads, a failure reaches every follower with its next attempt. */
  report(state: LiveState): void {
    const member = this.#member;
    if (member === null || !member.leader) return;
    if (state.status !== 'reconnecting' && (state.status !== 'stopped' || state.error === null)) {
      member.down = null;
      return;
    }
    member.hello = null;
    member.down = { code: state.error, retryAt: state.retryAt };
    member.channel.postMessage({ kind: 'down', ...member.down } satisfies Message);
  }

  /** Ends this tab's part for good (the channel stops): a held lock goes to the next tab. */
  close(): void {
    this.#closed = true;
    this.#share?.lifecycle?.removeEventListener('freeze', this.#frozen);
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
    // a relayed stream ends: the channel reconnects at once, now with the real stream
    this.#end(member, new Handover());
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
    if (item.event === 'hello') member.hello = item.data;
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
    for (const body of member.bodies) body.enqueue(bytes);
  }

  /** A tab joined: it gets the newest `hello` of the open stream, or the leader's wait. */
  #answer(member: Member, to: string): void {
    if (member.hello !== null) {
      member.channel.postMessage({ kind: 'frame', event: 'hello', data: member.hello, to } satisfies Message);
    } else if (member.down !== null) {
      member.channel.postMessage({ kind: 'down', ...member.down, to } satisfies Message);
    }
  }
}
