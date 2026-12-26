// U-WEB-calm-table-rows (ADR-086 section 1): the rows of `ResponsiveTable` render again only when they changed - a
// row by identity or by the caller's `same`, every other prop of a row by identity - so a window that moves renders
// only the rows that came into it.
import { screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { type Column, ResponsiveTable } from '../../../src/ui/calm/ResponsiveTable';
import { sameValue } from '../../../src/ui/screens/members/lists';
import { mount } from './harness';

interface Row {
  readonly id: string;
  readonly name: string;
}

const key = (row: Row) => row.id;
const ROWS: readonly Row[] = [
  { id: 'a', name: 'Alpha' },
  { id: 'b', name: 'Beta' },
];
const copy = (rows: readonly Row[]): Row[] => rows.map((row) => ({ ...row }));

/** Columns whose cell counts the rows it rendered. */
function counted() {
  const cell = vi.fn((row: Row) => row.name);
  const columns: readonly Column<Row>[] = [{ id: 'name', header: 'Name', kind: 'title', cell }];
  return { cell, columns };
}

const table = (
  columns: readonly Column<Row>[],
  rows: readonly Row[],
  extra: Partial<{ same: (a: Row, b: Row) => boolean; card: boolean }> = {},
) => <ResponsiveTable label="Rows" columns={columns} rows={rows} getKey={key} limit={10} testId="rows" {...extra} />;

const names = () => screen.getAllByTestId('rows.cell').map((cell) => cell.textContent);

describe('the rows of a table', () => {
  it('render again neither for the same rows nor for a parent that renders again', () => {
    const { cell, columns } = counted();
    const view = mount(table(columns, ROWS));
    expect(cell).toHaveBeenCalledTimes(2);
    view.update(table(columns, ROWS));
    expect(cell).toHaveBeenCalledTimes(2);
    // a row that came in renders, the rows kept do not
    view.update(table(columns, [...ROWS, { id: 'c', name: 'Gamma' }]));
    expect(cell).toHaveBeenCalledTimes(3);
    expect(names()).toEqual(['Alpha', 'Beta', 'Gamma']);
    // each row names its key, by which the windowed list finds it
    expect([...document.querySelectorAll('[data-key]')].map((row) => row.getAttribute('data-key'))).toEqual([
      'a',
      'b',
      'c',
    ]);
  });

  it('render again when a row is a new object, unless the caller names it the same by `same`', () => {
    const { cell, columns } = counted();
    const view = mount(table(columns, ROWS));
    // without `same`: a new object is a changed row
    view.update(table(columns, copy(ROWS)));
    expect(cell).toHaveBeenCalledTimes(4);
    // a new `same` is a new prop of every row
    const rows = copy(ROWS);
    view.update(table(columns, rows, { same: sameValue }));
    expect(cell).toHaveBeenCalledTimes(6);
    // with `same`: a new object of the same content is no change
    view.update(table(columns, copy(rows), { same: sameValue }));
    expect(cell).toHaveBeenCalledTimes(6);
    // with `same`: a new object of another content is a change, and only that row renders
    view.update(
      table(
        columns,
        [
          { id: 'a', name: 'Alpha' },
          { id: 'b', name: 'Bravo' },
        ],
        { same: sameValue },
      ),
    );
    expect(cell).toHaveBeenCalledTimes(7);
    expect(names()).toEqual(['Alpha', 'Bravo']);
  });

  it('render again when another prop of the rows changes: new columns, or the frame of a card', () => {
    const first = counted();
    const view = mount(table(first.columns, ROWS));
    const second = counted();
    view.update(table(second.columns, ROWS));
    expect(second.cell).toHaveBeenCalledTimes(2);
    // a card table rounds its last row: every row gets the new prop
    view.update(table(second.columns, ROWS, { card: true }));
    expect(second.cell).toHaveBeenCalledTimes(4);
    expect(first.cell).toHaveBeenCalledTimes(2);
  });
});
