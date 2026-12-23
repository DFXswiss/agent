// U-WEB-hub-table (ADR-906 section 6, invariant 7; WM-25a): the table's ranges over values the hub holds as the hub
// part of a query - the clauses of the tree, joined with the query field's hub part, and the parameter of the list and
// of the counters.
import { describe, expect, it } from 'vitest';
import { countsTarget } from '../../../src/core/tasks/counts';
import { withQuery } from '../../../src/core/tasks/filters';
import { listTarget } from '../../../src/core/tasks/list';
import {
  type ColumnFilter,
  HUB_RANGE_FIELDS,
  hubRange,
  hubRangeClauses,
  withTableQuery,
} from '../../../src/core/tasks/table';

const range = (column: string, min: string, max: string): ColumnFilter => ({ column, kind: 'range', min, max });

describe('the hub ranges of the table', () => {
  it('sends the ranges of the number, the creation and the last activity as clauses, never a range with a problem', () => {
    expect(HUB_RANGE_FIELDS).toEqual({ number: 'number', created: 'created', activity: 'updated' });
    expect(hubRange(range('number', '2', ''))).toBe(true);
    // a date or integer custom field is sealed: its range stays the browser's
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

  it('joins the ranges with the hub part of the query field', () => {
    expect(withTableQuery(null, [])).toBeNull();
    const field = JSON.stringify({ where: { field: 'status', op: '=', value: 'todo' } });
    expect(withTableQuery(field, [range('number', '0', '')])).toBe(field);
    expect(JSON.parse(withTableQuery(null, [range('number', '3', '')])!)).toEqual({
      where: { field: 'number', op: '>=', value: 3 },
    });
    expect(JSON.parse(withTableQuery(field, [range('number', '3', '4')])!)).toEqual({
      where: {
        and: [
          { field: 'status', op: '=', value: 'todo' },
          { field: 'number', op: '>=', value: 3 },
          { field: 'number', op: '<=', value: 4 },
        ],
      },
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
    const joined = JSON.parse(withTableQuery(both, [range('number', '', '5')])!) as { where: { and: unknown[] } };
    expect(joined.where.and).toHaveLength(3);
    // a tree without a condition (only an order) takes the ranges as its condition and keeps the rest
    const ordered = JSON.stringify({ order: [{ field: 'number', dir: 'asc' }] });
    expect(JSON.parse(withTableQuery(ordered, [range('number', '2', '')])!)).toEqual({
      order: [{ field: 'number', dir: 'asc' }],
      where: { field: 'number', op: '>=', value: 2 },
    });
  });

  it('sends the ranges to the list in its order of the latest activity and to the counters', () => {
    const key = withQuery(null, withTableQuery(null, [range('created', '2026-12-01', '2026-12-20')]));
    const list = new URL(`https://hub${listTarget('wg', key, null, 'Europe/Zurich')}`).searchParams;
    expect(JSON.parse(list.get('query')!)).toEqual({
      where: {
        and: [
          { field: 'created', op: '>=', value: '2026-12-01' },
          { field: 'created', op: '<=', value: '2026-12-20' },
        ],
      },
    });
    expect([list.get('order'), list.get('tz')]).toEqual(['activity', 'Europe/Zurich']);
    const counts = new URL(`https://hub${countsTarget(['org'], key, [], [], 'Europe/Zurich')}`).searchParams;
    expect(counts.get('query')).toBe(list.get('query'));
  });
});
