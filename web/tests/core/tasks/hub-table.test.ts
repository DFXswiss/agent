// U-WEB-hub-table (ADR-906 section 6, invariant 7; WM-25a): the table's sorts and ranges over values the hub holds as
// the hub part of a query - the order and the clauses of the tree, the parameter of the list, the order a list key
// names, and the merge of the workgroups' lists in that order, as the hub orders.
import { describe, expect, it } from 'vitest';
import { filterKey, hubQueryOf, parseFilter, queryOrderOf, withQuery } from '../../../src/core/tasks/filters';
import { comesAfterInOrder, type Item, type ResolvedOrder, sortRows } from '../../../src/core/query/plan';
import { listPage, taskList, type TaskRow } from '../../../src/core/store/slices/tasks';
import { overview } from '../../../src/core/tasks/overview';
import { listTarget } from '../../../src/core/tasks/list';
import { countsTarget } from '../../../src/core/tasks/counts';
import { taskRow, taskWorld } from './world';
import {
  type ColumnFilter,
  HUB_RANGE_FIELDS,
  HUB_SORT_FIELDS,
  hubRange,
  hubRangeClauses,
  hubSortOf,
  withTableQuery,
} from '../../../src/core/tasks/table';

const range = (column: string, min: string, max: string): ColumnFilter => ({ column, kind: 'range', min, max });

describe('the hub order of the table', () => {
  it('orders by the number, the urgency, the creation and the last activity in either direction', () => {
    expect(HUB_SORT_FIELDS).toEqual({ number: 'number', urgency: 'priority', created: 'created', activity: 'updated' });
    expect(hubSortOf({ column: 'number', direction: 'asc' })).toEqual({ field: 'number', dir: 'asc' });
    expect(hubSortOf({ column: 'activity', direction: 'desc' })).toEqual({ field: 'updated', dir: 'desc' });
    expect(hubSortOf({ column: 'urgency', direction: 'asc' })).toEqual({ field: 'priority', dir: 'asc' });
    // a sealed value and a column the hub does not order by stay the browser's
    expect(hubSortOf({ column: 'title', direction: 'asc' })).toBeNull();
    expect(hubSortOf({ column: 'status', direction: 'desc' })).toBeNull();
    expect(hubSortOf(null)).toBeNull();
  });
});

describe('the hub ranges of the table', () => {
  it('sends the ranges of the number, the creation and the last activity as clauses, never a range with a problem', () => {
    expect(HUB_RANGE_FIELDS).toEqual({ number: 'number', created: 'created', activity: 'updated' });
    expect(hubRange(range('number', '2', ''))).toBe(true);
    expect(hubRange(range('field:0190f000-0000-7000-8000-0000000000f1', '1', '2'))).toBe(false);
    expect(hubRange({ column: 'title', kind: 'text', text: 'x' })).toBe(false);
    expect(
      hubRangeClauses([
        range('number', '2', '9'),
        range('created', '2026-12-01', ''),
        range('activity', '', '2026-12-20'),
        // a bound of no form and a reversed range narrow nothing
        range('number', '0', ''),
        range('created', '2026-12-09', '2026-12-01'),
        range('activity', '', ''),
        { column: 'labels', kind: 'options', values: ['x'] },
      ]),
    ).toEqual([
      { field: 'number', op: '>=', value: 2 },
      { field: 'number', op: '<=', value: 9 },
      { field: 'created', op: '>=', value: '2026-12-01' },
      { field: 'updated', op: '<=', value: '2026-12-20' },
    ]);
  });

  it('joins the ranges and the order with the hub part of the query field', () => {
    const sort = { column: 'created', direction: 'asc' } as const;
    expect(withTableQuery(null, [], null)).toBeNull();
    const field = JSON.stringify({ where: { field: 'status', op: '=', value: 'todo' } });
    expect(withTableQuery(field, [], null)).toBe(field);
    expect(JSON.parse(withTableQuery(null, [], sort)!)).toEqual({ order: [{ field: 'created', dir: 'asc' }] });
    expect(JSON.parse(withTableQuery(null, [range('number', '3', '')], null)!)).toEqual({
      where: { field: 'number', op: '>=', value: 3 },
    });
    expect(JSON.parse(withTableQuery(field, [range('number', '3', '4')], sort)!)).toEqual({
      where: {
        and: [
          { field: 'status', op: '=', value: 'todo' },
          { field: 'number', op: '>=', value: 3 },
          { field: 'number', op: '<=', value: 4 },
        ],
      },
      order: [{ field: 'created', dir: 'asc' }],
    });
    // the clauses of a top-level AND stand beside the ranges, one level deep
    const both = JSON.stringify({
      where: {
        and: [
          { field: 'status', op: '=', value: 'todo' },
          { field: 'topic', op: 'empty' },
        ],
      },
    });
    const joined = JSON.parse(withTableQuery(both, [range('number', '', '5')], null)!) as { where: { and: unknown[] } };
    expect(joined.where.and).toHaveLength(3);
  });
});

describe('the order of a list key', () => {
  it('carries the order of the query to the hub, with or without a condition and beside only open tasks', () => {
    const order = [{ field: 'number', dir: 'asc' }];
    const onlyOrder = withQuery(null, JSON.stringify({ order }));
    expect(queryOrderOf(onlyOrder)).toEqual(order);
    expect(JSON.parse(hubQueryOf(parseFilter(onlyOrder))!)).toEqual({ order });
    const open = filterKey({
      open: '1',
      query: JSON.stringify({ where: { field: 'number', op: '>', value: 1 }, order }),
    });
    expect(JSON.parse(hubQueryOf(parseFilter(open))!)).toEqual({
      where: {
        and: [
          { field: 'status', op: 'in', values: ['todo', 'inProgress'] },
          { field: 'number', op: '>', value: 1 },
        ],
      },
      order,
    });
    // an empty order is none, and a key without a query names none
    expect(hubQueryOf(parseFilter(withQuery(null, JSON.stringify({ order: [] }))))).toBeNull();
    expect(queryOrderOf(null)).toEqual([]);
    expect(queryOrderOf(withQuery(null, 'not json'))).toEqual([]);
    expect(queryOrderOf(withQuery(null, JSON.stringify({ where: null })))).toEqual([]);
  });
});

describe('the requests of a list key with an order', () => {
  it('names no list order beside the query order, and gives a counter the query without its order', () => {
    const order = [{ field: 'created', dir: 'asc' }];
    const key = withQuery(filterKey({ status: 'todo', order: 'urgency' }), JSON.stringify({ order }));
    const list = new URL(`https://hub${listTarget('wg', key, null)}`).searchParams;
    // the hub refuses `order` beside a query that orders (`request_invalid` at `/order`)
    expect(list.has('order')).toBe(false);
    expect(JSON.parse(list.get('query')!)).toEqual({ order });
    expect(list.get('status')).toBe('todo');
    // without a query order the list's order stays, the latest activity by default
    expect(new URL(`https://hub${listTarget('wg', null, null)}`).searchParams.get('order')).toBe('activity');
    // a count has no order (`request_invalid` at `/query/order`): only the conditions go to the counters
    const ranged = withQuery(null, JSON.stringify({ where: { field: 'number', op: '>=', value: 2 }, order }));
    const counts = new URL(`https://hub${countsTarget(['org'], ranged, [], [], null)}`).searchParams;
    expect(JSON.parse(counts.get('query')!)).toEqual({ where: { field: 'number', op: '>=', value: 2 } });
    expect(new URL(`https://hub${countsTarget(['org'], key, [], [], null)}`).searchParams.has('query')).toBe(false);
  });
});

describe('the lists in the order of the hub', () => {
  it('keeps each list in the order the hub answered and merges the workgroups in it up to the cut-off', async () => {
    const t = await taskWorld();
    const other = '0190f000-0000-7000-8000-0000000000b2';
    const key = withQuery(null, JSON.stringify({ order: [{ field: 'number', dir: 'asc' }] }));
    // the later activity on the smaller number: an order by activity would turn each list round
    const row = (id: string, wg: string, number: number) =>
      taskRow(t, {
        task_id: `0190f000-0000-7000-8000-00000000${String(number).padStart(4, '0')}`,
        wg_id: wg,
        number,
        last_activity_at: `2026-12-2${9 - number}T08:00:00.000Z`,
        ...(id === '' ? {} : {}),
      }) as TaskRow;
    listPage(t.store, {
      wg: t.wg,
      state: key,
      rows: [row('', t.wg, 1), row('', t.wg, 4)],
      nextBefore: 'c1',
      first: true,
    });
    listPage(t.store, {
      wg: other,
      state: key,
      rows: [row('', other, 2), row('', other, 3), row('', other, 5)],
      nextBefore: null,
      first: true,
    });
    const numbers = (ids: readonly string[]) => ids.map((id) => t.store.getState().tasks.tasks[id]!.number);
    expect(numbers(taskList(t.store.getState().tasks, t.wg, key).ids)).toEqual([1, 4]);
    const found = overview(t.store.getState(), { org: t.org, wgs: [t.wg, other], state: key, search: '' });
    // the first list has a further page after 4: 5 waits for it
    expect(found.merged.map((item) => item.number)).toEqual([1, 2, 3, 4]);
    expect(found.binding).toBe(t.wg);
    // the next page of the first list follows its rows as the hub answered it
    listPage(t.store, { wg: t.wg, state: key, rows: [row('', t.wg, 6)], nextBefore: null, first: false });
    expect(numbers(taskList(t.store.getState().tasks, t.wg, key).ids)).toEqual([1, 4, 6]);
    const all = overview(t.store.getState(), { org: t.org, wgs: [t.wg, other], state: key, search: '' });
    expect(all.merged.map((item) => item.number)).toEqual([1, 2, 3, 4, 5, 6]);
    expect(all.binding).toBeNull();
  });
});

describe('the merge in the order of the hub', () => {
  const item = (task: string, row: Record<string, unknown>): Item => ({ row: { task_id: task, ...row }, sealed: {} });

  it('orders as the hub does and as sortRows sorts: no value last in either direction, the task ID descending last', () => {
    const items = [
      item('0190f000-0000-7000-8000-000000000001', { number: 3, urgency: 'high' }),
      item('0190f000-0000-7000-8000-000000000002', { number: 1, urgency: 'low' }),
      item('0190f000-0000-7000-8000-000000000003', { number: null, urgency: 'high' }),
      item('0190f000-0000-7000-8000-000000000004', { number: 3, urgency: 'urgent' }),
    ];
    for (const order of [
      [{ field: 'number', dir: 'asc' }],
      [{ field: 'number', dir: 'desc' }],
      [{ field: 'priority', dir: 'desc' }],
      [
        { field: 'priority', dir: 'asc' },
        { field: 'number', dir: 'desc' },
      ],
      [],
    ] as ResolvedOrder[][]) {
      const merged = [...items].sort((a, b) => (comesAfterInOrder(a, b, order) ? 1 : -1));
      expect(merged.map((found) => found.row.task_id)).toEqual(
        sortRows(items, order).map((found) => found.row.task_id),
      );
    }
    // two tasks without a number: the next step decides
    const [low, high] = [
      item('0190f000-0000-7000-8000-000000000005', { number: null, urgency: 'low' }),
      item('0190f000-0000-7000-8000-000000000006', { number: null, urgency: 'urgent' }),
    ];
    const both = [
      { field: 'number', dir: 'asc' },
      { field: 'priority', dir: 'desc' },
    ] as ResolvedOrder[];
    expect([comesAfterInOrder(low, high, both), comesAfterInOrder(high, low, both)]).toEqual([true, false]);
    // a task without a number comes after every task with one, ascending and descending
    expect(comesAfterInOrder(items[2]!, items[1]!, [{ field: 'number', dir: 'asc' }])).toBe(true);
    expect(comesAfterInOrder(items[1]!, items[2]!, [{ field: 'number', dir: 'desc' }])).toBe(false);
  });
});
