// The query of a list of linked pull requests (`core/pulls/queries.ts`): what each list asks the hub for, its key in the
// store, and which lists are read again after a change of a link.
import { describe, expect, it, vi } from 'vitest';
import { applyFrame } from '../../../src/core/net/frames';
import { HubError } from '../../../src/core/net/signedFetch';
import { loadQuery, type QueryRead } from '../../../src/core/pulls/links';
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
import { linkId } from '../../../src/core/pulls/state';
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
    let further: () => Promise<void> = async () => undefined;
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
