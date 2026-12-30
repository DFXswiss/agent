// The search and the orders of a list page whose rows are the monitoring tree (`tree.ts`): the entries of the list are
// the rows of one level, each with its children below it. The search looks through what an entry's own row says, never
// through its children, of which the page may hold the first ones only, and an entry stays or goes with all of its rows.
// An order moves whole entries. A row above that level (the session whose work VMs are listed) is the head of the list:
// it stands first in every order, and while any entry is found.
import '../../../core/i18n/lazy/calm';
import '../../../core/i18n/lazy/monitoring';
import '../../../core/i18n/lazy/names';
import { useCallback, useMemo } from 'react';
import type { SortDef } from '../../calm/FullListPage';
import { byText } from '../../calm/orders';
import { useI18n } from '../../i18n';
import { type ListOrders, type Paging, useListSorts } from '../task/work/sorts';
import { rowKey, type TreeRow } from './tree';

type Translate = ReturnType<typeof useI18n>['t'];

/** What the row of an entry says of it: its name and what the row names beside it. */
export function treeText(t: Translate, row: TreeRow): string {
  switch (row.kind) {
    case 'vm': {
      const { vm_id, wg_id, state } = row.item;
      const workgroup = wg_id === null ? '' : (row.wgName ?? t('monitoring.wg.unnamed'));
      return [vm_id, workgroup, t(`monitoring.vm-state.${state}`)].join(' ');
    }
    case 'session':
      return [row.title ?? t('names.task.unknown'), t(`task.state.${row.item.state}`)].join(' ');
    case 'workvm':
      return [t('monitoring.workvm'), row.item.workvm_id, row.item.state].join(' ');
    // a note or a link below an entry is no entry
    default:
      return '';
  }
}

/** The name an entry is ordered by; a session has the title of its task, '' while none is known. */
export function treeName(row: TreeRow): string {
  if (row.kind === 'vm') return row.item.vm_id;
  return row.kind === 'session' ? (row.title ?? '') : '';
}

interface Place {
  /** The number of the row's entry in the hub's order, -1 for the head of the list. */
  readonly entry: number;
  readonly index: number;
  /** The row of the entry itself. */
  readonly row: TreeRow;
}

/** The place of every row by its key, and the rows of the entries. */
function placesOf(items: readonly TreeRow[], level: number) {
  const entries: TreeRow[] = [];
  const places = new Map<string, Place>();
  items.forEach((row, index) => {
    if (row.level === level) entries.push(row);
    const entry = row.level < level ? -1 : entries.length - 1;
    places.set(rowKey(row), { entry, index, row: entries[entry] ?? row });
  });
  return { entries, places };
}

/** `level`: the level of the entries; `given` and `back`: the hub's order and its reverse; `named`: also by name. */
export function useTreeList(
  items: readonly TreeRow[],
  level: number,
  { given, back, named }: Required<Pick<ListOrders<TreeRow>, 'given' | 'back'>> & { readonly named: boolean },
  paging: Paging,
): { readonly text: (row: TreeRow) => string; readonly sorts: readonly SortDef<TreeRow>[] } {
  const { t, locale } = useI18n();
  const { entries, places } = useMemo(() => placesOf(items, level), [items, level]);
  const place = (row: TreeRow): Place => places.get(rowKey(row))!;
  const moved = (order: (a: Place, b: Place) => number) => (a: TreeRow, b: TreeRow) => {
    const [one, other] = [place(a), place(b)];
    if (one.entry === other.entry) return one.index - other.index;
    if (one.entry < 0 || other.entry < 0) return one.entry - other.entry;
    // two entries of the same name keep the hub's order, so the rows of each stay together
    return order(one, other) || one.entry - other.entry;
  };
  const byName = byText(({ row }: Place) => treeName(row), locale);
  const others: SortDef<TreeRow>[] = [
    {
      id: back === true ? 'oldest' : 'reverse',
      label: typeof back === 'object' ? back.label : t('calm.list.sort.oldest'),
      compare: moved((one, other) => other.entry - one.entry),
    },
    ...(named ? [{ id: 'name', label: t('calm.list.sort.name'), compare: moved(byName) }] : []),
  ];
  const sorts = useListSorts(items, rowKey, { given, others }, paging);
  const text = useCallback(
    (row: TreeRow): string => {
      const { entry, row: own } = places.get(rowKey(row))!;
      return entry < 0 ? entries.map((found) => treeText(t, found)).join('\n') : treeText(t, own);
    },
    [t, entries, places],
  );
  return { text, sorts };
}
