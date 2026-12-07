// ADR-455 section 5 (table view): the columns, the value of each cell, the column filters (also applied by the overview),
// the order of the loaded rows and the table settings.
import { describe, expect, it } from 'vitest';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { listPage, type TaskRow } from '../../../src/core/store/slices/tasks';
import { filterKey } from '../../../src/core/tasks/filters';
import { listTarget } from '../../../src/core/tasks/list';
import { clientFiltered, overview, type OverviewQuery } from '../../../src/core/tasks/overview';
import {
  BUILTIN_COLUMNS,
  cellValue,
  checkRange,
  clampWidth,
  codeRank,
  compareKeys,
  type ColumnFilter,
  type RangeFilter,
  DEFAULT_CONFIG,
  DEFAULT_COLUMNS,
  fieldColumn,
  fieldOf,
  filterSet,
  hubOrder,
  isColumn,
  matchesColumns,
  localDay,
  matchesFilter,
  moveColumn,
  sealedColumn,
  searchText,
  sortRows,
  toggleColumn,
  valuesKnown,
  valuesLocked,
  WIDTH_DEFAULT,
  WIDTH_MAX,
  WIDTH_MIN,
  withFilter,
} from '../../../src/core/tasks/table';
import { taskRow, type TaskWorld, taskWorld } from './world';

const TOPIC = '0190f000-0000-7000-8000-0000000000c1';
const PERSON = '0190f000-0000-7000-8000-0000000000aa';

function entry(t: TaskWorld, seq: number, kind: string, task: string, body: unknown): EventEntry {
  return {
    org: t.org,
    scopeId: t.wg,
    scopeSeq: seq,
    receivedAt: null,
    event: { header: { id: `e${seq}` } },
    status: 'verified',
    code: null,
    header: { id: `e${seq}`, author: t.me.id, kind, task, ts: '2026-11-21T12:00:00.000Z' },
    body,
  };
}

const row = (t: TaskWorld, overrides: Record<string, unknown> = {}) =>
  taskRow(t, { state: 'idle', main_session_id: null, ...overrides }) as TaskRow;

describe('columns', () => {
  it('names the built-in and custom field columns', () => {
    expect(fieldColumn('3f524cdc-07a1-71d7-8c62-20bdb049fe8d')).toBe('field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d');
    expect(fieldOf('field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d')).toBe('3f524cdc-07a1-71d7-8c62-20bdb049fe8d');
    expect(fieldOf('title')).toBeNull();
    expect(BUILTIN_COLUMNS.every(isColumn)).toBe(true);
    expect(isColumn('field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d')).toBe(true);
    expect(isColumn('field:')).toBe(false);
    expect(isColumn('nope')).toBe(false);
    expect(DEFAULT_COLUMNS.every(isColumn)).toBe(true);
  });
});

describe('cellValue', () => {
  it('reads each column from the row, the sealed task.meta and the sealed task.fields', async () => {
    const t = await taskWorld();
    const full = row(t, {
      task_id: 't1',
      number: 7,
      status: 'todo',
      urgency: 'high',
      assignee_id: PERSON,
      topic_id: TOPIC,
      last_activity_at: '2026-11-22T12:00:00.000Z',
    });
    const bare = row(t, { task_id: 't2' });
    putEvents(t.store, t.wg, [
      entry(t, 1, 'task.meta', 't1', { title: 'Invoices', github_org: 'acme', github_repo: 'acme/web' }),
      entry(t, 2, 'task.fields', 't1', {
        values: {
          ['3f524cdc-07a1-71d7-8c62-20bdb049fe8d']: 3,
          ['e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa']: ['2352da72-80f1-7dec-8c3a-cf1ba84eb945'],
        },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      }),
      entry(t, 3, 'task.meta', 't3', { title: 'Without GitHub' }),
    ]);
    const cell = (task: TaskRow, column: string) => cellValue(t.store.getState(), task, column);
    expect(BUILTIN_COLUMNS.map((column) => cell(full, column))).toEqual([
      7,
      'Invoices',
      'todo',
      'high',
      PERSON,
      TOPIC,
      'acme',
      'acme/web',
      ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      t.wg,
      '2026-11-21T12:00:00.000Z',
      '2026-11-22T12:00:00.000Z',
    ]);
    expect(cell(full, 'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d')).toBe(3);
    expect(cell(full, 'field:e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa')).toEqual(['2352da72-80f1-7dec-8c3a-cf1ba84eb945']);
    expect(cell(full, 'field:07de662a-1e93-700c-82b8-b66853909081')).toBeNull();
    expect(BUILTIN_COLUMNS.slice(0, 9).map((column) => cell(bare, column))).toEqual([
      null,
      null,
      'inProgress',
      'normal',
      null,
      null,
      null,
      null,
      [],
    ]);
    expect(cell(bare, 'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d')).toBeNull();
    const plain = row(t, { task_id: 't3' });
    expect([cell(plain, 'github_org'), cell(plain, 'github_repo')]).toEqual([null, null]);
  });
});

describe('filters', () => {
  const text = (value: string): ColumnFilter => ({ column: 'title', kind: 'text', text: value });
  const options = (...values: string[]): ColumnFilter => ({ column: 'labels', kind: 'options', values });
  const range = (min: string, max: string): RangeFilter => ({
    column: 'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d',
    kind: 'range',
    min,
    max,
  });
  const bool = (value: 'yes' | 'no' | 'empty'): ColumnFilter => ({
    column: 'field:e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa',
    kind: 'bool',
    value,
  });

  it('matches texts, options, ranges and yes / no / empty', () => {
    expect(searchText('  ＡＢＣ ')).toBe('abc');
    expect(matchesFilter(text(' '), null)).toBe(true);
    expect(matchesFilter(text('VOICE'), 'Invoices')).toBe(true);
    expect(matchesFilter(text('x'), 'Invoices')).toBe(false);
    expect(matchesFilter(text('x'), 5)).toBe(false);
    expect(matchesFilter(options(), null)).toBe(true);
    // labels: every chosen label
    expect(
      matchesFilter(options('2804bad6-fe94-7a55-8f18-b2b37e300919', '10dacdcc-fe87-77dc-8064-d57442e6fa7a'), [
        '2804bad6-fe94-7a55-8f18-b2b37e300919',
        '10dacdcc-fe87-77dc-8064-d57442e6fa7a',
        'l4',
      ]),
    ).toBe(true);
    expect(
      matchesFilter(options('8a1cee43-6cba-7c14-889a-1883c9d886fc', '10dacdcc-fe87-77dc-8064-d57442e6fa7a'), [
        '2804bad6-fe94-7a55-8f18-b2b37e300919',
        '10dacdcc-fe87-77dc-8064-d57442e6fa7a',
      ]),
    ).toBe(false);
    expect(
      matchesFilter(options('8a1cee43-6cba-7c14-889a-1883c9d886fc'), ['2804bad6-fe94-7a55-8f18-b2b37e300919']),
    ).toBe(false);
    // a choice field: any chosen option
    const choice = (...values: string[]): ColumnFilter => ({
      column: 'field:625e0f64-9de2-7780-80fc-3bcf4c118ef7',
      kind: 'options',
      values,
    });
    expect(
      matchesFilter(choice('9250b991-2ee9-71d6-8b46-e23299459ecd', 'de2d91dc-0a25-7804-814e-9a70f7dfc76a'), [
        '2352da72-80f1-7dec-8c3a-cf1ba84eb945',
        'de2d91dc-0a25-7804-814e-9a70f7dfc76a',
      ]),
    ).toBe(true);
    expect(
      matchesFilter(
        choice('9250b991-2ee9-71d6-8b46-e23299459ecd', 'de2d91dc-0a25-7804-814e-9a70f7dfc76a'),
        'de2d91dc-0a25-7804-814e-9a70f7dfc76a',
      ),
    ).toBe(true);
    expect(
      matchesFilter(choice('9250b991-2ee9-71d6-8b46-e23299459ecd', 'de2d91dc-0a25-7804-814e-9a70f7dfc76a'), [
        '2352da72-80f1-7dec-8c3a-cf1ba84eb945',
      ]),
    ).toBe(false);
    expect(matchesFilter(options('2352da72-80f1-7dec-8c3a-cf1ba84eb945'), '2352da72-80f1-7dec-8c3a-cf1ba84eb945')).toBe(
      true,
    );
    expect(matchesFilter(options('2352da72-80f1-7dec-8c3a-cf1ba84eb945'), null)).toBe(false);
    expect(matchesFilter(range(' ', ''), null)).toBe(true);
    expect(matchesFilter(range('1', ''), null)).toBe(false);
    expect(matchesFilter(range('1', ''), true)).toBe(false);
    expect(matchesFilter(range('1', ''), ['a'])).toBe(false);
    expect(matchesFilter(range('1', '5'), 3)).toBe(true);
    expect(matchesFilter(range('1', '5'), 0)).toBe(false);
    expect(matchesFilter(range('1', '5'), 6)).toBe(false);
    expect(matchesFilter(range('', '5'), -4)).toBe(true);
    expect(matchesFilter(range(' 2026-01-01 ', ''), '2026-03-01')).toBe(true);
    expect(matchesFilter(range('', '2026-01-31'), '2026-03-01')).toBe(false);
    // a value of another type than the bounds lies in no range (the agent tool's `within`): a text or a date against
    // numbers, a number or a text that is no day against days
    expect(matchesFilter(range('1', '5'), '3')).toBe(false);
    expect(matchesFilter(range('1', '5'), '2026-03-01')).toBe(false);
    expect(matchesFilter(range('2026-01-01', ''), 20260301)).toBe(false);
    expect(matchesFilter(range('2026-01-01', ''), 'soon')).toBe(false);
    // one check of a range (`checkRange`, the rules of a saved view and of the agent tool): a bound of no form – of
    // neither type, both types mixed, `1.5`, a partly typed day, beyond a safe integer – or a reversed range is a
    // problem the input marks; the range then narrows nothing, never an emptied or silently widened result
    expect(checkRange(range('1', '5'))).toEqual({ bounds: ['1', '5', true], problem: null });
    expect(checkRange(range(' 2026-01-01 ', ''))).toEqual({ bounds: ['2026-01-01', '', false], problem: null });
    expect(checkRange(range(' ', ''))).toEqual({ bounds: null, problem: null });
    expect(checkRange(range('1', '2026-12-31')).problem).toBe('min');
    expect(checkRange(range('1.5', '')).problem).toBe('min');
    expect(checkRange(range('', '1.5')).problem).toBe('max');
    expect(checkRange(range('2026-1', '2026-01-31')).problem).toBe('min');
    expect(checkRange(range(String(2 ** 53), '')).problem).toBe('min');
    expect(checkRange(range('5', '1')).problem).toBe('order');
    expect(checkRange(range('-1', '-1')).problem).toBeNull();
    expect(checkRange(range('2026-02-01', '2026-01-01')).problem).toBe('order');
    expect(matchesFilter(range('1', '2026-12-31'), 3)).toBe(true);
    expect(matchesFilter(range('1.5', '5'), 6)).toBe(true);
    expect(matchesFilter(range('5', '1'), 3)).toBe(true);
    expect(matchesFilter(range('2026-1', '2026-01-31'), '2026-03-01')).toBe(true);
    // the task number by task numbers (1 or more), creation and last activity by days only
    const number = (min: string, max: string): RangeFilter => ({ column: 'number', kind: 'range', min, max });
    expect(checkRange(number('0', '2')).problem).toBe('min');
    expect(checkRange(number('2026-01-01', '')).problem).toBe('min');
    expect(checkRange(number('1', '0')).problem).toBe('max');
    expect(checkRange(number('9', '3')).problem).toBe('order');
    expect(matchesFilter(number('0', '2'), 3)).toBe(true);
    expect(matchesFilter(number('1', '2'), 3)).toBe(false);
    const activity = (min: string, max: string): RangeFilter => ({ column: 'activity', kind: 'range', min, max });
    expect(checkRange(activity('5', '')).problem).toBe('min');
    expect(matchesFilter(activity('5', ''), '2026-11-21T10:00:00.000Z')).toBe(true);
    // a range with a problem is kept, so its input stays as typed and is marked
    expect(filterSet(activity('5', ''))).toBe(true);
    expect(filterSet(number('0', ''))).toBe(true);
    // a time (created, last activity) by its calendar day in the reader's own time zone (`view_date_range`): the whole
    // local day of each bound counts, on either side of local midnight
    const day = (min: string, max: string): ColumnFilter => ({ column: 'created', kind: 'range', min, max });
    const local = (hour: number, minute: number, date = 21) => new Date(2026, 10, date, hour, minute).toISOString();
    expect(matchesFilter(day('2026-11-21', '2026-11-21'), local(0, 0))).toBe(true);
    expect(matchesFilter(day('2026-11-21', '2026-11-21'), local(23, 59))).toBe(true);
    // a minute before local midnight is still the 21st, a minute after is the 22nd
    expect(matchesFilter(day('', '2026-11-21'), local(23, 59))).toBe(true);
    expect(matchesFilter(day('', '2026-11-21'), local(0, 1, 22))).toBe(false);
    expect(matchesFilter(day('2026-11-22', ''), local(23, 59))).toBe(false);
    expect(matchesFilter(day('2026-11-22', ''), local(0, 1, 22))).toBe(true);
    expect(localDay(local(0, 1, 22))).toBe('2026-11-22');
    expect(localDay(local(23, 59))).toBe('2026-11-21');
    // the year in four digits, as a bound is written (`YYYY-MM-DD`)
    const early = new Date(2000, 0, 5, 12, 0);
    early.setFullYear(999);
    expect(localDay(early.toISOString())).toBe('0999-01-05');
    expect(matchesFilter(bool('yes'), true)).toBe(true);
    expect(matchesFilter(bool('yes'), false)).toBe(false);
    expect(matchesFilter(bool('no'), false)).toBe(true);
    expect(matchesFilter(bool('no'), null)).toBe(false);
    expect(matchesFilter(bool('empty'), null)).toBe(true);
    expect(matchesFilter(bool('empty'), false)).toBe(false);
  });

  it('knows which filters narrow anything and keeps one filter per column', () => {
    expect([text(' '), text('a')].map(filterSet)).toEqual([false, true]);
    expect([options(), options('a')].map(filterSet)).toEqual([false, true]);
    expect([range(' ', ' '), range('1', ''), range('', '1')].map(filterSet)).toEqual([false, true, true]);
    expect(filterSet(bool('empty'))).toBe(true);
    const first = withFilter([], text('a'));
    expect(first).toEqual([text('a')]);
    const both = withFilter(first, options('2804bad6-fe94-7a55-8f18-b2b37e300919'));
    expect(withFilter(both, text('b'))).toEqual([options('2804bad6-fe94-7a55-8f18-b2b37e300919'), text('b')]);
    expect(withFilter(both, text(''))).toEqual([options('2804bad6-fe94-7a55-8f18-b2b37e300919')]);
  });

  it('matches a row against every column filter, also in the overview', async () => {
    const t = await taskWorld();
    // t2: values not read yet (unknown); t3: read, without values
    const rows = [row(t, { task_id: 't1' }), row(t, { task_id: 't2' }), row(t, { task_id: 't3' })];
    listPage(t.store, { wg: t.wg, state: null, rows, nextBefore: null, first: true });
    putEvents(t.store, t.wg, [
      entry(t, 1, 'task.fields', 't1', {
        values: { ['3f524cdc-07a1-71d7-8c62-20bdb049fe8d']: 3, ['e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa']: true },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      }),
      entry(t, 2, 'task.fields', 't3', { values: {}, labels: [] }),
    ]);
    const state = t.store.getState();
    expect(matchesColumns(state, rows[0]!, [])).toBe(true);
    expect(
      matchesColumns(state, rows[0]!, [options('2804bad6-fe94-7a55-8f18-b2b37e300919'), range('1', '3'), bool('yes')]),
    ).toBe(true);
    expect(matchesColumns(state, rows[1]!, [options('2804bad6-fe94-7a55-8f18-b2b37e300919')])).toBe(false);
    // an unknown value is no empty one; a filter of a column the hub fills still applies
    expect(matchesColumns(state, rows[1]!, [bool('empty')])).toBe(false);
    expect(matchesColumns(state, rows[2]!, [bool('empty')])).toBe(true);
    expect(matchesColumns(state, rows[1]!, [{ column: 'status', kind: 'options', values: ['inProgress'] }])).toBe(true);
    expect(sealedColumn('labels')).toBe(true);
    expect(sealedColumn('field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d')).toBe(true);
    expect(sealedColumn('title')).toBe(false);
    expect(valuesKnown(state, rows[1]!)).toBe(false);
    const query: OverviewQuery = { org: t.org, wgs: [t.wg], state: null, mine: null, search: '' };
    const shown = (columns: readonly ColumnFilter[]) =>
      overview(state, { ...query, columns }).rows.map((item) => item.task_id);
    expect(shown([options('2804bad6-fe94-7a55-8f18-b2b37e300919')])).toEqual(['t1']);
    expect(shown([bool('empty')])).toEqual(['t3']);
    expect([...shown([])].sort()).toEqual(['t1', 't2', 't3']);
    expect(clientFiltered({ ...query, columns: [] })).toBe(false);
    expect(clientFiltered({ ...query, columns: [options('2804bad6-fe94-7a55-8f18-b2b37e300919')] })).toBe(true);
  });

  it('treats a row whose newest task.fields is locked as locked, not as its older values nor as loading', async () => {
    const t = await taskWorld();
    const locked = row(t, { task_id: 't4' });
    const unread = row(t, { task_id: 't5' });
    listPage(t.store, { wg: t.wg, state: null, rows: [locked], nextBefore: null, first: true });
    putEvents(t.store, t.wg, [
      entry(t, 1, 'task.fields', 't4', {
        values: { ['e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa']: true },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      }),
      {
        ...entry(t, 2, 'task.fields', 't4', null),
        status: 'locked',
        code: 'key_missing',
      },
    ]);
    const state = t.store.getState();
    expect(valuesKnown(state, locked)).toBe(false);
    // locked for good, told apart from a row whose values are not read yet
    expect(valuesLocked(state, locked)).toBe(true);
    expect([valuesKnown(state, unread), valuesLocked(state, unread)]).toEqual([false, false]);
    // neither the older label and value nor "empty" match
    expect(matchesColumns(state, locked, [options('2804bad6-fe94-7a55-8f18-b2b37e300919')])).toBe(false);
    expect(matchesColumns(state, locked, [bool('yes')])).toBe(false);
    expect(matchesColumns(state, locked, [bool('empty')])).toBe(false);
    expect(matchesColumns(state, locked, [{ column: 'status', kind: 'options', values: ['inProgress'] }])).toBe(true);
  });
});

describe('order', () => {
  it('ranks statuses and urgencies by their order', () => {
    expect(['todo', 'inProgress', 'completed'].map((value) => codeRank('status', value))).toEqual([0, 1, 2]);
    expect(['low', 'normal', 'high', 'urgent'].map((value) => codeRank('urgency', value))).toEqual([0, 1, 2, 3]);
    expect(codeRank('urgency', 'todo')).toBe(-1);
  });

  it('sorts numbers and texts in both directions, stable, empty keys last', () => {
    const items = [
      { id: 'a', key: 3 },
      { id: 'b', key: null },
      { id: 'c', key: 1 },
      { id: 'd', key: 3 },
      { id: 'e', key: null },
      { id: 'f', key: 2 },
    ];
    const ids = (sorted: { id: string }[]) => sorted.map((item) => item.id).join('');
    expect(ids(sortRows(items, (item) => item.key, 'asc'))).toBe('cfadbe');
    expect(ids(sortRows(items, (item) => item.key, 'desc'))).toBe('adfcbe');
    const words = [
      { id: 'a', key: 'beta' },
      { id: 'b', key: 'Alpha' },
      { id: 'c', key: 'beta' },
      { id: 'd', key: 10 },
    ];
    expect(ids(sortRows(words, (item) => item.key, 'asc'))).toBe('dbac');
    expect(ids(sortRows(words, (item) => item.key, 'desc'))).toBe('acbd');
    expect(sortRows([], () => null, 'asc')).toEqual([]);
  });

  it('orders keys as the agent tool: numbers before texts, texts folded by code point', () => {
    expect(compareKeys(10, 'a')).toBe(-1);
    expect(compareKeys('a', 10)).toBe(1);
    expect(compareKeys(2, 10)).toBe(-1);
    expect(compareKeys(10, 10)).toBe(0);
    // by code point, not by the locale: "Z" before "ä", a case difference is none
    expect(compareKeys('ä', 'z')).toBe(1);
    expect(compareKeys('ABC', 'abc')).toBe(0);
  });

  it('uses a hub order only where the hub has one, descending', () => {
    expect(hubOrder(null)).toBeNull();
    expect(hubOrder({ column: 'created', direction: 'asc' })).toBeNull();
    expect(hubOrder({ column: 'created', direction: 'desc' })).toBe('created');
    expect(hubOrder({ column: 'urgency', direction: 'desc' })).toBe('urgency');
    expect(hubOrder({ column: 'activity', direction: 'desc' })).toBe('activity');
    expect(hubOrder({ column: 'title', direction: 'desc' })).toBeNull();
  });

  it('sends a hub order with the list request instead of the latest activity', () => {
    const order = hubOrder({ column: 'created', direction: 'desc' })!;
    const target = new URL(listTarget('w', filterKey({ order }), null), 'https://hub.example');
    expect(target.searchParams.getAll('order')).toEqual(['created']);
    expect(new URL(listTarget('w', null, null), 'https://hub.example').searchParams.get('order')).toBe('activity');
  });
});

describe('settings', () => {
  it('shows, hides and moves columns and keeps widths in range', () => {
    expect(DEFAULT_CONFIG).toEqual({
      columns: DEFAULT_COLUMNS,
      sort: null,
      widths: {},
      filters: [],
      titles: {},
      notUnique: false,
    });
    expect(toggleColumn(['a', 'b'], 'a')).toEqual(['b']);
    expect(toggleColumn(['a', 'b'], 'c')).toEqual(['a', 'b', 'c']);
    expect(moveColumn(['a', 'b', 'c'], 'x', 1)).toEqual(['a', 'b', 'c']);
    expect(moveColumn(['a', 'b', 'c'], 'a', 1)).toEqual(['b', 'a', 'c']);
    expect(moveColumn(['a', 'b', 'c'], 'a', 9)).toEqual(['b', 'c', 'a']);
    expect(moveColumn(['a', 'b', 'c'], 'c', -9)).toEqual(['c', 'a', 'b']);
    expect(clampWidth(200.4)).toBe(200);
    expect(clampWidth(1)).toBe(WIDTH_MIN);
    expect(clampWidth(10_000)).toBe(WIDTH_MAX);
    expect(clampWidth(Number.NaN)).toBe(WIDTH_DEFAULT);
    expect(clampWidth(Number.POSITIVE_INFINITY)).toBe(WIDTH_DEFAULT);
  });
});
