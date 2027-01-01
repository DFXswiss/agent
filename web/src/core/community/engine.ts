// The community client of one signed-in browser (14-community.md section 4.2, ADR-069): one `Community` per store and
// sign-in (`community(deps)`; `communityOf(store)` finds the running one), driven by the background job `community`
// (start, every 10 minutes), the live frame `community` and the screen.
//
// - Start: `POST /v1/community/join`, `GET /v1/community`; a hub without the community (`404`) makes the area `absent`
//   and nothing further runs.
// - Messages are read only while the community screen or its list page of the muted users is open (`watch`): the client
//   runs behind every page, and a page that shows no message asks for none (ADR-796). Meanwhile a frame reads the state
//   alone, which carries the hub's figures (the unread badge); a visit of the screen reads the newest page (`visit`).
// - Key: no epoch → draw `CMK_1`, key check, self-wrap, `POST /v1/community/epochs` (`community_epoch_exists` → read
//   again); a self-wrap → check its signature, open it, compare the key check; neither → a one-off X25519 request key
//   (memory only), `PUT /v1/community/request`, wait for the frame `key` (and read again every minute); a wrapped
//   request → check the wrapper's signature, open, compare the key check, store the self-wrap, else reject it. A
//   wrapped request of another browser of the same user gets one minute to be stored before it is replaced.
// - Serve: a holder seals the key to open requests (`GET`/`POST /v1/community/requests…`) at start, on the frame
//   `request` after a random delay of up to 3 s, and every 10 minutes.
// - Read: pages before the oldest loaded message, pulls after the newest on the frame `message` (and after a
//   reconnect); every message is checked under its author's identity key, which is pinned on first sight per viewer
//   after a valid signature (a changed key makes the message unverifiable), and only a verified message shows content.
//   An author that is an own-identity agent (ADR-082) also needs a certificate that verifies under its user's signing
//   key, pinned like a user's key; its messages are marked `agent` ("Agent of <name>"), else they are unverifiable.
// - Post (a `429` notes `retryAt` from `Retry-After`), delete, read position and moderation are the screen's actions.
// - Figures: the unread count, the read position, `posted` and the actions of each message are the hub's (section
//   4.2): every page, the read position and a deletion answer with the reader's figures (`applyFigures` keeps the
//   newest), and a `message` or `delete` frame pulls (or reads the state, see above); the client counts nothing.
import type { Prefs } from '../account/prefs';
import { b64uDecode, b64uEncode } from '../encoding/b64u';
import { uuid7 } from '../encoding/ids';
import { formatTime, parseTime } from '../encoding/time';
import * as C from '../crypto/community';
import { CryptoError } from '../crypto/errors';
import { type Identity, type KeyPair, x25519KeyPair } from '../crypto/keys';
import { Secret } from '../crypto/secret';
import { random } from '../crypto/subtle';
import { HubError, type SignedClient } from '../net/signedFetch';
import { SYSTEM_TIMERS, type Timers } from '../net/sse';
import { isRecord } from '../registry';
import {
  applyFigures,
  type CommunityMessage,
  type CommunityState,
  type MessageAction,
  onCommunityFrame,
  patchCommunity,
  putMessages,
  type ReaderFigures,
  removeMessage,
  showLatest,
} from '../store/slices/community';
import type { Store } from '../store/store';
import { selectDirectory } from '../tasks/directory';
import { agentUser } from './agent-author';
import { codeOf } from './codes';

export const PAGE = 50;
export const PULL = 100;
/** The key requests of one page: serving runs behind every page, which asks for at most 10 entries (ADR-796). */
export const REQUESTS = 10;
/** The mutes of one page of their list. */
export const MUTES = 100;
/** At most this many request pages are served in one run. */
export const SERVE_ROUNDS = 10;
export const POLL_MS = 60_000;
export const SERVE_DELAY_MS = 3000;
/** `tick` (the job's `interval` trigger, once per org) runs at most this often. */
export const TICK_MS = 60_000;
/** The wait after a `429` without a usable `Retry-After` (one refill of the hub's bucket, ADR-069 decision 7). */
export const RETRY_FALLBACK_S = 6;

export interface CommunityDeps {
  readonly store: Store;
  readonly client: Pick<SignedClient, 'request'>;
  readonly prefs?: Pick<Prefs, 'communityName' | 'setCommunityName' | 'communityKeys' | 'setCommunityKeys'>;
  readonly now?: () => number;
  readonly timers?: Timers;
  readonly random?: () => number;
}

interface Row {
  readonly seq: number;
  readonly id: string;
  readonly author: string;
  readonly created_at: string;
  readonly deleted: string | null;
  readonly message: unknown;
  readonly actions: readonly MessageAction[];
}

interface Author {
  readonly sig_pub: string;
  readonly moderator: boolean;
  /** An own-identity agent (ADR-082): its user, the user's signing key, its keys and certificate (unchecked here). */
  readonly agent?: unknown;
}

interface Page {
  readonly rows: Row[];
  readonly authors: ReadonlyMap<string, Author>;
  readonly nextBefore: string | null;
  readonly figures: ReaderFigures;
}

interface Wrapped {
  readonly epoch: unknown;
  readonly wrap: unknown;
  readonly sig: unknown;
  readonly wrapper_sig: unknown;
}

/** The parts of `GET /v1/community` the client acts on. */
interface Overview {
  readonly epoch: { readonly epoch: number; readonly check: string } | null;
  readonly wrap: { readonly wrap: string; readonly sig: unknown } | null;
  readonly request: { readonly id: string; readonly wrapped: Wrapped | null } | null;
  readonly patch: Partial<CommunityState>;
  readonly figures: ReaderFigures;
}

interface Kept {
  readonly name: string;
  readonly text: string;
  readonly message: unknown;
}

const isText = (value: unknown): value is string => typeof value === 'string';
const count = (value: unknown, fallback: number): number =>
  Number.isSafeInteger(value) && (value as number) >= 0 ? (value as number) : fallback;

function invalid(): never {
  throw new HubError('request_invalid', 200);
}

const ACTIONS: readonly unknown[] = ['delete', 'remove', 'mute'] satisfies MessageAction[];
const isActions = (value: unknown): value is MessageAction[] =>
  Array.isArray(value) && value.every((action) => ACTIONS.includes(action));
const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

function parseRow(value: unknown): Row {
  if (
    !isRecord(value) ||
    !Number.isSafeInteger(value.seq) ||
    !isText(value.id) ||
    !isText(value.author) ||
    !isText(value.created_at) ||
    !(value.deleted === null || isText(value.deleted)) ||
    !isActions(value.actions)
  ) {
    invalid();
  }
  return value as unknown as Row;
}

/** The reader's figures of a hub answer (`unread`, `head_seq`, `last_read_seq`, `posted`), `request_invalid` else. */
function parseFigures(body: unknown): ReaderFigures {
  if (
    !isRecord(body) ||
    !isCount(body.unread) ||
    !isCount(body.head_seq) ||
    !isCount(body.last_read_seq) ||
    typeof body.posted !== 'boolean'
  ) {
    invalid();
  }
  return { unread: body.unread, head: body.head_seq, lastRead: body.last_read_seq, posted: body.posted };
}

function parsePage(body: unknown): Page {
  if (!isRecord(body) || !Array.isArray(body.messages) || !isRecord(body.authors)) invalid();
  const authors = new Map<string, Author>();
  for (const [user, entry] of Object.entries(body.authors)) {
    if (isRecord(entry) && isText(entry.sig_pub)) {
      const agent = entry.agent === undefined ? {} : { agent: entry.agent };
      authors.set(user, { sig_pub: entry.sig_pub, moderator: entry.moderator === true, ...agent });
    }
  }
  const nextBefore = isText(body.next_before) ? body.next_before : null;
  return { rows: body.messages.map(parseRow), authors, nextBefore, figures: parseFigures(body) };
}

function parseOverview(body: unknown): Overview {
  if (!isRecord(body) || !isRecord(body.member) || !isRecord(body.limits)) invalid();
  const { epoch, wrap, request, member, limits } = body;
  // `GET /v1/community` carries the read position and `posted` in `member`
  const { unread, head_seq } = body;
  const figures = parseFigures({ unread, head_seq, last_read_seq: member.last_read_seq, posted: member.posted });
  if (epoch !== null && !(isRecord(epoch) && Number.isSafeInteger(epoch.epoch) && isText(epoch.key_check))) invalid();
  if (wrap !== null && !(isRecord(wrap) && isText(wrap.wrap))) invalid();
  if (request !== null && !(isRecord(request) && isText(request.id))) invalid();
  return {
    epoch: epoch === null ? null : { epoch: epoch.epoch as number, check: epoch.key_check as string },
    wrap: wrap === null ? null : { wrap: wrap.wrap as string, sig: wrap.sig },
    request:
      request === null
        ? null
        : {
            id: request.id as string,
            wrapped: isRecord(request.wrapped) ? (request.wrapped as unknown as Wrapped) : null,
          },
    patch: {
      muted: member.muted === true,
      moderator: body.moderator === true,
      textChars: count(limits.text_chars, C.MAX_TEXT_CHARS),
      nameChars: count(limits.name_chars, C.MAX_NAME_CHARS),
    },
    figures,
  };
}

function timeOf(text: string): number {
  try {
    return parseTime(text);
  } catch {
    return 0;
  }
}

/** A hub without the community answers its routes with `404 not_found`. */
const isAbsent = (error: unknown): boolean =>
  error instanceof HubError && error.status === 404 && error.code === 'not_found';

const engines = new WeakMap<Store, Community>();

/** The community client of `deps.store` for the current sign-in (created on first use, renewed after a sign-out). */
export function community(deps: CommunityDeps): Community {
  return communityOf(deps.store) ?? create(deps);
}

function create(deps: CommunityDeps): Community {
  const created = new Community(deps);
  engines.set(deps.store, created);
  return created;
}

/** The running community client of `store` for the current sign-in, null before the job created one. */
export function communityOf(store: Store): Community | null {
  const known = engines.get(store);
  return known !== undefined && known.generation === store.generation ? known : null;
}

/** A muted user and the time of the mute (0: not readable). */
export interface Mute {
  readonly user: string;
  readonly mutedAt: number;
}

export interface MutesPage {
  readonly rows: readonly Mute[];
  /** The hub's number of the muted users; null above the bound of its count. */
  readonly total: number | null;
  readonly nextBefore: string | null;
}

export class Community {
  readonly generation: number;
  readonly #deps: CommunityDeps;
  readonly #store: Store;
  readonly #now: () => number;
  readonly #timers: Timers;
  readonly #random: () => number;
  #started: Promise<void> | null = null;
  #lastTick = -Infinity;
  #key: { readonly epoch: number; readonly secret: Secret } | null = null;
  #request: { readonly id: string; readonly pair: KeyPair } | null = null;
  /** A wrapped request of another browser of this user that was given time to store its self-wrap. */
  #foreign: string | null = null;
  #pins: Record<string, string> | null = null;
  /** Verified rows not opened yet (no key) by `seq`, with their author's key. */
  readonly #pending = new Map<number, { readonly row: Row; readonly author: Author }>();
  #poll: unknown = null;
  #pull: Promise<void> = Promise.resolve();
  #refreshing: Promise<void> = Promise.resolve();
  #serving: Promise<void> | null = null;
  #kept: Kept | null = null;
  /** The loaded rows carry the actions of a moderator role the reader no longer has (`#refresh`). */
  #stale = false;
  /** The open community screens (`watch`). */
  #watchers = 0;

  constructor(deps: CommunityDeps) {
    this.#deps = deps;
    this.#store = deps.store;
    this.generation = deps.store.generation;
    this.#now = deps.now ?? Date.now;
    this.#timers = deps.timers ?? SYSTEM_TIMERS;
    this.#random = deps.random ?? Math.random;
    onCommunityFrame(this.#store, (frame) => this.#frame(frame.change));
  }

  /** No sign-out since this client was created. */
  get #current(): boolean {
    return this.#store.generation === this.generation;
  }

  get #alive(): boolean {
    return this.#current && this.#state.phase !== 'absent';
  }

  get #state(): CommunityState {
    return this.#store.getState().community;
  }

  get #me(): string {
    return this.#store.getState().me.userId!;
  }

  #patch(patch: Partial<CommunityState>): void {
    if (this.#current) patchCommunity(this.#store, patch);
  }

  #put(messages: readonly CommunityMessage[], patch?: Partial<CommunityState>): void {
    if (this.#current) putMessages(this.#store, messages, patch);
  }

  /** The hub's reader figures into the slice (the unread badge, the read position, the first-post notice). */
  #figures(figures: ReaderFigures): void {
    if (this.#current) applyFigures(this.#store, figures);
  }

  #call(method: string, target: string, body?: unknown): Promise<unknown> {
    return this.#deps.client.request(method, target, body === undefined ? {} : { body });
  }

  /**
   * The community screen (or its list page of the muted users) is open until the returned function is called: only then
   * messages are read and pulled.
   */
  watch(): () => void {
    this.#watchers += 1;
    let open = true;
    return () => {
      if (open) this.#watchers -= 1;
      open = false;
    };
  }

  /**
   * The read of a visit of the screen (14-community.md section 6): a client that already runs reads the state and the
   * newest page again, side by side; a new one starts, and the start reads the newest page while the screen is open.
   */
  async visit(): Promise<void> {
    if (this.#state.phase === 'ready') await Promise.all([this.refresh(), this.readLatest()]);
    else await this.start();
  }

  /**
   * The read of a visit of the list page of the muted users, which is a part of the community screen and names them
   * from the loaded messages: messages a visit of the screen loaded stay, with the older pages read there, and what is
   * newer is pulled; without any it is the read of a visit of the screen.
   */
  async visitNames(): Promise<void> {
    const { phase, loaded } = this.#state;
    await (phase === 'ready' && loaded ? this.pullNew() : this.visit());
  }

  /**
   * Join, state and key flow, and the newest page while the screen is open, once per sign-in (again after a failed
   * start, never after `absent`).
   */
  start(): Promise<void> {
    this.#started ??= this.#start().catch((error: unknown) => {
      if (!this.#current) return;
      if (isAbsent(error)) {
        this.#stopPoll();
        this.#patch({ phase: 'absent', code: null });
        return;
      }
      this.#started = null;
      this.#patch({ phase: 'error', code: codeOf(error) });
    });
    return this.#started;
  }

  async #start(): Promise<void> {
    this.#patch({ phase: 'loading', code: null, me: this.#me });
    await this.#call('POST', '/v1/community/join', {});
    await this.refresh();
    if (this.#watchers > 0) await this.#loadLatest();
    await this.serve();
  }

  /** The job's `interval` trigger: start if needed, else read the state again and serve (at most once a minute). */
  async tick(): Promise<void> {
    const now = this.#now();
    if (now - this.#lastTick < TICK_MS) return;
    this.#lastTick = now;
    if (this.#started === null) return this.start();
    await this.#started;
    if (!this.#alive || this.#state.phase !== 'ready') return;
    await this.refresh().catch(() => undefined);
    await this.serve();
  }

  /**
   * `GET /v1/community` into the slice, then the key flow (one at a time: two flows would replace each other's
   * request).
   */
  refresh(): Promise<void> {
    this.#refreshing = this.#refreshing.catch(() => undefined).then(() => this.#refresh());
    return this.#refreshing;
  }

  async #refresh(): Promise<void> {
    const overview = parseOverview(await this.#call('GET', '/v1/community'));
    if (!this.#current) return;
    // the actions of the loaded rows follow the reader's moderator role: a changed role reads them again, and the rows
    // stay stale until a reading succeeded with the screen still open (one that failed, or that the screen was left
    // during, is repeated by the next refresh with an open screen; the key flow runs anyway)
    if (this.#state.loaded && overview.patch.moderator !== this.#state.moderator) this.#stale = true;
    this.#patch({ ...overview.patch, phase: 'ready', code: null, me: this.#me });
    this.#figures(overview.figures);
    if (this.#stale && this.#watchers > 0) {
      await this.#reload().then(
        () => {
          this.#stale = this.#watchers === 0;
        },
        () => undefined,
      );
    }
    const identity = this.#store.getState().me.identity;
    if (identity !== null) await this.#ensureKey(identity, overview);
  }

  async #ensureKey(identity: Identity, overview: Overview): Promise<void> {
    if (overview.epoch === null) return this.#bootstrap(identity);
    const { epoch, check } = overview.epoch;
    if (this.#key?.epoch === epoch) return;
    const own = overview.wrap;
    if (own !== null) {
      try {
        await C.verifyCommunityWrap(identity.sigPublic(), epoch, this.#me, own.wrap, own.sig);
        await this.#accept(epoch, check, await C.unwrapCommunityKey(identity.kem, epoch, this.#me, own.wrap));
      } catch (error) {
        // a broken self-wrap cannot be repaired by this client (the hub refuses requests of holders)
        this.#patch({ key: 'failed', keyCode: codeOf(error), waitingSince: null });
      }
      return;
    }
    const request = overview.request;
    if (request !== null && request.id === this.#request?.id) {
      if (request.wrapped !== null) return this.#openWrapped(identity, epoch, check, request.wrapped);
      return this.#wait();
    }
    if (request !== null && request.wrapped !== null && request.id !== this.#foreign) {
      this.#foreign = request.id;
      return this.#wait();
    }
    await this.#newRequest(identity);
  }

  async #accept(epoch: number, check: string, secret: Secret): Promise<void> {
    if (!(await C.matchesCheck(secret, epoch, check))) throw new CryptoError('decrypt_failed');
    this.#key = { epoch, secret };
    this.#request = null;
    this.#stopPoll();
    this.#patch({ key: 'ready', keyCode: null, waitingSince: null });
    await this.#openPending();
  }

  async #bootstrap(identity: Identity): Promise<void> {
    const secret = Secret.random(32);
    const wrap = await C.wrapCommunityKey(identity.kemPublic(), 1, this.#me, secret);
    const check = b64uEncode(await C.keyCheck(secret, 1));
    const sig = await C.signCommunityWrap(identity.sig.privateKey, 1, this.#me, wrap);
    try {
      await this.#call('POST', '/v1/community/epochs', { epoch: 1, key_check: check, wrap, sig });
    } catch (error) {
      if (codeOf(error) !== 'community_epoch_exists') throw error;
      return this.#refresh();
    }
    await this.#accept(1, check, secret);
  }

  async #openWrapped(identity: Identity, epoch: number, check: string, wrapped: Wrapped): Promise<void> {
    const request = this.#request!;
    let secret: Secret;
    try {
      if (wrapped.epoch !== epoch) throw new CryptoError('epoch_stale');
      const wrap = wrapped.wrap as string;
      await C.verifyCommunityWrap(b64uDecode(wrapped.wrapper_sig, 32), epoch, request.id, wrap, wrapped.sig);
      secret = await C.unwrapCommunityKey(request.pair, epoch, request.id, wrap);
      if (!(await C.matchesCheck(secret, epoch, check))) throw new CryptoError('decrypt_failed');
    } catch {
      // a wrong key or a forged wrap: the hub records the wrapper, the request stays open for another holder
      await this.#reject();
      return this.#wait();
    }
    const self = await C.wrapCommunityKey(identity.kemPublic(), epoch, this.#me, secret);
    const sig = await C.signCommunityWrap(identity.sig.privateKey, epoch, this.#me, self);
    await this.#call('POST', '/v1/community/wraps', { epoch, wrap: self, sig });
    await this.#accept(epoch, check, secret);
    void this.serve();
  }

  async #reject(): Promise<void> {
    try {
      await this.#call('POST', '/v1/community/request/reject', {});
    } catch (error) {
      // `not_found`: the wrap is gone already (replaced or rejected by another browser of this user)
      if (codeOf(error) !== 'not_found') throw error;
    }
  }

  async #newRequest(identity: Identity): Promise<void> {
    const pair = await x25519KeyPair(random(32));
    const id = uuid7(this.#now());
    const kemPub = b64uEncode(pair.publicKey);
    const sig = await C.signRequest(identity.sig.privateKey, { id, kem_pub: kemPub, user: this.#me });
    await this.#call('PUT', '/v1/community/request', { id, kem_pub: kemPub, sig });
    this.#request = { id, pair };
    this.#wait();
  }

  #wait(): void {
    if (this.#state.key !== 'waiting') this.#patch({ key: 'waiting', keyCode: null, waitingSince: this.#now() });
    if (this.#poll !== null) return;
    this.#poll = this.#timers.setTimeout(() => {
      this.#poll = null;
      if (this.#alive) void this.refresh().catch(() => this.#wait());
    }, POLL_MS);
  }

  #stopPoll(): void {
    if (this.#poll !== null) this.#timers.clearTimeout(this.#poll);
    this.#poll = null;
  }

  /** Seals the key to open requests of others (holders only; one run at a time); a failure ends the run quietly. */
  serve(): Promise<void> {
    this.#serving ??= this.#serve().finally(() => {
      this.#serving = null;
    });
    return this.#serving;
  }

  async #serve(): Promise<void> {
    const key = this.#key;
    const identity = this.#store.getState().me.identity;
    if (key === null || identity === null || !this.#alive) return;
    try {
      for (let round = 0; round < SERVE_ROUNDS; round += 1) {
        const body = await this.#call('GET', `/v1/community/requests?limit=${REQUESTS}`);
        const requests: unknown[] = isRecord(body) && Array.isArray(body.requests) ? body.requests : [];
        const wraps = [];
        for (const request of requests) {
          try {
            if (!isRecord(request)) throw new CryptoError('header_invalid');
            const id = request.id as string;
            const wrap = await C.wrapCommunityKey(b64uDecode(request.kem_pub, 32), key.epoch, id, key.secret);
            const sig = await C.signCommunityWrap(identity.sig.privateKey, key.epoch, id, wrap);
            wraps.push({ request: id, epoch: key.epoch, wrap, sig });
          } catch {
            // an entry that cannot be sealed is skipped (14-community.md section 4.2)
          }
        }
        if (wraps.length > 0) await this.#call('POST', '/v1/community/requests/wraps', { wraps });
        if (requests.length < REQUESTS) return;
      }
    } catch {
      // serving is best effort: the next trigger tries again
    }
  }

  #frame(change: string): void {
    if (!this.#alive || this.#started === null) return;
    // a new or a removed message changes the reader's figures: the pull brings the hub's new ones, the state does while
    // no screen shows messages, also when the screen was left before the pull had its turn (it reads nothing then)
    const follow = async () => {
      if (this.#watchers > 0) await this.pullNew();
      if (this.#watchers === 0) await this.refresh();
    };
    if (change === 'message' || change === 'delete') void follow().catch(() => undefined);
    // `read`: the person or an agent of the person moved the read position, maybe in another browser
    else if (change === 'key' || change === 'mute' || change === 'read') void this.refresh().catch(() => undefined);
    else if (change === 'request' && this.#key !== null) {
      this.#timers.setTimeout(() => void this.serve(), Math.floor(this.#random() * SERVE_DELAY_MS));
    } else if (change === 'hello') {
      void this.refresh()
        .then(() => (this.#watchers > 0 ? this.pullNew() : undefined))
        .catch(() => undefined);
    }
  }

  /** Whether `key` is the pinned key of `author` for this viewer (the first key seen is pinned). */
  #pinned(author: string, key: string): boolean {
    const prefs = this.#deps.prefs;
    this.#pins ??= prefs?.communityKeys(this.#me) ?? {};
    const known = this.#pins[author];
    if (known !== undefined) return known === key;
    this.#pins[author] = key;
    prefs?.setCommunityKeys(this.#me, this.#pins);
    return true;
  }

  /**
   * An agent author (ADR-082): its certificate must verify under its user's signing key, which is pinned like the key
   * of a user author (first sight, then it must not change); true when it does, null otherwise. `agent-author.ts` is a
   * static import: the engine is loaded lazily and the bundler puts both into one chunk, where a dynamic import names
   * no chunk and the integrity-checking loader refuses it (`core/assets/integrity.ts`).
   */
  async #agentOk(agentId: string, author: Author): Promise<true | null> {
    const user = await agentUser(agentId, author.sig_pub, author.agent);
    return user !== null && this.#pinned(user.id, user.sigPub) ? true : null;
  }

  async #read(row: Row, author: Author | undefined): Promise<CommunityMessage> {
    const base = {
      seq: row.seq,
      id: row.id,
      author: row.author,
      at: timeOf(row.created_at),
      moderator: author?.moderator === true,
      name: null,
      text: null,
      actions: row.actions,
    };
    if (row.deleted !== null || row.message === null) return { ...base, removed: true, status: 'verified' };
    const failed = { ...base, removed: false, status: 'unverifiable' } as const;
    if (author === undefined) return failed;
    let header: Record<string, unknown>;
    let sigPublic: Uint8Array;
    try {
      sigPublic = b64uDecode(author.sig_pub, 32);
      header = await C.verifyMessage(row.message, sigPublic);
    } catch {
      return failed;
    }
    if (header.id !== row.id || header.author !== row.author || !this.#pinned(row.author, author.sig_pub)) {
      return failed;
    }
    const agent = author.agent === undefined ? false : await this.#agentOk(row.author, author);
    if (agent === null) return failed;
    const key = this.#key;
    if (key === null) {
      this.#pending.set(row.seq, { row, author });
      return { ...base, removed: false, status: 'pending' };
    }
    if (header.epoch !== key.epoch) return failed;
    try {
      const body = await C.openMessage(key.secret, row.message, sigPublic);
      return { ...base, removed: false, status: 'verified', name: body.name, text: body.text, agent };
    } catch {
      return failed;
    }
  }

  /**
   * The rows of a page checked and opened side by side (a page waits for its slowest row, not for the sum of them): an
   * author's key is pinned on first sight, so two rows of one author pin the same key.
   */
  async #ingest(page: Page): Promise<CommunityMessage[]> {
    return Promise.all(page.rows.map((row) => this.#read(row, page.authors.get(row.author))));
  }

  async #openPending(): Promise<void> {
    const pending = [...this.#pending.values()];
    this.#pending.clear();
    const opened: CommunityMessage[] = [];
    for (const item of pending) opened.push(await this.#read(item.row, item.author));
    this.#put(opened);
  }

  /** One page of messages into the slice, with the hub's reader figures; its messages. */
  async #page(query: string, patch: (nextBefore: string | null) => Partial<CommunityState>) {
    const page = parsePage(await this.#call('GET', `/v1/community/messages?${query}`));
    const messages = await this.#ingest(page);
    this.#put(messages, patch(page.nextBefore));
    this.#figures(page.figures);
    return messages;
  }

  async #loadLatest(): Promise<void> {
    await this.#page(`limit=${PAGE}`, (nextBefore) => ({ loaded: true, older: nextBefore !== null }));
  }

  /** The next older page (before the oldest loaded message). */
  async loadOlder(): Promise<void> {
    const oldest = this.#state.messages[0]?.seq;
    if (oldest === undefined) return;
    await this.#page(`before=${oldest}&limit=${PAGE}`, (nextBefore) => ({ older: nextBefore !== null }));
  }

  /** Pulls every message after the newest one known (one pull at a time). */
  pullNew(): Promise<void> {
    return this.#pulling(() => this.#newest());
  }

  /**
   * The read of a visit of the screen (06-web.md section 12.2a): the newest page again, as the start reads it, with the
   * removals, actions and figures the hub holds now. The shown window becomes that page and what is newer than it; the
   * older pages loaded before are dropped (scrolling to them reads them again), so a visit reads one page however
   * far the reader went back. One read at a time, like the pulls; one that waited until the screen was left reads
   * nothing.
   */
  readLatest(): Promise<void> {
    this.#pull = this.#pull.catch(() => undefined).then(() => this.#readLatest());
    return this.#pull;
  }

  async #readLatest(): Promise<void> {
    if (this.#watchers === 0) return;
    const page = parsePage(await this.#call('GET', `/v1/community/messages?limit=${PAGE}`));
    const messages = await this.#ingest(page);
    if (!this.#current) return;
    // rows of the dropped pages that wait for the key are dropped with them (`#openPending` would show them again)
    const oldest = Math.min(...page.rows.map((row) => row.seq));
    for (const seq of [...this.#pending.keys()]) if (seq < oldest) this.#pending.delete(seq);
    showLatest(this.#store, messages, { loaded: true, older: page.nextBefore !== null });
    this.#figures(page.figures);
  }

  /** The `seq` after which new messages start: the newest one known, before the first page the hub's head. */
  #newest(): number {
    const state = this.#state;
    return Math.max(state.messages[state.messages.length - 1]?.seq ?? 0, state.loaded ? 0 : state.head);
  }

  /**
   * Reads the loaded messages again from the oldest one on, so every row carries the hub's current `actions` (after
   * the reader's moderator role changed; one pull at a time, like `pullNew`).
   */
  #reload(): Promise<void> {
    return this.#pulling(() => (this.#state.messages[0]?.seq ?? 1) - 1);
  }

  #pulling(from: () => number): Promise<void> {
    this.#pull = this.#pull.catch(() => undefined).then(() => this.#pullFrom(from()));
    return this.#pull;
  }

  /** Every message after `after`, page by page, while the screen is open: the next visit reads the newest page. */
  async #pullFrom(after: number): Promise<void> {
    let next = after;
    while (this.#current && this.#watchers > 0) {
      const messages = await this.#page(`after=${next}&limit=${PULL}`, () => ({}));
      if (messages.length < PULL) return;
      next = messages[messages.length - 1]!.seq;
    }
  }

  /**
   * The display name to offer: the one chosen in this browser, else the name of the user's newest own message, else
   * the user's `member.profile` in the active org (cleaned and cut to the limit), else empty.
   */
  defaultName(): string {
    const chosen = this.#deps.prefs?.communityName(this.#me) ?? null;
    if (chosen !== null) return chosen;
    const own = this.#state.messages.filter((m) => m.author === this.#me && m.name !== null);
    const newest = own[own.length - 1]?.name;
    if (newest !== undefined && newest !== null) return newest;
    const state = this.#store.getState();
    const org = state.session.activeOrg;
    const profile = org === null ? undefined : selectDirectory(org)(state).members.get(this.#me);
    return C.cleanName([...C.cleanName(profile ?? '')].slice(0, this.#state.nameChars).join(''));
  }

  /** Remembers the chosen display name in this browser (an empty name forgets it). */
  rememberName(name: string): void {
    this.#deps.prefs?.setCommunityName(this.#me, C.cleanName(name));
  }

  /**
   * Seals and posts a message (name and text cleaned by `cleanName`/`cleanText` first; a body that still breaks a rule
   * is `header_invalid`). A failed post that may succeed later keeps the sealed message: sending the same name and
   * text again repeats it byte for byte (the hub answers `replayed` if the first attempt was stored). A `429` sets
   * `retryAt`.
   */
  async post(name: string, text: string): Promise<void> {
    const key = this.#key;
    const identity = this.#store.getState().me.identity;
    if (key === null || identity === null) throw new HubError('community_no_key', 409);
    const cleanName = C.cleanName(name);
    const cleanText = C.cleanText(text);
    const kept = this.#kept;
    let message: unknown;
    if (kept !== null && kept.name === cleanName && kept.text === cleanText) {
      message = kept.message;
    } else {
      const body = C.bodyBytes(cleanName, cleanText);
      const now = this.#now();
      const header = C.newHeader({ id: uuid7(now), author: this.#me, epoch: key.epoch, ts: formatTime(now) });
      message = await C.sealMessage(key.secret, header, body, identity.sig.privateKey);
    }
    try {
      await this.#call('POST', '/v1/community/messages', { message });
    } catch (error) {
      const code = codeOf(error);
      this.#kept =
        code === 'unavailable' || code === 'rate_limited' ? { name: cleanName, text: cleanText, message } : null;
      if (code === 'community_muted') this.#patch({ muted: true });
      if (code === 'rate_limited') {
        const seconds = error instanceof HubError && error.retryAfter !== null ? error.retryAfter : RETRY_FALLBACK_S;
        this.#patch({ retryAt: this.#now() + seconds * 1000 });
      }
      throw error;
    }
    this.#kept = null;
    this.rememberName(cleanName);
    this.#patch({ retryAt: null });
    await this.pullNew().catch(() => undefined);
  }

  /** Moves the read position to `seq` (never back); the hub answers with the reader's figures after the move. */
  async markRead(seq: number): Promise<void> {
    if (seq <= this.#state.lastRead) return;
    this.#figures(parseFigures(await this.#call('PUT', '/v1/community/read', { seq })));
  }

  /** Deletes a message (an action the hub named for it); the hub answers with the reader's figures after it. */
  async remove(id: string): Promise<void> {
    const body = await this.#call('DELETE', `/v1/community/messages/${encodeURIComponent(id)}`);
    if (this.#current) removeMessage(this.#store, { id });
    this.#figures(parseFigures(body));
  }

  /** One page of the muted users, newest mute first (moderators), with the hub's number of all of them. */
  async mutes(limit: number, before: string | null = null): Promise<MutesPage> {
    const from = before === null ? '' : `&before=${encodeURIComponent(before)}`;
    const body = await this.#call('GET', `/v1/community/mutes?limit=${limit}${from}`);
    if (!isRecord(body) || !Array.isArray(body.mutes)) invalid();
    const { total, next_before: next } = body;
    const rows = (body.mutes as unknown[])
      .filter((row) => isRecord(row) && isText(row.user))
      .map((row): Mute => {
        const { user, muted_at: mutedAt } = row as { user: string; muted_at: unknown };
        return { user, mutedAt: isText(mutedAt) ? timeOf(mutedAt) : 0 };
      });
    return {
      rows,
      // above `MUTES_COUNTED` (codes.ts) it says "more than" that bound
      total: typeof total === 'number' ? total : null,
      nextBefore: isText(next) ? next : null,
    };
  }

  /** Mutes or unmutes a user (moderators). */
  async setMuted(user: string, muted: boolean): Promise<void> {
    const target = `/v1/community/mutes/${encodeURIComponent(user)}`;
    await (muted ? this.#call('PUT', target, {}) : this.#call('DELETE', target));
  }
}
