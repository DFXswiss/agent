// Slice `community` (14-community.md section 6): the state of the community for the signed-in user – whether the hub
// has one (`absent` hides the area), the key state (waiting for a key since when), mute and moderator flags, the
// reader's figures of the hub (unread count, newest `seq`, read position, whether the user posted; the client counts
// none of them, section 4.2), and the loaded messages ascending by `seq` with the hub's actions and their checked
// plaintext (name and text of a verified message only; an unverifiable one carries no content, a removed one none
// either). The community job (`core/community/engine.ts`) writes it; the live frame `community` reaches the engine
// through `onCommunityFrame`, and a `delete` drops the plaintext of that `seq` here at once, before anything else runs.
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

export type CommunityPhase = 'idle' | 'loading' | 'ready' | 'absent' | 'error';
/** `none` before the key flow ran, `waiting` for a key from another user, `ready` with the key, `failed` otherwise. */
export type KeyState = 'none' | 'waiting' | 'ready' | 'failed';
/** What the reader may do on a message, as the hub names it (`actions` of a row, 14-community.md section 4.1). */
export type MessageAction = 'delete' | 'remove' | 'mute';

/** The reader's figures the hub serves with its state, a page, the read position and a deletion. */
export interface ReaderFigures {
  readonly unread: number;
  readonly head: number;
  readonly lastRead: number;
  readonly posted: boolean;
}

export interface CommunityMessage {
  readonly seq: number;
  readonly id: string;
  readonly author: string;
  /** The hub's receive time (Unix ms). */
  readonly at: number;
  readonly removed: boolean;
  /** `pending`: not opened yet (no key); `unverifiable`: a check failed, no content is shown. */
  readonly status: 'pending' | 'verified' | 'unverifiable';
  readonly name: string | null;
  readonly text: string | null;
  readonly moderator: boolean;
  /** Written by an own-identity agent whose certificate verified (shown as "Agent of <name>", ADR-082). */
  readonly agent?: boolean;
  /** What the reader may do on it, computed by the hub (empty: no menu). */
  readonly actions: readonly MessageAction[];
}

export interface CommunityState {
  readonly phase: CommunityPhase;
  readonly code: string | null;
  readonly key: KeyState;
  readonly keyCode: string | null;
  /** When this browser started to wait for the key (Unix ms), null while not waiting. */
  readonly waitingSince: number | null;
  readonly me: string | null;
  readonly muted: boolean;
  readonly posted: boolean;
  readonly moderator: boolean;
  /** The hub's read position, newest `seq` and unread count of the newest figures received (`applyFigures`). */
  readonly lastRead: number;
  readonly head: number;
  readonly unread: number;
  readonly messages: readonly CommunityMessage[];
  /** Older messages exist at the hub (`next_before` of the oldest page). */
  readonly older: boolean;
  /** The newest page was loaded (live pulls continue from it). */
  readonly loaded: boolean;
  readonly textChars: number;
  readonly nameChars: number;
  /** After a refused post (`429`): when the next post may be sent (Unix ms, from `Retry-After`), null otherwise. */
  readonly retryAt: number | null;
}

declare module '../store' {
  interface StoreState {
    community: CommunityState;
  }
}

export const initialCommunity = (): CommunityState => ({
  phase: 'idle',
  code: null,
  key: 'none',
  keyCode: null,
  waitingSince: null,
  me: null,
  muted: false,
  posted: false,
  moderator: false,
  lastRead: 0,
  head: 0,
  unread: 0,
  messages: [],
  older: false,
  loaded: false,
  textChars: 2000,
  nameChars: 64,
  retryAt: null,
});

export const slice: Slice<'community'> = { name: 'community', initial: initialCommunity };

/** Replaces fields of the slice. */
export function patchCommunity(store: Store, patch: Partial<CommunityState>): void {
  store.update('community', (state) => ({ ...state, ...patch }));
}

/**
 * Takes the hub's reader figures as they are. Figures with a smaller read position or newest `seq` than the ones held
 * answer an older request and are left out (neither ever moves back at the hub).
 */
export function applyFigures(store: Store, figures: ReaderFigures): void {
  store.update('community', (state) =>
    figures.lastRead < state.lastRead || figures.head < state.head ? state : { ...state, ...figures },
  );
}

/** Adds or replaces messages by `seq` (ascending order kept); a removed message never gets its content back. */
export function putMessages(store: Store, messages: readonly CommunityMessage[], patch: Partial<CommunityState> = {}) {
  store.update('community', (state) => {
    const bySeq = new Map(state.messages.map((m) => [m.seq, m]));
    for (const message of messages) if (bySeq.get(message.seq)?.removed !== true) bySeq.set(message.seq, message);
    const sorted = [...bySeq.values()].sort((a, b) => a.seq - b.seq);
    return { ...state, ...patch, messages: sorted };
  });
}

/**
 * The newest page of a visit (`Community.readLatest`): the shown messages become `messages` and the held ones newer than
 * it (a pull that came first); older held ones are dropped. An empty page leaves no message. A message the store holds
 * as removed stays removed (a `delete` frame while the page was on its way), as in `putMessages`.
 */
export function showLatest(store: Store, messages: readonly CommunityMessage[], patch: Partial<CommunityState> = {}) {
  store.update('community', (state) => {
    const removed = new Map(state.messages.filter((m) => m.removed).map((m) => [m.seq, m]));
    // the page's own removed row is the newer one (its moderator mark); a held removal wins only over content
    const sorted = messages.map((m) => (m.removed ? m : (removed.get(m.seq) ?? m))).sort((a, b) => a.seq - b.seq);
    const newest = sorted.at(-1)?.seq ?? Infinity;
    return { ...state, ...patch, messages: [...sorted, ...state.messages.filter((m) => m.seq > newest)] };
  });
}

const REMOVED = { removed: true, status: 'verified', name: null, text: null, actions: [] } as const;

/** Drops the plaintext and the actions of a removed message (by `seq` or by message ID); unknown ones are ignored. */
export function removeMessage(store: Store, match: { readonly seq?: number; readonly id?: string }): void {
  store.update('community', (state) => {
    const hit = (m: CommunityMessage) => !m.removed && (m.seq === match.seq || m.id === match.id);
    if (!state.messages.some(hit)) return state;
    return { ...state, messages: state.messages.map((m) => (hit(m) ? { ...m, ...REMOVED } : m)) };
  });
}

type FrameListener = (data: { readonly change: string; readonly seq: number }) => void;

const listeners = new WeakMap<Store, FrameListener>();

/** Registers the engine of `store` for `community`, `hello` and `resync` frames (one per store; the newest wins). */
export function onCommunityFrame(store: Store, listener: FrameListener): void {
  listeners.set(store, listener);
}

/** The `community {change, seq}` data of a frame, null if malformed. */
export function frameData(data: unknown): { change: string; seq: number } | null {
  if (!isRecord(data) || typeof data.change !== 'string' || !Number.isSafeInteger(data.seq)) return null;
  return { change: data.change, seq: data.seq as number };
}

export const frames = {
  community: (store: Store, data: unknown) => {
    const frame = frameData(data);
    if (frame === null) return;
    if (frame.change === 'delete') removeMessage(store, { seq: frame.seq });
    listeners.get(store)?.(frame);
  },
  // after a reconnect or a resync: frames may have been lost
  hello: (store: Store) => listeners.get(store)?.({ change: 'hello', seq: 0 }),
  resync: (store: Store) => listeners.get(store)?.({ change: 'hello', seq: 0 }),
};
