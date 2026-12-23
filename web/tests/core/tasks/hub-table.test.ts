// U-WEB-hub-table (ADR-906 section 6, invariant 7; WM-25a): the table's ranges over values the hub holds as the hub
// part of a query - the clauses of the tree, joined with the query field's hub part, and the parameter of the list and
// of the counters.
import { describe, expect, it, vi } from 'vitest';
import { countsTarget } from '../../../src/core/tasks/counts';
import { withOpen, withQuery } from '../../../src/core/tasks/filters';
import { listTarget } from '../../../src/core/tasks/list';
import {
  checkRange,
  HUB_RANGE_FIELDS,
  hubRange,
  hubRangeClauses,
  hubRangeMode,
  hubRangesFit,
  leftToHub,
  type RangeFilter,
  toHub,
  withTableQuery,
} from '../../../src/core/tasks/table';
import { NO_VIEW_FILTERS, parseFilters, saveView, type ViewBody } from '../../../src/core/tasks/views';
import { markRefused, onRefused, ownZone, refusedCount } from '../../../src/core/work/zone';
import { setSwitch } from '../work/fixtures';
import { taskWorld } from './world';

const DATE_FIELD = 'field:0190f000-0000-7000-8000-0000000000f1';

/** The browser reports `zone` as its time zone (`Intl`) until the returned spy is restored. */
function reportingZone(zone: string) {
  const original = Intl.DateTimeFormat.prototype.resolvedOptions;
  return vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockImplementation(function (
    this: Intl.DateTimeFormat,
  ) {
    return { ...original.call(this), timeZone: zone };
  });
}
const range = (column: string, min: string, max: string): RangeFilter => ({ column, kind: 'range', min, max });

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
    expect(checkRange(range('created', '1900-01-01', '2999-12-31'), 'all')).toEqual({
      bounds: ['1900-01-01', '2999-12-31', false],
      problem: null,
    });
    expect(checkRange(range('activity', '1800-01-01', ''), 'all').problem).toBe('min');
    expect(checkRange(range('created', '', '9999-12-31'), 'all').problem).toBe('max');
    expect(checkRange(range('created', '1899-12-31', '3000-01-01'), 'all')).toEqual({ bounds: null, problem: 'min' });
    // the years a date input reports while a year is typed (0002, 0020, 0202) are no days of the hub
    for (const day of ['0002-12-23', '0020-12-23', '0202-12-23']) {
      expect(checkRange(range('created', day, ''), 'all').problem).toBe('min');
    }
    expect(hubRangeClauses([range('created', '0202-12-23', '')])).toEqual([]);
    // with the switch off nothing changes: the browser takes every calendar day, as before (invariant 11)
    expect(checkRange(range('activity', '1800-01-01', ''), 'off')).toEqual({
      bounds: ['1800-01-01', '', false],
      problem: null,
    });
    expect(checkRange(range('created', '', '9999-12-31'))).toEqual({
      bounds: ['', '9999-12-31', false],
      problem: null,
    });
    // a date custom field stays the browser's range: its days are not the hub's
    expect(checkRange(range(DATE_FIELD, '1800-01-01', ''), 'all').problem).toBeNull();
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

  it('counts the clause of "only open tasks" the list key adds after the join, as the hub gets the tree', () => {
    const leaf = (value: number) => ({ field: 'number', op: '!=', value });
    const ranges = [range('number', '2', '3')];
    const query = JSON.stringify({ where: { and: Array.from({ length: 48 }, (_, index) => leaf(index + 1)) } });
    // 48 + 2 = 50 clauses fit; with the open clause the hub would get 51
    expect(hubRangesFit(query, ranges, 'all', false)).toBe(true);
    expect(hubRangesFit(query, ranges, 'all', true)).toBe(false);
    expect(withTableQuery(query, ranges, 'all', true)).toBe(query);
    // what the list and the counters send for a key that fits: within the hub's 50 clauses
    const fits = JSON.stringify({ where: { and: Array.from({ length: 47 }, (_, index) => leaf(index + 1)) } });
    expect(hubRangesFit(fits, ranges, 'all', true)).toBe(true);
    const key = withOpen(withQuery(null, withTableQuery(fits, ranges, 'all', true)), true);
    const sent = new URL(`https://hub${listTarget('wg', key, null, 'UTC')}`).searchParams.get('query')!;
    expect((JSON.parse(sent) as { where: { and: unknown[] } }).where.and).toHaveLength(50);
    expect(new URL(`https://hub${countsTarget(['org'], key)}`).searchParams.get('query')).toBe(sent);
    // the open clause stands beside the parts of the joined AND, no level deeper: an OR of 7 levels still fits
    let deep: Record<string, unknown> = leaf(1);
    for (let level = 1; level < 7; level += 1) deep = { or: [deep, leaf(level + 1)] };
    const seven = JSON.stringify({ where: deep });
    expect(hubRangesFit(seven, ranges, 'all', true)).toBe(true);
    const deepKey = withOpen(withQuery(null, withTableQuery(seven, ranges, 'all', true)), true);
    const deepSent = JSON.parse(
      new URL(`https://hub${listTarget('wg', deepKey, null, 'UTC')}`).searchParams.get('query')!,
    ) as { where: { and: unknown[] } };
    expect(deepSent.where.and).toHaveLength(4);
    // a text near the bound: the open clause's characters count too
    const near = JSON.stringify({ where: { field: 'title', op: '~', value: 'x'.repeat(8060) } });
    expect(hubRangesFit(near, [range('number', '2', '')], 'all', false)).toBe(true);
    expect(hubRangesFit(near, [range('number', '2', '')], 'all', true)).toBe(false);
  });

  it('leaves a hub range out of the browser filters only while the hub applies it or it is a marked problem', () => {
    const sent = range('number', '2', '');
    const old = range('created', '1800-01-01', '');
    expect([leftToHub(sent, 'all', true), leftToHub(sent, 'all', false), leftToHub(sent, 'off', true)]).toEqual([
      true,
      false,
      false,
    ]);
    // a day the hub does not take narrows nothing while the hub evaluates days, sent or not; off, the browser applies it
    expect([leftToHub(old, 'all', true), leftToHub(old, 'all', false), leftToHub(old, 'off', false)]).toEqual([
      true,
      true,
      false,
    ]);
    expect(leftToHub(range(DATE_FIELD, '2026-01-01', ''), 'all', true)).toBe(false);
    // without the browser's own zone a day range is the browser's (any day), the number the hub's
    expect([leftToHub(old, 'numbers', true), leftToHub(sent, 'numbers', true)]).toEqual([false, true]);
  });

  it('sends a day range only while the reads name the browser own zone, the number range always while on', () => {
    expect([hubRangeMode(false, true), hubRangeMode(true, true), hubRangeMode(true, false)]).toEqual([
      'off',
      'all',
      'numbers',
    ]);
    const filters = [range('number', '2', ''), range('created', '2026-12-23', '2026-12-23'), range('activity', '', '')];
    expect(hubRangeClauses(filters, 'numbers')).toEqual([{ field: 'number', op: '>=', value: 2 }]);
    expect(hubRangeClauses(filters, 'off')).toEqual([]);
    expect(hubRangeClauses(filters, 'all')).toHaveLength(3);
    expect(JSON.parse(withTableQuery(null, filters, 'numbers')!)).toEqual({
      where: { field: 'number', op: '>=', value: 2 },
    });
    expect(withTableQuery(null, [range('created', '2026-12-23', '')], 'numbers')).toBeNull();
    expect(hubRangesFit(null, filters, 'numbers')).toBe(true);
    // a day range the browser keeps takes any calendar day, as with the switch off
    expect(checkRange(range('created', '1800-01-01', ''), 'numbers').problem).toBeNull();
    expect([toHub(filters[0]!, 'numbers'), toHub(filters[1]!, 'numbers'), toHub(filters[1]!, 'all')]).toEqual([
      true,
      false,
      true,
    ]);
  });

  it('knows the browser own zone: a region the hub takes and has not refused, told to the page when refused', () => {
    expect(ownZone(() => 'Europe/Zurich')).toBe(true);
    expect(ownZone(() => 'UTC')).toBe(true);
    // a form the hub does not take: the request names UTC, not the zone of the browser's clock
    expect(ownZone(() => 'CET')).toBe(false);
    expect(ownZone(() => 7)).toBe(false);
    expect(
      ownZone(() => {
        throw new Error('no Intl');
      }),
    ).toBe(false);
    const told: number[] = [];
    const stop = onRefused(() => told.push(refusedCount()));
    const before = refusedCount();
    expect(ownZone(() => 'Asia/Calcutta')).toBe(true);
    markRefused('Asia/Calcutta');
    markRefused('Asia/Calcutta');
    expect(ownZone(() => 'Asia/Calcutta')).toBe(false);
    expect(told).toEqual([before + 1]);
    stop();
    markRefused('America/Buenos_Aires');
    expect(told).toHaveLength(1);
  });

  it('reads a saved view and a link with a day the hub does not take as a range with a marked problem', () => {
    const filters = parseFilters({ created: { from: '1800-01-01' }, activity: { to: '0202-12-23' } });
    expect(filters.ranges).toEqual([range('created', '1800-01-01', ''), range('activity', '', '0202-12-23')]);
    expect(filters.ranges.map((filter) => checkRange(filter as RangeFilter, 'all').problem)).toEqual(['min', 'max']);
    expect(hubRangeClauses(filters.ranges, 'all')).toEqual([]);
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
    // switched on in a browser that reports `CET`: the day range stays the browser's, which takes any day
    setSwitch(t.store, true);
    const zone = reportingZone('CET');
    try {
      await saveView(t.context, t.org, { ...view, name: 'Old in CET' });
    } finally {
      zone.mockRestore();
    }
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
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
