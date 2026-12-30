// The search and the orders of a list page whose rows are the monitoring tree
// (`src/ui/screens/monitoring/tree-list.ts`): the entries of one level move and are found with all of their rows, the
// row above them stays the head of the list, and any order but the hub's reads the list to its end.
import { renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { I18nProvider } from '../../src/ui/i18n';
import type { TreeRow } from '../../src/ui/screens/monitoring/tree';
import { treeName, treeText, useTreeList } from '../../src/ui/screens/monitoring/tree-list';

const EN = createI18n('en');

const vm = (id: string, extra: Record<string, unknown> = {}, wgName: string | null = null) =>
  ({
    kind: 'vm',
    key: `v ${id}`,
    level: 0,
    item: { vm_id: id, wg_id: null, state: 'running', ...extra },
    wgName,
  }) as unknown as TreeRow;
const session = (id: string, title: string | null, level = 0) =>
  ({ kind: 'session', key: `s ${id}`, level, item: { session_id: id, state: 'idle' }, title }) as unknown as TreeRow;
const work = (id: string, level = 1) =>
  ({ kind: 'workvm', key: `w ${id}`, level, item: { workvm_id: id, state: 'running' } }) as unknown as TreeRow;
const link = (id: string) => ({ kind: 'all', key: `a ${id}`, level: 1, total: 11, to: '/vms' }) as TreeRow;

const IDLE = { hasMore: false, loading: false, failed: false, loadMore: () => undefined };

function list(
  items: readonly TreeRow[],
  level = 0,
  orders: Parameters<typeof useTreeList>[2] = { given: 'newest', back: true, named: true },
  paging = IDLE,
  address = '/list',
) {
  const { result } = renderHook(() => useTreeList(items, level, orders, paging), {
    wrapper: ({ children }: { readonly children: ReactNode }) => (
      <MemoryRouter initialEntries={[address]}>
        <I18nProvider value={EN}>{children}</I18nProvider>
      </MemoryRouter>
    ),
  });
  const { text, sorts } = result.current;
  return {
    text,
    ids: sorts.map(({ id }) => id),
    labels: sorts.map(({ label }) => label),
    order: (id: string) => [...items].sort(sorts.find((sort) => sort.id === id)!.compare).map((row) => row.key),
    find: (word: string) => items.filter((row) => text(row).toLowerCase().includes(word)).map((row) => row.key),
  };
}

describe('the words of a row of the monitoring tree', () => {
  it('names a VM with its workgroup and state, a session by its task, and a work VM', () => {
    const text = (row: TreeRow) => treeText(EN.t, row);
    expect(text(vm('vm-1'))).toBe(`vm-1  ${EN.t('monitoring.vm-state.running')}`);
    expect(text(vm('vm-1', { wg_id: 'wg' }, 'Payments'))).toContain('vm-1 Payments ');
    expect(text(vm('vm-1', { wg_id: 'wg' }))).toContain(EN.t('monitoring.wg.unnamed'));
    expect(text(session('s', 'Build it'))).toBe(`Build it ${EN.t('task.state.idle')}`);
    expect(text(session('s', null))).toContain(EN.t('names.task.unknown'));
    expect(text(work('wvm-1'))).toBe(`${EN.t('monitoring.workvm')} wvm-1 running`);
    // a link below an entry is no entry
    expect(text(link('x'))).toBe('');
  });

  it('orders a VM by its ID, a session by its title, and gives every other row no name', () => {
    expect([vm('vm-1'), session('s', 'Build it'), session('t', null), work('w')].map(treeName)).toEqual([
      'vm-1',
      'Build it',
      '',
      '',
    ]);
  });
});

describe('a list page of the monitoring tree', () => {
  // two entries of the same name, each with rows of its own, and one without a name
  const items = [
    session('1', 'Same'),
    work('b1'),
    session('2', null),
    session('3', 'Same'),
    work('b3'),
    link('3'),
    vm('early'),
  ];

  it('moves every entry with all of its rows', () => {
    const { ids, order } = list(items);
    expect(ids).toEqual(['newest', 'oldest', 'name']);
    const given = items.map((row) => row.key);
    expect(order('newest')).toEqual(given);
    expect(order('oldest')).toEqual(['v early', 's 3', 'w b3', 'a 3', 's 2', 's 1', 'w b1']);
    // of one name in the hub's order, the one without a name last
    expect(order('name')).toEqual(['v early', 's 1', 'w b1', 's 3', 'w b3', 'a 3', 's 2']);
  });

  it('finds an entry by what its own row says, with all of its rows, never by a row below it', () => {
    const { find } = list(items);
    expect(find('same')).toEqual(['s 1', 'w b1', 's 3', 'w b3', 'a 3']);
    expect(find('b1')).toEqual([]);
  });

  it('keeps the row above the entries first in every order, and while any of them is found', () => {
    const head = session('0', 'Build it');
    const { ids, labels, order, find } = list([head, work('w1'), work('w2')], 1, {
      given: { label: 'By ID' },
      back: { label: 'By ID, reversed' },
      named: false,
    });
    expect([ids, labels]).toEqual([
      ['given', 'reverse'],
      ['By ID', 'By ID, reversed'],
    ]);
    expect(order('reverse')).toEqual(['s 0', 'w w2', 'w w1']);
    expect(find('w2')).toEqual(['s 0', 'w w2']);
    // the head is no entry: its own words find nothing
    expect(find('build')).toEqual([]);
  });

  it('reads the list to its end for every order but the one of the hub', () => {
    const loadMore = vi.fn();
    const paging = { ...IDLE, hasMore: true, loadMore };
    list(items, 0, { given: 'newest', back: true, named: true }, paging, '/list?sort=newest');
    expect(loadMore).not.toHaveBeenCalled();
    list(items, 0, { given: 'newest', back: true, named: true }, paging, '/list?sort=name');
    expect(loadMore).toHaveBeenCalledTimes(1);
  });
});
