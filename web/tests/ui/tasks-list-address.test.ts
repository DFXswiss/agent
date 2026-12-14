// U-WEB-ui-tasks (the address of a full task list, ADR-796 C4): which column filters of the table stand in the query
// (`f.<column>`: closed values only – chosen options, yes / no / empty, valid ranges of the columns the hub knows),
// how the address names them back, and the changes of the address a change of the table's filters makes. Text and
// the range of a custom field never go into the address.
import { describe, expect, it } from 'vitest';
import { type ColumnFilter, fieldColumn } from '../../src/core/tasks/table';
import {
  changesAddress,
  columnFilterOf,
  columnFiltersOf,
  columnParam,
  tableChanges,
} from '../../src/ui/screens/tasks/listAddress';

const FIELD = fieldColumn('0190f000-0000-7000-8000-0000000000f1');
const [SMALL, LARGE] = ['5ad71f3e-b844-7b28-850b-38dbcd6bc028', '5ad71f3e-b844-7b28-850b-38dbcd6bc029'];

describe('the column filters of a task list in its address', () => {
  it('writes closed values and keeps text out of the address', () => {
    const value = (filter: ColumnFilter) => columnParam(filter);
    expect(value({ column: FIELD, kind: 'options', values: [SMALL, LARGE] })).toBe(`${SMALL},${LARGE}`);
    expect(value({ column: FIELD, kind: 'options', values: [] })).toBeNull();
    // a value that is no ID is no closed value
    expect(value({ column: FIELD, kind: 'options', values: [SMALL, 'a secret'] })).toBeNull();
    expect(value({ column: 'number', kind: 'range', min: ' 2 ', max: '' })).toBe('2..');
    expect(value({ column: 'created', kind: 'range', min: '2026-11-01', max: '2026-11-30' })).toBe(
      '2026-11-01..2026-11-30',
    );
    expect(value({ column: 'activity', kind: 'range', min: '', max: '2026-11-30' })).toBe('..2026-11-30');
    // the range of a custom field is free input about sealed values: it never stands in the address, valid or not
    expect(value({ column: FIELD, kind: 'range', min: '', max: '9' })).toBeNull();
    expect(value({ column: FIELD, kind: 'range', min: '2026-11-01', max: '2026-11-30' })).toBeNull();
    // a bound a person is still typing, a reversed range and an empty one are no value of the address
    expect(value({ column: 'created', kind: 'range', min: '2026-11', max: '' })).toBeNull();
    expect(value({ column: 'number', kind: 'range', min: '9', max: '2' })).toBeNull();
    expect(value({ column: 'number', kind: 'range', min: '', max: '' })).toBeNull();
    for (const answer of ['yes', 'no', 'empty'] as const)
      expect(value({ column: FIELD, kind: 'bool', value: answer })).toBe(answer);
    expect(value({ column: FIELD, kind: 'text', text: 'sec-' })).toBeNull();
  });

  it('reads a filter back from its parameter and nothing from any other value', () => {
    expect(columnFilterOf(FIELD, `${SMALL},${LARGE}`)).toEqual({
      column: FIELD,
      kind: 'options',
      values: [SMALL, LARGE],
    });
    expect(columnFilterOf(FIELD, 'empty')).toEqual({ column: FIELD, kind: 'bool', value: 'empty' });
    // a range of a custom field in a link is no filter: the page never writes one
    expect(columnFilterOf(FIELD, '3..')).toBeNull();
    expect(columnFilterOf(FIELD, '2026-11-01..2026-11-30')).toBeNull();
    expect(columnFilterOf('number', '2..9')).toEqual({ column: 'number', kind: 'range', min: '2', max: '9' });
    expect(columnFilterOf('activity', '..2026-11-30')).toEqual({
      column: 'activity',
      kind: 'range',
      min: '',
      max: '2026-11-30',
    });
    // text, a range that is not valid, a choice of a built-in column, a column that holds no such filter
    expect(columnFilterOf(FIELD, 'some words')).toBeNull();
    expect(columnFilterOf(FIELD, `${SMALL},words`)).toBeNull();
    expect(columnFilterOf('number', '0..2')).toBeNull();
    expect(columnFilterOf('created', '..')).toBeNull();
    expect(columnFilterOf('number', 'yes')).toBeNull();
    expect(columnFilterOf('number', SMALL)).toBeNull();
    expect(columnFilterOf('title', '2..9')).toBeNull();
    expect(columnFilterOf('field:not-an-id', 'yes')).toBeNull();
    expect(
      columnFiltersOf({ status: 'todo', 'f.number': '2..', [`f.${FIELD}`]: 'no', 'f.title': 'x', 'f.created': 'soon' }),
    ).toEqual([
      { column: 'number', kind: 'range', min: '2', max: '' },
      { column: FIELD, kind: 'bool', value: 'no' },
    ]);
  });

  it('turns the filters of the table into one change of the address', () => {
    const values = { status: 'todo', not_unique: '1', 'f.number': '2..', 'f.created': '2026-11-01..' };
    const changes = tableChanges(
      values,
      [
        { column: 'number', kind: 'range', min: '3', max: '' },
        { column: FIELD, kind: 'bool', value: 'yes' },
        { column: 'activity', kind: 'range', min: '2026-1', max: '' },
        { column: FIELD, kind: 'text', text: 'sec-' },
        { column: fieldColumn('0190f000-0000-7000-8000-0000000000f3'), kind: 'range', min: '1', max: '5' },
      ],
      false,
    );
    // every column filter of the address that is no closed filter any more is removed, "Only not unique" too
    expect(changes).toEqual({ not_unique: null, 'f.number': '3..', 'f.created': null, [`f.${FIELD}`]: 'yes' });
    expect(changesAddress(values, changes)).toBe(true);
    expect(tableChanges({}, [], true)).toEqual({ not_unique: '1' });
    // the same filters again change nothing: no step of the address for a change of the columns or a text filter
    const same = tableChanges(values, columnFiltersOf(values), true);
    expect(same).toEqual({ not_unique: '1', 'f.number': '2..', 'f.created': '2026-11-01..' });
    expect(changesAddress(values, same)).toBe(false);
    expect(changesAddress({}, { not_unique: null })).toBe(false);
    expect(changesAddress({}, { 'f.number': '2..' })).toBe(true);
  });
});
