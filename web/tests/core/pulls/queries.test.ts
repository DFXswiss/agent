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
  rereadQueries,
  rereadShown,
  watchQuery,
} from '../../../src/core/pulls/queries';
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
    // the first read begins with the frame itself, with no timer before it
    changed();
    expect(order).toEqual(['list']);
    changed();
    connect();
    changed();
    await next();
    expect(order).toEqual(['list', 'beside']);
    await next();
    expect(order.splice(0)).toEqual(['list', 'beside', 'list']);
    await next();
    await next();
    expect(order.splice(0)).toEqual(['beside']);
    // a new connection alone
    connect();
    expect(order.splice(0)).toEqual(['list']);
    await next();
    await next();
    expect(order.splice(0)).toEqual(['beside']);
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
