// Slice `credentials` (06-web.md sections 8.2 and 11 job 5): the user's credential records as `core/credentials`
// last opened them (`unknown` until loaded) – kind, version, epoch, update time and the non-secret summary only (never
// a token, key or password) – and the toasts of the credential re-wrap job (a rotation runs silently; one blocked by
// records the browser cannot open leaves a notice until it is dismissed; at most `MAX_NOTICES`, oldest dropped).
import type { CredentialKind, Summary } from '../../credentials/records';
import type { RotationResult } from '../../credentials/rotation';
import type { Slice, Store } from '../store';

export interface CredentialEntry {
  readonly kind: CredentialKind;
  readonly version: number;
  readonly epoch: number;
  readonly updatedAt: string;
  readonly status: 'verified' | 'unverifiable';
  readonly summary: Summary | null;
  /** The code of an unverifiable record. */
  readonly code: string | null;
}

export interface CredentialRotationNotice {
  readonly id: number;
  /** A rotation blocked by unreadable records (the user deletes or replaces them). */
  readonly result: Extract<RotationResult, { status: 'blocked' }>;
  readonly at: number;
}

export interface CredentialsState {
  readonly entries: readonly CredentialEntry[] | null;
  readonly notices: readonly CredentialRotationNotice[];
  readonly next: number;
  /** The number of the read begun last, and of the one that found `entries` (0 before the first). */
  readonly begun: number;
  readonly shown: number;
}

/** A read of the records, taken as it begins (`beginCredentials`): its number, the sign-in and the person it reads for. */
export interface CredentialsRead {
  readonly number: number;
  readonly generation: number;
  readonly userId: string | null;
}

declare module '../store' {
  interface StoreState {
    credentials: CredentialsState;
  }
}

export const MAX_NOTICES = 3;

export const slice: Slice<'credentials'> = {
  name: 'credentials',
  initial: () => ({ entries: null, notices: [], next: 1, begun: 0, shown: 0 }),
};

/** Begins a read of the records; `setCredentials` takes what it found. */
export function beginCredentials(store: Store): CredentialsRead {
  const number = store.getState().credentials.begun + 1;
  store.update('credentials', (state) => ({ ...state, begun: number }));
  return { number, generation: store.generation, userId: store.getState().me.userId };
}

/** Stores the records `read` found, unless a read begun after it stored its own already (one that failed stores none
 *  and holds back none) or somebody else is signed in now. Returns the records that hold for this read: the stored
 *  ones, also when a later read found them. */
export function setCredentials(
  store: Store,
  read: CredentialsRead,
  entries: readonly CredentialEntry[],
): readonly CredentialEntry[] {
  const { credentials, me } = store.getState();
  if (store.generation !== read.generation || me.userId !== read.userId) return entries;
  if (credentials.entries !== null && read.number < credentials.shown) return credentials.entries;
  store.update('credentials', (state) => ({ ...state, entries, shown: read.number }));
  return entries;
}

export function noteCredentialRotation(store: Store, notice: Omit<CredentialRotationNotice, 'id'>): void {
  store.update('credentials', (state) => ({
    ...state,
    notices: [...state.notices, { ...notice, id: state.next }].slice(-MAX_NOTICES),
    next: state.next + 1,
  }));
}

export function dismissCredentialRotation(store: Store, id: number): void {
  store.update('credentials', (state) =>
    state.notices.some((notice) => notice.id === id)
      ? { ...state, notices: state.notices.filter((notice) => notice.id !== id) }
      : state,
  );
}
