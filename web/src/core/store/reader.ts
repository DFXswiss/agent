// The reader of 04-crypto.md section 5.12 for events arriving from the live channel or from pulls: every event enters
// the store at once as `pending` and is then checked against the org's verified log (header, author signature, the
// author's right at `lh`, decertified platform devices excluded, persons of DFX support from the support authors of the
// verified platform log, ADR-096) and opened with the scope key of its epoch.
// An event with `lh` beyond the verified head first triggers the log job (L10); if the refreshed log still does not
// reach `lh`, the org is blocked (`log_fork`). The same job runs first when the org has platform devices but the
// platform log is not verified yet (a member who just accepted holds the org's log before its first log job ran):
// without it the reader cannot tell whether the author is an excluded platform device, and refusing then (`log_rights`)
// would hide a genuine event for good (KOR-05: the names of a notification stayed "…"). Failures make the entry
// `unverifiable` with the code – never dropped, never shown as content. A missing epoch key makes it `locked`;
// `retry(org)` re-reads pending and locked entries after the jobs brought a new log, a new platform log or new keys.
// Writes are batched (HOT-05): settled entries are written to the store at most once per frame (`FRAME_MS`), so a burst
// of thousands of events costs a few store updates (and timeline builds) instead of one per event. `ingest` and
// `retry` write their last batch before they return; the live channel passes `defer` and leaves it to the frame timer.
// The reader hands the main thread back once a frame while it reads many events in a row (KOR-35), and a direct read
// (`ingest` without `defer`, `retry`) still writes once, when it ends.
// The live channel also passes `skipUnshown` (ADR-086 section 1): an event of a bulk kind whose (unchecked) header
// names a task and session no mounted view shows (`focus.ts`) is neither decrypted nor stored – the channel's cursor
// moves on – and the registry notes it, so that the view that opens the task later reads its newest page.
import { b64uDecode } from '../encoding/b64u';
import { fromUtf8 } from '../encoding/bytes';
import { CryptoError } from '../crypto/errors';
import { openEvent } from '../crypto/event';
import { refusalCode } from '../log/entries';
import { checkEvent } from '../log/events';
import { excludedFor, type PlatformState } from '../log/platform';
import { epochKey, type OrgState } from '../log/state';
import { checkLh } from '../jobs/log-verify';
import { authorsOf } from '../support/names';
import type { JobRunner } from '../jobs';
import type { StoredEvent, Timers } from '../net/sse';
import { noteSkipped, skips } from './focus';
import { type EventEntry, findEvents, putEvents } from './slices/events';
import { orgEntry } from './slices/orgs';
import { memoize } from './selectors';
import type { Store } from './store';

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

/** The raw (unchecked) header of an event, `{}` if it has none. */
const rawHeader = (event: unknown): Record<string, unknown> =>
  isRecord(event) && isRecord(event.header) ? event.header : {};

/** `header.org`, `header.scope_id`, `header.id` and `header.lh` of a raw event, as far as they are well-formed. */
function headerOf(event: unknown): { org: unknown; scopeId: unknown; id: unknown; lh: number | null } {
  const header = rawHeader(event);
  return {
    org: header.org,
    scopeId: header.scope_id,
    id: header.id,
    lh: Number.isSafeInteger(header.lh) ? (header.lh as number) : null,
  };
}

/** The key of "no verified platform log" in `excludedByPlatform`. */
const NO_PLATFORM = {};
/** Per platform state (or `NO_PLATFORM`) the excluded devices per org state. */
const excludedByPlatform = memoize((platform: object) =>
  memoize((state: OrgState): readonly string[] =>
    Object.freeze(excludedFor(platform === NO_PLATFORM ? null : (platform as PlatformState), state)),
  ),
);

/**
 * The excluded platform devices of an org (`excludedFor`), once per platform state and org state - both are immutable
 * snapshots - instead of once per event: each answer walks every principal of the org, and a tab that pulls ten pages
 * of events read them ten thousand times (KOR-35, the tab "Consumption" of the volume task). A refusal is not kept.
 */
export function excludedOnce(platform: PlatformState | null, state: OrgState): readonly string[] {
  return excludedByPlatform(platform ?? NO_PLATFORM)(state);
}

/** Whether an org has a platform device, once per org state (see `excludedOnce`). */
export const withPlatformDevice: (state: OrgState) => boolean = memoize((state: OrgState) =>
  [...state.principals.values()].some((principal) => principal.platformSeq !== null),
);

const unverifiable = (entry: EventEntry, code: string): EventEntry => ({
  ...entry,
  status: 'unverifiable',
  code,
  header: null,
  body: null,
});

/** Minimum time between two batched writes (one frame at 60 Hz). */
export const FRAME_MS = 16;

export interface ReaderClock extends Timers {
  now(): number;
}

const SYSTEM_CLOCK: ReaderClock = {
  now: () => Date.now(),
  setTimeout: (callback, ms) => globalThis.setTimeout(callback, ms),
  clearTimeout: (handle) => globalThis.clearTimeout(handle as ReturnType<typeof globalThis.setTimeout>),
};

/** A buffered write: `fresh` entries are new (`pending`), the others replace an entry only while it is stored. */
interface Buffered {
  readonly entry: EventEntry;
  readonly fresh: boolean;
}

export interface IngestOptions {
  /** Leave the last batch to the frame timer (the live channel: many small deliveries in a row). */
  readonly defer?: boolean;
  /** Skip bulk events no mounted view shows (the live channel, module comment). */
  readonly skipUnshown?: boolean;
  /** Gets every event of a direct read (without `defer`) as it is settled: the bounded store may evict an old event
   *  before the caller could take it from there. */
  readonly each?: (entry: EventEntry) => void;
}

export class EventReader {
  readonly #store: Store;
  readonly #runner: Pick<JobRunner, 'trigger'>;
  /** Per scope: event ID → the `scope_seq` it was first read at (E9 on the reader side: one ID, one position). */
  readonly #ids = new Map<string, Map<string, number>>();
  /** Orgs whose log job succeeded without a platform log to verify (the hub has none). */
  readonly #platformMissing = new Set<string>();
  readonly #clock: ReaderClock;
  /** Per scope: buffered writes by `scope_seq`, written by `flush`. */
  #buffer = new Map<string, Map<number, Buffered>>();
  /** The store generation the buffer was started in (a sign-out drops it). */
  #bufferGeneration = 0;
  #timer: unknown = null;
  #lastFlush = Number.NEGATIVE_INFINITY;
  /** Reads begun so far; `#readNumber` holds the number of the read that gave each settled entry (`#held`). */
  #reads = 0;
  readonly #readNumber = new WeakMap<EventEntry, number>();

  constructor(store: Store, runner: Pick<JobRunner, 'trigger'>, clock: ReaderClock = SYSTEM_CLOCK) {
    this.#store = store;
    this.#runner = runner;
    this.#clock = clock;
  }

  /**
   * Stores new events of a scope of `org` as `pending` and reads them in order. An event the store already holds
   * settled - verified or unverifiable - at the same `scope_seq` with the same ID is not stored as `pending` again: a
   * scope position is the hub's for good, and a second pull that brings it again (another page that reads the same
   * kinds) would otherwise take it from every view while it is checked again - a list that shows it is emptied and
   * mounted anew, and the keyboard focus inside it is lost (WM-06, the whiteboard of a task). Pending and locked
   * entries are read again as before.
   */
  async ingest(
    org: string,
    scopeId: string,
    items: readonly StoredEvent[],
    options: IngestOptions = {},
  ): Promise<void> {
    const held = this.#store.getState().events[scopeId]?.entries;
    const settled = (item: StoredEvent): boolean => {
      const known = held?.get(item.scope_seq);
      return (
        known !== undefined &&
        (known.status === 'verified' || known.status === 'unverifiable') &&
        rawHeader(known.event).id === rawHeader(item.event).id
      );
    };
    const unsettled = held === undefined ? items : items.filter((item) => !settled(item));
    if (options.each !== undefined && held !== undefined)
      for (const item of items) if (settled(item)) options.each(held.get(item.scope_seq)!);
    const shown =
      options.skipUnshown === true
        ? unsettled.filter((item) => {
            const header = rawHeader(item.event);
            if (!skips(this.#store, header.kind, header.task, header.session)) return true;
            noteSkipped(this.#store, header.task, header.session);
            return false;
          })
        : unsettled;
    const arrivedAt = this.#clock.now();
    const entries: EventEntry[] = shown.map((item) => ({
      org,
      scopeId,
      scopeSeq: item.scope_seq,
      receivedAt: item.received_at,
      arrivedAt,
      event: item.event,
      status: 'pending',
      code: null,
      header: null,
      body: null,
    }));
    if (options.defer === true) {
      this.#queue(entries, true);
      await this.#settleAll(entries, (next) => {
        if (this.#latest(next)) this.#queue([next], false);
      });
      return;
    }
    this.flush();
    putEvents(this.#store, scopeId, entries);
    await this.#held(entries, options.each);
  }

  /**
   * Reads `entries` as a direct read (an `ingest` without `defer`, a `retry`) and writes them when it ends: they wait
   * in a buffer of the read's own, so the slices of `#settleAll` do not turn the one write of a pulled page into one
   * per frame (each write runs every view's selectors again). The live channel's entries keep their frame timer
   * meanwhile (HOT-05). A result is written only while it is the latest (`#latest`), an entry evicted meanwhile stays
   * evicted (`flush`), and a sign-out during the read drops what it read.
   */
  async #held(entries: readonly EventEntry[], each?: (entry: EventEntry) => void): Promise<void> {
    const generation = this.#store.generation;
    const read: EventEntry[] = [];
    await this.#settleAll(entries, (next) => {
      read.push(next);
      each?.(next);
    });
    if (this.#store.generation === generation) {
      const current = read.filter((next) => this.#latest(next));
      if (current.length > 0) this.#queue(current, false);
    }
    this.flush();
  }

  /**
   * Whether no read that began later than the one that gave `next` has a result of the same position, in the store or
   * in the buffer (`#readNumber`): of two reads of one event - a pull and a `retry` after new keys, the live channel
   * and either of them - the later one's result stays, whichever ends first.
   */
  #latest(next: EventEntry): boolean {
    const number = (entry: EventEntry | undefined) => (entry === undefined ? 0 : (this.#readNumber.get(entry) ?? 0));
    const buffered = this.#bufferGeneration === this.#store.generation ? this.#buffer : null;
    const stored = this.#store.getState().events[next.scopeId]?.entries.get(next.scopeSeq);
    return Math.max(number(stored), number(buffered?.get(next.scopeId)?.get(next.scopeSeq)?.entry)) < number(next);
  }

  /**
   * Reads `entries` in order and hands each settled one to `done`, handing the main thread back once a frame
   * (`FRAME_MS`) has passed: the checks of an event settle on microtasks, so a pulled page of a thousand events was
   * read in one task of half a second and more on a phone, during which no input, frame or timer ran (KOR-35: the tab
   * "Consumption" pulls ten such pages after it is shown). Between two slices the timers, input and rendering of the
   * page run; the work and its order stay.
   */
  async #settleAll(entries: readonly EventEntry[], done: (next: EventEntry) => void): Promise<void> {
    let slice = this.#clock.now();
    for (const entry of entries) {
      if (this.#clock.now() - slice >= FRAME_MS) {
        await new Promise<void>((resolve) => this.#clock.setTimeout(resolve, 0));
        slice = this.#clock.now();
      }
      await this.#settle(entry, done);
    }
  }

  /** Reads the pending and locked entries of an org again. */
  async retry(org: string): Promise<void> {
    // entries of the live channel may still wait in the buffer: retry must see them
    this.flush();
    const open = findEvents(
      this.#store.getState().events,
      (entry) => (entry.status === 'pending' || entry.status === 'locked') && entry.org === org,
    ).sort((a, b) => a.scopeSeq - b.scopeSeq);
    await this.#held(open);
  }

  /** Writes the buffered entries now (one store update per scope). */
  flush(): void {
    if (this.#timer !== null) this.#clock.clearTimeout(this.#timer);
    this.#timer = null;
    if (this.#buffer.size === 0) return;
    const buffer = this.#buffer;
    this.#buffer = new Map();
    this.#lastFlush = this.#clock.now();
    if (this.#store.generation !== this.#bufferGeneration) return;
    for (const [scopeId, writes] of buffer) {
      const stored = this.#store.getState().events[scopeId]?.entries;
      // an entry evicted meanwhile stays evicted
      const entries = [...writes.values()]
        .filter((write) => write.fresh || stored?.has(write.entry.scopeSeq) === true)
        .map((write) => write.entry);
      putEvents(this.#store, scopeId, entries);
    }
  }

  #queue(entries: readonly EventEntry[], fresh: boolean): void {
    // a buffer of an earlier store generation (before a sign-out) is dropped
    if (this.#buffer.size > 0 && this.#bufferGeneration !== this.#store.generation) this.#buffer = new Map();
    if (this.#buffer.size === 0) this.#bufferGeneration = this.#store.generation;
    for (const entry of entries) {
      const writes = this.#buffer.get(entry.scopeId) ?? new Map<number, Buffered>();
      this.#buffer.set(entry.scopeId, writes);
      writes.set(entry.scopeSeq, { entry, fresh: fresh || writes.get(entry.scopeSeq)?.fresh === true });
    }
    if (this.#timer !== null) return;
    const wait = Math.max(0, this.#lastFlush + FRAME_MS - this.#clock.now());
    this.#timer = this.#clock.setTimeout(() => this.flush(), wait);
  }

  async #settle(entry: EventEntry, done: (next: EventEntry) => void): Promise<void> {
    const generation = this.#store.generation;
    this.#reads += 1;
    const number = this.#reads;
    const next = this.#unique(await this.read(entry));
    if (next.status === 'pending' || this.#store.generation !== generation) return;
    this.#readNumber.set(next, number);
    done(next);
  }

  /** A second position of an already read event ID is `event_conflict` (the hub repeated or moved it). */
  #unique(entry: EventEntry): EventEntry {
    if (entry.status !== 'verified' && entry.status !== 'locked') return entry;
    const id = entry.header!.id as string;
    const ids = this.#ids.get(entry.scopeId) ?? new Map<string, number>();
    this.#ids.set(entry.scopeId, ids);
    const seen = ids.get(id);
    if (seen !== undefined && seen !== entry.scopeSeq) return unverifiable(entry, 'event_conflict');
    ids.set(id, entry.scopeSeq);
    return entry;
  }

  /**
   * The reader's verdict on one entry. The header must name the org and scope the event was delivered for. It stays
   * `pending` while the org's log (or the platform log it needs) cannot be verified (a failed refresh is retried later
   * and never blocks the org).
   */
  async read(entry: EventEntry): Promise<EventEntry> {
    const { org, scopeId, lh } = headerOf(entry.event);
    if (org !== entry.org || scopeId !== entry.scopeId || lh === null) return unverifiable(entry, 'header_invalid');
    let found = orgEntry(this.#store.getState().orgs, entry.org);
    const platformUnread =
      found.log !== null &&
      this.#store.getState().orgs.platform === null &&
      !this.#platformMissing.has(entry.org) &&
      withPlatformDevice(found.log.state);
    if (found.blocked === null && (found.log === null || lh > found.log.head.seq || platformUnread)) {
      const refreshed = await this.#runner.trigger('lh', entry.org);
      // a successful run that found no platform log: later events of the org need no run of their own
      if (refreshed && this.#store.getState().orgs.platform === null) this.#platformMissing.add(entry.org);
      found = orgEntry(this.#store.getState().orgs, entry.org);
      if (refreshed && found.log !== null && !checkLh(this.#store, entry.org, lh)) {
        found = orgEntry(this.#store.getState().orgs, entry.org);
      }
      if (!refreshed && found.blocked === null) return entry;
    }
    if (found.blocked !== null) return unverifiable(entry, found.blocked.code);
    if (found.log === null) return entry;
    try {
      const platform = this.#store.getState().orgs.platform?.state ?? null;
      // events of DFX support persons are checked against the support authors of the platform log (ADR-096)
      const checked = await checkEvent(entry.event, found.log, {
        excluded: excludedOnce(platform, found.log.state),
        support: authorsOf(platform),
      });
      const { header } = checked;
      const key = found.keys.get(epochKey(header.scope as string, header.scope_id as string, header.epoch as number));
      if (key === undefined) return { ...entry, status: 'locked', code: null, header, body: null };
      const plaintext = await openEvent(key, entry.event, b64uDecode(checked.authorSig));
      const body = parseBody(plaintext);
      const { authorKind } = checked;
      return { ...entry, status: 'verified', code: null, header, body, bodyBytes: plaintext.length, authorKind };
    } catch (error) {
      return unverifiable(entry, refusalCode(error));
    }
  }
}

/** The UTF-8 JSON body of an event; anything else is `header_invalid` (the body schema is the kind's business). */
function parseBody(plaintext: Uint8Array): unknown {
  try {
    return JSON.parse(fromUtf8(plaintext)) as unknown;
  } catch {
    throw new CryptoError('header_invalid');
  }
}
