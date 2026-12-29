// The kit of the DFX Work design for the pages (06-web.md section 12.3a): the card table with its kinds and its order,
// the row menu, the segmented control, the line chart, the read-only dialog, the short ID and the page container.
import { act, fireEvent, renderHook, screen, within } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { Card } from '../../../src/ui/calm/Card';
import { LineChart, chartMax, linePoints, plainNumber, pointCount, shownLabels } from '../../../src/ui/calm/LineChart';
import { Meter, meterFill } from '../../../src/ui/calm/Meter';
import { PAGE, Page, PageHead } from '../../../src/ui/calm/Page';
import { type Column, ResponsiveTable, ROW_HIT } from '../../../src/ui/calm/ResponsiveTable';
import { RowMenu } from '../../../src/ui/calm/RowMenu';
import { Segmented } from '../../../src/ui/calm/Segmented';
import { ShortId } from '../../../src/ui/calm/ShortId';
import { compareColumn, firstDirection, nextSort, sortRows, useTableSort } from '../../../src/ui/calm/useTableSort';
import { Sheet } from '../../../src/ui/responsive/Sheet';
import { mount } from './harness';

interface Device {
  readonly id: string;
  readonly name: string;
  readonly state: string;
  readonly slots: number | null;
  readonly seen: string;
}

const DEVICES: readonly Device[] = [
  { id: 'a', name: 'Studio desk', state: 'Online', slots: 18, seen: '2 min ago' },
  { id: 'b', name: 'build runner', state: 'Limited', slots: 58, seen: 'just now' },
  { id: 'c', name: 'Office Mini', state: 'Offline', slots: null, seen: '3 days ago' },
  { id: 'd', name: 'Runner 10', state: 'Online', slots: 4, seen: '1 hour ago' },
  { id: 'e', name: 'Runner 9', state: 'Online', slots: 22, seen: '5 min ago' },
];

const remove = vi.fn();
const COLUMNS: readonly Column<Device>[] = [
  {
    id: 'name',
    header: 'Name',
    kind: 'title',
    sortable: true,
    sortValue: (row) => row.name,
    cell: (row) => (
      <a className={ROW_HIT} href={`#${row.id}`}>
        {row.name}
      </a>
    ),
  },
  {
    id: 'state',
    header: 'State',
    kind: 'status',
    sortable: true,
    sortValue: (row) => row.state,
    cell: (row) => row.state,
  },
  {
    id: 'slots',
    header: 'Slots',
    kind: 'num',
    sortable: true,
    sortValue: (row) => row.slots,
    cell: (row) => row.slots,
  },
  { id: 'seen', header: 'Last seen', kind: 'time', cell: (row) => row.seen },
  { id: 'id', header: 'ID', kind: 'extra', cell: (row) => row.id },
  {
    id: 'menu',
    header: 'Actions',
    kind: 'menu',
    cell: (row) => (
      <RowMenu
        name={row.name}
        items={[
          { id: 'open', label: 'Open', onSelect: () => undefined },
          { id: 'remove', label: 'Remove', onSelect: () => remove(row.id), danger: true },
        ]}
      />
    ),
  },
];

function Devices({ rows = DEVICES }: { readonly rows?: readonly Device[] }) {
  const sorted = useTableSort(COLUMNS, rows);
  return (
    <ResponsiveTable
      label="Devices"
      columns={COLUMNS}
      rows={sorted.rows}
      getKey={(row) => row.id}
      sort={sorted.sort}
      onSort={sorted.onSort}
      card
      empty="No device yet."
    />
  );
}

const names = () => screen.getAllByTestId('calm.table.row').map((row) => within(row).getByRole('link').textContent);
const cell = (row: HTMLElement, column: string) => row.querySelector<HTMLElement>(`[data-column="${column}"]`)!;

describe('the card table', () => {
  it('is the design table in a card once a column names its kind: head on the surface, two lines on a phone', () => {
    mount(<Devices />);
    const table = screen.getByRole('table', { name: 'Devices' });
    expect(table).toHaveAttribute('data-layout', 'card');
    const card = screen.getByTestId('calm.table.card');
    expect(card.className).toContain('rounded-lg');
    expect(card.className).toContain('border-gray-200');
    expect(card.className).toContain('bg-white');
    // the head: xs secondary text on the card's surface with a line below it, never a tinted row
    const headers = screen.getAllByRole('columnheader');
    for (const header of headers) {
      expect(header.className).toContain('text-xs');
      expect(header.className).toContain('text-gray-600');
      expect(header.className).toContain('border-b');
      expect(header.className).not.toMatch(/\bbg-/);
    }
    // the menu column has no visible header, only its name for a screen reader
    const menuHead = headers.find((header) => header.getAttribute('data-column') === 'menu')!;
    expect(within(menuHead).getByText('Actions')).toHaveClass('sr-only');
    const row = screen.getAllByTestId('calm.table.row')[0]!;
    expect(row.className).toContain('flex-wrap');
    expect(row.className).toContain('relative');
    expect(row.className).toContain('md:table-row');
    // the title: the first line beside the menu; the menu at its top right; status and time on the second line
    expect(cell(row, 'name').className).toContain('order-1');
    expect(cell(row, 'name').className).toContain('basis-[calc(100%-44px-8px)]');
    // never also the whole line, which would win and push the menu to the second line
    expect(cell(row, 'name').className).not.toMatch(/\bbasis-full\b/);
    // no cell keeps the browser's 1 px of a td below `md` (it made the 44 px menu wrap); the table's padding from `md`
    expect(cell(row, 'menu').className).toMatch(/(^|\s)p-0(\s|$)/);
    expect(cell(row, 'name').className).toMatch(/(^|\s)p-0(\s|$)/);
    expect(cell(row, 'name').className).toContain('md:px-4');
    expect(cell(row, 'menu').className).toContain('order-2');
    expect(cell(row, 'menu').className).toContain('ml-auto');
    expect(cell(row, 'state').className).toContain('order-3');
    expect(cell(row, 'state').className).toContain('mr-auto');
    // times and counts in the monospace, quiet; numbers at the end of their column
    expect(cell(row, 'seen').className).toContain('font-mono');
    expect(cell(row, 'slots').className).toContain('font-mono');
    expect(cell(row, 'slots').className).toContain('md:text-right');
    // the kind extra is left out on a phone, never a column by its place
    expect(cell(row, 'id').className).toContain('hidden min-[1181px]:table-cell');
    expect(cell(row, 'id').className).not.toContain('md:table-cell');
    expect(row.querySelector('a')!.className).toContain('after:inset-0');
  });

  it('leaves a ranked column of priority 2 or 3 out of a phone, never a menu or an extra by its priority', () => {
    const ranked: Column<Device>[] = [
      { id: 'name', header: 'Name', kind: 'title', cell: (row) => row.name },
      { id: 'two', header: 'Two', priority: 2, cell: (row) => row.state },
      { id: 'three', header: 'Three', priority: 3, cell: (row) => row.state },
      { id: 'one', header: 'One', cell: (row) => row.state },
      { id: 'extra', header: 'Extra', kind: 'extra', priority: 2, cell: (row) => row.id },
      { id: 'menu', header: 'Actions', kind: 'menu', priority: 3, cell: (row) => row.id },
    ];
    mount(<ResponsiveTable label="Ranked" columns={ranked} rows={DEVICES} getKey={(row) => row.id} card />);
    const row = screen.getAllByTestId('calm.table.row')[0]!;
    // priority 2 from `md`, priority 3 from `lg`, the default on a phone's second line
    expect(cell(row, 'two').className).toContain('hidden md:table-cell');
    expect(cell(row, 'three').className).toContain('hidden lg:table-cell');
    expect(cell(row, 'one').className).not.toMatch(/(^|\s)hidden(\s|$)/);
    // an extra keeps its own breakpoint and a menu stays in the first line, whatever their priority
    expect(cell(row, 'extra').className).toContain('hidden min-[1181px]:table-cell');
    expect(cell(row, 'extra').className).not.toContain('md:table-cell');
    expect(cell(row, 'menu').className).not.toMatch(/(^|\s)hidden(\s|$)/);
    expect(cell(row, 'menu').className).not.toContain('lg:table-cell');
  });

  it('keeps the stacked cards of a table without kinds', () => {
    mount(
      <ResponsiveTable
        label="Plain"
        columns={[{ id: 'name', header: 'Name', cell: (row: Device) => row.name }]}
        rows={DEVICES}
        getKey={(row) => row.id}
      />,
    );
    expect(screen.getByRole('table')).toHaveAttribute('data-layout', 'stacked');
    expect(screen.queryByTestId('calm.table.card')).toBeNull();
    expect(screen.getAllByTestId('calm.table.row')[0]!.className).toContain('rounded-lg');
  });

  it('orders by a header: text columns ascending first, number columns descending, missing values last', () => {
    mount(<Devices />);
    expect(names()).toEqual(['Studio desk', 'build runner', 'Office Mini', 'Runner 10', 'Runner 9']);
    const sort = (column: string) =>
      fireEvent.click(screen.getAllByTestId('calm.table.sort').find((b) => b.dataset.column === column)!);
    sort('name');
    // the locale's order, without case, numbers in a name read as numbers
    expect(names()).toEqual(['build runner', 'Office Mini', 'Runner 9', 'Runner 10', 'Studio desk']);
    const nameHead = screen.getAllByRole('columnheader')[0]!;
    expect(nameHead).toHaveAttribute('aria-sort', 'ascending');
    sort('name');
    expect(nameHead).toHaveAttribute('aria-sort', 'descending');
    expect(names()[0]).toBe('Studio desk');
    sort('slots');
    expect(names()).toEqual(['build runner', 'Runner 9', 'Studio desk', 'Runner 10', 'Office Mini']);
    expect(screen.getAllByRole('columnheader')[2]).toHaveAttribute('aria-sort', 'descending');
    sort('slots');
    // ascending, the row without a value still last
    expect(names()).toEqual(['Runner 10', 'Studio desk', 'Runner 9', 'build runner', 'Office Mini']);
    // a column without a header button: the time and the menu
    expect(screen.getAllByTestId('calm.table.sort').map((b) => b.dataset.column)).toEqual(['name', 'state', 'slots']);
    // on a phone there is no head row, as the prototype's phone rows: it is a table head from `md` only
    const head = screen.getAllByRole('columnheader')[0]!.closest('thead')!;
    expect(head.className.split(' ')).toEqual(['hidden', 'md:table-header-group']);
  });

  it('says so in one sentence when there is no row', () => {
    mount(<Devices rows={[]} />);
    expect(screen.getByTestId('calm.table.empty')).toHaveTextContent('No device yet.');
    expect(screen.queryAllByTestId('calm.table.row')).toHaveLength(0);
  });

  it('orders through its pure helpers as the hook does', () => {
    expect(firstDirection({ kind: 'num' })).toBe('desc');
    expect(firstDirection({ numeric: true })).toBe('desc');
    expect(firstDirection({ kind: 'title' })).toBe('asc');
    expect(nextSort(COLUMNS, undefined, 'slots')).toEqual({ column: 'slots', direction: 'desc' });
    expect(nextSort(COLUMNS, { column: 'slots', direction: 'desc' }, 'slots')).toEqual({
      column: 'slots',
      direction: 'asc',
    });
    expect(nextSort(COLUMNS, { column: 'slots', direction: 'desc' }, 'name')).toEqual({
      column: 'name',
      direction: 'asc',
    });
    expect(nextSort(COLUMNS, undefined, 'gone')).toEqual({ column: 'gone', direction: 'asc' });
    // no order, or a column without a value to order by: the rows as given
    expect(sortRows(DEVICES, COLUMNS, undefined)).toBe(DEVICES);
    expect(sortRows(DEVICES, COLUMNS, { column: 'seen', direction: 'asc' })).toBe(DEVICES);
    // equal values keep their order
    const twice = sortRows(DEVICES, COLUMNS, { column: 'state', direction: 'asc' });
    expect(twice.map((row) => row.id)).toEqual(['b', 'c', 'a', 'd', 'e']);
    // so do the rows without a value, all of them last
    const unread = DEVICES.map((row) => (row.id === 'a' ? { ...row, slots: null } : row));
    expect(sortRows(unread, COLUMNS, { column: 'slots', direction: 'desc' }).map((row) => row.id)).toEqual([
      'b',
      'e',
      'd',
      'a',
      'c',
    ]);
    const { result } = renderHook(() =>
      useTableSort(COLUMNS, DEVICES, { initial: { column: 'slots', direction: 'asc' } }),
    );
    expect(result.current.rows[0]!.id).toBe('d');
    act(() => result.current.onSort('slots'));
    expect(result.current.sort).toEqual({ column: 'slots', direction: 'desc' });
  });

  it('clips nothing in its card, so a last row opens its menu past the lower edge, and rounds that row instead', () => {
    mount(<Devices />);
    const card = screen.getByTestId('calm.table.card');
    expect(card.className.split(' ')).not.toContain('overflow-hidden');
    expect(card.className).not.toMatch(/\boverflow-/);
    expect(screen.getByRole('table', { name: 'Devices' }).className).toContain('md:border-separate');
    const rows = screen.getAllByTestId('calm.table.row');
    const last = rows.at(-1)!;
    expect(last.className).toContain('max-md:last:rounded-b-[11px]');
    // from md the hover tint is the cells', the outer cells of the last row take the frame's inner corners
    expect(cell(last, 'name').className).toContain('md:group-hover:bg-gray-50');
    expect(cell(last, 'name').className).toContain('md:group-last:first:rounded-bl-[11px]');
    expect(cell(last, 'menu').className).toContain('md:group-last:last:rounded-br-[11px]');
    // the menu of the last row opens and stays inside no clipping ancestor up to the card
    fireEvent.click(within(last).getByRole('button', { name: 'Actions for Runner 9' }));
    let node: HTMLElement | null = screen.getByRole('menu');
    while (node !== null && node !== card) {
      expect(node.className).not.toMatch(/\boverflow-(hidden|clip|auto|scroll)\b/);
      node = node.parentElement;
    }
    expect(screen.queryByTestId('calm.table.frame')).toBeNull();
  });

  it('caps its rows at 480 px from md in a frame a keyboard reaches, under a sticky head; not on a phone', () => {
    mount(
      <ResponsiveTable
        label="Devices"
        columns={COLUMNS}
        rows={DEVICES}
        getKey={(row) => row.id}
        card
        capped
        limit={100}
      />,
    );
    const frame = screen.getByTestId('calm.table.frame');
    expect(frame).toHaveAttribute('role', 'region');
    expect(frame).toHaveAccessibleName('Devices');
    expect(frame).toHaveAttribute('tabindex', '0');
    expect(frame).toHaveAttribute('data-capped');
    expect(frame).not.toHaveAttribute('data-scroll-ok');
    const classes = frame.className.split(' ');
    expect(classes).toEqual(expect.arrayContaining(['md:max-h-[480px]', 'md:overflow-y-auto', 'md:rounded-[11px]']));
    expect(classes.filter((name) => !name.startsWith('md:') && /^(max-h|overflow)/.test(name))).toEqual([]);
    for (const header of screen.getAllByRole('columnheader')) {
      expect(header.className).toContain('md:sticky md:top-0');
      expect(header.className).toContain('md:bg-white');
    }
  });

  it('caps its rows also without a card around it, whose inner corners the frame then does not take', () => {
    mount(
      <ResponsiveTable label="Devices" columns={COLUMNS} rows={DEVICES} getKey={(row) => row.id} capped limit={100} />,
    );
    const classes = screen.getByTestId('calm.table.frame').className.split(' ');
    expect(classes).toEqual(expect.arrayContaining(['md:max-h-[480px]', 'md:overflow-y-auto']));
    expect(classes).not.toContain('md:rounded-[11px]');
    expect(screen.queryByTestId('calm.table.card')).toBeNull();
  });

  it('leaves the rows of a column without a value to order by as they are', () => {
    const compare = compareColumn<Device>({}, 'asc', 'en');
    expect([...DEVICES].sort(compare)).toEqual(DEVICES);
    expect([...DEVICES].reverse().sort(compare)).toEqual([...DEVICES].reverse());
  });
});

describe('Card', () => {
  it('has the head of the design: 18 px bold title, the quiet monospace count, the tools at the right', () => {
    mount(
      <Card title="Members" count={4} tools={<button type="button">Invite</button>} testId="members">
        <p>body</p>
      </Card>,
    );
    const head = screen.getByTestId('members.head');
    expect(head.className.split(' ')).toEqual(
      expect.arrayContaining(['flex', 'min-h-10', 'items-center', 'gap-2', 'px-4', 'pt-4', 'pb-2']),
    );
    const title = screen.getByRole('heading', { level: 2, name: 'Members' });
    expect(title.className.split(' ')).toEqual(expect.arrayContaining(['text-lg', 'font-bold', 'tracking-tight']));
    const count = screen.getByTestId('members.count');
    expect(count).toHaveTextContent('4');
    expect(count.className.split(' ')).toEqual(expect.arrayContaining(['font-mono', 'text-xs', 'text-gray-500']));
    const tools = screen.getByRole('button', { name: 'Invite' }).parentElement!;
    expect(tools.className.split(' ')).toEqual(expect.arrayContaining(['ml-auto', 'gap-2']));
    expect(screen.getByTestId('members').className).not.toMatch(/\boverflow-/);
  });

  it('takes 16 px under its head on request, a region named by its title, and no head without title or tools', () => {
    const { unmount } = mount(
      <Card title="Profile" headBelow={16} titleId="profile-title" count="" testId="profile">
        <p>body</p>
      </Card>,
    );
    expect(screen.getByTestId('profile.head').className.split(' ')).toContain('pb-4');
    expect(screen.getByRole('region', { name: 'Profile' })).toBe(screen.getByTestId('profile'));
    expect(screen.queryByTestId('profile.count')).toBeNull();
    unmount();
    mount(
      <Card testId="plain">
        <p>body</p>
      </Card>,
    );
    expect(screen.queryByTestId('plain.head')).toBeNull();
    expect(screen.getByTestId('plain')).not.toHaveAttribute('aria-labelledby');
  });
});

describe('RowMenu', () => {
  it('is the 16 px three-dot button named for its row, 32 px from md and 44 px below, with a danger item', () => {
    remove.mockClear();
    mount(<Devices />);
    const button = screen.getByRole('button', { name: 'Actions for Studio desk' });
    expect(button).toHaveAttribute('data-look', 'row');
    expect(button.className).toContain('h-11 w-11');
    expect(button.className).toContain('md:h-8 md:w-8');
    expect(button.className).not.toContain('border');
    expect(button.querySelector('svg')!.getAttribute('class')).toContain('h-4 w-4');
    fireEvent.click(button);
    const menu = screen.getByRole('menu', { name: 'Actions for Studio desk' });
    // the design's menu: radius 12, a line, no shadow
    expect(menu.className).toContain('rounded-lg');
    expect(menu.className).not.toContain('shadow');
    const danger = within(menu).getByRole('menuitem', { name: 'Remove' });
    expect(danger).toHaveAttribute('data-destructive', 'true');
    expect(danger.className).toContain('text-red-800');
    fireEvent.click(danger);
    expect(remove).toHaveBeenCalledWith('a');
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('says it in German and renders nothing without an action', () => {
    mount(
      <>
        <RowMenu name="Bürogerät" items={[{ id: 'open', label: 'Öffnen', onSelect: () => undefined }]} />
        <RowMenu name="Leer" items={[]} testId="empty" />
      </>,
      'de',
    );
    expect(screen.getByRole('button', { name: 'Aktionen für Bürogerät' })).toBeInTheDocument();
    expect(screen.queryByTestId('empty.more')).toBeNull();
  });
});

describe('Segmented', () => {
  function Switch() {
    const [value, setValue] = useState<'list' | 'board'>('list');
    return (
      <Segmented
        value={value}
        values={['list', 'board'] as const}
        label="View"
        text={(item) => (item === 'list' ? 'List' : 'Board')}
        onChange={setValue}
        testId="view"
      />
    );
  }

  it('is as wide as its labels, never stretched, the chosen segment raised on the surface', () => {
    mount(<Switch />);
    const group = screen.getByRole('group', { name: 'View' });
    expect(group.className).toContain('inline-flex');
    expect(group.className).toContain('w-max');
    expect(group.className).toContain('grow-0');
    expect(group.className.split(' ')).not.toContain('w-full');
    expect(group.className).toContain('bg-gray-100');
    const list = screen.getByTestId('view.list');
    expect(list).toHaveAttribute('aria-pressed', 'true');
    expect(list.className).toContain('bg-white');
    // 40 px from md (with the track's inset); below md each button is a touch target of 44 px itself
    expect(list.className.split(' ')).toContain('min-h-11');
    expect(list.className).toContain('md:min-h-9');
    fireEvent.click(screen.getByTestId('view.board'));
    expect(screen.getByTestId('view.board')).toHaveAttribute('aria-pressed', 'true');
    expect(list.className).not.toContain('bg-white');
  });
});

describe('LineChart', () => {
  it('computes its scale, points and labels', () => {
    expect(chartMax([{ label: 'a', values: [0, 0] }])).toBe(1);
    expect(
      chartMax([
        { label: 'a', values: [3, 12] },
        { label: 'b', values: [20] },
      ]),
    ).toBe(20);
    expect(pointCount([{ label: 'a', values: [1, 2, 3] }], ['x'])).toBe(3);
    expect(pointCount([], [])).toBe(1);
    expect(linePoints([0, 10], 2, 10)).toBe('0.00,100.00 100.00,0.00');
    expect(linePoints([5], 1, 10)).toBe('0.00,50.00');
    expect(shownLabels(0)).toEqual([]);
    expect(shownLabels(1)).toEqual([0]);
    expect(shownLabels(2)).toEqual([0, 1]);
    expect(shownLabels(30)).toEqual([0, 14, 29]);
    expect(plainNumber(12)).toBe('12');
    expect(plainNumber(12.345)).toBe('12.3');
  });

  it('draws one line in the primary colour with three gridlines, a dot on its last point and no end label', () => {
    mount(
      <LineChart
        title="Cost"
        series={[{ label: 'This month', values: [12, 18, 15, 22] }]}
        xLabels={['1', '8', '15', '22']}
        yUnit="CHF"
      />,
    );
    const chart = screen.getByRole('img', { name: 'Cost' });
    // 220 px, 180 px below md
    expect(chart.className).toContain('h-[180px] md:h-[220px]');
    const plot = screen.getByTestId('calm.chart.plot');
    expect(plot.querySelectorAll('line')).toHaveLength(3);
    const lines = plot.querySelectorAll('polyline');
    expect(lines).toHaveLength(1);
    expect(lines[0]!.getAttribute('class')).toContain('stroke-theme-accent-border-strong');
    expect(lines[0]).toHaveAttribute('stroke-width', '2');
    expect(plot.querySelector('path, polygon')).toBeNull();
    expect(screen.getAllByTestId('calm.chart.dot')).toHaveLength(1);
    expect(screen.queryByTestId('calm.chart.end')).toBeNull();
    // the y axis: the largest value with its unit and 0; the x axis: first, middle and last
    expect(screen.getByTestId('calm.chart.y')).toHaveTextContent(/^22 CHF0$/);
    expect(screen.getByTestId('calm.chart.y').className).toContain('font-mono text-[11px]');
    expect([...screen.getByTestId('calm.chart.x').children].map((label) => label.textContent)).toEqual([
      '1',
      '8',
      '22',
    ]);
  });

  it('names its lines at their ends, the second in the tertiary colour, a third muted, at a height of its own', () => {
    mount(
      <LineChart
        title="Tokens"
        series={[
          { label: 'Large', values: [1, 4, 9] },
          { label: 'Fast', values: [2, 2, 1] },
          { label: 'Third', values: [5] },
        ]}
        xLabels={['a', 'b', 'c']}
        height={160}
        format={(value) => `${value}k`}
      />,
    );
    const chart = screen.getByRole('img', { name: 'Tokens' });
    expect(chart).toHaveStyle({ height: '160px' });
    const plot = screen.getByTestId('calm.chart.plot');
    expect(plot.querySelectorAll('polyline')).toHaveLength(3);
    const line = (at: number) => plot.querySelector(`polyline[data-series="${at}"]`)!;
    expect(line(0).getAttribute('class')).toContain('stroke-theme-accent-border-strong');
    expect(line(1).getAttribute('class')).toContain('stroke-theme-text-subtle');
    // a further line in the muted tone, thinner, drawn below the two lines of the design's colours
    expect(line(2).getAttribute('class')).toContain('stroke-theme-border-control');
    expect(line(2)).toHaveAttribute('stroke-width', '1.5');
    expect(plot.querySelector('polyline')).toBe(line(2));
    const ends = screen.getAllByTestId('calm.chart.end');
    expect(ends.map((end) => end.textContent)).toEqual(['Large', 'Fast', 'Third']);
    // the last points lie in the right half: the labels stand to their left
    expect(ends[0]!.className).toContain('-translate-x-full');
    // the first line ends at the top: its label below the point, out of the edge
    expect(ends[0]!.className).toContain('pt-1');
    expect(ends[1]!.className).toContain('-translate-y-full');
    expect(screen.getByTestId('calm.chart.y')).toHaveTextContent(/^9k0$/);
  });

  it('draws nothing for a line without a value, neither a line nor a dot nor its name', () => {
    mount(
      <LineChart
        title="Tokens"
        series={[
          { label: 'Large', values: [1, 4] },
          { label: 'Not measured', values: [] },
        ]}
        xLabels={['a', 'b']}
      />,
    );
    expect(screen.getByTestId('calm.chart.plot').querySelectorAll('polyline')).toHaveLength(1);
    expect(screen.getAllByTestId('calm.chart.dot')).toHaveLength(1);
    expect(screen.getAllByTestId('calm.chart.end').map((end) => end.textContent)).toEqual(['Large']);
  });
});

describe('Meter', () => {
  it('is full once something is used of nothing, and empty for a figure that is no number', () => {
    expect(meterFill(1, 0)).toEqual({ px: 96, tone: 'full' });
    expect(meterFill(0, 0)).toEqual({ px: 0, tone: 'ok' });
    expect(meterFill(Number.NaN, Number.NaN)).toEqual({ px: 0, tone: 'ok' });
    mount(<Meter value={2} max={0} />);
    const meter = screen.getByRole('img', { name: '100 %' });
    expect(meter).toHaveAttribute('data-tone', 'full');
    // nothing used of nothing: empty, not full
    mount(<Meter value={0} max={0} />);
    expect(screen.getByRole('img', { name: '0 %' })).toHaveAttribute('data-tone', 'ok');
  });

  it('of what is still free fills with the free part and warns from the other side', () => {
    // the limits of the use read from the other side: a warning from 20 % free down, the accent at nothing free
    expect(meterFill(38, 100, true)).toEqual({ px: 36, tone: 'ok' });
    expect(meterFill(21, 100, true).tone).toBe('ok');
    expect(meterFill(20, 100, true).tone).toBe('warn');
    expect(meterFill(0, 100, true)).toEqual({ px: 0, tone: 'full' });
    mount(<Meter value={20} max={100} label="Free capacity of Ada" free="20% free" />);
    const meter = screen.getByRole('img', { name: 'Free capacity of Ada: 20% free' });
    expect(meter).toHaveTextContent(/^20% free$/);
    expect(meter).toHaveAttribute('data-tone', 'warn');
    expect(within(meter).getByText('20% free')).toHaveClass('text-gray-500');
  });

  it('shows nothing free in red at the figure, since the bar is empty then', () => {
    mount(<Meter value={0} max={100} free="0% free" />);
    const track = screen.getByRole('img', { name: '0% free' }).firstElementChild!;
    expect(track.firstElementChild).toHaveStyle({ width: '0px' });
    expect(screen.getByText('0% free')).toHaveClass('text-red-800');
    // a meter of the use is a full red bar at its limit; its figure stays quiet
    mount(<Meter value={64} max={64} />);
    expect(screen.getByText('100 %')).toHaveClass('text-gray-500');
  });
});

describe('Sheet', () => {
  it('is the one dialog also for a read-only content: its body and the one button that closes it', () => {
    const onClose = vi.fn();
    mount(
      <Sheet title="Details" testId="details" onClose={onClose} dismiss="Close">
        <p>Read only</p>
      </Sheet>,
    );
    const dialog = screen.getByRole('dialog', { name: 'Details' });
    const button = within(dialog).getByRole('button', { name: 'Close' });
    expect(button).toBe(screen.getByTestId('details.dismiss'));
    expect(button.parentElement!.className).toContain('justify-start');
    fireEvent.click(button);
    expect(onClose).toHaveBeenCalledOnce();
  });

  it('keeps the dismissal while busy and takes the test id of its caller', () => {
    const onClose = vi.fn();
    mount(
      <Sheet title="Busy" testId="busy" busy onClose={onClose} dismiss="Close" dismissTestId="mine.close">
        <p>Working</p>
      </Sheet>,
    );
    fireEvent.click(screen.getByTestId('mine.close'));
    expect(onClose).not.toHaveBeenCalled();
  });
  it('focuses its first field on open, before a link or a button above it', () => {
    mount(
      <Sheet title="Invite" testId="invite" onClose={() => undefined}>
        <a href="#help">Help</a>
        <button type="button">Paste</button>
        <label>
          Name <input type="text" />
        </label>
      </Sheet>,
    );
    expect(screen.getByRole('textbox', { name: 'Name' })).toHaveFocus();
  });

  it("is the prototype's dialog for every caller: the bottom sheet up to 560 px, the centred card wider", () => {
    mount(
      <Sheet title="Invite user" testId="invite" onClose={() => undefined}>
        <p>Body</p>
      </Sheet>,
    );
    const sheet = screen.getByRole('dialog', { name: 'Invite user' });
    const classes = sheet.className.split(' ');
    // up to 560 px: from the lower edge, the whole width, at most 85 % high, rounded above, no line below; never the
    // full screen
    expect(classes).toEqual(expect.arrayContaining(['w-full', 'max-h-[85dvh]', 'rounded-t-lg', 'border-b-0']));
    expect(classes).not.toContain('h-full');
    expect(sheet.parentElement!.className.split(' ')).toEqual(
      expect.arrayContaining(['items-end', 'min-[561px]:items-center']),
    );
    // wider: the centred card
    expect(classes).toEqual(expect.arrayContaining(['min-[561px]:max-w-[560px]', 'min-[561px]:rounded-lg']));
  });
});

describe('ShortId', () => {
  it('shows eight characters in the monospace, the whole ID in the tooltip, and copies the whole ID', async () => {
    const copy = vi.fn(async () => undefined);
    const id = '0190f000-0000-7000-8000-0000000000dd';
    mount(<ShortId id={id} copy={copy} />);
    const button = screen.getByRole('button', { name: `Copy the ID ${id}` });
    expect(button).toHaveTextContent(/^0190f000$/);
    expect(button).toHaveAttribute('title', id);
    expect(button.className).toContain('font-mono');
    expect(button.className).toContain('text-gray-600');
    await act(async () => fireEvent.click(button));
    expect(copy).toHaveBeenCalledWith(id);
    expect(screen.getByTestId('calm.id.status')).toHaveTextContent('ID copied');
  });

  it('names an ID without a separator after its shown characters with them as a word of their own', async () => {
    const copy = vi.fn(async () => undefined);
    const id = '6a1APo3UAKdJqOyPp3L5qg';
    mount(<ShortId id={id} copy={copy} />);
    const button = screen.getByRole('button', { name: 'Copy the ID 6a1APo3U AKdJqOyPp3L5qg' });
    expect(button).toHaveTextContent(/^6a1APo3U$/);
    expect(button).toHaveAttribute('title', id);
    expect(button.className.split(' ')).not.toContain('md:min-h-6');
    await act(async () => fireEvent.click(button));
    expect(copy).toHaveBeenCalledWith(id);
  });

  it('keeps a dense table row: 44 px below md, a 24 px target inside its row from md', () => {
    mount(<ShortId id="0190f000-0000-7000-8000-0000000000dd" dense />);
    const classes = screen.getByTestId('calm.id').className.split(' ');
    expect(classes).toEqual(expect.arrayContaining(['-my-3', 'min-h-11', 'md:my-0', 'md:min-h-6']));
  });
});

describe('Page', () => {
  it('takes the whole content column with the inset of each width and no maximum width', () => {
    mount(
      <Page
        head={<PageHead title="Devices" tools={<button type="button">Add</button>} />}
        testId="page"
        data={{ 'data-x': '1' }}
      >
        <p>Body</p>
      </Page>,
    );
    const page = screen.getByTestId('page');
    expect(page.tagName).toBe('MAIN');
    expect(page).toHaveAttribute('data-x', '1');
    expect(PAGE).toContain('w-full');
    expect(PAGE).toContain('p-4');
    expect(PAGE).toContain('md:p-6');
    expect(PAGE).toContain('lg:px-8');
    expect(PAGE).not.toMatch(/max-w-|mx-auto/);
    const heading = screen.getByRole('heading', { level: 1, name: 'Devices' });
    expect(heading.className).toContain('text-[26px]');
    expect(heading.className).toContain('font-bold');
    expect(screen.getByTestId('calm.page.head.tools')).toContainElement(screen.getByRole('button', { name: 'Add' }));
  });

  it('adds the classes of its caller and leaves the tools out when there are none', () => {
    mount(
      <Page className="min-h-full" head={<PageHead title="Plain" />}>
        <p>Body</p>
      </Page>,
    );
    expect(screen.getByRole('main').className).toBe(`${PAGE} min-h-full`);
    expect(screen.queryByTestId('calm.page.head.tools')).toBeNull();
  });
});

describe('the card table with a head', () => {
  it("is the prototype's table inside its card: title, quiet count and tools above the rows", () => {
    mount(
      <ResponsiveTable
        label="Devices"
        columns={COLUMNS}
        rows={DEVICES}
        getKey={(row) => row.id}
        card
        title="Devices"
        count={5}
        tools={<button type="button">Add</button>}
      />,
    );
    const card = screen.getByRole('region', { name: 'Devices' });
    expect(card).toBe(screen.getByTestId('calm.table.card'));
    expect(within(card).getByRole('heading', { level: 2, name: 'Devices' })).toBeInTheDocument();
    expect(screen.getByTestId('calm.table.card.count')).toHaveTextContent('5');
    expect(within(screen.getByTestId('calm.table.card.head')).getByRole('button', { name: 'Add' })).toBeVisible();
    // the head stands before the table, inside the one frame
    expect(screen.getByTestId('calm.table.card.head').nextElementSibling).toBe(screen.getByRole('table'));
    expect(card.className).not.toMatch(/\boverflow-/);
  });
});
