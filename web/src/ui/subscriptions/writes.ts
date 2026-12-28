// The writes of one subscription and what became of them, above the rows of the lists: a search, a filter or another
// page takes a card out of the document and brings a new one, while a write of the first one still runs. They are kept
// per subscription and owner (the person or an organization), as long as the browser is unlocked with the same keys.
//
// - `saveLabels`, `saveMailbox`, `chooseUse`: the saves of name and note, mailbox and use run one after the other, in the order they were sent, so an
//   older one - its read, its write and its second try - never writes over a later one. A write that is not done in
//   time is given up (`WRITE_MS`), so none holds the later ones back for ever, and none starts under other keys.
// - `atOnce`: a logout or a removal takes no turn and has the same time.
// - What is given to either is requests alone. Everything a write changes in the browser - labels, forms, messages -
//   its caller does with the one result it gets, so a write that was given up changes nothing, however late it ends.
// - `useListReload`: the lists that are shown are read again after every write that was done, and after every one that
//   ended without an answer (`unanswered`), as the hub may have done it - also when no card of the subscription is there.
// - `outcome`: what failed since the last write was started. Whichever card is there shows it.
//
// A record on the screen may be older than the last write: the list read after it hangs or fails. So one rule stands
// before every comparison with a record (`proves`): it says something about a write only when it opened and its read was
// started after that write had ended (`core/subscriptions/order.ts`). Until then the last write says what the hub holds
// (`Known`): what it stored, or that nobody knows, because it got no answer.
//
// - `startLabels`, `changes`: what the form "Name and note" opens with, and what a save has to write.
// - `useNow`, `chooseUse`: the same for the form "Use"; `useSaves`, `sinceRound`: what an open one has to name in doubt.
// - `holdsNothing`, `settled`: whether a login that keeps neither name nor note nor mailbox loses nothing.
// - `rest`: what of a failure is still to say.
//
// The second rule: a write that waits is settled when it is sent. What it is to write is decided then, once; at its turn
// it leaves nothing out, reads no record of a card - the card may be gone, or an older one than another card's - and
// writes onto the record it reads from the hub itself. What it leaves is joined to what the writes before it left by
// then, never to what was known when it was sent.
//
// No subscription is kept (CONTRIBUTING.md "The frontend shows what the database holds"): what a write left goes with the
// first record that proves more, and at the latest with the last list and card of its owner. A subscription is forgotten
// once no card shows it, no write of it runs or waits and nothing is left to say; all of it once the keys change, also
// with no card there: the write that runs is aborted then and every one is over at once, so nothing of what they were to
// store stays either.
import { useEffect, useSyncExternalStore } from 'react';
import { type Labels, type Subscription, type SubscriptionUse, UseChanged } from '../../core/credentials/subscriptions';
import { HubError, type RequestOptions } from '../../core/net/signedFetch';
import { HEARTBEAT_TIMEOUT_MS } from '../../core/net/sse';
import type { RequestsContext } from '../../core/requests/client';
import type { Store } from '../../core/store/store';
import { nextInOrder } from '../../core/subscriptions/order';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';
import { failureCode } from './refusal';

/** How long a write may take from its first request on: as long as the client waits for a sign of the hub before it
 *  counts the connection as gone. */
export const WRITE_MS = HEARTBEAT_TIMEOUT_MS;

const unavailable = () => new HubError('unavailable', 0);

/** Whether a write that failed with `code` got no answer the browser can trust: none at all, or one that does not verify
 *  as the hub's. The hub may have done what it asked. */
export const unanswered = (code: string): boolean =>
  code === 'unavailable' || code === 'signature_invalid' || code === 'time_skew';

/** A write of the form "Mailbox": the mailbox is stored, or removed. */
export type MailboxWrite = 'mailbox' | 'mailbox-remove';

/** A write that failed: `what` was to be done, of a save the labels that are not stored; one of the mailbox or the use
 *  only when its form was closed before (`SubscriptionMailbox`, `UseEditor`). */
export interface Failure {
  readonly code: string;
  readonly what: 'logout' | 'remove' | 'use' | MailboxWrite | Partial<Labels>;
  /** When it ended (`nextInOrder`). */
  readonly at: number;
}

interface Outcome {
  readonly failures: readonly Failure[];
}

const NOTHING: Outcome = { failures: [] };

const FIELDS = ['name', 'note'] as const;

/** The choices of the form "Use" whose write has no answer, or none yet: nobody knows whether the hub holds the one
 *  before or after. */
export interface Doubt {
  readonly pool: boolean;
  readonly orgs: readonly string[];
}

export const NO_DOUBT: Doubt = { pool: false, orgs: [] };

/** The choices that stand in one of `all`. */
export const joined = (...all: readonly Doubt[]): Doubt => ({
  pool: all.some(({ pool }) => pool),
  orgs: [...new Set(all.flatMap(({ orgs }) => orgs))],
});

/** What the form "Use" starts from. */
export interface UseStart {
  readonly use: SubscriptionUse;
  /** What the saves that had ended by then left in doubt; the later ones are told by `sinceRound`. */
  readonly doubt: Doubt;
  /** How many own saves of the use may have changed it by then. */
  readonly round: number;
  /** Whether a save that ended may have changed the use since the record on the screen was read, asked now: what that
   *  record says of it may be over. */
  readonly outdated: () => boolean;
}

/** The own saves of the use, by the choices each may change; another object after every change (`useSaves`). */
export interface UseSaves {
  /** The ones that run or wait. One that ends with nothing sent leaves no trace. */
  readonly running: readonly Doubt[];
  /** The ones that ended `at` and may have changed it, answered or not, in their order. */
  readonly moved: readonly { readonly save: Doubt; readonly at: number }[];
}

/** The choices an own save may have changed since a form started at `round`, or may still change; without `own`, the
 *  save the form itself sent. */
export const sinceRound = ({ running, moved }: UseSaves, round: number, own: Doubt | null = null): Doubt =>
  joined(...[...running, ...moved.slice(round).map(({ save }) => save)].filter((save) => save !== own));

/** Whether the record of `item` was read and opened: any other one says nothing of what it holds. */
export const isOpened = (item: Subscription): boolean =>
  item.status !== 'unverifiable' && (item.status !== 'unchecked' || item.needCode !== undefined);

/** Whether `item` says what the hub holds after a write that ended `at` (module comment). */
const proves = (item: Subscription, at: number): boolean => isOpened(item) && (item.readAt ?? 0) > at;

/** The own saves of a value as they stood when a form opened with it: when the last one had ended, and whether nobody
 *  knew what became of it. */
interface Mark {
  readonly ended: number;
  readonly unclear: boolean;
}

/** What the form "Name and note" opened with. It stays with the form, whatever record comes below it. */
export interface LabelStart {
  readonly values: Labels;
  readonly marks: Readonly<Record<keyof Labels, Mark>>;
}

/** What is known of one value of the subscription - its name, its note, its use or whether it has an own mailbox - beside
 *  the record a card shows. */
class Known<T> {
  /** What the last answered write stored and when it ended, until a record proves more. */
  private stored: { readonly value: T; readonly at: number } | null = null;
  /** When the last write ended that may have changed it, answered or not (0: none). The number alone is kept once a record
   *  proved more, as another card may still show an older one. */
  private ended = 0;
  private proven = true;
  /** The saves of it that run or wait. */
  pending = 0;

  /** A write stored `value` just now, or found it `at` its end. */
  store(value: T, at = nextInOrder()): void {
    this.stored = { value, at };
    this.doubt(at);
  }

  /** A write that ended `at` got no answer: nobody knows whether it changed it. */
  doubt(at: number): void {
    this.ended = at;
    this.proven = false;
  }

  /** A card shows `item`. */
  show(item: Subscription): void {
    if (this.stored !== null && proves(item, this.stored.at)) this.stored = null;
    if (proves(item, this.ended)) this.proven = true;
  }

  /** The last value the hub is known to have held: what was stored, or what a later record `item` says, `read`. */
  now(item: Subscription, read: T): T {
    return this.stored === null || proves(item, this.stored.at) ? read : this.stored.value;
  }

  /** Whether the last write of it got no answer and `item` does not say either what became of it. */
  private unclear(item: Subscription): boolean {
    return this.ended !== 0 && this.stored?.at !== this.ended && !proves(item, this.ended);
  }

  /** Whether a write that may have changed it ended, answered or not, after a read that was started `at`. */
  outdated(at: number): boolean {
    return this.ended > at;
  }

  /** What the last answered write stored and when, while it is known and later than a read that was started `at`. */
  after(at: number): { readonly value: T; readonly at: number } | null {
    return this.stored !== null && this.stored.at > at ? this.stored : null;
  }

  /** Whether the hub surely holds `now`, and nothing sent is still to change it. */
  sure(item: Subscription): boolean {
    if (this.pending > 0 || this.unclear(item)) return false;
    return this.stored !== null || isOpened(item);
  }

  /** What a form that opens with `now` has to remember of the own saves. */
  mark(item: Subscription): Mark {
    return { ended: this.ended, unclear: this.unclear(item) };
  }

  /** Whether an own save may have changed it since a form opened with `mark`: one that runs or waits, whenever it was
   *  sent, one that ended since, or one in doubt when the form opened. One that was refused changed nothing. */
  movedSince({ ended, unclear }: Mark): boolean {
    return this.pending > 0 || unclear || this.ended > ended;
  }

  /** Whether a write left something no record has proved yet. */
  open(): boolean {
    return !this.proven;
  }

  clear(): void {
    this.stored = null;
    this.ended = 0;
    this.proven = true;
  }
}

/** Whether `value` is another text than `held`, also one with spaces around it; a change that is stored as `held` is none
 *  (it is stored trimmed). */
const edited = (value: string, held: string): boolean => value !== held && value.trim() !== held;

/** What of `failure` is still to say beside `item`: of a write without an answer not what the record holds all the same;
 *  null when nothing is left. */
export function rest(failure: Failure, item: Subscription): Failure | null {
  const { code, what, at } = failure;
  if (!unanswered(code) || !proves(item, at)) return failure;
  if (typeof what === 'string') return what === 'logout' && item.status === 'not_logged_in' ? null : failure;
  const open = FIELDS.filter((field) => what[field] !== undefined && what[field] !== (item[field] ?? ''));
  if (open.length === Object.keys(what).length) return failure;
  return open.length === 0 ? null : { ...failure, what: Object.fromEntries(open.map((field) => [field, what[field]])) };
}

/** The owner of the person's own subscriptions, beside the IDs of the organizations. */
export const OWN = '';

/** What is kept while the browser is unlocked with the same keys. */
class Unlocked {
  private readonly writes = new Map<string, Writes>();
  /** What reads each list that is shown again, with the owners whose subscriptions it holds. */
  private readonly lists = new Map<() => void, readonly string[]>();
  private readonly over = new AbortController();
  /** Aborted once the keys changed (`end`). */
  readonly ended = this.over.signal;

  constructor(private readonly same: () => boolean) {}

  /** Whether the browser is still unlocked with these keys. */
  open(): boolean {
    return !this.ended.aborted && this.same();
  }

  of(owner: string, id: string): Writes {
    const name = `${owner}/${id}`;
    const found = this.writes.get(name) ?? new Writes(this, name, owner);
    this.writes.set(name, found);
    return found;
  }

  /** Keeps the writes `name`, or forgets them (`needed` false). */
  hold(name: string, writes: Writes, needed: boolean): void {
    const kept = this.writes.get(name);
    if (needed && kept === undefined && !this.ended.aborted) this.writes.set(name, writes);
    if (!needed && kept === writes) this.writes.delete(name);
  }

  /** `read` reads a list of the subscriptions of `owners` again, until the returned function is called. */
  show(owners: readonly string[], read: () => void): () => void {
    this.lists.set(read, owners);
    return () => {
      this.lists.delete(read);
      for (const writes of [...this.writes.values()]) writes.keep();
    };
  }

  /** Whether a list shows the subscriptions of `owner` now. */
  shows(owner: string): boolean {
    return [...this.lists.values()].some((owners) => owners.includes(owner));
  }

  /** Reads every list again that shows the subscriptions of `owner` now. */
  reload(owner: string): void {
    if (!this.open()) return;
    for (const [read, owners] of [...this.lists]) if (owners.includes(owner)) read();
  }

  end(): void {
    this.over.abort();
    for (const writes of this.writes.values()) writes.forget();
    this.writes.clear();
    this.lists.clear();
  }
}

export class Writes {
  private last: Promise<unknown> = Promise.resolve();
  private current: Outcome = NOTHING;
  private readonly label = { name: new Known<string>(), note: new Known<string>() };
  private readonly mailbox = new Known<boolean>();
  private readonly use = new Known<SubscriptionUse>();
  private saves: UseSaves = { running: [], moved: [] };
  /** When each write that failed ended, by its error. */
  private readonly ends = new WeakMap<object, number>();
  /** The errors of the writes that failed with nothing sent that is still without an answer: the read before the write
   *  failed, so the hub surely changed nothing. */
  private readonly unsent = new WeakSet<object>();
  /** The writes that run or wait. */
  private pending = 0;
  private readonly listeners = new Set<() => void>();

  constructor(
    private readonly unlocked: Unlocked,
    private readonly name: string,
    private readonly owner: string,
  ) {}

  /** Kept while a card shows them, a write runs or waits, or a failure is left to say. What a write left stays as long as
   *  a card or a list may show a record read before it, also a list that hides the card now: a list shown later reads
   *  the record anew. */
  keep(): void {
    const used = this.listeners.size > 0 || this.pending > 0;
    if (!used && !this.unlocked.shows(this.owner)) this.drop();
    const left = this.known().some((known) => known.open());
    this.unlocked.hold(this.name, this, used || left || this.current.failures.length > 0);
  }

  private known(): readonly Known<unknown>[] {
    return [this.label.name, this.label.note, this.mailbox, this.use];
  }

  private drop(): void {
    for (const known of this.known()) known.clear();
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

  /** The own saves of the use now; `subscribe` tells an open form of every change. */
  readonly useSaves = (): UseSaves => this.saves;

  private setSaves(saves: UseSaves): void {
    this.saves = saves;
    for (const listener of this.listeners) listener();
  }

  private set(failures: Outcome['failures']): void {
    if (!this.unlocked.open()) return;
    this.current = { failures };
    this.keep();
    for (const listener of this.listeners) listener();
  }

  forget(): void {
    this.current = NOTHING;
    this.drop();
  }

  /** Counts `work` as a write that runs until it is done, and reads the lists again when the record may hold something
   *  else then. */
  private track<T>(work: Promise<T>): Promise<T> {
    this.pending += 1;
    this.keep();
    const over = (changed: boolean) => {
      this.pending -= 1;
      this.keep();
      if (changed) this.reload();
    };
    work.then(
      () => over(true),
      (error: unknown) => over(unanswered(failureCode(error))),
    );
    return work;
  }

  /** Runs `work` once the saves before are over. */
  private turn<T>(work: () => Promise<T>): Promise<T> {
    const turn = this.last.then(work);
    const over = () => undefined;
    this.last = turn.then(over, over);
    return this.track(turn);
  }

  /** Runs the requests of `write` now, beside the ones that take their turn. */
  atOnce<T>(context: RequestsContext, write: (context: RequestsContext) => Promise<T>): Promise<T> {
    return this.track(this.bounded(context, write));
  }

  /** `write` for at most `WRITE_MS`: then it is given up - its request is aborted, an answer that still arrives is not
   *  used, no further request is sent, and it failed as `unavailable`. A later write reads the record anew as every one
   *  does. Once the keys changed it is given up at once, and no request is sent. */
  private async bounded<T>(context: RequestsContext, write: (context: RequestsContext) => Promise<T>): Promise<T> {
    if (!this.unlocked.open()) throw unavailable();
    const abort = new AbortController();
    const { signal } = abort;
    const goOn = () => {
      if (signal.aborted || !this.unlocked.open()) throw unavailable();
    };
    // whether a request that changes something was sent and has no answer yet
    let asked = false;
    const client = {
      request: async (method: string, target: string, options?: RequestOptions) => {
        goOn();
        const before = asked;
        if (method !== 'GET') asked = true;
        try {
          const answer = await context.client.request(method, target, { ...options, signal });
          goOn();
          return answer;
        } catch (error) {
          // refused: this one changed nothing
          if (!unanswered(failureCode(error))) asked = before;
          throw error;
        }
      },
    };
    const givenUp = new Promise<never>((_, reject) => {
      signal.addEventListener('abort', () => reject(unavailable()));
    });
    const giveUp = () => abort.abort();
    const timer = setTimeout(giveUp, WRITE_MS);
    this.unlocked.ended.addEventListener('abort', giveUp);
    try {
      return await Promise.race([write({ store: context.store, now: () => context.now(), client }), givenUp]);
    } catch (error) {
      // before the lists are read again (`track`)
      if (error instanceof Error) {
        this.ends.set(error, nextInOrder());
        if (!asked) this.unsent.add(error);
      }
      throw error;
    } finally {
      clearTimeout(timer);
      this.unlocked.ended.removeEventListener('abort', giveUp);
    }
  }

  /** Reads the lists again that show the subscription's owner: the record holds something else than they say. */
  reload(): void {
    this.unlocked.reload(this.owner);
  }

  /** A write is started: the failures of the ones before are over. One that waits for its turn leaves theirs. */
  start(): void {
    this.set([]);
  }

  failed(what: Failure['what'], error: unknown): void {
    this.set([...this.current.failures, { code: failureCode(error), what, at: this.endOf(error) }]);
  }

  private endOf(error: unknown): number {
    return (error instanceof Error ? this.ends.get(error) : undefined) ?? nextInOrder();
  }

  /** A card shows the record as `item` read it: what it proves is over. */
  show(item: Subscription): void {
    for (const known of this.known()) known.show(item);
    const { failures } = this.current;
    const open = failures.map((failure) => rest(failure, item));
    if (open.some((failure, index) => failure !== failures[index]))
      this.set(open.filter((failure) => failure !== null));
  }

  /** The name and the note as they are known now. */
  private labels(item: Subscription): Labels {
    const { name, note } = this.label;
    return { name: name.now(item, item.name ?? ''), note: note.now(item, item.note ?? '') };
  }

  /** What the form "Name and note" opens with. */
  startLabels(item: Subscription): LabelStart {
    const { name, note } = this.label;
    return { values: this.labels(item), marks: { name: name.mark(item), note: note.mark(item) } };
  }

  /** Whether the subscription surely has neither a name nor a note nor an own mailbox. */
  holdsNothing(item: Subscription): boolean {
    const held = this.labels(item);
    const boxed = this.mailbox.now(item, item.mailbox !== null) || !this.mailbox.sure(item);
    return !boxed && FIELDS.every((field) => this.label[field].sure(item) && held[field] === '');
  }

  /** Whether no save of name, note or mailbox runs or waits, and none left something no record has proved yet: for a list
   *  that shows no record of its own to compare with. */
  settled(): boolean {
    return [this.label.name, this.label.note, this.mailbox].every((known) => known.pending === 0 && !known.open());
  }

  /** What of `typed`, the fields the person typed in, a save sent now has to write: a field that differs from what its
   *  form opened with, and one typed back to that only when an own save may have changed it since. Else the person left
   *  it as it was, and what somebody else stored meanwhile stays. No record is asked, however new. */
  changes({ values, marks }: LabelStart, typed: Partial<Labels>): Partial<Labels> {
    const open = FIELDS.filter((field) => {
      const value = typed[field];
      return value !== undefined && (edited(value, values[field]) || this.label[field].movedSince(marks[field]));
    });
    return Object.fromEntries(open.map((field) => [field, typed[field]!.trim()]));
  }

  /** Writes `labels` (`changes`) with `send`, all of them at its turn; says what failed itself. */
  saveLabels(
    context: RequestsContext,
    labels: Partial<Labels>,
    send: (context: RequestsContext) => Promise<void>,
  ): Promise<void> {
    const sent = FIELDS.filter((field) => labels[field] !== undefined);
    const parts = sent.map((field) => ({ known: this.label[field], value: labels[field]! }));
    return this.save(context, parts, send, (error) => this.failed(labels, error));
  }

  /** Sets the own mailbox with `send`, or removes it (`held` false). */
  saveMailbox(
    context: RequestsContext,
    held: boolean,
    send: (context: RequestsContext) => Promise<void>,
  ): Promise<void> {
    return this.save(context, [{ known: this.mailbox, value: held }], send);
  }

  /** Runs `send` at its turn, which stores `parts`, and keeps what is known of them then; `failed` says a failure. */
  private save<T>(
    context: RequestsContext,
    parts: readonly { readonly known: Known<T>; readonly value: T }[],
    send: (context: RequestsContext) => Promise<void>,
    failed: (error: unknown) => void = () => undefined,
  ): Promise<void> {
    for (const { known } of parts) known.pending += 1;
    return this.turn(async () => {
      try {
        await this.bounded(context, send);
        if (this.unlocked.open()) for (const { known, value } of parts) known.store(value);
      } catch (error) {
        if (this.unlocked.open() && unanswered(failureCode(error)))
          for (const { known } of parts) known.doubt(this.endOf(error));
        failed(error);
        throw error;
      } finally {
        for (const { known } of parts) known.pending -= 1;
      }
    });
  }

  /** What the form "Use" starts from, `read` being the use the record of its card was last read with, by a read that was
   *  started `at`. In doubt is what every save may have changed that ended after what the form shows: another card's
   *  record may be newer, which proves nothing of this one. */
  useNow(read: SubscriptionUse, at: number): UseStart {
    const stored = this.use.after(at);
    const later = this.saves.moved.filter((save) => save.at > (stored?.at ?? at));
    return {
      ...this.useStart(stored?.value ?? read),
      doubt: joined(...later.map(({ save }) => save)),
      outdated: () => this.use.outdated(at),
    };
  }

  /** What it starts from once a write found the hub to hold `use`. */
  useStart(use: SubscriptionUse): UseStart {
    return { use, doubt: NO_DOUBT, round: this.saves.moved.length, outdated: () => false };
  }

  /** Whether nobody knows if the hub stored the use of the write that failed with `error`. */
  leavesDoubt(error: unknown): boolean {
    return unanswered(failureCode(error)) && !(error instanceof Error && this.unsent.has(error));
  }

  /** Writes a use with `send`, which returns the one the record then holds; `sent` are the choices this write may change:
   *  what nobody knows of it when it gets no answer. The object is the save's own, never one another save was sent with:
   *  the save is known by it (`UseSaves`). */
  chooseUse(
    context: RequestsContext,
    sent: Doubt,
    send: (context: RequestsContext) => Promise<SubscriptionUse>,
  ): Promise<SubscriptionUse> {
    this.setSaves({ ...this.saves, running: [...this.saves.running, sent] });
    return this.turn(async () => {
      // when it ended, once it may have changed the use
      let moved: number | null = null;
      const store = (use: SubscriptionUse, at: number) => {
        if (this.unlocked.open()) this.use.store(use, at);
      };
      try {
        const use = await this.bounded(context, send);
        moved = nextInOrder();
        store(use, moved);
        return use;
      } catch (error) {
        if (error instanceof UseChanged) store(error.use, this.endOf(error));
        else if (this.unlocked.open() && this.leavesDoubt(error)) {
          moved = this.endOf(error);
          this.use.doubt(moved);
        }
        throw error;
      } finally {
        // in one step, so no open form sees the save gone before it sees what it left
        this.setSaves({
          running: this.saves.running.filter((save) => save !== sent),
          moved: moved === null ? this.saves.moved : [...this.saves.moved, { save: sent, at: moved }],
        });
      }
    });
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

function useUnlocked(): Unlocked {
  const { app } = useAppEnv();
  // other keys are other writes
  useStore((state) => state.me.identity, app.store);
  return unlockedOf(app.store);
}

/** While the list is shown, `read` reads it again after a write of a subscription of `owners` (`OWN` or the ID of an
 *  organization; a stable list) that was done or got no answer. */
export function useListReload(owners: readonly string[], read: () => void): void {
  const unlocked = useUnlocked();
  useEffect(() => unlocked.show(owners, read), [unlocked, owners, read]);
}

/** The writes of the subscription `id` of the organization `org`, or of the person without one. */
export function useWrites(id: string, org: string | undefined): Outcome & { readonly writes: Writes } {
  const writes = useUnlocked().of(org ?? OWN, id);
  const outcome = useSyncExternalStore(writes.subscribe, writes.outcome);
  return { ...outcome, writes };
}
