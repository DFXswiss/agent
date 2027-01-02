// The reads of the CI runs of a task (`core/ci/runs.ts`): a page of the hub's list with every event of each run, the
// older ones from the events route, a run reached by its address with the newer runs of the task, the answers out of
// form, a sign-out in between, an event the store lost, and the events a mounted view has the store keep.
import { describe, expect, it, vi } from 'vitest';
import { CI_CHECK_KIND } from '../../../src/core/ci/checks';
import {
  keepCiEvents,
  NEWER_PAGES,
  NEWER_RUNS,
  readCiRun,
  readCiRuns,
  readLaterRuns,
  RUN_EVENTS,
  RUN_PAGES,
  RUNS_COUNTED,
  RUNS_PAGE,
} from '../../../src/core/ci/runs';
import { HubError } from '../../../src/core/net/signedFetch';
import type { StoredEvent } from '../../../src/core/net/sse';
import { shownKeys } from '../../../src/core/store/focus';
import { type EventEntry, MAX_EVENTS, putEvents } from '../../../src/core/store/slices/events';
import { taskWorld, type TaskWorld } from '../tasks/world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const ROUTE = `GET /v1/tasks/${TASK}/ci-runs`;
const runId = (n: number) => `0190f000-0000-7000-8000-${n.toString(16).padStart(12, '0')}`;

const header = (run: string, kind = CI_CHECK_KIND) => ({ kind, task: TASK, ref: run });
const stored = (run: string, seq: number): StoredEvent => ({
  scope_seq: seq,
  received_at: null,
  event: { header: header(run) },
});
const listed = (run: string, events: readonly StoredEvent[], older: number | null = null) => ({
  run,
  device_id: runId(1),
  first_at: '2026-12-06T12:00:00.000Z',
  last_at: '2026-12-06T12:00:00.000Z',
  events,
  events_total: events.length,
  events_next_before: older,
});
const page = (runs: readonly unknown[], next: string | null = null, total = runs.length) => ({
  runs,
  next_before: next,
  total,
});

const entryOf = (t: TaskWorld, seq: number, event: unknown): EventEntry =>
  ({ org: t.org, scopeId: t.wg, scopeSeq: seq, receivedAt: null, event, status: 'verified', code: null }) as never;

/** The world whose event reader enters what it gets into the store. */
async function world(): Promise<TaskWorld> {
  const t = await taskWorld();
  t.context.ingest.mockImplementation(
    async (_org: string, scope: string, items: readonly StoredEvent[], each?: (entry: EventEntry) => void) => {
      const entries = items.map((item) => ({
        ...entryOf(t, item.scope_seq, item.event),
        header: (item.event as { header: EventEntry['header'] }).header,
      }));
      entries.forEach((entry) => each?.(entry));
      putEvents(t.store, scope, entries);
    },
  );
  return t;
}

const query = (target: string) => new URL(target, 'https://hub.example').searchParams;
const rejects = (promise: Promise<unknown>) =>
  promise.then(
    () => 'resolved',
    (error: { code?: string }) => error.code,
  );

describe('readCiRuns', () => {
  it('reads one page of ten runs behind the cursor with every event of each', async () => {
    const t = await world();
    t.client.on(ROUTE, () =>
      page([listed(runId(9), [stored(runId(9), 30)]), listed(runId(8), [], 21)], runId(8), 1001),
    );
    t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) =>
      query(target).get('before') === '21'
        ? { events: [stored(runId(8), 20)], next_before: 20, head: 30 }
        : { events: [stored(runId(8), 11)], next_before: null, head: 30 },
    );
    const answer = await readCiRuns(t.context, t.org, t.wg, TASK, runId(15));
    expect(t.client.of(ROUTE)[0]!.target).toBe(
      `/v1/tasks/${TASK}/ci-runs?limit=${RUNS_PAGE}&events=${RUN_EVENTS}&before=${runId(15)}`,
    );
    expect(answer.rows.map(({ run, entries, whole }) => [run, entries.map((entry) => entry.scopeSeq), whole])).toEqual([
      [runId(9), [30], true],
      [runId(8), [20, 11], true],
    ]);
    expect([answer.nextBefore, answer.total]).toEqual([runId(8), RUNS_COUNTED + 1]);
    const older = t.client.of(`GET /v1/scopes/${t.wg}/events`).map((call) => query(call.target));
    expect(older.map((found) => [found.get('kinds'), found.get('ref'), found.get('before')])).toEqual([
      [CI_CHECK_KIND, runId(8), '21'],
      [CI_CHECK_KIND, runId(8), '20'],
    ]);
  });

  it('refuses an answer out of form', async () => {
    const t = await world();
    const good = listed(runId(9), []);
    for (const bad of [
      null,
      { runs: 'none', next_before: null, total: 0 },
      page([{ ...good, run: 'run' }]),
      page([{ ...good, events: [{ scope_seq: 'x' }] }]),
      page([{ ...good, events_next_before: 'x' }]),
      { ...page([good]), next_before: 'x' },
      { ...page([good]), next_before: `${'A'.repeat(60)}=` },
      { ...page([good]), next_before: 'A'.repeat(257) },
    ]) {
      t.client.on(ROUTE, () => bad);
      expect(await rejects(readCiRuns(t.context, t.org, t.wg, TASK, null))).toBe('unavailable');
    }
  });

  it('goes on behind the cursor of the hub with the oldest run first', async () => {
    const t = await world();
    const next = 'A'.repeat(60);
    t.client.on(ROUTE, (_body, target) =>
      query(target).get('before') === null
        ? page([listed(runId(7), [stored(runId(7), 10)]), listed(runId(8), [stored(runId(8), 20)])], next, 3)
        : page([listed(runId(9), [stored(runId(9), 30)])], null, 3),
    );
    const view = { sort: 'oldest', text: '', filters: {} } as const;
    const answer = await readCiRuns(t.context, t.org, t.wg, TASK, null, view);
    // the page says where the runs behind it begin, and none of them is a row of it
    expect([answer.nextBefore, answer.meta, answer.viewed]).toEqual([next, next, true]);
    expect(answer.rows.map((row) => row.run)).toEqual([runId(7), runId(8)]);
    const later = await readLaterRuns(t.context, t.org, t.wg, TASK, answer.meta!, view);
    expect(later.map(({ run, entries }) => [run, entries.map((entry) => entry.scopeSeq)])).toEqual([[runId(9), [30]]]);
    const path = `/v1/tasks/${TASK}/ci-runs`;
    expect(t.client.of(ROUTE).map((call) => call.target)).toEqual([
      `${path}?limit=${RUNS_PAGE}&events=${RUN_EVENTS}&sort=oldest`,
      `${path}?limit=${NEWER_RUNS}&events=1&sort=oldest&before=${next}`,
    ]);
  });

  it('names no runs behind a page at the end of the list, nor on a hub that takes no order', async () => {
    const t = await world();
    const view = { sort: 'oldest', text: '', filters: {} } as const;
    t.client.on(ROUTE, () => page([listed(runId(9), [])]));
    expect((await readCiRuns(t.context, t.org, t.wg, TASK, null, view)).meta).toBeUndefined();
    t.client.on(ROUTE, (_body, target) => {
      if (query(target).has('sort')) throw new HubError('request_invalid', 400);
      return page([listed(runId(9), [])], runId(9), 2);
    });
    const { nextBefore, meta, viewed } = await readCiRuns(t.context, t.org, t.wg, TASK, null, view);
    expect([nextBefore, meta, viewed]).toEqual([runId(9), undefined, false]);
  });

  it('reads no more pages behind one with the oldest run first than its bound, and names none newest first', async () => {
    const t = await world();
    let at = 8;
    t.client.on(ROUTE, (_body, target) => {
      at += 1;
      const next = query(target).get('sort') === 'oldest' ? 'A'.repeat(60) : runId(at);
      return page([listed(runId(at), [stored(runId(at), at)])], next, 1000);
    });
    const view = { sort: 'oldest', text: '', filters: {} } as const;
    const { meta } = await readCiRuns(t.context, t.org, t.wg, TASK, null, view);
    expect(t.client.of(ROUTE)).toHaveLength(1);
    expect(await readLaterRuns(t.context, t.org, t.wg, TASK, meta!, view)).toHaveLength(NEWER_PAGES);
    expect(t.client.of(ROUTE)).toHaveLength(1 + NEWER_PAGES);
    expect(NEWER_PAGES * NEWER_RUNS).toBe(80);
    const newest = await readCiRuns(t.context, t.org, t.wg, TASK, null, { ...view, sort: 'newest' });
    expect(newest.meta).toBeUndefined();
  });

  it('stores and asks for no more behind a page once nobody waits for it, also while an event is stored', async () => {
    const t = await world();
    t.client.on(ROUTE, () =>
      page([listed(runId(8), [stored(runId(8), 20)]), listed(runId(9), [stored(runId(9), 30)])], 'A'.repeat(60), 1000),
    );
    const view = { sort: 'oldest', text: '', filters: {} } as const;
    let waits = true;
    const ingest = t.context.ingest.getMockImplementation() as (...args: unknown[]) => Promise<void>;
    let held: () => void = () => undefined;
    t.context.ingest.mockImplementation(async (...args) => {
      await new Promise<void>((resolve) => (held = resolve));
      return ingest(...args);
    });
    const later = readLaterRuns(t.context, t.org, t.wg, TASK, 'A'.repeat(60), view, () => waits);
    await vi.waitFor(() => expect(t.context.ingest).toHaveBeenCalledTimes(1));
    waits = false;
    held();
    expect((await later).map(({ run }) => run)).toEqual([runId(8)]);
    expect(t.context.ingest).toHaveBeenCalledTimes(1);
    expect(t.client.of(ROUTE)).toHaveLength(1);
  });

  it('says of a run with more events than it reads that it is not whole', async () => {
    const t = await world();
    t.client.on(ROUTE, () => page([listed(runId(9), [stored(runId(9), 500)], 500), listed(runId(8), [])]));
    let seq = 500;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      seq -= 1;
      return { events: [stored(runId(9), seq)], next_before: seq, head: 500 };
    });
    const { rows } = await readCiRuns(t.context, t.org, t.wg, TASK, null);
    expect(rows.map(({ run, entries, whole }) => [run, entries.length, whole])).toEqual([
      [runId(9), 1 + RUN_PAGES, false],
      [runId(8), 0, true],
    ]);
  });

  it('takes an event as the reader settled it when the full store evicts it at once', async () => {
    const t = await world();
    t.client.on(ROUTE, () => page([listed(runId(9), [stored(runId(9), 30)], 30)]));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({
      events: [stored(runId(9), 1)],
      next_before: null,
      head: 9000,
    }));
    // the store holds as many newer events of the workgroup as it may
    const of = header('x', 'task.meta');
    const full = Array.from({ length: MAX_EVENTS }, (_, index) => ({
      ...entryOf(t, index + 1000, { header: of }),
      header: of,
    }));
    putEvents(t.store, t.wg, full as EventEntry[]);
    const { rows } = await readCiRuns(t.context, t.org, t.wg, TASK, null);
    expect(t.store.getState().events[t.wg]!.entries.has(1)).toBe(false);
    expect(rows.map(({ entries, whole }) => [entries.map((entry) => entry.scopeSeq), whole])).toEqual([
      [[30, 1], true],
    ]);
  });

  it('fails rather than show a run without a check when an event was not settled, and after a sign-out', async () => {
    const t = await world();
    t.client.on(ROUTE, () => page([listed(runId(9), [stored(runId(9), 30)])]));
    t.context.ingest.mockImplementation(async () => undefined);
    expect(await rejects(readCiRuns(t.context, t.org, t.wg, TASK, null))).toBe('unavailable');
    t.client.on(ROUTE, () => {
      t.store.reset();
      return page([listed(runId(9), [stored(runId(9), 30)])]);
    });
    expect(await rejects(readCiRuns(t.context, t.org, t.wg, TASK, null))).toBe('unauthorized');
  });
});

describe('readCiRun', () => {
  it('reads the run whole and the newest event of the runs after it, until their pages meet it', async () => {
    const t = await world();
    const pages: Record<string, unknown> = {
      first: page([listed(runId(9), [stored(runId(9), 90)], 90), listed(runId(8), [stored(runId(8), 80)])], runId(8)),
      [runId(8)]: page([listed(runId(7), [stored(runId(7), 70)]), listed(runId(5), [stored(runId(5), 50)])], runId(5)),
    };
    t.client.on(ROUTE, (_body, target) => pages[query(target).get('before') ?? 'first']);
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({
      events: [stored(runId(6), 60), stored(runId(6), 61)],
      next_before: null,
      head: 90,
    }));
    const { entries, whole } = await readCiRun(t.context, t.org, t.wg, TASK, runId(6));
    expect(entries.map((entry) => entry.scopeSeq)).toEqual([60, 61, 90, 80, 70]);
    expect(whole).toBe(true);
    expect(t.client.of(ROUTE).map((call) => query(call.target).get('events'))).toEqual(['1', '1']);
  });

  it('reads no more pages than its bounds and says that the run is not whole', async () => {
    const t = await world();
    let at = 1000;
    t.client.on(ROUTE, () => {
      at -= 1;
      return page([listed(runId(at), [stored(runId(at), at)])], runId(at));
    });
    let seq = 500;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      seq -= 1;
      return { events: [stored(runId(2), seq)], next_before: seq, head: 1000 };
    });
    expect((await readCiRun(t.context, t.org, t.wg, TASK, runId(2))).whole).toBe(false);
    expect(t.client.of(ROUTE)).toHaveLength(NEWER_PAGES);
    expect(new Set(t.client.of(`GET /v1/scopes/${t.wg}/events`).map((call) => query(call.target).get('ref')))).toEqual(
      new Set([runId(2)]),
    );
    expect(RUN_PAGES).toBe(4);
  });
});

describe('keepCiEvents', () => {
  it('keeps the checks of the task shown while newer events of the workgroup come in, until the view is left', async () => {
    const t = await world();
    const release = keepCiEvents(t.store, t.wg, TASK);
    expect(shownKeys(t.store).size).toBe(1);
    const check = { ...entryOf(t, 1, { header: header(runId(9)) }), header: header(runId(9)) } as EventEntry;
    const others = Array.from({ length: MAX_EVENTS + 1 }, (_, index) => {
      const of = header('x', 'task.meta');
      return { ...entryOf(t, index + 2, { header: of }), header: of } as EventEntry;
    });
    putEvents(t.store, t.wg, [check, ...others]);
    expect(t.store.getState().events[t.wg]!.entries.has(1)).toBe(true);
    release();
    expect(shownKeys(t.store).size).toBe(0);
  });
});
