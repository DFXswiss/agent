// The query of a list of linked pull requests (`core/pulls/queries.ts`): what each list asks the hub for, its key in the
// store, and which lists are read again after a change of a link.
import { describe, expect, it, vi } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import { applyFrame } from '../../../src/core/net/frames';
import { HubError, type RequestOptions } from '../../../src/core/net/signedFetch';
import { loadLinks, loadQuery, type QueryRead, unlinkPull } from '../../../src/core/pulls/links';
import {
  LINK_SORTS,
  linkSearch,
  linkSort,
  queryKey,
  READS_AT_ONCE,
  rereadQueries,
  rereadShown,
  watchQuery,
} from '../../../src/core/pulls/queries';
import { linkId, listKey, type PullLink } from '../../../src/core/pulls/state';
import { setConfig } from '../../../src/core/store/slices/config';
import { createStore } from '../../../src/core/store/store';
import { taskWorld } from '../tasks/world';
import { sealedRow } from './rows';

const TASK = '0190f000-0000-7000-8000-000000000001';

const params = (search: string) => Object.fromEntries(new URLSearchParams(search));

describe('the query of a list of linked pull requests', () => {
  it('asks for the open list with its order, filters, size and total', () => {
    const search = linkSearch({ person: 'p', age: '24h', sort: 'need', kept: 'conflict', auto: 'waiting', limit: 10 });
    expect(params(search)).toEqual({
      state: 'open',
      person: 'p',
      age: '24h',
      sort: 'need',
      kept: 'conflict',
      auto: 'waiting',
      limit: '10',
      total: 'true',
    });
  });

  it('leaves out what is not chosen', () => {
    expect(params(linkSearch({ person: null, age: null, kept: '', auto: '', limit: 10 }))).toEqual({
      state: 'open',
      limit: '10',
      total: 'true',
    });
  });

  it('asks for the merged ones without what only the open list has', () => {
    const search = linkSearch({ obligations: true, person: 'p', sort: 'need', kept: 'clean', people: 10, limit: 10 });
    expect(params(search)).toEqual({ state: 'obligation', person: 'p', limit: '10', total: 'true' });
    // their order by time is the hub's as well
    expect(params(linkSearch({ obligations: true, sort: 'oldest', limit: 10 }))).toMatchObject({ sort: 'oldest' });
  });

  it('asks for the ones of an unknown state, for every reason or for one, without what only the open list has', () => {
    const search = linkSearch({
      unknown: { reason: 'not_core' },
      person: 'p',
      age: '3d',
      sort: 'need',
      kept: 'clean',
      auto: 'waiting',
      people: 10,
      limit: 50,
    });
    expect(params(search)).toEqual({
      state: 'unknown',
      person: 'p',
      age: '3d',
      reason: 'not_core',
      limit: '50',
      total: 'true',
    });
    expect(params(linkSearch({ unknown: { reason: '' }, sort: 'oldest', limit: 50 }))).toEqual({
      state: 'unknown',
      sort: 'oldest',
      limit: '50',
      total: 'true',
    });
  });

  it('asks for the first persons of the numbers per person', () => {
    expect(params(linkSearch({ people: 10, limit: 1 }))).toMatchObject({ people: '10', limit: '1' });
  });

  it('gives lists that ask for different things different keys', () => {
    const keys = [{ limit: 10 }, { limit: 50 }, { limit: 10, person: 'p' }, { limit: 10, obligations: true }].map(
      (query) => queryKey('wg', linkSearch(query)),
    );
    expect(new Set(keys).size).toBe(keys.length);
    expect(queryKey('other', linkSearch({ limit: 10 }))).not.toBe(keys[0]);
  });

  it('takes the first order for an address that names none', () => {
    expect(LINK_SORTS[0]).toBe('newest');
    expect(linkSort('')).toBe(LINK_SORTS[0]);
    expect(linkSort('unknown')).toBe(LINK_SORTS[0]);
    expect(linkSort('oldest')).toBe('oldest');
  });
});

describe('the lists on the screen', () => {
  it('reads those of the workgroup again, and none that left the screen', async () => {
    const store = createStore();
    const reads = [vi.fn(), vi.fn(), vi.fn(), vi.fn()].map((read) => read.mockResolvedValue(undefined));
    const [mine, other, gone, own] = reads;
    watchQuery(store, 'wg', mine!);
    watchQuery(store, 'other', other!);
    watchQuery(store, 'wg', gone!)();
    watchQuery(store, 'wg', own!, true);
    const counts = () => reads.map((read) => read.mock.calls.length);
    // a change the page made itself: a list that took it over already is left out
    await rereadQueries(store, 'wg');
    expect(counts()).toEqual([1, 0, 0, 0]);
    // a change the hub told of is none the page made
    await rereadShown(store, 'wg');
    expect(counts()).toEqual([2, 0, 0, 1]);
  });

  it('reads them at each frame of the workgroup and each new connection, at once and what arrives meanwhile once', async () => {
    const store = createStore();
    const order: string[] = [];
    const waiting: (() => void)[] = [];
    const read = (name: string) => () => {
      order.push(name);
      return new Promise<void>((resolve) => waiting.push(resolve));
    };
    /** Lets the read that runs end, and what follows it begin. */
    const next = async () => {
      waiting.shift()!();
      await new Promise((resolve) => setTimeout(resolve, 0));
    };
    const frame = (data: unknown) => applyFrame(store, 'pr_links', data, 0);
    const changed = (wg = 'wg') => frame({ org_id: 'org', wg_id: wg });
    const connect = () => store.update('connection', (now) => ({ ...now, round: now.round + 1 }));
    const forget = [watchQuery(store, 'wg', read('list')), watchQuery(store, 'wg', read('beside'), true)];
    // the reads begin with the frame itself, with no timer before them
    changed();
    expect(order.splice(0)).toEqual(['list', 'beside']);
    changed();
    connect();
    changed();
    // one more read of them all, once the one that runs has ended
    await next();
    expect(order).toEqual([]);
    await next();
    expect(order.splice(0)).toEqual(['list', 'beside']);
    await next();
    await next();
    expect(order).toEqual([]);
    // a new connection alone
    connect();
    expect(order.splice(0)).toEqual(['list', 'beside']);
    await next();
    await next();
    expect(order).toEqual([]);
    // another workgroup, a frame of another form and a sign-out ask for nothing
    changed('other');
    for (const bad of [null, {}, { wg_id: 5 }]) frame(bad);
    store.reset();
    expect(order).toEqual([]);
    // nor does anything once no list is on the screen, until one is again
    forget.forEach((leave) => leave());
    forget[0]!();
    changed();
    await rereadShown(store, 'wg');
    expect(order).toEqual([]);
    watchQuery(store, 'wg', read('later'));
    changed();
    expect(order).toEqual(['later']);
  });

  /** As many lists as are read at the same time, whose reads wait for `end`, then one that leaves the screen and one
   *  that stays: the two begin only once a read before them has ended. */
  function behind() {
    const store = createStore();
    const waiting: (() => void)[] = [];
    const first = vi.fn(() => new Promise<void>((resolve) => waiting.push(resolve)));
    const [gone, kept] = [vi.fn(() => Promise.resolve()), vi.fn(() => Promise.resolve())];
    for (let list = 0; list < READS_AT_ONCE; list += 1) watchQuery(store, 'wg', first);
    const leave = watchQuery(store, 'wg', gone);
    watchQuery(store, 'wg', kept);
    return {
      store,
      waiting,
      leave,
      /** How often the first lists, the one that left and the one that stays were read. */
      counts: () => [first, gone, kept].map((read) => read.mock.calls.length),
      /** Lets every read that waits end. */
      end: () => waiting.splice(0).forEach((resolve) => resolve()),
    };
  }

  it('reads no list that left the screen, and none after a sign-out, while the ones before it were read', async () => {
    const { store, waiting, leave, counts, end } = behind();
    const reads = rereadShown(store, 'wg');
    expect(counts()).toEqual([READS_AT_ONCE, 0, 0]);
    leave();
    end();
    await reads;
    expect(counts()).toEqual([READS_AT_ONCE, 0, 1]);
    const last = rereadShown(store, 'wg');
    // what asks for one more read before the sign-out asks for none after it
    void rereadShown(store, 'wg');
    store.reset();
    end();
    await last;
    expect(counts()).toEqual([2 * READS_AT_ONCE, 0, 1]);
    // what asks after it, while a read of before still runs, gets its read
    const before = rereadShown(store, 'wg');
    store.reset();
    void rereadShown(store, 'wg');
    end();
    await vi.waitFor(() => expect(waiting).toHaveLength(READS_AT_ONCE));
    end();
    await before;
    expect(counts()).toEqual([4 * READS_AT_ONCE, 0, 2]);
  });

  it('reads none of them either after a change the page made itself', async () => {
    const { store, leave, counts, end } = behind();
    const reads = rereadQueries(store, 'wg');
    expect(counts()).toEqual([READS_AT_ONCE, 0, 0]);
    leave();
    end();
    await reads;
    expect(counts()).toEqual([READS_AT_ONCE, 0, 1]);
    const last = rereadQueries(store, 'wg');
    store.reset();
    end();
    await last;
    expect(counts()).toEqual([2 * READS_AT_ONCE, 0, 1]);
  });

  it('reads a bounded number of lists at the same time, so the last one follows after the longest reads', async () => {
    // review 1 of DFXswiss/agent#4630: Home holds one list per task line, and each was read after the one before it
    vi.useFakeTimers();
    try {
      const store = createStore();
      const [lists, took] = [3 * READS_AT_ONCE, 100];
      const began: number[] = [];
      let [running, most, ended] = [0, 0, 0];
      for (let list = 0; list < lists; list += 1) {
        watchQuery(store, 'wg', async () => {
          began.push(list);
          running += 1;
          most = Math.max(most, running);
          await new Promise((resolve) => setTimeout(resolve, took));
          running -= 1;
          ended = Date.now();
        });
      }
      const start = Date.now();
      const reads = rereadShown(store, 'wg');
      await vi.advanceTimersByTimeAsync(lists * took);
      await reads;
      expect(most).toBe(READS_AT_ONCE);
      expect(began).toEqual([...Array(lists).keys()]);
      // the time to the last list: three rounds of reads (300 ms), not the sum of all twelve (1,200 ms)
      expect(ended - start).toBe((lists / READS_AT_ONCE) * took);
    } finally {
      vi.useRealTimers();
    }
  });

  it('shares the bound among the reads of a workgroup that overlap, whatever began them', async () => {
    // review 2 of DFXswiss/agent#5260: a frame of the hub and a change on the page each began readers of their own, so
    // twice as many lists and more were read at the same time
    const store = createStore();
    const lists = 2 * READS_AT_ONCE;
    const waiting: (() => void)[] = [];
    let [running, most, began] = [0, 0, 0];
    const read = async () => {
      began += 1;
      running += 1;
      most = Math.max(most, running);
      await new Promise<void>((resolve) => waiting.push(resolve));
      running -= 1;
    };
    for (let list = 0; list < lists; list += 1) watchQuery(store, 'wg', read);
    const beside = vi.fn(() => Promise.resolve());
    watchQuery(store, 'other', beside);
    // a frame, and two changes on the page while its reads run
    const all = [rereadShown(store, 'wg'), rereadQueries(store, 'wg'), rereadQueries(store, 'wg')];
    expect(running).toBe(READS_AT_ONCE);
    // the bound is the workgroup's own: the lists of another one are read beside them
    await rereadShown(store, 'other');
    expect(beside).toHaveBeenCalledTimes(1);
    // each read that ends lets the one that waits longest begin, until every one that was asked for is done
    for (let next = waiting.shift(); next !== undefined; next = waiting.shift()) {
      next();
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(running).toBeLessThanOrEqual(READS_AT_ONCE);
    }
    await Promise.all(all);
    expect(most).toBe(READS_AT_ONCE);
    expect(began).toBe(all.length * lists);
    // nothing of it is left: the next read begins at once again
    const later = rereadQueries(store, 'wg');
    expect(running).toBe(READS_AT_ONCE);
    for (let next = waiting.shift(); next !== undefined; next = waiting.shift()) {
      next();
      await new Promise((resolve) => setTimeout(resolve, 0));
    }
    await later;
    expect(began).toBe((all.length + 1) * lists);
  });

  it('gives a place to the read that waits longest, whichever call asked for it', async () => {
    // review 2 of DFXswiss/agent#5774: the order among the calls that wait, by which read begins and which call ends
    const store = createStore();
    const runs: { readonly name: string; readonly end: () => void }[] = [];
    const list = (name: string) => () => new Promise<void>((end) => runs.push({ name, end }));
    /** Lets the reads of these places in `runs` end, and what follows them begin. */
    const end = async (...places: number[]) => {
      for (const place of places) runs[place]!.end();
      await new Promise((resolve) => setTimeout(resolve, 0));
    };
    const began = () => runs.map((run) => run.name).join(' ');
    // four lists the page fills by itself, which only a frame reads again, and two the hub orders and filters
    for (const name of ['a', 'b', 'c', 'd']) watchQuery(store, 'wg', list(name), true);
    for (const name of ['e', 'f']) watchQuery(store, 'wg', list(name));
    const done: string[] = [];
    const call = (name: string, reads: Promise<void>) => void reads.then(() => done.push(name));
    call('frame', rereadShown(store, 'wg'));
    call('first change', rereadQueries(store, 'wg'));
    call('second change', rereadQueries(store, 'wg'));
    expect(began()).toBe('a b c d');
    // the first change asked for `e` and `f` before the frame came to them, and the second change after the first
    await end(0, 1);
    expect(began()).toBe('a b c d e f');
    await end(4, 5);
    expect(done).toEqual(['first change']);
    expect(began()).toBe('a b c d e f e f');
    await end(6, 7);
    expect(done).toEqual(['first change', 'second change']);
    expect(began()).toBe('a b c d e f e f e f');
    // the frame's own reads of `e` and `f` come last, and it ends with the last of its lists
    await end(8, 9);
    expect(done).toEqual(['first change', 'second change']);
    await end(2, 3);
    expect(done).toEqual(['first change', 'second change', 'frame']);
    expect(runs).toHaveLength(10);
  });

  it('goes on after a read that rejects, with every place free again', async () => {
    const store = createStore();
    const good = vi.fn(() => Promise.resolve());
    const late = vi.fn(() => new Promise<void>((_resolve, reject) => setTimeout(() => reject(new Error('late')), 0)));
    const failing = [
      vi.fn(() => Promise.reject(new Error('refused'))),
      vi.fn((): Promise<void> => {
        throw new Error('before its first wait');
      }),
      late,
    ];
    watchQuery(store, 'wg', failing[0]!);
    watchQuery(store, 'wg', good);
    watchQuery(store, 'wg', failing[1]!);
    watchQuery(store, 'wg', failing[2]!);
    for (let list = 0; list < READS_AT_ONCE; list += 1) watchQuery(store, 'wg', good);
    // neither call rejects, and the lists after the ones that failed are read
    await expect(rereadShown(store, 'wg')).resolves.toBeUndefined();
    await expect(rereadQueries(store, 'wg')).resolves.toBeUndefined();
    expect(failing.map((read) => read.mock.calls.length)).toEqual([2, 2, 2]);
    expect(good).toHaveBeenCalledTimes(2 * (READS_AT_ONCE + 1));
    // no place is lost with a failure: as many reads as before begin with the next call
    const waiting: (() => void)[] = [];
    const slow = vi.fn(() => new Promise<void>((resolve) => waiting.push(resolve)));
    const shown = [...Array(READS_AT_ONCE + 1).keys()].map(() => watchQuery(store, 'wg', slow, true));
    good.mockClear();
    const reads = rereadShown(store, 'wg');
    await vi.waitFor(() => expect(good).toHaveBeenCalledTimes(READS_AT_ONCE + 1));
    await vi.waitFor(() => expect(slow).toHaveBeenCalledTimes(READS_AT_ONCE));
    shown.forEach((leave) => leave());
    await reads;
  });

  it('ends the reads of a list that left the screen and of a sign-out, and hands their places on at once', async () => {
    const store = createStore();
    const signals: AbortSignal[] = [];
    // reads the hub never answers: nothing but their signal ends them
    const stalled = (signal: AbortSignal) => {
      signals.push(signal);
      return new Promise<void>(() => undefined);
    };
    const home = [...Array(READS_AT_ONCE).keys()].map(() => watchQuery(store, 'wg', stalled, true));
    const frame = rereadShown(store, 'wg');
    expect(signals).toHaveLength(READS_AT_ONCE);
    expect(signals.some((signal) => signal.aborted)).toBe(false);
    // the person goes to another page, whose list is read after a change on it
    const list = vi.fn((_signal: AbortSignal) => Promise.resolve());
    watchQuery(store, 'wg', list);
    home.forEach((leave) => leave());
    expect(signals.every((signal) => signal.aborted)).toBe(true);
    await rereadQueries(store, 'wg');
    expect(list).toHaveBeenCalledTimes(1);
    // the frame's call ends with the reads it began, and the next frame reads the list of the new page
    await frame;
    await rereadShown(store, 'wg');
    expect(list).toHaveBeenCalledTimes(2);
    expect(list.mock.calls.every(([signal]) => !signal.aborted)).toBe(true);
    // a sign-out ends what runs for the person of before, also of a list that stays on the screen
    const kept = watchQuery(store, 'wg', stalled, true);
    const last = rereadShown(store, 'wg');
    await vi.waitFor(() => expect(signals).toHaveLength(READS_AT_ONCE + 1));
    store.reset();
    expect(signals.at(-1)!.aborted).toBe(true);
    await last;
    kept();
  });

  /** A hub that answers the list of everyone when the test says so and never answers a read that may be ended: only
   *  its signal ends that one, as the network layer does (`SignedClient.request`). */
  async function stalling() {
    const t = await taskWorld();
    const signals: AbortSignal[] = [];
    const answers: ((body: unknown) => void)[] = [];
    const asked: string[] = [];
    const request = (method: string, target: string, options: RequestOptions = {}): Promise<unknown> => {
      if (method !== 'GET') return Promise.resolve({ deleted: true });
      if (!target.includes('/pr-links?')) return Promise.reject(new HubError('not_found', 404));
      asked.push(target);
      const { signal } = options;
      if (signal === undefined) return new Promise((resolve) => answers.push(resolve));
      signals.push(signal);
      return new Promise((_resolve, reject) => {
        signal.addEventListener('abort', () => reject(signal.reason as Error));
      });
    };
    return { t, context: { ...t.context, client: { request } }, signals, answers, asked };
  }

  it('lets the read after an unlink run while four reads of the page before are never answered', async () => {
    // review 2 of DFXswiss/agent#5774: the four reads of Home kept every place of the workgroup after the person had
    // left it, so the read after an unlink on the next page waited for answers nobody needed
    const { t, context, signals, answers, asked } = await stalling();
    const tasks = [...Array(READS_AT_ONCE).keys()].map((line) => `0190f000-0000-7000-8000-00000000010${line}`);
    // Home: one list per task line, read again at the frame of the workgroup
    const home = tasks.map((task) =>
      watchQuery(
        t.store,
        t.wg,
        (signal) => loadLinks(context, t.org, t.wg, task, false, { again: true, signal }),
        true,
      ),
    );
    applyFrame(t.store, 'pr_links', { org_id: t.org, wg_id: t.wg }, 0);
    await vi.waitFor(() => expect(asked).toHaveLength(READS_AT_ONCE));
    const lists = () => t.store.getState().pulls.lists;
    expect(tasks.map((task) => lists()[listKey(t.wg, task)]?.status)).toEqual(tasks.map(() => 'loading'));
    // the person goes to the page "Pull Requests" and unlinks a pull request there
    home.forEach((leave) => leave());
    const search = linkSearch({ limit: 10 });
    const leave = watchQuery(t.store, t.wg, () => loadQuery(context, t.org, t.wg, search, 'again'));
    const own: PullLink = {
      wg: t.wg,
      epoch: 1,
      tag: 'tag_1',
      taskId: TASK,
      sessionId: null,
      linkedBy: t.me.id,
      createdAt: '2026-11-24T12:00:00.000Z',
      pull: { repo: 'acme/app', number: 1 },
      code: null,
      outcome: null,
      outcomeAt: null,
    };
    const unlinked = unlinkPull(context, own);
    // its read of the list begins, although none of the four was answered
    await vi.waitFor(() => expect(answers).toHaveLength(1));
    answers[0]!({ items: [], next_cursor: null, total: 0 });
    await unlinked;
    expect(lists()[queryKey(t.wg, search)]).toMatchObject({ status: 'ready', total: 0 });
    // the four requests were cancelled, and their lists say neither that they are read nor that a read failed
    expect(signals.map((signal) => signal.aborted)).toEqual(tasks.map(() => true));
    expect(tasks.map((task) => lists()[listKey(t.wg, task)])).toEqual(tasks.map(() => undefined));
    leave();
  });

  it('leaves a list as it was when its read is ended, with the read before it the newest one again', async () => {
    const { t, context, answers } = await stalling();
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'acme/app', number: 1 } });
    const search = linkSearch({ limit: 10 });
    const list = () => t.store.getState().pulls.lists[queryKey(t.wg, search)];
    // the first read is on its way when a read that may be ended begins, and is ended
    const first = loadQuery(context, t.org, t.wg, search);
    const stop = new AbortController();
    const again = loadQuery(context, t.org, t.wg, search, 'again', true, false, stop.signal);
    stop.abort();
    await again;
    expect(list()).toMatchObject({ status: 'loading', code: null });
    await vi.waitFor(() => expect(answers).toHaveLength(1));
    answers[0]!({ items: [row], next_cursor: null, total: 1 });
    await first;
    expect(list()).toMatchObject({ status: 'ready', total: 1 });
    expect(list()!.ids).toHaveLength(1);
    // a list that was read stays as it was read, and one whose read had failed keeps saying so
    for (const before of ['ready', 'error'] as const) {
      if (before === 'error') {
        const failing = loadQuery(context, t.org, t.wg, search);
        await vi.waitFor(() => expect(answers).toHaveLength(2));
        answers[1]!('no answer of the hub');
        await failing;
      }
      const ended = new AbortController();
      const reads = loadQuery(context, t.org, t.wg, search, 'again', true, false, ended.signal);
      expect(list()!.status).toBe('loading');
      ended.abort();
      await reads;
      expect(list()!.status).toBe(before);
      expect(list()!.ids).toHaveLength(1);
    }
    expect(list()!.code).toBe('unavailable');
  });

  it('leaves no list loading when its read is ended after the read before it has ended without writing', async () => {
    // review 1 of DFXswiss/agent#5825: the ended read put back the state it had found, which was the "loading" of a
    // read that had ended meanwhile, so the list waited for a read that did not exist
    const { t, context, answers } = await stalling();
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'acme/app', number: 1 } });
    const search = linkSearch({ limit: 10 });
    const list = () => t.store.getState().pulls.lists[queryKey(t.wg, search)];
    const answer = { items: [row], next_cursor: null, total: 1 };
    /** The read of the mount is on its way, a frame begins a read that may be ended, the answer of the first one
     *  arrives and is left out because the second one is newer, then the list leaves the screen. */
    const sequence = async () => {
      const asked = answers.length;
      const mount = loadQuery(context, t.org, t.wg, search, 'fresh');
      const stop = new AbortController();
      const frame = loadQuery(context, t.org, t.wg, search, 'again', true, false, stop.signal);
      await vi.waitFor(() => expect(answers).toHaveLength(asked + 1));
      answers[asked]!({ items: [], next_cursor: null, total: 0 });
      await mount;
      expect(list()!.status).toBe('loading');
      stop.abort();
      await frame;
    };
    // a list no read ever wrote is gone again, as before anybody asked for it
    await sequence();
    expect(list()).toBeUndefined();
    // a list that was read says so again, with the rows of that read
    const read = async (body: unknown) => {
      const asked = answers.length;
      const reads = loadQuery(context, t.org, t.wg, search);
      await vi.waitFor(() => expect(answers).toHaveLength(asked + 1));
      answers[asked]!(body);
      await reads;
    };
    await read(answer);
    expect(list()).toMatchObject({ status: 'ready', total: 1 });
    await sequence();
    expect(list()).toMatchObject({ status: 'ready', code: null, total: 1 });
    expect(list()!.ids).toHaveLength(1);
    // and one whose last read failed says that again, with its code
    await read('no answer of the hub');
    expect(list()).toMatchObject({ status: 'error', code: 'unavailable' });
    await sequence();
    expect(list()).toMatchObject({ status: 'error', code: 'unavailable' });
    // the next read is the newest one of the list and writes its answer
    await read(answer);
    expect(list()).toMatchObject({ status: 'ready', code: null, total: 1 });
  });

  it('leaves no list loading when two reads of it are ended in the order they began', async () => {
    const { t, context, signals } = await stalling();
    const task = '0190f000-0000-7000-8000-000000000100';
    const list = () => t.store.getState().pulls.lists[listKey(t.wg, task)];
    // two places on the screen show the list of one task, and a frame reads both again
    const read = (signal: AbortSignal) => loadLinks(context, t.org, t.wg, task, false, { again: true, signal });
    const shown = [watchQuery(t.store, t.wg, read, true), watchQuery(t.store, t.wg, read, true)];
    const frame = rereadShown(t.store, t.wg);
    await vi.waitFor(() => expect(signals).toHaveLength(2));
    expect(list()!.status).toBe('loading');
    // the first one leaves: the read of the second one still runs, so the list is still being read
    shown[0]!();
    await vi.waitFor(() => expect(signals[0]!.aborted).toBe(true));
    expect(signals[1]!.aborted).toBe(false);
    expect(list()!.status).toBe('loading');
    // the second one leaves: no read of the list runs any more
    shown[1]!();
    await frame;
    expect(signals[1]!.aborted).toBe(true);
    await vi.waitFor(() => expect(list()).toBeUndefined());
  });

  /** A hub that answers every list at once, with one row, and the auto-fix of its pull request; while `leaves` is set,
   *  the read is ended right after each answer of a list, when only the rows of the answer are still to be opened. */
  async function opening() {
    const t = await taskWorld();
    setConfig(t.store, { features: { auto_fix_conflicts: true } } as unknown as PlatformConfig);
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'acme/app', number: 1 } });
    const fixes: string[] = [];
    const hub = { leaves: true, stop: new AbortController() };
    const request = (_method: string, target: string): Promise<unknown> => {
      if (!target.includes('/pr-links?')) {
        fixes.push(target);
        return Promise.resolve({ items: [] });
      }
      // no request is left to cancel: the hub has answered
      if (hub.leaves) queueMicrotask(() => hub.stop.abort());
      return Promise.resolve({ items: [row], next_cursor: null, total: 1 });
    };
    return { t, context: { ...t.context, client: { request } }, fixes, hub };
  }

  it('writes no page of a list and reads no auto-fix when its read is ended while its rows are opened', async () => {
    // review 2 of DFXswiss/agent#5825: the signal ended only the request, so a read ended after the hub's answer
    // still wrote its page and began the read of the auto-fix
    const { t, context, fixes, hub } = await opening();
    const list = () => t.store.getState().pulls.lists[listKey(t.wg, TASK)];
    const read = () => loadLinks(context, t.org, t.wg, TASK, false, { autoFix: true, signal: hub.stop.signal });
    await read();
    expect(hub.stop.signal.aborted).toBe(true);
    expect(list()).toBeUndefined();
    expect(fixes).toHaveLength(0);
    // the same read, not ended, writes the page and reads the auto-fix of its row
    hub.leaves = false;
    hub.stop = new AbortController();
    await read();
    expect(list()).toMatchObject({ status: 'ready' });
    expect(list()!.ids).toHaveLength(1);
    expect(fixes).toHaveLength(1);
    // and ended again it leaves the list as that read left it
    hub.leaves = true;
    await read();
    expect(list()).toMatchObject({ status: 'ready' });
    expect(fixes).toHaveLength(1);
  });

  it('writes no page of a query and reads no auto-fix when its read is ended while its rows are opened', async () => {
    const { t, context, fixes, hub } = await opening();
    const search = linkSearch({ limit: 10 });
    const list = () => t.store.getState().pulls.lists[queryKey(t.wg, search)];
    const read = () => loadQuery(context, t.org, t.wg, search, 'first', true, false, hub.stop.signal);
    await read();
    expect(hub.stop.signal.aborted).toBe(true);
    expect(list()).toBeUndefined();
    expect(fixes).toHaveLength(0);
    hub.leaves = false;
    hub.stop = new AbortController();
    await read();
    expect(list()).toMatchObject({ status: 'ready', total: 1 });
    expect(list()!.ids).toHaveLength(1);
    expect(fixes).toHaveLength(1);
    hub.leaves = true;
    await read();
    expect(list()).toMatchObject({ status: 'ready', total: 1 });
    expect(fixes).toHaveLength(1);
  });

  it('reads a list again for the place that stayed when its last read is ended after an answer was left out', async () => {
    // review 1 of DFXswiss/agent#5877: two places show one list, a frame reads it for each, the answer of the first
    // read is left out for the second one, and the second place leaves before its answer - the place that stayed
    // showed what it had shown before the frame until the next one
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'acme/app', number: 1 } });
    const asked: { readonly answer: (body: unknown) => void; readonly signal: AbortSignal | undefined }[] = [];
    const request = (_method: string, _target: string, options: RequestOptions = {}): Promise<unknown> =>
      new Promise((resolve, reject) => {
        const { signal } = options;
        asked.push({ answer: resolve, signal });
        signal?.addEventListener('abort', () => reject(signal.reason as Error));
      });
    const context = { ...t.context, client: { request } };
    const search = linkSearch({ limit: 10 });
    const key = queryKey(t.wg, search);
    const list = () => t.store.getState().pulls.lists[key];
    const ends: unknown[] = [];
    const read = async (signal: AbortSignal) => {
      const end = await loadQuery(context, t.org, t.wg, search, 'again', true, false, signal);
      ends.push(end);
      return end;
    };
    const answer = { items: [row], next_cursor: null, total: 1 };
    const stays = watchQuery(t.store, t.wg, read);
    const leaves = watchQuery(t.store, t.wg, read);
    const frame = rereadShown(t.store, t.wg);
    await vi.waitFor(() => expect(asked).toHaveLength(2));
    asked[0]!.answer(answer);
    await vi.waitFor(() => expect(ends).toEqual([{ list: key, end: 'overtaken' }]));
    expect(list()!.status).toBe('loading');
    leaves();
    await frame;
    expect(asked[1]!.signal!.aborted).toBe(true);
    // the list is read once more for the place that stayed, with a signal of its own, and shows the hub's answer
    await vi.waitFor(() => expect(asked).toHaveLength(3));
    expect(ends[1]).toEqual({ list: key, end: 'unread' });
    expect(asked[2]!.signal!.aborted).toBe(false);
    asked[2]!.answer(answer);
    await vi.waitFor(() => expect(list()).toMatchObject({ status: 'ready', total: 1 }));
    expect(list()!.ids).toHaveLength(1);
    // that read is ended like every other when its place leaves, and begins no further one: it says that the list
    // still shows nothing of the hub's answer, and no place is left whose answer was left out
    const other = watchQuery(t.store, t.wg, read);
    const next = rereadShown(t.store, t.wg);
    await vi.waitFor(() => expect(asked).toHaveLength(5));
    asked[3]!.answer(answer);
    await vi.waitFor(() => expect(ends).toHaveLength(4));
    expect(ends[3]).toEqual({ list: key, end: 'overtaken' });
    other();
    await next;
    await vi.waitFor(() => expect(asked).toHaveLength(6));
    stays();
    expect(asked[5]!.signal!.aborted).toBe(true);
    await vi.waitFor(() => expect(ends).toHaveLength(6));
    expect(ends.slice(4)).toEqual([
      { list: key, end: 'unread' },
      { list: key, end: 'unread' },
    ]);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(asked).toHaveLength(6);
    expect(list()).toMatchObject({ status: 'ready', total: 1 });
  });

  /** A hub that answers or fails each read of a list when the test says so and ends one whose signal is aborted, and
   *  the places that show one list: each read of a place says how it ended (`ends`, in the order the reads ended). */
  async function asking() {
    const t = await taskWorld();
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'acme/app', number: 1 } });
    const asked: {
      readonly answer: (body: unknown) => void;
      readonly fail: (error: Error) => void;
      readonly signal: AbortSignal | undefined;
    }[] = [];
    const request = (_method: string, _target: string, options: RequestOptions = {}): Promise<unknown> =>
      new Promise((resolve, reject) => {
        const { signal } = options;
        asked.push({ answer: resolve, fail: reject, signal });
        signal?.addEventListener('abort', () => reject(signal.reason as Error));
      });
    const context = { ...t.context, client: { request } };
    const ends: unknown[] = [];
    /** A place that shows the list `load` reads. */
    const place = (load: (signal: AbortSignal) => Promise<unknown>) =>
      watchQuery(t.store, t.wg, async (signal) => {
        const end = await load(signal);
        ends.push(end);
        return end;
      });
    return { t, context, asked, ends, place, answer: { items: [row], next_cursor: null, total: 1 } };
  }

  it('reads a list for every place whose answer was left out, also when the place read first leaves meanwhile', async () => {
    // review 1 of DFXswiss/agent#5877: three places show one list, two answers are left out, the third place leaves,
    // and the first one leaves while the list is read again for it - the second one got no read
    const { t, context, asked, ends, place, answer } = await asking();
    const search = linkSearch({ limit: 10 });
    const key = queryKey(t.wg, search);
    const list = () => t.store.getState().pulls.lists[key];
    const load = (signal: AbortSignal) => loadQuery(context, t.org, t.wg, search, 'again', true, false, signal);
    const [first, second, third] = [place(load), place(load), place(load)];
    const frame = rereadShown(t.store, t.wg);
    await vi.waitFor(() => expect(asked).toHaveLength(3));
    asked[0]!.answer(answer);
    await vi.waitFor(() => expect(ends).toHaveLength(1));
    asked[1]!.answer(answer);
    await vi.waitFor(() => expect(ends).toHaveLength(2));
    expect(ends).toEqual([
      { list: key, end: 'overtaken' },
      { list: key, end: 'overtaken' },
    ]);
    expect(list()!.status).toBe('loading');
    third();
    await frame;
    // the list is read again for the first place, which leaves before the hub answers
    await vi.waitFor(() => expect(asked).toHaveLength(4));
    first();
    expect(asked[3]!.signal!.aborted).toBe(true);
    // so it is read for the second one, whose answer was left out as well, and that read writes the list
    await vi.waitFor(() => expect(asked).toHaveLength(5));
    expect(ends.slice(2)).toEqual([
      { list: key, end: 'unread' },
      { list: key, end: 'unread' },
    ]);
    expect(asked[4]!.signal!.aborted).toBe(false);
    asked[4]!.answer(answer);
    await vi.waitFor(() => expect(list()).toMatchObject({ status: 'ready', total: 1 }));
    expect(list()!.ids).toHaveLength(1);
    // one read for each answer that was left out at most, and none by itself after the list was written
    await vi.waitFor(() => expect(ends).toHaveLength(5));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(asked).toHaveLength(5);
    second();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(asked).toHaveLength(5);
  });

  it('reads a list again for the place that stayed when the read left out had failed instead of answering', async () => {
    // review 1 of DFXswiss/agent#5877: a failure of a read that a newer one overtook was left out without a word, so
    // the place that stayed kept what it had shown before when the newer read was ended
    const { t, context, asked, ends, place, answer } = await asking();
    const lists = () => t.store.getState().pulls.lists;
    const search = linkSearch({ limit: 10 });
    const reads = {
      [queryKey(t.wg, search)]: (signal: AbortSignal) =>
        loadQuery(context, t.org, t.wg, search, 'again', true, false, signal),
      [listKey(t.wg, TASK)]: (signal: AbortSignal) =>
        loadLinks(context, t.org, t.wg, TASK, false, { again: true, signal }),
    };
    for (const [key, load] of Object.entries(reads)) {
      const from = asked.length;
      const stays = place(load);
      const leaves = place(load);
      const frame = rereadShown(t.store, t.wg);
      await vi.waitFor(() => expect(asked).toHaveLength(from + 2));
      const before = ends.length;
      asked[from]!.fail(new HubError('unavailable', 503));
      await vi.waitFor(() => expect(ends).toHaveLength(before + 1));
      // the failure of the read that was overtaken is not written, and the list knows that it was left out
      expect(ends[before]).toEqual({ list: key, end: 'overtaken' });
      expect(lists()[key]).toMatchObject({ status: 'loading', code: null });
      leaves();
      await frame;
      expect(asked[from + 1]!.signal!.aborted).toBe(true);
      await vi.waitFor(() => expect(asked).toHaveLength(from + 3));
      expect(ends[before + 1]).toEqual({ list: key, end: 'unread' });
      asked[from + 2]!.answer(answer);
      await vi.waitFor(() => expect(lists()[key]).toMatchObject({ status: 'ready', code: null }));
      expect(lists()[key]!.ids).toHaveLength(1);
      await vi.waitFor(() => expect(ends).toHaveLength(before + 3));
      stays();
    }
  });

  it('reads the list of a task again for the place that stayed when its last read is ended', async () => {
    // review 1 of DFXswiss/agent#5877: `loadLinks`, the read of the lists of a task line, says by itself how it ended
    // and had no test of two places on one list
    const { t, context, asked, ends, place, answer } = await asking();
    const key = listKey(t.wg, TASK);
    const list = () => t.store.getState().pulls.lists[key];
    const load = (signal: AbortSignal) => loadLinks(context, t.org, t.wg, TASK, false, { again: true, signal });
    const stays = place(load);
    const leaves = place(load);
    const frame = rereadShown(t.store, t.wg);
    await vi.waitFor(() => expect(asked).toHaveLength(2));
    asked[0]!.answer(answer);
    await vi.waitFor(() => expect(ends).toEqual([{ list: key, end: 'overtaken' }]));
    expect(list()!.status).toBe('loading');
    leaves();
    await frame;
    expect(asked[1]!.signal!.aborted).toBe(true);
    // no list nobody wrote is left behind: it is read once more for the place that stayed, and shows the answer
    await vi.waitFor(() => expect(asked).toHaveLength(3));
    expect(ends[1]).toEqual({ list: key, end: 'unread' });
    expect(asked[2]!.signal!.aborted).toBe(false);
    asked[2]!.answer(answer);
    await vi.waitFor(() => expect(list()).toMatchObject({ status: 'ready' }));
    expect(list()!.ids).toHaveLength(1);
    await vi.waitFor(() => expect(ends).toHaveLength(3));
    expect(ends[2]).toBeUndefined();
    // the read that wrote is ended like every other one when its place leaves, and nothing is read by itself
    stays();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(asked).toHaveLength(3);
  });

  /** A list on the screen with the link `a`, whose reason the hub stored as `unread`, and the hub's side of it. */
  async function reasons() {
    const t = await taskWorld();
    const since = '2026-12-05T08:00:00.000Z';
    const untold = (value: string) => ({ since, basis: 'read', reason: value });
    const watch = { state: 'clean', checked_at: since, conflict_since: null, told_at: null, current: true };
    const [a, b] = await Promise.all(
      [1, 2].map((number) => sealedRow(t, { task: TASK, ref: { repo: 'acme/app', number } })),
    );
    const answer = (reason: string) => ({ items: [{ ...a!, watch, untold: untold(reason) }, b], next_cursor: null });
    const waiting: ((value: unknown) => void)[] = [];
    let first = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => {
      if (!first) return new Promise((resolve) => waiting.push(resolve));
      first = false;
      return answer('unread');
    });
    const search = linkSearch({ limit: 10 });
    const read = (mode: QueryRead) => loadQuery(t.context, t.org, t.wg, search, mode);
    await read('first');
    const leave = watchQuery(t.store, t.wg, () => read('again'));
    return {
      leave,
      reason: () =>
        t.store.getState().pulls.links[linkId(t.wg, a!.epoch as number, a!.tag as string)]!.untold?.reason ?? null,
      /** The hub's answer of the read that waits longest. */
      answers: async (reason: string) => {
        await vi.waitFor(() => expect(waiting).not.toHaveLength(0));
        waiting.shift()!(answer(reason));
        const list = () => t.store.getState().pulls.lists[queryKey(t.wg, search)]!;
        await vi.waitFor(() => expect(list().status).toBe('ready'));
      },
      /** The frame after a commit that stored something of the workgroup's links. */
      stored: () => applyFrame(t.store, 'pr_links', { org_id: t.org, wg_id: t.wg }, 0),
      frame: (reason: string | null, checked = true) => {
        const says = { watch: checked ? watch : null, untold: reason === null ? null : untold(reason) };
        applyFrame(t.store, 'pr_watch', { wg_id: t.wg, epoch: a!.epoch, tag: a!.tag, ...says }, 0);
      },
    };
  }

  it('shows the stored reason in the end when a read another link began still answers the one before', async () => {
    const { leave, reason, answers, stored, frame } = await reasons();
    frame('pending');
    expect(reason()).toBe('pending');
    // the other link's change is stored first: its read answers this one as it was
    stored();
    await answers('unread');
    expect(reason()).toBe('unread');
    // the commit that stores the new reason sends the frame as well
    stored();
    await answers('pending');
    expect(reason()).toBe('pending');
    leave();
  });

  it.each([
    ['of the same check', 'reader', true],
    ['of no check', 'reader', false],
    ['that clears the check and its reason', null, false],
  ] as const)('shows the stored reason over a late frame %s during the read', async (_what, late, same) => {
    const { leave, reason, answers, stored, frame } = await reasons();
    stored();
    frame(late, same);
    expect(reason()).toBe(late);
    await answers('pending');
    expect(reason()).toBe('pending');
    leave();
  });

  it('keeps the row of the read that began later when a read of another list answers after it', async () => {
    // review 2 of DFXswiss/agent#4630: the newest read was known per list alone, so the slow first read of one list
    // put its older answer over the row that the read of another list, begun at the frame `pr_links`, had brought
    const t = await taskWorld();
    const since = '2026-12-05T08:00:00.000Z';
    const watch = { state: 'clean', checked_at: since, conflict_since: null, told_at: null, current: true };
    const row = await sealedRow(t, { task: TASK, ref: { repo: 'acme/app', number: 1 } });
    const id = linkId(t.wg, row.epoch as number, row.tag as string);
    const answer = (reason: string) => ({
      items: [{ ...row, watch, untold: { since, basis: 'read', reason } }],
      next_cursor: null,
    });
    // the hub's answers wait, each under the person its list asks for ('' for the list of everyone)
    const waiting = new Map<string, (value: unknown) => void>();
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      const person = new URLSearchParams(target.split('?')[1]).get('person') ?? '';
      return new Promise((resolve) => waiting.set(person, resolve));
    });
    const [everyone, mine] = [linkSearch({ limit: 10 }), linkSearch({ person: 'p', limit: 10 })];
    const reason = () => t.store.getState().pulls.links[id]?.untold?.reason ?? null;
    const list = (search: string) => t.store.getState().pulls.lists[queryKey(t.wg, search)]!;
    const answers = async (person: string, says: string) => {
      await vi.waitFor(() => expect(waiting.has(person)).toBe(true));
      waiting.get(person)!(answer(says));
      waiting.delete(person);
    };
    // the list of everyone is read first and answers last, with the row as it was before the other read began
    const slow = loadQuery(t.context, t.org, t.wg, everyone);
    const later = loadQuery(t.context, t.org, t.wg, mine);
    await answers('p', 'pending');
    await later;
    expect(reason()).toBe('pending');
    await answers('', 'unread');
    await slow;
    expect(reason()).toBe('pending');
    // the slow list is the one its own read answered, with the shared row in it
    expect(list(everyone)).toMatchObject({ status: 'ready', ids: [id] });
    expect(list(mine)).toMatchObject({ status: 'ready', ids: [id] });
    // a read that begins after both is the newest word again, of whichever list
    const again = loadQuery(t.context, t.org, t.wg, everyone, 'again');
    await answers('', 'reader');
    await again;
    expect(reason()).toBe('reader');
  });

  it('keeps the total of the hub as it answers it, also against the rows, and none where the hub stores none', async () => {
    const t = await taskWorld();
    const search = linkSearch({ limit: 10 });
    const list = () => t.store.getState().pulls.lists[queryKey(t.wg, search)];
    const totals: (number | undefined)[] = [];
    for (const total of [69, 123_456, undefined]) {
      t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: 'c', total }));
      await loadQuery(t.context, t.org, t.wg, search);
      expect(list()).toMatchObject({ status: 'ready', nextCursor: 'c' });
      totals.push(list()?.total);
    }
    expect(totals).toEqual([69, 123_456, undefined]);
    // absent says that none is stored: null is no form of the answer
    for (const total of [null, -1, 1.5, '3']) {
      t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: 'c', total }));
      await loadQuery(t.context, t.org, t.wg, search);
      expect(list()).toMatchObject({ status: 'error', code: 'unavailable' });
    }
  });

  it('reads a list without its order from a hub that does not know one', async () => {
    const t = await taskWorld();
    const asked: (string | null)[] = [];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      const sort = new URLSearchParams(target.split('?')[1]).get('sort');
      asked.push(sort);
      if (sort !== null) throw new HubError('request_invalid', 400, { pointers: ['/sort'] });
      return { items: [], next_cursor: null };
    });
    const search = 'sort=oldest&limit=10';
    await loadQuery(t.context, t.org, t.wg, search, 'first', true, true);
    expect(asked).toEqual(['oldest', null]);
    expect(t.store.getState().pulls.lists[queryKey(t.wg, search)]).toMatchObject({ status: 'ready', viewed: false });
  });

  it('reads as many pages again as the list holds, and shows them at once', async () => {
    const t = await taskWorld();
    const rows = await Promise.all(
      [1, 2, 3, 4, 5].map((number) => sealedRow(t, { task: TASK, ref: { repo: 'acme/app', number } })),
    );
    // the hub's list: pages of two, the cursor is the place of the next row
    let hub = rows;
    const asked: (string | null)[] = [];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      const cursor = new URLSearchParams(target.split('?')[1]).get('cursor');
      asked.push(cursor);
      const from = Number(cursor ?? 0);
      const next = from + 2 < hub.length ? String(from + 2) : null;
      return { items: hub.slice(from, from + 2), next_cursor: next, total: hub.length };
    });
    const search = linkSearch({ limit: 2 });
    const list = () => t.store.getState().pulls.lists[queryKey(t.wg, search)]!;
    const read = (mode: QueryRead) => loadQuery(t.context, t.org, t.wg, search, mode);
    await read('again');
    expect(asked.splice(0)).toEqual([null]);
    await read('next');
    expect(asked.splice(0)).toEqual(['2']);
    const before = list().ids;
    expect(before).toHaveLength(4);
    // one of them is unlinked: the reader keeps both pages, and the list goes on after them
    hub = rows.slice(1);
    const lengths = new Set<number>();
    const forget = t.store.subscribe(() => lengths.add(list().ids.length));
    await read('again');
    forget();
    expect(asked.splice(0)).toEqual([null, '2']);
    expect(list()).toMatchObject({ nextCursor: null, total: 4, status: 'ready' });
    expect(list().ids).toEqual([...before.slice(1), expect.any(String)]);
    expect([...lengths]).toEqual([4]);
    // a list that got shorter ends where the hub ends
    hub = rows.slice(4);
    await read('again');
    expect(asked.splice(0)).toEqual([null]);
    expect(list().ids).toHaveLength(1);
  });

  it('drops the pages of a read that a newer one overtook, and keeps the rows when a further page fails', async () => {
    const t = await taskWorld();
    const rows = await Promise.all(
      [1, 2, 3].map((number) => sealedRow(t, { task: TASK, ref: { repo: 'acme/app', number } })),
    );
    const search = linkSearch({ limit: 1 });
    const list = () => t.store.getState().pulls.lists[queryKey(t.wg, search)]!;
    const read = (mode: QueryRead) => loadQuery(t.context, t.org, t.wg, search, mode);
    let further: () => Promise<unknown> = async () => undefined;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, async (_body, target) => {
      const from = Number(new URLSearchParams(target.split('?')[1]).get('cursor') ?? 0);
      if (from > 0) await further();
      return { items: [rows[from]], next_cursor: from < 2 ? String(from + 1) : null, total: 3 };
    });
    await read('first');
    await read('next');
    expect(list().ids).toHaveLength(2);
    // the page is opened anew while its further page is read again
    further = () => read('first');
    await read('again');
    expect(list()).toMatchObject({ nextCursor: '1', status: 'ready' });
    expect(list().ids).toHaveLength(1);
    further = async () => undefined;
    await read('next');
    further = () => Promise.reject(new HubError('unavailable', 503));
    await read('again');
    expect(list()).toMatchObject({ status: 'error', code: 'unavailable' });
    expect(list().ids).toHaveLength(2);
  });

  it('reads no further page of a list not read yet, and none past the last one', async () => {
    const t = await taskWorld();
    const route = `GET /v1/workgroups/${t.wg}/pr-links`;
    t.client.on(route, () => ({ items: [], next_cursor: null, total: 0 }));
    const search = linkSearch({ limit: 10 });
    await loadQuery(t.context, t.org, t.wg, search, 'next');
    expect(t.store.getState().pulls.lists[queryKey(t.wg, search)]).toBeUndefined();
    expect(t.client.of(route)).toHaveLength(0);
    await loadQuery(t.context, t.org, t.wg, search);
    await loadQuery(t.context, t.org, t.wg, search, 'next');
    expect(t.client.of(route)).toHaveLength(1);
  });

  it('reads nothing for a store without a list on the screen', async () => {
    await expect(rereadQueries(createStore(), 'wg')).resolves.toBeUndefined();
    await expect(rereadShown(createStore(), 'wg')).resolves.toBeUndefined();
  });
});
