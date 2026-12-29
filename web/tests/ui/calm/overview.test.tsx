// U-WEB-calm-overview (ADR-796): the overview of a calm landing page – at most six summary figures, the first rows of
// a list (at most ten, marked for the guard), the link to the whole list, the folded remainder group – and the table
// that never scrolls sideways.
import { fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { type Figure, Overview, OVERVIEW_FIGURES, OVERVIEW_LIMIT, OverviewList } from '../../../src/ui/calm/Overview';
import { type Column, ResponsiveTable } from '../../../src/ui/calm/ResponsiveTable';
import { UsageBar } from '../../../src/ui/calm/UsageBar';
import { address, mount } from './harness';

interface Sub {
  readonly id: string;
  readonly name: string;
  readonly share: number;
}

const subs = (count: number): Sub[] =>
  Array.from({ length: count }, (_, index) => ({ id: `s${index}`, name: `Sub ${index}`, share: index / 20 }));
const Row = ({ item }: { readonly item: Sub }) => <span data-testid="row.name">{item.name}</span>;
const getKey = (item: Sub) => item.id;

describe('Overview', () => {
  it('shows at most six figures with label, value, hint and tone', () => {
    const figures: Figure[] = [
      { id: 'free', label: 'Frei', value: '23,5 %', hint: 'bis Montag', tone: 'good' },
      { id: 'active', label: 'Aktiv', value: '12' },
      ...Array.from({ length: 6 }, (_, index) => ({ id: `more${index}`, label: `Zahl ${index}`, value: index })),
    ];
    mount(<Overview figures={figures} />, 'de');
    expect(OVERVIEW_FIGURES).toBe(6);
    const list = screen.getByTestId('calm.overview.figures');
    expect(list.tagName).toBe('DL');
    expect(list.children).toHaveLength(6);
    const free = screen.getByTestId('calm.overview.figure.free');
    expect(within(free).getByRole('term')).toHaveTextContent('Frei');
    expect(within(free).getByRole('definition')).toHaveTextContent('23,5 %bis Montag');
    expect(free.querySelector('[data-tone]')).toHaveAttribute('data-tone', 'good');
    expect(free.querySelector('[data-tone]')!.className).toContain('text-green-800');
    const active = screen.getByTestId('calm.overview.figure.active');
    expect(within(active).getByRole('definition')).toHaveTextContent(/^12$/);
    expect(active.querySelector('[data-tone]')).toHaveAttribute('data-tone', 'neutral');
    expect(screen.getByTestId('calm.overview.figure.more3')).toBeInTheDocument();
    expect(screen.queryByTestId('calm.overview.figure.more4')).toBeNull();
    // nothing else was asked for
    expect(screen.queryByTestId('calm.overview.show-all')).toBeNull();
    expect(screen.queryByTestId('calm.overview.remainder')).toBeNull();
  });

  it('links to the whole list only when it has more than the overview shows', () => {
    const view = mount(
      <Overview total={1234} allTo="/subscriptions/all">
        <p data-testid="rows">rows</p>
      </Overview>,
      'de',
    );
    expect(screen.queryByTestId('calm.overview.figures')).toBeNull();
    expect(screen.getByTestId('rows')).toBeInTheDocument();
    const all = screen.getByRole('link', { name: 'Alle 1.234 anzeigen' });
    expect(all).toBe(screen.getByTestId('calm.overview.show-all'));
    expect(all).toHaveAttribute('href', '/subscriptions/all');
    expect(all).toHaveAttribute('data-total', '1234');
    view.update(<Overview total={OVERVIEW_LIMIT} allTo="/subscriptions/all" />);
    expect(screen.queryByTestId('calm.overview.show-all')).toBeNull();
    view.update(<Overview total={5} limit={4} allTo="/subscriptions/all" testId="subs.overview" />);
    expect(screen.getByTestId('subs.overview.show-all')).toHaveTextContent('Alle 5 anzeigen');
    // without a sub-page there is no link
    view.update(<Overview total={50} />);
    expect(screen.queryByTestId('calm.overview.show-all')).toBeNull();
  });

  it('names no number while the hub gives no total, and links while the hub has more', () => {
    const view = mount(<Overview total={null} more allTo="/all" />);
    const all = () => screen.queryByTestId('calm.overview.show-all');
    expect(all()).toHaveTextContent(/^Show all$/);
    expect(all()).not.toHaveAttribute('data-total');
    view.update(<Overview total={null} more={false} allTo="/all" />);
    expect(all()).toBeNull();
    view.update(<Overview total={null} allTo="/all" />);
    expect(all()).toBeNull();
    view.unmount();
    mount(<Overview total={null} more allTo="/all" />, 'de');
    expect(all()).toHaveTextContent(/^Alle anzeigen$/);
  });

  it('leads to the whole list when the hub sent fewer rows than asked for, however short the list is', () => {
    const view = mount(<Overview total={8} more allTo="/all" />);
    expect(screen.getByTestId('calm.overview.show-all')).toHaveTextContent(/^Show all 8$/);
    view.update(<Overview total={8} more={false} allTo="/all" />);
    expect(screen.queryByTestId('calm.overview.show-all')).toBeNull();
  });

  it('says "more than" the bound up to which the hub counts, never the number past it', () => {
    const view = mount(<Overview total={10_000} bound={10_000} allTo="/all" />);
    const all = () => screen.getByTestId('calm.overview.show-all');
    expect(all()).toHaveTextContent(/^Show all 10,000$/);
    expect(all()).toHaveAttribute('data-total', '10000');
    expect(all()).not.toHaveAttribute('data-over');
    view.update(<Overview total={10_001} bound={10_000} allTo="/all" />);
    expect(all()).toHaveTextContent(/^Show all, more than 10,000$/);
    expect(all()).toHaveAttribute('data-over', '10000');
    expect(all()).not.toHaveAttribute('data-total');
    // the bound of every list of the hub that names no other one
    view.update(<Overview total={10_001} allTo="/all" />);
    expect(all()).toHaveTextContent(/^Show all, more than 10,000$/);
    view.unmount();
    mount(<Overview total={10_001} bound={10_000} allTo="/all" />, 'de');
    expect(all()).toHaveTextContent(/^Alle anzeigen, mehr als 10.000$/);
  });

  it('takes the chosen filters along to the whole list', () => {
    const filters = { state: 'open', owner: null, q: 'zen' };
    mount(<Overview total={50} allTo="/all?tab=ci" filters={filters} />);
    expect(screen.getByTestId('calm.overview.show-all')).toHaveAttribute('href', '/all?tab=ci&state=open#q=zen');
  });

  it('says "Show all" in English', () => {
    mount(<Overview total={1234} allTo="/all" />);
    expect(screen.getByTestId('calm.overview.show-all')).toHaveTextContent(/^Show all 1,234$/);
  });

  it('says "Show all" without a number when the list has more and nobody knows how many', () => {
    const view = mount(<Overview more allTo="/all" />, 'de');
    const all = screen.getByTestId('calm.overview.show-all');
    expect(all).toHaveTextContent(/^Alle anzeigen$/);
    expect(all).toHaveAttribute('href', '/all');
    expect(all).not.toHaveAttribute('data-total');
    // a known number stays in the link
    view.update(<Overview more total={11} allTo="/all" />);
    expect(screen.getByTestId('calm.overview.show-all')).toHaveTextContent(/^Alle 11 anzeigen$/);
    view.update(<Overview more={false} allTo="/all" />);
    expect(screen.queryByTestId('calm.overview.show-all')).toBeNull();
  });

  it('leads to the page of a remainder group', () => {
    mount(<Overview remainder={{ label: '12 ungenutzte Abos', to: '/subscriptions/unused' }} />, 'de');
    const link = screen.getByRole('link', { name: '12 ungenutzte Abos' });
    expect(link).toBe(screen.getByTestId('calm.overview.remainder'));
    expect(link).toHaveAttribute('href', '/subscriptions/unused');
  });

  it('sets the way to the whole list and the way to a remainder group side by side', () => {
    const view = mount(
      <Overview total={50} allTo="/all" remainder={{ label: '12 unused subscriptions', to: '/all?use=unused' }} />,
    );
    const more = screen.getByTestId('calm.overview.more');
    expect(more.className).toContain('flex-wrap');
    expect([...more.children].map((node) => (node as HTMLElement).dataset.testid)).toEqual([
      'calm.overview.show-all',
      'calm.overview.remainder',
    ]);
    // neither way: no empty line
    view.update(<Overview total={5} allTo="/all" />);
    expect(screen.queryByTestId('calm.overview.more')).toBeNull();
    // a remainder that opens in place is no link: it stands below, on its own
    view.update(<Overview total={5} allTo="/all" remainder={{ label: '12 unused', content: <p>the twelve</p> }} />);
    expect(screen.queryByTestId('calm.overview.more')).toBeNull();
    expect(screen.getByTestId('calm.overview.remainder')).toBeInTheDocument();
  });

  it('opens a remainder group in place, folded until then', () => {
    mount(<Overview remainder={{ label: '12 unused subscriptions', content: <p>the twelve</p> }} />);
    const toggle = screen.getByTestId('calm.overview.remainder.toggle');
    expect(toggle).toHaveTextContent('12 unused subscriptions');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('the twelve')).toBeNull();
    fireEvent.click(toggle);
    expect(screen.getByText('the twelve')).toBeVisible();
    expect(address()).toBe('/page');
  });

  it('keeps an opened remainder group in the address when asked to', () => {
    mount(<Overview remainder={{ label: 'Unused', content: <p>the twelve</p>, urlKey: 'unused' }} />);
    fireEvent.click(screen.getByTestId('calm.overview.remainder.toggle'));
    expect(address()).toBe('/page?unused=1');
    expect(screen.getByText('the twelve')).toBeVisible();
  });
});

describe('OverviewList', () => {
  it('shows at most ten items and marks the list and its items for the guard', () => {
    mount(<OverviewList items={subs(12)} getKey={getKey} Row={Row} label="Subscriptions" />);
    const list = screen.getByRole('list', { name: 'Subscriptions' });
    expect(list).toBe(screen.getByTestId('calm.overview.list'));
    expect(list).toHaveAttribute('data-calm-list');
    expect(list.children).toHaveLength(OVERVIEW_LIMIT);
    expect(list.querySelectorAll('[data-calm-item]')).toHaveLength(10);
    expect(screen.getAllByTestId('calm.overview.list.item')).toHaveLength(10);
    expect(screen.getAllByTestId('row.name').map((node) => node.textContent)).toEqual(
      subs(10).map((item) => item.name),
    );
  });

  it('takes its own limit, row attributes and test id', () => {
    mount(
      <OverviewList
        items={subs(5)}
        getKey={getKey}
        Row={Row}
        label="Subscriptions"
        limit={3}
        rowAttributes={(item) => ({ className: 'row-extra', 'data-sub': item.id })}
        testId="subs.top"
      />,
    );
    const items = screen.getAllByTestId('subs.top.item');
    expect(items).toHaveLength(3);
    expect(items[2]).toHaveAttribute('data-sub', 's2');
    expect(items[2]!.className).toContain('row-extra');
  });

  it('leaves out no item its caller asked for', () => {
    mount(<OverviewList items={subs(30)} getKey={getKey} Row={Row} label="Subscriptions" limit={25} />);
    expect(screen.getAllByTestId('calm.overview.list.item')).toHaveLength(25);
  });
});

describe('ResponsiveTable', () => {
  const COLUMNS: readonly Column<Sub>[] = [
    { id: 'name', header: 'Name', cell: (row) => row.name, sortable: true },
    {
      id: 'share',
      header: 'Used',
      cell: (row) => <UsageBar share={row.share} label={`Used of ${row.name}`} />,
      priority: 2,
      align: 'end',
      sortable: true,
    },
    { id: 'id', header: 'Key', cell: (row) => row.id.toUpperCase(), priority: 3 },
  ];

  it('is a named table whose columns appear by priority and whose rows stack below md', () => {
    mount(<ResponsiveTable label="Subscriptions" columns={COLUMNS} rows={subs(12)} getKey={getKey} />);
    const table = screen.getByRole('table', { name: 'Subscriptions' });
    expect(table).toBe(screen.getByTestId('calm.table'));
    // the layout is the breakpoint's: a block of cards below md, a table from md; never a scroll box
    expect(table.className).toContain('block');
    expect(table.className).toContain('md:table');
    expect(table.className).not.toContain('overflow-x');
    const headers = screen.getAllByRole('columnheader');
    expect(headers.map((header) => header.textContent)).toEqual(['Name', 'Used', 'Key']);
    expect(headers[0]!.closest('thead')!.className).toContain('hidden md:table-header-group');
    expect(headers[0]!.className).toContain('text-left');
    expect(headers[1]!.className).toContain('text-right');
    expect(headers[2]!.className).toContain('hidden lg:table-cell');
    expect(headers.every((header) => !header.hasAttribute('aria-sort'))).toBe(true);
    // no order was asked for: plain headers
    expect(screen.queryByTestId('calm.table.sort')).toBeNull();
    const rows = screen.getAllByTestId('calm.table.row');
    expect(rows).toHaveLength(OVERVIEW_LIMIT);
    expect(rows[0]!.parentElement).toHaveAttribute('data-calm-list');
    expect(rows[0]).toHaveAttribute('data-calm-item');
    expect(rows[0]!.className).toContain('flex-col');
    expect(rows[0]!.className).toContain('md:table-row');
    const cells = within(rows[1]!).getAllByRole('cell');
    expect(cells.map((cell) => cell.getAttribute('data-column'))).toEqual(['name', 'share', 'id']);
    // a card line is "label: value": the label is the header, drawn from data-label below md only
    expect(cells[0]).toHaveTextContent(/^Sub 1$/);
    expect(cells[0]).toHaveAttribute('data-label', 'Name');
    expect(cells[0]!.className).toContain('before:content-[attr(data-label)]');
    expect(cells[0]!.className).toContain('md:before:content-none');
    expect(cells[0]!.className).toContain('min-h-8');
    expect(cells[0]!.className).toContain('md:table-cell');
    // a cell without content is no line of the card, and stays the empty cell of its column in the table
    expect(cells[0]!.className).toContain('empty:hidden');
    expect(cells[0]!.className).toContain('md:empty:table-cell');
    expect(cells[0]!.className).toContain('[overflow-wrap:anywhere]');
    expect(cells[1]!.className).toContain('hidden md:table-cell');
    expect(cells[1]!.className).toContain('md:text-right');
    expect(cells[2]!.className).toContain('hidden lg:table-cell');
    expect(cells[2]).toHaveTextContent(/^S1$/);
    expect(cells[2]).toHaveAttribute('data-label', 'Key');
    // a usage bar as a cell
    expect(within(cells[1]!).getByRole('meter', { name: 'Used of Sub 1' })).toHaveAttribute('aria-valuetext', '5%');
  });

  it('orders by a header button and says the order', () => {
    const onSort = vi.fn();
    const view = mount(
      <ResponsiveTable
        label="Abos"
        columns={COLUMNS}
        rows={subs(2)}
        getKey={getKey}
        sort={{ column: 'name', direction: 'asc' }}
        onSort={onSort}
      />,
      'de',
    );
    const [name, used, key] = screen.getAllByRole('columnheader');
    expect(name).toHaveAttribute('aria-sort', 'ascending');
    expect(used).not.toHaveAttribute('aria-sort');
    // the column that is not sortable keeps a plain header
    expect(within(key!).queryByRole('button')).toBeNull();
    const buttons = screen.getAllByTestId('calm.table.sort');
    expect(buttons.map((button) => button.getAttribute('data-column'))).toEqual(['name', 'share']);
    expect(buttons[0]).toHaveAccessibleName('Nach Name sortieren');
    expect(buttons[0]).toHaveTextContent(/^Name$/);
    // the arrow: both chevrons on a column that does not order the rows, one in the direction of the order
    const marks = (button: HTMLElement) => button.querySelector('svg')!.getAttribute('data-sorted');
    expect(marks(buttons[0]!)).toBe('asc');
    expect(marks(buttons[1]!)).toBe('none');
    fireEvent.click(buttons[1]!);
    expect(onSort).toHaveBeenCalledWith('share');
    view.update(
      <ResponsiveTable
        label="Abos"
        columns={COLUMNS}
        rows={subs(2)}
        getKey={getKey}
        sort={{ column: 'share', direction: 'desc' }}
        onSort={onSort}
      />,
    );
    expect(screen.getAllByRole('columnheader')[1]).toHaveAttribute('aria-sort', 'descending');
    expect(marks(screen.getAllByTestId('calm.table.sort')[1]!)).toBe('desc');
  });

  it('says "Sort by" in English and takes its own limit, row attributes and test id', () => {
    mount(
      <ResponsiveTable
        label="Subscriptions"
        columns={COLUMNS}
        rows={subs(5)}
        getKey={getKey}
        limit={2}
        onSort={() => undefined}
        rowAttributes={(row) => ({ className: 'row-extra', 'data-sub': row.id })}
        testId="subs.table"
      />,
    );
    expect(screen.getAllByTestId('subs.table.sort')[0]).toHaveAccessibleName('Sort by Name');
    const rows = screen.getAllByTestId('subs.table.row');
    expect(rows).toHaveLength(2);
    expect(rows[1]).toHaveAttribute('data-sub', 's1');
    expect(rows[1]!.className).toContain('row-extra');
    expect(screen.getAllByTestId('subs.table.cell')).toHaveLength(6);
    // without `scroll` there is no frame
    expect(screen.queryByTestId('subs.table.frame')).toBeNull();
    expect(screen.queryByRole('region')).toBeNull();
  });

  it('scrolls sideways inside its own frame from md on when asked, a phone keeps the cards', () => {
    mount(
      <ResponsiveTable label="Devices" columns={COLUMNS} rows={subs(2)} getKey={getKey} scroll testId="wide.table" />,
    );
    const frame = screen.getByRole('region', { name: 'Devices' });
    expect(frame).toBe(screen.getByTestId('wide.table.frame'));
    // marked on purpose for the guard of calm pages (06-web.md section 12.3c C12), reachable by keyboard
    expect(frame).toHaveAttribute('data-scroll-ok', '');
    expect(frame).toHaveAttribute('tabindex', '0');
    expect(frame.className).toContain('md:overflow-x-auto');
    expect(frame.className).not.toMatch(/(^| )overflow-x-auto/);
    // positioned, so it also clips the hidden head of a menu column, which else widens the page (C12)
    expect(frame).toHaveClass('md:relative');
    const table = within(frame).getByRole('table', { name: 'Devices' });
    expect(table).toBe(screen.getByTestId('wide.table'));
    // from md the table takes the width of its cells, at least the frame's; below md it stays a block of cards
    expect(table.className).toContain('md:w-max md:min-w-full');
    expect(table.className).toContain('block');
    expect(screen.getAllByTestId('wide.table.row')).toHaveLength(2);
  });

  it('ends with a footer row in its own row group that no order moves, a card of its filled cells below md', () => {
    const footer = { label: 'Total', cells: { name: 'All', share: '3 subscriptions', id: 'KEYS' } };
    const view = mount(
      <ResponsiveTable label="Subscriptions" columns={COLUMNS} rows={subs(3)} getKey={getKey} footer={footer} />,
    );
    const row = () => screen.getByTestId('calm.table.footer');
    expect(row()).toHaveAttribute('role', 'row');
    expect(row()).toHaveAccessibleName('Total');
    expect(row().closest('tfoot')).toHaveAttribute('role', 'rowgroup');
    // after every row, also a reversed order; a footer row is no item of the bounded list
    view.update(
      <ResponsiveTable
        label="Subscriptions"
        columns={COLUMNS}
        rows={[...subs(3)].reverse()}
        getKey={getKey}
        footer={{
          ...footer,
          cells: { share: '3 subscriptions' },
          attributes: { className: 'foot-extra', 'data-sum': '3' },
        }}
        sort={{ column: 'name', direction: 'desc' }}
        onSort={() => undefined}
      />,
    );
    const all = screen.getAllByRole('row');
    expect(all[all.length - 1]).toBe(row());
    expect(row()).not.toHaveAttribute('data-calm-item');
    expect(row()).toHaveAttribute('data-sum', '3');
    expect(row().className).toContain('foot-extra');
    // a filled cell of priority 2 is a line of the card; an empty one is none; one of priority 3 waits for lg
    const [name, share, id] = within(row()).getAllByTestId('calm.table.footer.cell');
    expect(share).toHaveTextContent(/^3 subscriptions$/);
    expect(share).toHaveAttribute('data-label', 'Used');
    expect(share!.className).toContain('before:content-[attr(data-label)]');
    expect(share!.classList.contains('hidden')).toBe(false);
    expect(share!.className).toContain('md:text-right');
    expect(name).toBeEmptyDOMElement();
    expect(name!.className).toContain('hidden md:table-cell');
    expect(id!.className).toContain('hidden lg:table-cell');
    view.update(
      <ResponsiveTable label="Subscriptions" columns={COLUMNS} rows={subs(3)} getKey={getKey} footer={footer} />,
    );
    expect(within(row()).getAllByTestId('calm.table.footer.cell')[2]).toHaveTextContent(/^KEYS$/);
    expect(within(row()).getAllByTestId('calm.table.footer.cell')[2]!.className).toContain('hidden lg:table-cell');
  });
});
