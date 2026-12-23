// U-WEB-hub-table (ADR-906 section 6, invariant 7; WM-25a): the table's ranges over values the hub holds as the hub
// part of a query - the clauses of the tree, joined with the query field's hub part, and the parameter of the list and
// of the counters.
import { describe, expect, it } from 'vitest';
import { countsTarget } from '../../../src/core/tasks/counts';
import { withQuery } from '../../../src/core/tasks/filters';
import { listTarget } from '../../../src/core/tasks/list';
import {
  checkRange,
  type ColumnFilter,
  HUB_RANGE_FIELDS,
  hubRange,
  hubRangeClauses,
  hubRangesFit,
  leftToHub,
  withTableQuery,
} from '../../../src/core/tasks/table';
import { NO_VIEW_FILTERS, saveView, type ViewBody } from '../../../src/core/tasks/views';
import { setSwitch } from '../work/fixtures';
import { taskWorld } from './world';

const DATE_FIELD = 'field:0190f000-0000-7000-8000-0000000000f1';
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

  it('marks a day the hub does not take as a problem of its range while the switch is on, and sends no clause', () => {
    // the hub's days are 1900-01-01 to 2999-12-31 (`agent_hub.tasks.days.DAY_MIN`, `DAY_MAX`)
    expect(checkRange(range('created', '1900-01-01', '2999-12-31'), true)).toEqual({
      bounds: ['1900-01-01', '2999-12-31', false],
      problem: null,
    });
    expect(checkRange(range('activity', '1800-01-01', ''), true).problem).toBe('min');
    expect(checkRange(range('created', '', '9999-12-31'), true).problem).toBe('max');
    expect(checkRange(range('created', '1899-12-31', '3000-01-01'), true)).toEqual({ bounds: null, problem: 'min' });
    // with the switch off nothing changes: the browser takes every calendar day, as before (invariant 11)
    expect(checkRange(range('activity', '1800-01-01', ''), false)).toEqual({
      bounds: ['1800-01-01', '', false],
      problem: null,
    });
    expect(checkRange(range('created', '', '9999-12-31'))).toEqual({
      bounds: ['', '9999-12-31', false],
      problem: null,
    });
    // a date custom field stays the browser's range: its days are not the hub's
    expect(checkRange(range(DATE_FIELD, '1800-01-01', ''), true).problem).toBeNull();
    expect(
      hubRangeClauses([
        range('created', '', '9999-12-31'),
        range('activity', '1800-01-01', '2026-12-20'),
        range('number', '1', '9007199254740991'),
      ]),
    ).toEqual([
      { field: 'number', op: '>=', value: 1 },
      { field: 'number', op: '<=', value: 9007199254740991 },
    ]);
  });

  it('keeps the ranges in the browser when joining them would break a bound of the hub tree', () => {
    const leaf = (value: number) => ({ field: 'number', op: '!=', value });
    const ranges = [range('number', '2', '')];
    // 50 clauses at most (`MAX_LEAVES`)
    const full = JSON.stringify({ where: { and: Array.from({ length: 50 }, (_, index) => leaf(index + 1)) } });
    expect(hubRangesFit(full, ranges)).toBe(false);
    expect(withTableQuery(full, ranges)).toBe(full);
    const room = JSON.stringify({ where: { and: Array.from({ length: 49 }, (_, index) => leaf(index + 1)) } });
    expect(hubRangesFit(room, ranges)).toBe(true);
    // 8 levels at most (`MAX_DEPTH`): an OR at that depth gains a level under the AND
    let deep: Record<string, unknown> = leaf(1);
    for (let level = 1; level < 8; level += 1) deep = { or: [deep, leaf(level + 1)] };
    const deepest = JSON.stringify({ where: deep });
    expect(hubRangesFit(deepest, ranges)).toBe(false);
    expect(withTableQuery(deepest, ranges)).toBe(deepest);
    // a NOT is a level as well: a NOT over that OR is one level too many already, one over a clause fits
    expect(hubRangesFit(JSON.stringify({ where: { not: deep } }), ranges)).toBe(false);
    const negated = JSON.stringify({ where: { not: leaf(1) } });
    expect(JSON.parse(withTableQuery(negated, ranges)!)).toEqual({
      where: { and: [{ not: leaf(1) }, { field: 'number', op: '>=', value: 2 }] },
    });
    // 8192 characters at most (`MAX_TEXT`)
    const long = JSON.stringify({ where: { field: 'title', op: '~', value: 'x'.repeat(8150) } });
    expect(hubRangesFit(long, ranges)).toBe(false);
    // no range to send fits always
    expect(hubRangesFit(full, [range('number', '0', '')])).toBe(true);
  });

  it('leaves a hub range out of the browser filters only while the hub applies it or it is a marked problem', () => {
    const sent = range('number', '2', '');
    const old = range('created', '1800-01-01', '');
    expect([leftToHub(sent, true, true), leftToHub(sent, true, false), leftToHub(sent, false, true)]).toEqual([
      true,
      false,
      false,
    ]);
    // a day the hub does not take narrows nothing while the switch is on, sent or not; off, the browser applies it
    expect([leftToHub(old, true, true), leftToHub(old, true, false), leftToHub(old, false, false)]).toEqual([
      true,
      true,
      false,
    ]);
    expect(leftToHub(range(DATE_FIELD, '2026-01-01', ''), true, true)).toBe(false);
  });

  it('refuses to save a view with a day the hub does not take while the switch is on, and saves it while off', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 2 }] }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    const view: ViewBody = {
      name: 'Old',
      shared: false,
      mode: 'table',
      filters: { ...NO_VIEW_FILTERS, ranges: [range('created', '1800-01-01', '')] },
      columns: ['number', 'title'],
      sort: null,
      widths: {},
      titles: {},
      groupBy: null,
      collapsed: [],
    };
    setSwitch(t.store, true);
    await expect(saveView(t.context, t.org, view)).rejects.toMatchObject({ code: 'range_invalid' });
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    setSwitch(t.store, false);
    await saveView(t.context, t.org, view);
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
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
