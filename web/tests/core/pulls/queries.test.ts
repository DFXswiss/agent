// The query of a list of linked pull requests (`core/pulls/queries.ts`): what each list asks the hub for, its key in the
// store, and which lists are read again after a change of a link.
import { describe, expect, it, vi } from 'vitest';
import { LINKS_COUNTED, loadQuery } from '../../../src/core/pulls/links';
import { LINK_SORTS, linkSearch, linkSort, queryKey, rereadQueries, watchQuery } from '../../../src/core/pulls/queries';
import type { Store } from '../../../src/core/store/store';
import { taskWorld } from '../tasks/world';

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
    expect(linkSort('')).toBe(LINK_SORTS[0]);
    expect(linkSort('unknown')).toBe(LINK_SORTS[0]);
    expect(linkSort('oldest')).toBe('oldest');
  });
});

describe('the lists on the screen', () => {
  it('reads those of the workgroup again, and none that left the screen', async () => {
    const store = {} as Store;
    const [mine, other, gone] = [vi.fn(), vi.fn(), vi.fn()].map((read) => read.mockResolvedValue(undefined));
    watchQuery(store, 'wg', mine!);
    watchQuery(store, 'other', other!);
    watchQuery(store, 'wg', gone!)();
    await rereadQueries(store, 'wg');
    expect(mine).toHaveBeenCalledTimes(1);
    expect(other).not.toHaveBeenCalled();
    expect(gone).not.toHaveBeenCalled();
  });

  it('keeps the total of the hub, also the one that says more than the bound of its count', async () => {
    const t = await taskWorld();
    const search = linkSearch({ limit: 10 });
    const totals: (number | undefined)[] = [];
    for (const total of [LINKS_COUNTED, LINKS_COUNTED + 1]) {
      t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: 'c', total }));
      await loadQuery(t.context, t.org, t.wg, search);
      totals.push(t.store.getState().pulls.lists[queryKey(t.wg, search)]?.total);
    }
    expect(totals).toEqual([LINKS_COUNTED, LINKS_COUNTED + 1]);
  });

  it('reads nothing for a store without a list on the screen', async () => {
    await expect(rereadQueries({} as Store, 'wg')).resolves.toBeUndefined();
  });
});
