// The writes of one subscription and what became of them, above the rows of the lists: a search, a filter or another
// page takes a card out of the document and brings a new one, while a write of the first one still runs. They are kept
// per subscription and owner (the person or an organization), as long as the browser is unlocked with the same keys.
//
// - `inTurn`: the saves of name and note, use and mailbox run one after the other, in the order they were sent, so an
//   older one - its read, its write and its second try - never writes over a later one. A write that is not done in
//   time is given up (`WRITE_MS`), so none holds the later ones back for ever, and none starts under other keys.
// - `outcome`: what failed since the last write was started, and the labels written since the record shown was read.
//   Whichever card is there shows them.
import { useCallback, useEffect, useSyncExternalStore } from 'react';
import type { Subscription } from '../../core/credentials/subscriptions';
import { HubError, type RequestOptions } from '../../core/net/signedFetch';
import { HEARTBEAT_TIMEOUT_MS } from '../../core/net/sse';
import type { RequestsContext } from '../../core/requests/client';
import type { Store } from '../../core/store/store';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';
import { failureCode } from './refusal';

/** How long a write may take from its first request on: as long as the client waits for a sign of the hub before it
 *  counts the connection as gone. */
export const WRITE_MS = HEARTBEAT_TIMEOUT_MS;

const unavailable = () => new HubError('unavailable', 0);

/** What the form "Name and note" edits, '' for none. */
export interface Labels {
  readonly name: string;
  readonly note: string;
}

/** A write of the form "Mailbox": the mailbox is stored, or removed. */
export type MailboxWrite = 'mailbox' | 'mailbox-remove';

/** A write that failed: `what` was to be done, of a save the labels that are not stored; one of the mailbox or the use
 *  only when its form was closed before (`SubscriptionMailbox`, `UseEditor`). */
export interface Failure {
  readonly code: string;
  readonly what: 'logout' | 'remove' | 'use' | MailboxWrite | Partial<Labels>;
}

interface Outcome {
  readonly failures: readonly Failure[];
  /** What was written since the record `over` was read: the form opens with it until the next one arrives. */
  readonly written: { readonly over: Subscription | null; readonly labels: Partial<Labels> } | null;
}

export class Writes {
  private last: Promise<unknown> = Promise.resolve();
  private current: Outcome = { failures: [], written: null };
  private item: Subscription | null = null;
  private readonly listeners = new Set<() => void>();
  private readonly readers = new Set<() => void>();

  /** `unlocked`: whether the browser is still unlocked with the keys these writes were sent under. */
  constructor(private readonly unlocked: () => boolean) {}

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  readonly outcome = (): Outcome => this.current;

  private set(change: Partial<Outcome>): void {
    this.current = { ...this.current, ...change };
    for (const listener of this.listeners) listener();
  }

  /** Runs `write` once the ones before are over, with the `context` its requests go through. */
  inTurn<T>(context: RequestsContext, write: (context: RequestsContext) => Promise<T>): Promise<T> {
    const turn = this.last.then(() => this.bounded(context, write));
    this.last = turn.catch(() => undefined);
    return turn;
  }

  /** `write` for at most `WRITE_MS`: then its request is aborted, no further one is sent, and it failed as
   *  `unavailable`. The hub may have stored the aborted one all the same: the list is read again, and a later write
   *  reads the record anew as every one does. No request is sent once the keys changed. */
  private async bounded<T>(context: RequestsContext, write: (context: RequestsContext) => Promise<T>): Promise<T> {
    const abort = new AbortController();
    const sends = () => !abort.signal.aborted && this.unlocked();
    if (!sends()) throw unavailable();
    const client = {
      request: async (method: string, target: string, options?: RequestOptions) => {
        if (!sends()) throw unavailable();
        return context.client.request(method, target, { ...options, signal: abort.signal });
      },
    };
    let timer: ReturnType<typeof setTimeout> | undefined;
    const late = new Promise<never>((_, reject) => {
      timer = setTimeout(() => {
        reject(unavailable());
        abort.abort();
        for (const read of this.readers) read();
      }, WRITE_MS);
    });
    try {
      return await Promise.race([write({ store: context.store, now: () => context.now(), client }), late]);
    } finally {
      clearTimeout(timer);
    }
  }

  /** A write is started: the failures of the ones before are over. One that waits for its turn leaves theirs. */
  start(): void {
    this.set({ failures: [] });
  }

  failed(what: Failure['what'], error: unknown): void {
    this.set({ failures: [...this.current.failures, { code: failureCode(error), what }] });
  }

  /** The record a card shows now. */
  show(item: Subscription): void {
    this.item = item;
  }

  wrote(labels: Partial<Labels>): void {
    const { written } = this.current;
    const over = this.item;
    this.set({ written: { over, labels: { ...(written?.over === over && written.labels), ...labels } } });
  }

  /** `read` reads the list of a card that is there again, until the returned function is called. */
  join(read: () => void): () => void {
    this.readers.add(read);
    return () => this.readers.delete(read);
  }

  /** The record holds something else now: the list of the card that wrote it is read again (`read`), and the one of the
   *  card that is there now. */
  changed(read: () => void): void {
    for (const each of new Set([read, ...this.readers])) each();
  }
}

/** By the store of the app and the keys it is unlocked with: nothing of a person is kept for the next one. */
const kept = new WeakMap<object, WeakMap<object, Map<string, Writes>>>();

function writesOf(store: Store, keys: object, name: string): Writes {
  const unlocked = kept.get(store) ?? new WeakMap<object, Map<string, Writes>>();
  kept.set(store, unlocked);
  const found = unlocked.get(keys) ?? new Map<string, Writes>();
  unlocked.set(keys, found);
  const writes = found.get(name) ?? new Writes(() => (store.getState().me.identity ?? store) === keys);
  found.set(name, writes);
  return writes;
}

/** The writes of the subscription `id` of the organization `org`, or of the person without one; `read` reads the list
 *  it stands in again. */
export function useWrites(
  id: string,
  org: string | undefined,
  read: () => void,
): Outcome & { readonly writes: Writes; readonly changed: () => void } {
  const { app } = useAppEnv();
  const identity = useStore((state) => state.me.identity, app.store);
  const writes = writesOf(app.store, identity ?? app.store, `${org ?? ''}/${id}`);
  const outcome = useSyncExternalStore(writes.subscribe, writes.outcome);
  useEffect(() => writes.join(read), [writes, read]);
  const changed = useCallback(() => writes.changed(read), [writes, read]);
  return { ...outcome, writes, changed };
}
