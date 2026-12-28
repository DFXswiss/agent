// The writes of one subscription and what became of them, above the rows of the lists: a search, a filter or another
// page takes a card out of the document and brings a new one, while a write of the first one still runs. They are kept
// per subscription and owner (the person or an organization), as long as the browser is unlocked with the same keys.
//
// - `inTurn`: the saves of name and note, use and mailbox run one after the other, in the order they were sent, so an
//   older one - its read, its write and its second try - never writes over a later one. A write that is not done in
//   time is given up (`WRITE_MS`), so none holds the later ones back for ever, and none starts under other keys.
// - `atOnce`: a logout or a removal takes no turn and has the same time.
// - `outcome`: what failed since the last write was started. Whichever card is there shows it.
// - `labels`: what was written since the record shown was read.
//
// No subscription is kept (CONTRIBUTING.md "The frontend shows what the database holds"): a read is known by an opaque
// mark (`Read`), which goes with the list that holds the read. A subscription is forgotten once no card shows it, no
// write of it runs or waits and no failure is left to say; all of it once the keys change, also with no card there: the
// write that runs is aborted then and every one is over at once, so nothing of what they were to store stays either.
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
}

const NOTHING: Outcome = { failures: [] };

/** The mark of one read of a subscription: the labels written since, with which the form opens until the next read
 *  arrives. It names nothing of what was read. */
interface Read {
  labels: Partial<Labels>;
}

/** What is kept while the browser is unlocked with the same keys. */
class Unlocked {
  private readonly writes = new Map<string, Writes>();
  /** By the object a list holds, which is not held here: the mark goes with it. */
  private readonly reads = new WeakMap<Subscription, Read>();
  private readonly over = new AbortController();
  /** Aborted once the keys changed (`end`). */
  readonly ended = this.over.signal;

  constructor(private readonly same: () => boolean) {}

  /** Whether the browser is still unlocked with these keys. */
  open(): boolean {
    return !this.ended.aborted && this.same();
  }

  of(name: string): Writes {
    const found = this.writes.get(name) ?? new Writes(this, name);
    this.writes.set(name, found);
    return found;
  }

  read(item: Subscription): Read {
    const found = this.reads.get(item) ?? { labels: {} };
    this.reads.set(item, found);
    return found;
  }

  /** Keeps the writes `name`, or forgets them (`needed` false). */
  hold(name: string, writes: Writes, needed: boolean): void {
    const kept = this.writes.get(name);
    if (needed && kept === undefined && !this.ended.aborted) this.writes.set(name, writes);
    if (!needed && kept === writes) this.writes.delete(name);
  }

  end(): void {
    this.over.abort();
    for (const writes of this.writes.values()) writes.forget();
    this.writes.clear();
  }
}

export class Writes {
  private last: Promise<unknown> = Promise.resolve();
  private current: Outcome = NOTHING;
  private shown: Read | null = null;
  /** The writes that run or wait. */
  private pending = 0;
  private readonly listeners = new Set<() => void>();
  private readonly readers = new Set<() => void>();

  constructor(
    private readonly unlocked: Unlocked,
    private readonly name: string,
  ) {}

  /** Kept while a card shows them, a write runs or waits, or a failure is left to say. The labels written stay with the
   *  read they were written over alone, once there is neither a card nor a write: they go with the list that holds it. */
  private keep(): void {
    if (this.listeners.size === 0 && this.pending === 0) this.shown = null;
    const needed = this.listeners.size > 0 || this.pending > 0 || this.current.failures.length > 0;
    this.unlocked.hold(this.name, this, needed);
  }

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    this.keep();
    return () => {
      this.listeners.delete(listener);
      this.keep();
    };
  };

  readonly outcome = (): Outcome => this.current;

  private set(failures: Outcome['failures']): void {
    if (!this.unlocked.open()) return;
    this.current = { failures };
    this.keep();
    for (const listener of this.listeners) listener();
  }

  forget(): void {
    this.current = NOTHING;
    this.shown = null;
  }

  /** Counts `work` as a write that runs until it is done. */
  private track<T>(work: Promise<T>): Promise<T> {
    this.pending += 1;
    this.keep();
    const done = () => {
      this.pending -= 1;
      this.keep();
    };
    work.then(done, done);
    return work;
  }

  /** Runs `write` once the ones before are over, with the `context` its requests go through. */
  inTurn<T>(context: RequestsContext, write: (context: RequestsContext) => Promise<T>): Promise<T> {
    const turn = this.last.then(() => this.bounded(context, write));
    const over = () => undefined;
    this.last = turn.then(over, over);
    return this.track(turn);
  }

  /** Runs `write` now, beside the ones that take their turn. */
  atOnce<T>(context: RequestsContext, write: (context: RequestsContext) => Promise<T>): Promise<T> {
    return this.track(this.bounded(context, write));
  }

  /** `write` for at most `WRITE_MS`: then its request is aborted, no further one is sent, and it failed as
   *  `unavailable`. The hub may have stored the aborted one all the same: the list is read again, and a later write
   *  reads the record anew as every one does. Once the keys changed it is given up at once, and no request is sent. */
  private async bounded<T>(context: RequestsContext, write: (context: RequestsContext) => Promise<T>): Promise<T> {
    const abort = new AbortController();
    const sends = () => !abort.signal.aborted && this.unlocked.open();
    if (!sends()) throw unavailable();
    const client = {
      request: async (method: string, target: string, options?: RequestOptions) => {
        if (!sends()) throw unavailable();
        return context.client.request(method, target, { ...options, signal: abort.signal });
      },
    };
    let giveUp = () => abort.abort();
    const late = new Promise<never>((_, reject) => {
      giveUp = () => {
        reject(unavailable());
        abort.abort();
      };
    });
    const timer = setTimeout(() => {
      giveUp();
      for (const read of this.readers) read();
    }, WRITE_MS);
    this.unlocked.ended.addEventListener('abort', giveUp);
    try {
      return await Promise.race([write({ store: context.store, now: () => context.now(), client }), late]);
    } finally {
      clearTimeout(timer);
      this.unlocked.ended.removeEventListener('abort', giveUp);
    }
  }

  /** A write is started: the failures of the ones before are over. One that waits for its turn leaves theirs. */
  start(): void {
    this.set([]);
  }

  failed(what: Failure['what'], error: unknown): void {
    this.set([...this.current.failures, { code: failureCode(error), what }]);
  }

  /** What counted as failed was done all the same, as the record read again shows. */
  done(what: Failure['what']): void {
    this.set(this.current.failures.filter((failure) => failure.what !== what));
  }

  /** A card shows the record as `item` read it: what was written over an earlier read is over. */
  show(item: Subscription): void {
    const read = this.unlocked.read(item);
    if (this.shown !== null && this.shown !== read) this.shown.labels = {};
    this.shown = read;
  }

  wrote(labels: Partial<Labels>): void {
    if (this.shown !== null) this.shown.labels = { ...this.shown.labels, ...labels };
  }

  /** What was written since `item` was read. */
  labels(item: Subscription): Partial<Labels> {
    return this.unlocked.read(item).labels;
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

/** By the store of the app: nothing of a person is kept for the next one. */
const kept = new WeakMap<Store, { readonly keys: object; readonly unlocked: Unlocked }>();

function unlockedOf(store: Store): Unlocked {
  const keysNow = (): object => store.getState().me.identity ?? store;
  const keys = keysNow();
  const found = kept.get(store);
  if (found?.keys === keys) return found.unlocked;
  const unlocked = new Unlocked(() => keysNow() === keys);
  const entry = { keys, unlocked };
  kept.set(store, entry);
  const stop = store.subscribe(() => {
    if (unlocked.open()) return;
    stop();
    unlocked.end();
    if (kept.get(store) === entry) kept.delete(store);
  });
  return unlocked;
}

/** The writes of the subscription `id` of the organization `org`, or of the person without one; `read` reads the list
 *  it stands in again. */
export function useWrites(
  id: string,
  org: string | undefined,
  read: () => void,
): Outcome & { readonly writes: Writes; readonly changed: () => void } {
  const { app } = useAppEnv();
  // other keys are other writes
  useStore((state) => state.me.identity, app.store);
  const writes = unlockedOf(app.store).of(`${org ?? ''}/${id}`);
  const outcome = useSyncExternalStore(writes.subscribe, writes.outcome);
  useEffect(() => writes.join(read), [writes, read]);
  const changed = useCallback(() => writes.changed(read), [writes, read]);
  return { ...outcome, writes, changed };
}
