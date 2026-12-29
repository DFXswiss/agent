// U-WEB-reader-batch (HOT-05): the reader writes settled entries at most once per frame; `ingest` and `retry` write
// their last batch before they return, the live channel (`defer`) leaves it to the frame timer; a sign-out drops the
// buffer and an entry evicted meanwhile stays evicted.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { StoredEvent } from '../../../src/core/net/sse';
import { createStore, type Store } from '../../../src/core/store';
import { show, skipMark } from '../../../src/core/store/focus';
import { EventReader, FRAME_MS, type ReaderClock } from '../../../src/core/store/reader';
import type { EventEntry } from '../../../src/core/store/slices/events';

const ORG = 'org';
const SCOPE = 'wg';

class Clock implements ReaderClock {
  time = 1000;
  timers: { at: number; callback: () => void; id: number }[] = [];
  #next = 0;
  now = () => this.time;
  setTimeout = (callback: () => void, ms: number) => {
    this.#next += 1;
    this.timers.push({ at: this.time + ms, callback, id: this.#next });
    return this.#next;
  };
  clearTimeout = (handle: unknown) => {
    this.timers = this.timers.filter((timer) => timer.id !== handle);
  };
  advance(ms: number) {
    this.time += ms;
    const due = this.timers.filter((timer) => timer.at <= this.time);
    this.timers = this.timers.filter((timer) => timer.at > this.time);
    for (const timer of due) timer.callback();
  }
}

let store: Store;
let clock: Clock;
let reader: EventReader;
let updates: number;

const stored = (seq: number): StoredEvent => ({ scope_seq: seq, received_at: null, event: { header: { seq } } });

const statuses = () =>
  [...(store.getState().events[SCOPE]?.entries.values() ?? [])].map((entry) => [entry.scopeSeq, entry.status]);

beforeEach(() => {
  store = createStore();
  clock = new Clock();
  reader = new EventReader(store, { trigger: async () => true }, clock);
  vi.spyOn(reader, 'read').mockImplementation(async (entry: EventEntry) => ({
    ...entry,
    status: 'verified',
    header: { id: `id-${entry.scopeSeq}` },
    body: {},
  }));
  updates = 0;
  store.subscribe(() => (updates += 1));
});

describe('batched writes', () => {
  it('writes a whole ingest in two updates and finishes before it returns', async () => {
    await reader.ingest(ORG, SCOPE, [1, 2, 3, 4, 5].map(stored));
    expect(statuses()).toEqual([1, 2, 3, 4, 5].map((seq) => [seq, 'verified']));
    expect(updates).toBe(2);
    expect(clock.timers).toEqual([]);
  });

  it('hands every event of a read to the caller as it is settled, also one the store holds or has evicted', async () => {
    await reader.ingest(ORG, SCOPE, [stored(1)]);
    vi.mocked(reader.read).mockImplementationOnce(async (entry) => {
      store.update('events', () => ({})); // evicted before its settled state was written
      return { ...entry, status: 'verified', header: { id: `id-${entry.scopeSeq}` }, body: {} };
    });
    const seen: [number, string][] = [];
    await reader.ingest(ORG, SCOPE, [stored(1), stored(2)], {
      each: (entry) => seen.push([entry.scopeSeq, entry.status]),
    });
    expect(seen).toEqual([
      [1, 'verified'],
      [2, 'verified'],
    ]);
    expect(store.getState().events).toEqual({});
  });

  it('collects deferred deliveries until the frame timer writes them', async () => {
    for (const seq of [1, 2, 3]) await reader.ingest(ORG, SCOPE, [stored(seq)], { defer: true });
    expect(statuses()).toEqual([]);
    expect(clock.timers).toHaveLength(1);
    clock.advance(0);
    expect(statuses()).toEqual([1, 2, 3].map((seq) => [seq, 'verified']));
    expect(updates).toBe(1);
    // the next batch waits for the rest of the frame
    await reader.ingest(ORG, SCOPE, [stored(4)], { defer: true });
    expect(clock.timers[0]!.at).toBe(clock.time + FRAME_MS);
    clock.advance(FRAME_MS);
    expect(statuses().at(-1)).toEqual([4, 'verified']);
    expect(updates).toBe(2);
    // nothing buffered: a flush writes nothing
    reader.flush();
    expect(updates).toBe(2);
  });

  it('writes the buffered live entries before a direct ingest', async () => {
    await reader.ingest(ORG, SCOPE, [stored(1)], { defer: true });
    await reader.ingest(ORG, SCOPE, [stored(2)]);
    expect(statuses()).toEqual([
      [1, 'verified'],
      [2, 'verified'],
    ]);
    expect(clock.timers).toEqual([]);
  });

  it('drops the buffer of a signed-out store', async () => {
    await reader.ingest(ORG, SCOPE, [stored(1)], { defer: true });
    store.reset();
    clock.advance(FRAME_MS);
    expect(store.getState().events).toEqual({});
  });

  it('leaves an entry evicted before its settled state was written evicted', async () => {
    vi.mocked(reader.read).mockImplementation(async (entry) => {
      store.update('events', () => ({}));
      return { ...entry, status: 'unverifiable', code: 'header_invalid', header: null, body: null };
    });
    await reader.ingest(ORG, SCOPE, [stored(1)]);
    expect(store.getState().events).toEqual({});
  });

  it('writes the entries read again by retry before it returns', async () => {
    vi.mocked(reader.read).mockImplementationOnce(async (entry) => entry);
    await reader.ingest(ORG, SCOPE, [stored(1)]);
    expect(statuses()).toEqual([[1, 'pending']]);
    await reader.retry(ORG);
    expect(statuses()).toEqual([[1, 'verified']]);
  });

  it('lets retry see the live entries still waiting in the buffer', async () => {
    vi.mocked(reader.read).mockImplementationOnce(async (entry) => ({ ...entry, status: 'locked', header: {} }));
    await reader.ingest(ORG, SCOPE, [stored(1)], { defer: true });
    expect(statuses()).toEqual([]);
    await reader.retry(ORG);
    expect(statuses()).toEqual([[1, 'verified']]);
  });

  it('drops a buffer of the previous generation when new entries arrive after a sign-out', async () => {
    await reader.ingest(ORG, SCOPE, [stored(1)], { defer: true });
    store.reset();
    await reader.ingest(ORG, SCOPE, [stored(2)], { defer: true });
    clock.advance(FRAME_MS);
    expect(statuses()).toEqual([[2, 'verified']]);
  });

  it('stamps an entry with the clock when it arrived and keeps that time when it is read again', async () => {
    vi.mocked(reader.read).mockImplementationOnce(async (entry) => entry);
    await reader.ingest(ORG, SCOPE, [stored(1)]);
    clock.advance(60_000);
    await reader.retry(ORG);
    expect(store.getState().events[SCOPE]!.entries.get(1)).toMatchObject({ status: 'verified', arrivedAt: 1000 });
  });

  it('uses the system clock by default', async () => {
    vi.useFakeTimers();
    try {
      const live = new EventReader(store, { trigger: async () => true });
      vi.spyOn(live, 'read').mockImplementation(async (entry) => ({
        ...entry,
        status: 'verified',
        header: { id: `id-${entry.scopeSeq}` },
        body: {},
      }));
      await live.ingest(ORG, SCOPE, [stored(1)], { defer: true });
      expect(statuses()).toEqual([]);
      await vi.advanceTimersByTimeAsync(FRAME_MS);
      expect(statuses()).toEqual([[1, 'verified']]);
      await live.ingest(ORG, SCOPE, [stored(2)], { defer: true });
      live.flush();
      expect(statuses()).toHaveLength(2);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('slices of a long read (KOR-35)', () => {
  /** A read that takes `ms` of the clock, as checking an event takes time of the main thread. */
  const taking = (ms: number) =>
    vi.mocked(reader.read).mockImplementation(async (entry: EventEntry) => {
      clock.time += ms;
      return { ...entry, status: 'verified', header: { id: `id-${entry.scopeSeq}` }, body: {} };
    });
  /** Lets the reader run until it waits for the clock (a pending pause), or ends. */
  const settle = async () => {
    for (let round = 0; round < 20; round += 1) await Promise.resolve();
  };

  it('hands the main thread back once a frame has passed and writes a pulled page once, when it ends', async () => {
    taking(10);
    let done = false;
    const read = reader.ingest(ORG, SCOPE, [1, 2, 3, 4, 5].map(stored)).then(() => (done = true));
    await settle();
    // two events took 20 ms: the reader waits for a timer before the third
    expect(vi.mocked(reader.read)).toHaveBeenCalledTimes(2);
    expect(clock.timers.map((timer) => timer.at - clock.time)).toEqual([0]);
    expect(done).toBe(false);
    clock.advance(0);
    await settle();
    expect(vi.mocked(reader.read)).toHaveBeenCalledTimes(4);
    clock.advance(0);
    await read;
    expect(statuses()).toEqual([1, 2, 3, 4, 5].map((seq) => [seq, 'verified']));
    // the pending entries and the settled ones: two writes, as without the slices
    expect(updates).toBe(2);
    expect(clock.timers).toEqual([]);
  });

  it('writes live entries by their frame timer while a direct read still runs (HOT-05)', async () => {
    taking(10);
    const read = reader.ingest(ORG, SCOPE, [1, 2, 3].map(stored));
    await settle();
    // a live delivery while the pull waits between two slices: its own frame timer writes it, the pull's
    // settled entries stay pending until the pull ends
    vi.mocked(reader.read).mockImplementationOnce(async (entry: EventEntry) => ({
      ...entry,
      status: 'verified',
      header: { id: `id-${entry.scopeSeq}` },
      body: {},
    }));
    await reader.ingest(ORG, SCOPE, [stored(9)], { defer: true });
    expect(clock.timers).toHaveLength(2);
    // the frame passes: the live entry's timer writes it at once, the pull goes on with its next slice afterwards
    clock.advance(FRAME_MS);
    const byStatus = () => Object.fromEntries(statuses());
    expect(byStatus()).toEqual({ 1: 'pending', 2: 'pending', 3: 'pending', 9: 'verified' });
    await read;
    expect(byStatus()).toEqual({ 1: 'verified', 2: 'verified', 3: 'verified', 9: 'verified' });
    expect(clock.timers).toEqual([]);
    // the retry of a long read slices and holds the same way
    vi.mocked(reader.read).mockImplementation(async (entry: EventEntry) => entry);
    await reader.ingest(ORG, SCOPE, [10, 11, 12].map(stored));
    taking(10).mockClear();
    const again = reader.retry(ORG);
    await settle();
    expect(vi.mocked(reader.read)).toHaveBeenCalledTimes(2);
    clock.advance(0);
    await again;
    expect(statuses().slice(-3)).toEqual([10, 11, 12].map((seq) => [seq, 'verified']));
    await reader.ingest(ORG, SCOPE, [stored(13)], { defer: true });
    expect(clock.timers).toHaveLength(1);
  });
});

it('keeps a newer result a retry wrote during a direct read instead of the older one of the read', async () => {
  // the pull reads events 1 and 2 before the epoch key is there (locked) and then waits for the next slice; the key
  // arrives, the retry reads them again and writes them verified; the pull's older results must not overwrite that
  let keys = false;
  vi.mocked(reader.read).mockImplementation(async (entry: EventEntry) => {
    // without the key a read takes 10 ms of the clock, so the pull waits for a slice after two of them
    if (!keys) clock.time += 10;
    const header = { id: `id-${entry.scopeSeq}` };
    return keys ? { ...entry, status: 'verified', header, body: {} } : { ...entry, status: 'locked', header };
  });
  const pull = reader.ingest(ORG, SCOPE, [1, 2, 3].map(stored));
  for (let round = 0; round < 20; round += 1) await Promise.resolve();
  expect(vi.mocked(reader.read)).toHaveBeenCalledTimes(2);
  keys = true;
  // the retry reads every pending or locked entry the store holds: the pull's three, still pending there
  await reader.retry(ORG);
  expect(Object.fromEntries(statuses())).toEqual({ 1: 'verified', 2: 'verified', 3: 'verified' });
  clock.advance(0);
  await pull;
  expect(Object.fromEntries(statuses())).toEqual({ 1: 'verified', 2: 'verified', 3: 'verified' });
});

it('keeps the result of a retry that began after a direct read and ends after it', async () => {
  // the pull reads events 1 and 2 without the key (locked) and waits for its next slice; the key arrives and a retry
  // reads 1 and 2 again (verified) and then waits for its own next slice; the pull ends first and writes its older
  // results; the retry's newer ones must still be written when it ends
  let keys = false;
  vi.mocked(reader.read).mockImplementation(async (entry: EventEntry) => {
    clock.time += 10;
    const header = { id: `id-${entry.scopeSeq}` };
    return keys ? { ...entry, status: 'verified', header, body: {} } : { ...entry, status: 'locked', header };
  });
  const pull = reader.ingest(ORG, SCOPE, [1, 2, 3].map(stored));
  for (let round = 0; round < 20; round += 1) await Promise.resolve();
  keys = true;
  const retry = reader.retry(ORG);
  for (let round = 0; round < 20; round += 1) await Promise.resolve();
  expect(clock.timers).toHaveLength(2);
  // both slices may go on: the pull's comes first and the pull ends before the retry
  clock.advance(0);
  await pull;
  await retry;
  expect(Object.fromEntries(statuses())).toEqual({ 1: 'verified', 2: 'verified', 3: 'verified' });
});

it('keeps the result of a retry over a live read that began before it and ends after it', async () => {
  // a pull leaves event 1 pending (no log yet); the live channel delivers it again and its read waits; the key arrives
  // and a retry reads it verified; the live read ends later with its older result (locked), which must not win
  vi.mocked(reader.read).mockImplementationOnce(async (entry: EventEntry) => entry);
  await reader.ingest(ORG, SCOPE, [stored(1)]);
  let release = () => {};
  vi.mocked(reader.read).mockImplementationOnce(async (entry: EventEntry) => {
    await new Promise<void>((resolve) => (release = resolve));
    return { ...entry, status: 'locked', header: { id: `id-${entry.scopeSeq}` } };
  });
  const live = reader.ingest(ORG, SCOPE, [stored(1)], { defer: true });
  await Promise.resolve();
  await reader.retry(ORG);
  expect(statuses()).toEqual([[1, 'verified']]);
  release();
  await live;
  clock.advance(FRAME_MS);
  expect(statuses()).toEqual([[1, 'verified']]);
  expect(clock.timers).toEqual([]);
});

it('keeps a newer result of the live channel that still waits for its frame instead of the older one of a read', async () => {
  let keys = false;
  vi.mocked(reader.read).mockImplementation(async (entry: EventEntry) => {
    const header = { id: `id-${entry.scopeSeq}` };
    if (entry.scopeSeq > 3) return { ...entry, status: 'verified', header, body: {} };
    if (!keys) clock.time += 10;
    return keys ? { ...entry, status: 'verified', header, body: {} } : { ...entry, status: 'locked', header };
  });
  // the pull reads events 1 and 2 without the key (locked) and waits for its next slice
  const pull = reader.ingest(ORG, SCOPE, [1, 2, 3].map(stored));
  for (let round = 0; round < 20; round += 1) await Promise.resolve();
  // a live event is written now, so the next frame of the live channel is 16 ms away
  await reader.ingest(ORG, SCOPE, [stored(8)], { defer: true });
  reader.flush();
  // the key arrives and the live channel delivers event 1 again: verified, waiting in the buffer for its frame
  keys = true;
  await reader.ingest(ORG, SCOPE, [stored(1)], { defer: true });
  expect(Object.fromEntries(statuses())).toMatchObject({ 1: 'pending', 8: 'verified' });
  // the pull ends before that frame: its older result of event 1 must not replace the buffered newer one
  clock.advance(0);
  await pull;
  expect(Object.fromEntries(statuses())).toEqual({ 1: 'verified', 2: 'locked', 3: 'verified', 8: 'verified' });
  expect(clock.timers).toEqual([]);
});

it('reads directly after a sign-out with the buffer of the earlier session dropped', async () => {
  await reader.ingest(ORG, SCOPE, [stored(1)], { defer: true });
  store.reset();
  await reader.ingest(ORG, SCOPE, [stored(2)]);
  expect(statuses()).toEqual([[2, 'verified']]);
});

it('drops what a direct read read when the store was signed out during it', async () => {
  vi.mocked(reader.read).mockImplementation(async (entry: EventEntry) => {
    clock.time += 10;
    return { ...entry, status: 'verified', header: { id: `id-${entry.scopeSeq}` }, body: {} };
  });
  const read = reader.ingest(ORG, SCOPE, [1, 2, 3].map(stored));
  for (let round = 0; round < 20; round += 1) await Promise.resolve();
  store.reset();
  clock.advance(0);
  await read;
  expect(store.getState().events).toEqual({});
  expect(clock.timers).toEqual([]);
});

describe('live bulk events no view shows (ADR-086)', () => {
  const live = (seq: number, kind: string, task: string | null, session: string | null): StoredEvent => ({
    scope_seq: seq,
    received_at: null,
    event: { header: { seq, kind, task, session } },
  });

  it('skips them without decrypting, notes the skip and keeps everything else', async () => {
    const close = show(store, { scope: SCOPE, task: 'shown' });
    const before = skipMark(store, { task: 'hidden', session: 's2' });
    await reader.ingest(
      ORG,
      SCOPE,
      [
        live(1, 'session.output', 'hidden', 's2'),
        live(2, 'session.output', 'shown', 's1'),
        live(3, 'task.meta', 'hidden', null),
        live(4, 'session.tool', 'hidden', 's2'),
        { scope_seq: 5, received_at: null, event: 'raw' },
      ],
      { defer: true, skipUnshown: true },
    );
    clock.advance(0);
    expect(statuses()).toEqual([2, 3, 5].map((seq) => [seq, 'verified']));
    expect(reader.read).toHaveBeenCalledTimes(3);
    expect(skipMark(store, { task: 'hidden', session: 's2' })).not.toBe(before);
    // pulls (no `skipUnshown`) store bulk events of any task
    await reader.ingest(ORG, SCOPE, [live(6, 'session.output', 'hidden', 's2')]);
    expect(statuses().at(-1)).toEqual([6, 'verified']);
    close();
  });
});
