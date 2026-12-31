// U-WEB-ui-calm-column-row: a row of a list page laid out from the columns of its table, and the orders of their heads.
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ColumnRow, columnSorts } from '../../../src/ui/calm/ColumnRow';
import type { Column } from '../../../src/ui/calm/ResponsiveTable';

interface Thing {
  readonly name: string;
  readonly size: number | null;
}

const COLUMNS: readonly Column<Thing>[] = [
  { id: 'name', header: 'Name', kind: 'title', sortable: true, sortValue: (row) => row.name, cell: (row) => row.name },
  {
    id: 'size',
    header: 'Size',
    kind: 'num',
    sortable: true,
    sortValue: (row) => row.size,
    cell: (row) => (row.size === null ? null : <b>{row.size}</b>),
  },
  { id: 'menu', header: 'Actions', kind: 'menu', cell: () => <button type="button">Menu</button> },
];

describe('a row laid out from the columns of a table', () => {
  it('names each cell by its column, but not the title and the menu, and leaves out an empty one', () => {
    const { container, rerender } = render(<ColumnRow item={{ row: { name: 'a', size: 3 }, columns: COLUMNS }} />);
    expect(container).toHaveTextContent('aSize: 3Menu');
    expect(screen.getByRole('button', { name: 'Menu' })).toBeInTheDocument();
    rerender(<ColumnRow item={{ row: { name: 'a', size: null }, columns: COLUMNS }} />);
    expect(container).toHaveTextContent('aMenu');
    expect(container).not.toHaveTextContent('Size');
  });

  it('orders by each column in its first direction, a missing value last', () => {
    const rows: readonly Thing[] = [
      { name: 'b', size: 1 },
      { name: 'a', size: null },
      { name: 'c', size: 20 },
    ];
    const sorts = columnSorts(COLUMNS, 'en');
    expect(sorts.map(({ id, label }) => [id, label])).toEqual([
      ['name', 'Name'],
      ['size', 'Size'],
    ]);
    const by = (index: number) =>
      rows
        .map((row) => ({ row, columns: COLUMNS }))
        .sort(sorts[index]!.compare)
        .map(({ row }) => row.name);
    expect(by(0)).toEqual(['a', 'b', 'c']);
    // numbers: the largest first
    expect(by(1)).toEqual(['c', 'b', 'a']);
    // a list read in pages keeps the order of the hub until its last page is read
    expect(sorts.map(({ compare }) => compare.whole)).toEqual([true, true]);
  });
});
