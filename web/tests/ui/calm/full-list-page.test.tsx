// U-WEB-calm-list (ADR-796): the shell of a calm sub-page – back link, heading, search, order, filters, the number of
// results, the rows in the shared windowed list and the empty states, with the state in the address; and the same
// shell around a body of the caller's own, which gets the view of the address.
import { act, fireEvent, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { FilterDef } from '../../../src/ui/calm/FilterBar';
import {
  type FullListBodyProps,
  FullListPage,
  type FullListPageProps,
  type ListView,
  type SortDef,
} from '../../../src/ui/calm/FullListPage';
import { Info } from '../../../src/ui/calm/Info';
import { asGiven, byText } from '../../../src/ui/calm/orders';
import { address, mount } from './harness';
import { readOn } from '../reach';

interface Sub {
  readonly id: string;
  readonly name: string;
  readonly used: number;
  readonly state: 'active' | 'paused';
}

const SUBS: readonly Sub[] = [
  { id: 's1', name: 'Büro Zürich', used: 40, state: 'active' },
  { id: 's2', name: 'Atelier Bern', used: 90, state: 'paused' },
  { id: 's3', name: 'Zentrale', used: 95, state: 'active' },
];

const Row = ({ item }: { readonly item: Sub }) => <span data-testid="row.name">{item.name}</span>;
const getKey = (item: Sub) => item.id;
const text = (item: Sub) => item.name;
const SORTS: readonly SortDef<Sub>[] = [
  { id: 'name', label: 'Name', compare: (a, b) => a.name.localeCompare(b.name) },
  { id: 'used', label: 'Most used', compare: (a, b) => b.used - a.used },
];
const FILTERS: readonly FilterDef[] = [
  {
    key: 'state',
    label: 'State',
    options: [
      { value: 'active', label: 'Active' },
      { value: 'paused', label: 'Paused' },
    ],
  },
];
const matches = (item: Sub, values: Readonly<Record<string, string>>) =>
  values.state === '' || item.state === values.state;

function page(props: Partial<FullListPageProps<Sub>> = {}) {
  return (
    <FullListPage<Sub>
      title="All subscriptions"
      back={{ to: '/subscriptions', label: 'AI subscriptions' }}
      listId="tasks.list"
      items={SUBS}
      getKey={getKey}
      Row={Row}
      empty={<p data-testid="page.empty">No subscription yet.</p>}
      {...props}
    />
  );
}

const names = () => screen.queryAllByTestId('row.name').map((node) => node.textContent);

describe('FullListPage', () => {
  it('shows the back link, the heading, the count and every row in the given order', () => {
    mount(page());
    expect(screen.getByRole('main')).toBe(screen.getByTestId('calm.list'));
    // the marker by which the calm-page guard knows a full-list sub-page (C4)
    expect(screen.getByRole('main')).toHaveAttribute('data-calm-page', 'full-list');
    const back = screen.getByRole('link', { name: 'AI subscriptions' });
    expect(back).toBe(screen.getByTestId('calm.list.back'));
    expect(back).toHaveAttribute('href', '/subscriptions');
    expect(screen.getByRole('heading', { level: 1, name: 'All subscriptions' })).toBe(
      screen.getByTestId('calm.list.title'),
    );
    expect(screen.getByTestId('calm.list.count')).toHaveTextContent(/^3 entries$/);
    expect(screen.getByTestId('calm.list.count')).toHaveAttribute('data-count', '3');
    expect(names()).toEqual(['Büro Zürich', 'Atelier Bern', 'Zentrale']);
    const rows = screen.getByTestId('calm.list.rows');
    expect(rows.closest('[data-list]')).toHaveAttribute('data-list', 'tasks.list');
    expect(rows).toHaveAttribute('data-shown', '3');
    // neither a search nor filters nor an order were asked for
    expect(screen.queryByTestId('calm.filter')).toBeNull();
    expect(screen.queryByTestId('calm.list.sort')).toBeNull();
    // nor an introduction
    expect(screen.queryByTestId('calm.list.intro')).toBeNull();
  });

  it('shows the introduction of the caller between the heading and the filters', () => {
    mount(page({ text, intro: <p data-testid="page.intro">The running week.</p> }));
    const intro = screen.getByTestId('calm.list.intro');
    expect(intro).toContainElement(screen.getByTestId('page.intro'));
    const main = screen.getByRole('main');
    const order = [...main.children].map((node) => (node as HTMLElement).dataset.testid ?? node.tagName);
    expect(order.slice(0, 3)).toEqual(['HEADER', 'calm.list.intro', 'calm.filter']);
  });

  it('sets the (i) of the caller beside the heading', () => {
    const info = (
      <Info topic="All subscriptions" testId="list.info">
        Every subscription you may see.
      </Info>
    );
    const name = 'About “All subscriptions”';
    const view = mount(page({ info }));
    const heading = screen.getByRole('heading', { level: 1, name: 'All subscriptions' });
    expect(heading.parentElement).toContainElement(screen.getByRole('button', { name }));
    expect(screen.queryByText('Every subscription you may see.')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name }));
    expect(screen.getByTestId('list.info.text')).toHaveTextContent('Every subscription you may see.');
    fireEvent.click(screen.getByTestId('list.info.close'));
    view.update(page());
    expect(screen.queryByRole('button', { name })).toBeNull();
  });

  it('searches through the fragment of the address and says when nothing matches', () => {
    mount(page({ text, filters: FILTERS, matches }), 'en', '/all#q=z');
    const search = screen.getByRole('searchbox', { name: 'Search' });
    expect(search).toHaveValue('z');
    expect(names()).toEqual(['Büro Zürich', 'Zentrale']);
    // no number under a search or a filter: neither of the hits nor "x of y" (E-101)
    expect(screen.queryByTestId('calm.list.count')).toBeNull();
    fireEvent.change(search, { target: { value: 'ZEN' } });
    expect(address()).toBe('/all#q=ZEN');
    expect(names()).toEqual(['Zentrale']);
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'paused' } });
    expect(address()).toBe('/all?state=paused#q=ZEN');
    expect(names()).toEqual([]);
    expect(screen.getByTestId('calm.list.none')).toHaveTextContent('No entry matches this selection.');
    expect(screen.queryByTestId('page.empty')).toBeNull();
    expect(screen.queryByTestId('calm.list.count')).toBeNull();
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    expect(address()).toBe('/all');
    expect(names()).toHaveLength(3);
    expect(screen.getByTestId('calm.list.count')).toHaveTextContent(/^3 entries$/);
  });

  it('filters without a search, with the name of the search the caller chose otherwise', () => {
    const view = mount(page({ filters: FILTERS, matches }), 'en', '/all?state=active#q=ignored');
    expect(screen.queryByRole('searchbox')).toBeNull();
    expect(names()).toEqual(['Büro Zürich', 'Zentrale']);
    // a search text of a link is not this page's without a search
    expect(screen.queryAllByTestId('calm.filter.chip')).toHaveLength(1);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    expect(address()).toBe('/all#q=ignored');
    view.update(page({ text, searchLabel: 'Search subscriptions' }));
    expect(screen.getByRole('searchbox', { name: 'Search subscriptions' })).toBeInTheDocument();
  });

  it('takes the value of a filter for "All" as not set: no chip, every row, and the address keeps it', () => {
    mount(page({ filters: [{ ...FILTERS[0]!, all: 'all' }], matches }), 'en', '/all?state=all');
    expect(screen.getByLabelText('State')).toHaveValue('');
    expect(screen.queryByTestId('calm.filter.chip')).toBeNull();
    expect(names()).toHaveLength(3);
    expect(screen.getByTestId('calm.list.count')).toHaveTextContent(/^3 entries$/);
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'paused' } });
    expect(names()).toEqual(['Atelier Bern']);
    fireEvent.change(screen.getByLabelText('State'), { target: { value: '' } });
    expect(address()).toBe('/all?state=all');
    expect(names()).toHaveLength(3);
  });

  it('shows the state of the caller instead of a count and a list while the items are not read', () => {
    const waiting = <p data-testid="page.loading">Loading…</p>;
    const view = mount(page({ items: [], text, sorts: SORTS, ready: false, empty: waiting, intro: <p>Week</p> }));
    expect(screen.getAllByTestId('page.loading')).toHaveLength(1);
    expect(screen.queryByTestId('calm.list.count')).toBeNull();
    expect(screen.queryByTestId('calm.list.sort')).toBeNull();
    expect(screen.queryByTestId('calm.list.rows')).toBeNull();
    // the heading, the introduction and the search stay, so nothing a person uses moves when the items arrive
    expect(screen.getByTestId('calm.list.title')).toBeInTheDocument();
    expect(screen.getByTestId('calm.list.intro')).toBeInTheDocument();
    const search = screen.getByRole('searchbox');
    view.update(page({ text, sorts: SORTS, ready: true, intro: <p>Week</p> }));
    expect(screen.getByRole('searchbox')).toBe(search);
    expect(screen.queryByTestId('page.loading')).toBeNull();
    expect(screen.getByTestId('calm.list.count')).toHaveTextContent(/^3 entries$/);
    expect(names()).toEqual(['Atelier Bern', 'Büro Zürich', 'Zentrale']);
  });

  it('orders by the choice in the address; the first order is the default', () => {
    mount(page({ sorts: SORTS }), 'en', '/all?sort=unknown');
    const sort = screen.getByLabelText('Sort by');
    expect(sort).toBe(screen.getByTestId('calm.list.sort'));
    expect(sort).toHaveValue('name');
    expect(names()).toEqual(['Atelier Bern', 'Büro Zürich', 'Zentrale']);
    fireEvent.change(sort, { target: { value: 'used' } });
    expect(address()).toBe('/all?sort=used');
    expect(names()).toEqual(['Zentrale', 'Atelier Bern', 'Büro Zürich']);
    expect(sort).toHaveValue('used');
    fireEvent.change(sort, { target: { value: 'name' } });
    expect(address()).toBe('/all');
    expect(names()).toEqual(['Atelier Bern', 'Büro Zürich', 'Zentrale']);
  });

  it('opens in the order of a link', () => {
    mount(page({ sorts: SORTS }), 'en', '/all?sort=used');
    expect(names()).toEqual(['Zentrale', 'Atelier Bern', 'Büro Zürich']);
    expect(screen.getByTestId('calm.list.sort')).toHaveValue('used');
  });

  it('has no order control without orders to choose from', () => {
    mount(page({ sorts: [] }));
    expect(screen.queryByTestId('calm.list.sort')).toBeNull();
    expect(names()).toHaveLength(3);
  });

  it('shows the empty state of the caller when there is no item at all', () => {
    mount(page({ items: [], text }));
    expect(screen.getByTestId('page.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('calm.list.none')).toBeNull();
    expect(screen.getByTestId('calm.list.count')).toHaveTextContent(/^0 entries$/);
  });

  it('speaks German and formats the numbers by the locale', () => {
    const many = Array.from({ length: 1234 }, (_, index) => ({ ...SUBS[0]!, id: `m${index}`, name: `Abo ${index}` }));
    const view = mount(page({ items: many, text, sorts: SORTS, testId: 'subs.all' }), 'de', '/all');
    expect(screen.getByTestId('subs.all.count')).toHaveTextContent(/^1\.234 Einträge$/);
    expect(screen.getByRole('searchbox', { name: 'Suchen' })).toBeInTheDocument();
    expect(screen.getByLabelText('Sortieren nach')).toBe(screen.getByTestId('subs.all.sort'));
    // a window of the list, not every row
    expect(screen.getByTestId('subs.all.rows')).toHaveAttribute('data-shown', '50');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'abo 12' } });
    expect(screen.queryByTestId('subs.all.count')).toBeNull();
    expect(names()[0]).toBe('Abo 12');
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'nichts' } });
    expect(screen.getByTestId('subs.all.none')).toHaveTextContent('Kein Eintrag passt zu dieser Auswahl.');
    view.update(page({ items: [SUBS[0]!], testId: 'subs.all' }));
    expect(screen.getByTestId('subs.all.count')).toHaveTextContent(/^1 Eintrag$/);
  });

  describe('what a screen reader hears of a changed list', () => {
    const region = () => screen.getByTestId('calm.list.changed');

    it.each([
      ['en', 'Search', 'The list was updated.', 'No entry matches this selection.'],
      ['de', 'Suchen', 'Die Liste wurde aktualisiert.', 'Kein Eintrag passt zu dieser Auswahl.'],
    ] as const)('says every search, filter and order, without a number (%s)', (locale, field, changed, none) => {
      mount(page({ text, sorts: SORTS, filters: FILTERS, matches }), locale, '/all');
      const stands = region();
      expect(stands).toHaveAttribute('aria-live', 'polite');
      // the first list is no change
      expect(stands).toBeEmptyDOMElement();
      const heard: Element[] = [];
      const says = (words: string) => {
        // the same region, and each time a node of its own: the same words twice are heard twice
        expect(region()).toBe(stands);
        expect(stands.textContent).toBe(words);
        expect(heard).not.toContain(stands.firstElementChild);
        heard.push(stands.firstElementChild!);
      };
      const search = (value: string) =>
        fireEvent.change(screen.getByRole('searchbox', { name: field }), { target: { value } });
      search('z');
      says(changed);
      search('zen');
      says(changed);
      search('nichts');
      expect(screen.getByTestId('calm.list.none')).toHaveTextContent(none);
      says(none);
      search('nichts da');
      says(none);
      search('');
      says(changed);
      fireEvent.change(screen.getByLabelText('State'), { target: { value: 'paused' } });
      says(changed);
      fireEvent.change(screen.getByTestId('calm.list.sort'), { target: { value: 'used' } });
      says(changed);
      // blanks search nothing: no change
      search(' ');
      expect(stands.firstElementChild).toBe(heard.at(-1));
    });

    it('says the answer of a list that is read again, and nothing while it is read', () => {
      const props: Partial<FullListPageProps<Sub>> = { sorts: SORTS, empty: <p data-testid="page.waiting">Reading</p> };
      const view = mount(page({ ...props, items: [], ready: false }));
      const stands = region();
      expect(stands).toBeEmptyDOMElement();
      view.update(page(props));
      expect(stands).toBeEmptyDOMElement();
      view.update(page({ ...props, items: [], ready: false }));
      expect(stands).toBeEmptyDOMElement();
      view.update(page(props));
      expect(region()).toBe(stands);
      expect(stands).toHaveTextContent(/^The list was updated\.$/);
    });

    it('hears a filter outside the shell, which takes the number away as one of the shell', () => {
      const view = mount(page());
      expect(screen.getByTestId('calm.list.count')).toBeInTheDocument();
      view.update(page({ narrowedBy: '3d' }));
      expect(region()).toHaveTextContent(/^The list was updated\.$/);
      expect(screen.queryByTestId('calm.list.count')).toBeNull();
      const row = screen.getAllByTestId('row.name')[0]!.closest('[aria-setsize]');
      expect(row).toHaveAttribute('aria-setsize', '-1');
      // none is left: the caller's words stand on the page
      view.update(page({ narrowedBy: '7d', items: [] }));
      expect(screen.getByTestId('page.empty')).toBeInTheDocument();
      expect(region()).toHaveTextContent(/^No entry matches this selection\.$/);
    });

    it('goes from "none loaded so far" to "none" once the last page is read', () => {
      const props: Partial<FullListPageProps<Sub>> = { text, hasMore: true, onLoadMore: vi.fn() };
      const view = mount(page(props), 'en', '/all');
      fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'nothing' } });
      expect(region()).toHaveTextContent(/^No entry loaded so far matches this selection\.$/);
      view.update(page({ ...props, hasMore: false }));
      expect(region()).toHaveTextContent(/^No entry matches this selection\.$/);
    });
  });

  it('says "1 entry" in English', () => {
    mount(page({ items: [SUBS[0]!] }));
    expect(screen.getByTestId('calm.list.count')).toHaveTextContent(/^1 entry$/);
  });

  describe('with a body of its own', () => {
    const CHOICES = [
      { id: 'name', label: 'Name' },
      { id: 'used', label: 'Most used' },
    ];
    const body = (view: ListView) => (
      <p data-testid="page.body" data-query={view.query} data-sort={String(view.sort)} data-state={view.values.state}>
        Levels
      </p>
    );
    const own = (props: Partial<FullListBodyProps> = {}) => (
      <FullListPage
        title="All subscriptions"
        back={{ to: '/subscriptions', label: 'AI subscriptions' }}
        body={body}
        {...props}
      />
    );

    it('keeps the way back, the heading and the marker of a full list, and renders the body of the caller', () => {
      mount(own());
      const main = screen.getByRole('main');
      expect(main).toBe(screen.getByTestId('calm.list'));
      expect(main).toHaveAttribute('data-calm-page', 'full-list');
      expect(screen.getByTestId('calm.list.back')).toHaveAttribute('href', '/subscriptions');
      expect(screen.getByRole('heading', { level: 1, name: 'All subscriptions' })).toBeInTheDocument();
      expect(main).toContainElement(screen.getByTestId('page.body'));
      // no rows of the shell, no count of them; no search, no order and no filter that were not asked for
      expect(screen.queryByTestId('calm.list.rows')).toBeNull();
      expect(screen.queryByTestId('calm.list.count')).toBeNull();
      expect(screen.queryByTestId('calm.filter')).toBeNull();
      expect(screen.queryByTestId('calm.list.sort')).toBeNull();
      expect(screen.getByTestId('page.body')).toHaveAttribute('data-query', '');
      expect(screen.getByTestId('page.body')).toHaveAttribute('data-sort', 'null');
    });

    it('gives the body the search, the order and the filters of the address, and writes them there', () => {
      mount(
        own({ search: true, searchLabel: 'Search subscriptions', sorts: CHOICES, filters: FILTERS }),
        'en',
        '/all?sort=used&state=paused#q=bern',
      );
      const shown = screen.getByTestId('page.body');
      expect(shown).toHaveAttribute('data-query', 'bern');
      expect(shown).toHaveAttribute('data-sort', 'used');
      expect(shown).toHaveAttribute('data-state', 'paused');
      const search = screen.getByRole('searchbox', { name: 'Search subscriptions' });
      expect(search).toHaveValue('bern');
      fireEvent.change(search, { target: { value: 'zen' } });
      expect(address()).toBe('/all?sort=used&state=paused#q=zen');
      expect(screen.getByTestId('page.body')).toHaveAttribute('data-query', 'zen');
      // the first order is the default and leaves the address as it is
      const sort = screen.getByLabelText('Sort by');
      expect(sort).toBe(screen.getByTestId('calm.list.sort'));
      fireEvent.change(sort, { target: { value: 'name' } });
      expect(address()).toBe('/all?state=paused#q=zen');
      expect(screen.getByTestId('page.body')).toHaveAttribute('data-sort', 'name');
      fireEvent.click(screen.getByTestId('calm.filter.reset'));
      expect(address()).toBe('/all');
      expect(screen.getByTestId('page.body')).toHaveAttribute('data-query', '');
      expect(screen.getByTestId('page.body')).toHaveAttribute('data-state', '');
    });

    it('takes an unknown order of a link as the first one and ignores a search it does not have', () => {
      mount(own({ sorts: CHOICES, intro: <p data-testid="page.intro">Fable</p> }), 'en', '/all?sort=unknown#q=x');
      expect(screen.getByTestId('page.body')).toHaveAttribute('data-sort', 'name');
      expect(screen.getByTestId('page.body')).toHaveAttribute('data-query', '');
      expect(screen.queryByRole('searchbox')).toBeNull();
      // the introduction between the heading and the order, as on every sub-page
      const main = screen.getByRole('main');
      const order = [...main.children].map((node) => (node as HTMLElement).dataset.testid ?? node.tagName);
      expect(order).toEqual(['HEADER', 'calm.list.intro', 'DIV', 'page.body']);
    });
  });

  describe('with filters of the page', () => {
    const controls = <input aria-label="Repository" data-testid="page.repo" />;

    it('names what the empty search field searches', () => {
      mount(page({ text, searchPlaceholder: 'Words from the name' }));
      expect(screen.getByRole('searchbox', { name: 'Search' })).toHaveAttribute('placeholder', 'Words from the name');
    });

    it('holds the controls of the page behind "More filters" of its one bar, also without a search or a filter', () => {
      mount(page({ custom: { controls, chips: [] } }));
      expect(screen.getAllByTestId('calm.filter')).toHaveLength(1);
      expect(screen.queryByTestId('calm.filter.search')).toBeNull();
      expect(screen.queryByTestId('page.repo')).toBeNull();
      expect(screen.queryByTestId('calm.filter.reset')).toBeNull();
      fireEvent.click(screen.getByTestId('calm.filter.more'));
      expect(screen.getByRole('dialog', { name: 'More filters' })).toContainElement(screen.getByTestId('page.repo'));
      // the open state is the bar's own: the address stays as it is
      expect(address()).toBe('/page');
      expect(screen.getByTestId('calm.list.count')).toHaveTextContent(/^3 entries$/);
    });

    it('shows the chips of the page and clears everything with the one "Reset", in one change of the address', () => {
      const onRemove = vi.fn();
      const onReset = vi.fn();
      const custom = {
        controls,
        chips: [{ key: 'repo', label: 'Repository', value: 'web', onRemove }],
        // "Reset" of the page: a key removed, a key set, beside the shell's own
        reset: { labels: null, open: '0' },
        onReset,
      };
      mount(
        page({ text, filters: FILTERS, matches, custom }),
        'en',
        '/all?tab=x&state=active&labels=a,b&open=1&sort=used#q=z',
      );
      expect(screen.getByTestId('calm.filter.more')).toHaveTextContent(/^More filters \(1 active\)$/);
      expect(screen.getAllByTestId('calm.filter.chip').map((chip) => chip.textContent)).toEqual([
        'State: Active',
        'Repository: web',
      ]);
      fireEvent.click(screen.getAllByTestId('calm.filter.chip')[1]!);
      expect(onRemove).toHaveBeenCalledTimes(1);
      expect(screen.getAllByTestId('calm.filter.reset')).toHaveLength(1);
      fireEvent.click(screen.getByTestId('calm.filter.reset'));
      // the search, the shell's filter and the keys of the page are gone; what is no filter stays
      expect(address()).toBe('/all?tab=x&open=0&sort=used');
      expect(onReset).toHaveBeenCalledTimes(1);
    });

    it('resets without a part of the page in the address or in its state', () => {
      mount(page({ text, custom: { controls, chips: [], active: true } }), 'en', '/all?labels=a#q=z');
      expect(names()).toEqual(['Büro Zürich', 'Zentrale']);
      fireEvent.click(screen.getByTestId('calm.filter.reset'));
      expect(address()).toBe('/all?labels=a');
      expect(names()).toHaveLength(3);
      // a filter of the page is still set, also without a chip: the page states no number
      expect(screen.queryByTestId('calm.list.count')).toBeNull();
    });

    it('takes a chip of the page as a filter of the list: no number while it stands', () => {
      const chips = [{ key: 'repo', label: 'Repository', value: 'web', onRemove: vi.fn() }];
      const view = mount(page({ items: SUBS.slice(0, 2), custom: { controls, chips } }));
      expect(names()).toHaveLength(2);
      expect(screen.queryByTestId('calm.list.count')).toBeNull();
      view.update(page({ items: SUBS.slice(0, 2), custom: { controls, chips: [], active: false } }));
      expect(screen.getByTestId('calm.list.count')).toHaveTextContent(/^2 entries$/);
    });

    it('states a number only without a search and a filter, also to a screen reader (E-101)', () => {
      const said = () => screen.queryByTestId('calm.list.count')?.textContent ?? null;
      const size = () =>
        screen.getByTestId('calm.list.rows').querySelector('[aria-setsize]')!.getAttribute('aria-setsize');
      mount(page({ text, filters: FILTERS, matches }), 'en', '/all?state=active');
      expect([names().length, said(), size()]).toEqual([2, null, '-1']);
      fireEvent.change(screen.getByLabelText('State'), { target: { value: '' } });
      expect([names().length, said(), size()]).toEqual([3, '3 entries', '3']);
      fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'zen' } });
      expect([names().length, said(), size()]).toEqual([1, null, '-1']);
      // blanks search nothing
      fireEvent.change(screen.getByRole('searchbox'), { target: { value: ' ' } });
      expect([names().length, said(), size()]).toEqual([3, '3 entries', '3']);
    });

    it('keeps the open state of "More filters" in the address under the key of the page', () => {
      mount(page({ text, custom: { controls, chips: [] }, moreKey: 'filters' }), 'en', '/all?filters=1&sort=used');
      // a link opens the filters
      expect(screen.getByRole('dialog', { name: 'More filters' })).toContainElement(screen.getByTestId('page.repo'));
      fireEvent.click(screen.getByTestId('calm.filter.done'));
      expect(address()).toBe('/all?sort=used');
      expect(screen.queryByRole('dialog')).toBeNull();
      fireEvent.click(screen.getByTestId('calm.filter.more'));
      expect(address()).toBe('/all?sort=used&filters=1');
      expect(screen.getByRole('dialog')).toBeInTheDocument();
    });

    it('passes them through the shell of a page with a body of its own', () => {
      const onReset = vi.fn();
      mount(
        <FullListPage
          title="All subscriptions"
          back={{ to: '/subscriptions', label: 'AI subscriptions' }}
          search
          searchPlaceholder="Words from the name"
          filters={FILTERS}
          custom={{
            controls,
            chips: [{ key: 'repo', label: 'Repository', value: 'web', onRemove: vi.fn() }],
            reset: { labels: null },
            onReset,
          }}
          moreKey="filters"
          body={(view) => <p data-testid="page.body">{JSON.stringify(view)}</p>}
        />,
        'en',
        '/all?state=paused&labels=a&filters=0#q=bern',
      );
      expect(screen.getByTestId('calm.filter.search')).toHaveAttribute('placeholder', 'Words from the name');
      // the search, the one filter and "More filters", which holds the controls of the page and counts its chip
      expect(screen.queryAllByTestId('calm.filter.select')).toHaveLength(1);
      expect(screen.queryByRole('dialog')).toBeNull();
      expect(screen.getByTestId('calm.filter.more')).toHaveTextContent(/^More filters \(1 active\)$/);
      expect(screen.getByTestId('page.body')).toHaveTextContent(
        JSON.stringify({ query: 'bern', sort: null, values: { q: 'bern', state: 'paused' } }),
      );
      fireEvent.click(screen.getByTestId('calm.filter.reset'));
      expect(address()).toBe('/all?filters=0');
      expect(onReset).toHaveBeenCalledTimes(1);
    });
  });

  it('hands the window, the paging and the row options to the windowed list', () => {
    const onLoadMore = vi.fn();
    const same = vi.fn((a: Sub, b: Sub) => a.name === b.name);
    const many = Array.from({ length: 10 }, (_, index) => ({ ...SUBS[0]!, id: `m${index}`, name: `Sub ${index}` }));
    const props: Partial<FullListPageProps<Sub>> = {
      items: many,
      page: 2,
      maxRows: 6,
      hasMore: true,
      loading: false,
      onLoadMore,
      same,
      rowAttributes: (item) => ({ className: 'row-extra', 'data-sub': item.id }),
    };
    const view = mount(page(props));
    const rows = screen.getByTestId('calm.list.rows');
    expect(rows).toHaveAttribute('data-shown', '4');
    expect(rows.firstElementChild).toHaveAttribute('data-sub', 'm0');
    expect(rows.firstElementChild!.className).toContain('row-extra');
    // an opened action menu of a row is not cut at the row's edge
    expect(rows.firstElementChild!.className).toContain('[&:has([role=menu])]:[content-visibility:visible]');
    readOn('calm.list.rows');
    expect(rows).toHaveAttribute('data-shown', '6');
    view.update(page({ ...props, items: many.map((item) => ({ ...item })) }));
    expect(same).toHaveBeenCalled();
    // the window reaches the loaded end only after further moves
    readOn('calm.list.rows');
    readOn('calm.list.rows');
    readOn('calm.list.rows');
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    view.update(page({ ...props, loading: true }));
    expect(screen.getByTestId('calm.list.rows.older')).toHaveTextContent('Loading…');
  });

  it('shows another order from its first row on, also to a reader who scrolled', () => {
    const many = Array.from({ length: 10 }, (_, index) => ({
      ...SUBS[0]!,
      id: `m${index}`,
      name: `Sub ${index}`,
      used: index,
    }));
    mount(page({ items: many, page: 2, maxRows: 4, sorts: SORTS }), 'en', '/all');
    for (let step = 0; step < 2; step += 1) readOn('calm.list.rows');
    expect(names()).toEqual(['Sub 4', 'Sub 5', 'Sub 6', 'Sub 7']);
    fireEvent.change(screen.getByTestId('calm.list.sort'), { target: { value: 'used' } });
    expect(names()).toEqual(['Sub 9', 'Sub 8', 'Sub 7', 'Sub 6']);
  });

  it('gives the focus that waits at its end to the row of the page, never to a live row the order puts last', () => {
    const onLoadMore = vi.fn();
    const props: Partial<FullListPageProps<Sub>> = { sorts: SORTS, hasMore: true, loading: false, onLoadMore };
    const live: Sub = { id: 'live', name: 'Lager Basel', used: 1, state: 'active' };
    const next: Sub = { id: 'next', name: 'Archiv Chur', used: 92, state: 'active' };
    const view = mount(page(props), 'en', '/all?sort=used');
    const end = () => screen.getByTestId('calm.list.rows.older');
    act(() => end().focus());
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    view.update(page({ ...props, loading: true }));
    // the hub names a live row first, the order of the page shows it behind every other one
    view.update(page({ ...props, items: [live, ...SUBS] }));
    expect(names().at(-1)).toBe('Lager Basel');
    expect(end()).toHaveFocus();
    expect(onLoadMore).toHaveBeenCalledTimes(2);
    view.update(page({ ...props, items: [live, ...SUBS], loading: true }));
    view.update(page({ ...props, items: [live, ...SUBS, next] }));
    expect(names()[1]).toBe('Archiv Chur');
    expect(document.activeElement).toHaveTextContent(/^Archiv Chur$/);
  });

  it('states no number of results while the hub has a further page', () => {
    const props: Partial<FullListPageProps<Sub>> = { text, sorts: SORTS, filters: FILTERS, matches, hasMore: true };
    const view = mount(page(props), 'en', '/all');
    // the loaded items are not the whole list: neither their number …
    expect(screen.queryByTestId('calm.list.count')).toBeNull();
    expect(screen.queryByRole('status')).toBeNull();
    expect(names()).toHaveLength(3);
    // … nor that of a search or a filter over them; the order stays, at the end of its line
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'z' } });
    expect(names()).toEqual(['Büro Zürich', 'Zentrale']);
    expect(screen.queryByTestId('calm.list.count')).toBeNull();
    const sort = screen.getByTestId('calm.list.sort');
    expect(sort.closest('div')!.className).toContain('justify-end');
    expect(sort.closest('div')!.className).not.toContain('justify-between');
    // the last page is read: without the search the number of the whole list is stated
    view.update(page({ ...props, hasMore: false }));
    expect(screen.queryByTestId('calm.list.count')).toBeNull();
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: '' } });
    expect(screen.getByTestId('calm.list.count')).toHaveTextContent(/^3 entries$/);
    expect(screen.getByTestId('calm.list.sort').closest('div')!.className).toContain('justify-between');
  });

  describe('with an order of the whole list alone', () => {
    const orders = [
      { id: 'given', label: 'As given', compare: asGiven },
      { id: 'name', label: 'By name', compare: byText(text, 'en') },
    ];
    const given = ['Büro Zürich', 'Atelier Bern', 'Zentrale'];
    const reading = () => screen.queryByTestId('calm.list.reading');

    it('keeps the given order and says so until the last page is read, also after a failed one', () => {
      const props: Partial<FullListPageProps<Sub>> = { sorts: orders, hasMore: true, onLoadMore: vi.fn() };
      const view = mount(page(props), 'en', '/all');
      const region = screen.getByTestId('calm.list.changed');
      expect(reading()).toBeNull();
      fireEvent.change(screen.getByTestId('calm.list.sort'), { target: { value: 'name' } });
      expect(address()).toBe('/all?sort=name');
      expect(screen.getByTestId('calm.list.sort')).toHaveValue('name');
      expect(names()).toEqual(given);
      expect(reading()).toHaveAttribute('role', 'status');
      expect(reading()).toHaveTextContent(/^The chosen order applies once the whole list is loaded…$/);
      // the chosen order is no change of the list before it applies
      expect(region).toBeEmptyDOMElement();
      view.update(page({ ...props, failed: true }));
      expect(names()).toEqual(given);
      expect(reading()).toBeVisible();
      view.update(page({ ...props, hasMore: false }));
      expect(names()).toEqual(['Atelier Bern', 'Büro Zürich', 'Zentrale']);
      expect(reading()).toBeNull();
      expect(region).toHaveTextContent(/^The list was updated\.$/);
    });

    it('says it in German, and not while the first page is read', () => {
      const props: Partial<FullListPageProps<Sub>> = { sorts: orders, sortStays: true, hasMore: true };
      const view = mount(page({ ...props, items: [], ready: false }), 'de', '/all?sort=name');
      expect(reading()).toBeNull();
      view.update(page(props));
      expect(reading()).toHaveTextContent(/^Die gewählte Reihenfolge gilt, sobald die ganze Liste geladen ist…$/);
    });

    it('applies any other order to the rows it has', () => {
      mount(page({ sorts: SORTS, hasMore: true }), 'en', '/all?sort=used');
      expect(names()).toEqual(['Zentrale', 'Atelier Bern', 'Büro Zürich']);
      expect(reading()).toBeNull();
    });
  });

  it('keeps the control of the order while a list is read whose orders come from the hub and from the page', () => {
    const waiting = <p data-testid="page.waiting">Reading</p>;
    const view = mount(page({ items: [], sorts: SORTS, ready: false, empty: waiting }));
    expect(screen.queryByTestId('calm.list.sort')).toBeNull();
    view.update(page({ items: [], sorts: SORTS, sortStays: true, ready: false, empty: waiting }));
    expect(screen.getByTestId('calm.list.sort')).toBeVisible();
    expect(screen.getByTestId('page.waiting')).toBeVisible();
    expect(screen.queryByTestId('calm.list.count')).toBeNull();
    view.update(page({ items: [], sortStays: true, ready: false, empty: waiting }));
    expect(screen.queryByTestId('calm.list.sort')).toBeNull();
  });

  describe('of a list the hub orders and searches', () => {
    const byHub = (total: number | null, narrowed = false, asked = '', resting = false) => ({
      byHub: { searched: true, narrowed, asked, resting, total },
    });
    const said = () => screen.queryByTestId('calm.list.count')?.textContent ?? null;
    const size = () =>
      screen.getByTestId('calm.list.rows').querySelector('[aria-setsize]')!.getAttribute('aria-setsize');

    it('states the number of the hub, never that of the loaded rows', () => {
      const view = mount(page({ ...byHub(57), hasMore: true }));
      expect(names()).toHaveLength(3);
      expect([said(), size()]).toEqual(['57 entries', '57']);
      view.update(page(byHub(57)));
      expect([said(), size()]).toEqual(['57 entries', '57']);
      view.update(page({ ...byHub(1), items: [SUBS[0]!] }));
      expect(said()).toBe('1 entry');
      // above its bound the hub's number is none of the list
      view.update(page(byHub(10_001)));
      expect([said(), size()]).toEqual(['more than 10,000 entries', '-1']);
      view.update(page(byHub(10_000)));
      expect([said(), size()]).toEqual(['10,000 entries', '10000']);
    });

    it('states an exact number of the hub as it is, also above the bound of the other lists', () => {
      mount(page({ byHub: { ...byHub(10_001).byHub, searched: false, exact: true } }));
      expect([said(), size()]).toEqual(['10,001 entries', '10001']);
    });

    it('states none where the hub names none, also when every row is read', () => {
      const view = mount(page(byHub(null)));
      expect(names()).toHaveLength(3);
      expect([said(), size()]).toEqual([null, '-1']);
      view.update(page({ ...byHub(null), hasMore: true }));
      expect([said(), size()]).toEqual([null, '-1']);
    });

    it('states none under a search or a filter, whatever the answer names', () => {
      const view = mount(page(byHub(3, true)));
      expect(names()).toHaveLength(3);
      expect([said(), size()]).toEqual([null, '-1']);
      view.update(page({ ...byHub(0, true), items: [] }));
      expect(said()).toBeNull();
      expect(screen.getByTestId('calm.list.none')).toBeVisible();
      expect(screen.queryByTestId('page.empty')).toBeNull();
    });

    it('lets a screen reader hear each answer of the hub once, never what is typed or still asked for', () => {
      const view = mount(page(byHub(3)));
      const region = screen.getByTestId('calm.list.changed');
      const type = (value: string) => fireEvent.change(screen.getByRole('searchbox'), { target: { value } });
      // typed, and waiting to be asked for
      type('zen');
      view.update(page(byHub(3, false, '', true)));
      expect(region).toBeEmptyDOMElement();
      // asked for
      view.update(page({ ...byHub(null, true, 'zen'), items: [], ready: false }));
      expect(region).toBeEmptyDOMElement();
      // answered while the next text is typed: its own answer is said, not this one
      type('zent');
      const found = { items: [SUBS[2]!] };
      view.update(page({ ...byHub(null, true, 'zen', true), ...found }));
      expect(region).toBeEmptyDOMElement();
      view.update(page({ ...byHub(null, true, 'zent'), items: [], ready: false }));
      view.update(page({ ...byHub(null, true, 'zent'), ...found }));
      expect(region).toHaveTextContent(/^The list was updated\.$/);
      const heard = region.firstElementChild;
      view.update(page({ ...byHub(null, true, 'zent'), ...found }));
      expect(region.firstElementChild).toBe(heard);
      // typed on and taken back before the hub was asked: nothing changed
      view.update(page({ ...byHub(null, true, 'zent', true), ...found }));
      view.update(page({ ...byHub(null, true, 'zent'), ...found }));
      expect(region.firstElementChild).toBe(heard);
      // an answer without a hit
      view.update(page({ ...byHub(null, true, 'nothing'), items: [], ready: false }));
      expect(region.firstElementChild).toBe(heard);
      view.update(page({ ...byHub(null, true, 'nothing'), items: [] }));
      expect(region).toHaveTextContent(/^No entry matches this selection\.$/);
    });

    it('says nothing of an empty list while a text is typed', () => {
      mount(page({ ...byHub(0), items: [] }));
      fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'zen' } });
      expect(screen.getByTestId('calm.list.changed')).toBeEmptyDOMElement();
    });
  });

  it('reads on and says nothing of the whole list when no loaded item is shown and the hub has more', () => {
    const onLoadMore = vi.fn();
    const props: Partial<FullListPageProps<Sub>> = { text, filters: FILTERS, matches, hasMore: true, onLoadMore };
    const view = mount(page(props), 'en', '/all#q=nothing');
    // no loaded item matches: that is said of the loaded ones only, and the next page stays reachable
    expect(names()).toEqual([]);
    expect(screen.queryByTestId('calm.list.none')).toBeNull();
    expect(screen.queryByTestId('page.empty')).toBeNull();
    expect(screen.getByTestId('calm.list.none-loaded')).toHaveTextContent(
      /^No entry loaded so far matches this selection\.$/,
    );
    readOn('calm.list.rows');
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    view.update(page({ ...props, loading: true }));
    expect(screen.getByTestId('calm.list.rows.older')).toHaveTextContent(/^Loading…$/);
    // the same with a filter instead of a search, and without a way to load: the text alone
    view.update(page({ text, filters: FILTERS, matches: () => false, hasMore: true }));
    expect(screen.getByTestId('calm.list.none-loaded')).toBeInTheDocument();
    expect(screen.queryByTestId('calm.list.rows.older')).toBeNull();
    // no item is loaded at all: neither the caller's "no item at all" nor a text about matches
    view.update(page({ ...props, items: [] }));
    expect(screen.queryByTestId('page.empty')).toBeNull();
    expect(screen.queryByTestId('calm.list.none')).toBeNull();
    expect(screen.queryByTestId('calm.list.none-loaded')).toBeNull();
    readOn('calm.list.rows');
    expect(onLoadMore).toHaveBeenCalledTimes(2);
    // the last page is read: the page says that no entry matches, and offers no further page
    view.update(page({ ...props, hasMore: false }));
    expect(screen.getByTestId('calm.list.none')).toHaveTextContent('No entry matches this selection.');
    expect(screen.queryByTestId('calm.list.none-loaded')).toBeNull();
    expect(screen.queryByTestId('calm.list.rows.older')).toBeNull();
    view.update(page({ ...props, hasMore: false, items: [] }));
    expect(screen.getByTestId('page.empty')).toBeInTheDocument();
  });

  it('keeps the search while a further page arrives: no match reads on, a match is shown, the focus stays', () => {
    const onLoadMore = vi.fn();
    const props: Partial<FullListPageProps<Sub>> = { text, hasMore: true, onLoadMore };
    const view = mount(page({ ...props, items: SUBS.slice(0, 2) }), 'en', '/all#q=zen');
    expect(screen.getByTestId('calm.list.none-loaded')).toBeInTheDocument();
    readOn('calm.list.rows');
    // the page that arrives holds no match either and the hub has more: the text stays, and the list reads on
    const other: Sub = { id: 's4', name: 'Lager Basel', used: 1, state: 'active' };
    view.update(page({ ...props, items: [...SUBS.slice(0, 2), other] }));
    expect(names()).toEqual([]);
    expect(screen.getByTestId('calm.list.none-loaded')).toBeInTheDocument();
    readOn('calm.list.rows');
    expect(onLoadMore).toHaveBeenCalledTimes(2);
    // the last page holds a match: its row is shown, and the page states no number of the search
    view.update(page({ ...props, hasMore: false, items: [...SUBS.slice(0, 2), other, SUBS[2]!] }));
    expect(names()).toEqual(['Zentrale']);
    expect(document.activeElement).toBe(document.body);
    expect(screen.queryByTestId('calm.list.none-loaded')).toBeNull();
    expect(screen.queryByTestId('calm.list.rows.older')).toBeNull();
    expect(screen.queryByTestId('calm.list.count')).toBeNull();
    expect(address()).toBe('/all#q=zen');
  });

  it('says that a page could not be read as the caller knows it, and reads it again on request only', () => {
    const onLoadMore = vi.fn();
    const props: Partial<FullListPageProps<Sub>> = { text, hasMore: true, onLoadMore };
    const view = mount(page({ ...props, failed: true }));
    expect(screen.getByTestId('calm.list.rows.older')).toHaveTextContent('could not be loaded');
    fireEvent.click(screen.getByTestId('calm.list.rows.retry'));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    view.update(page({ ...props, failed: false }));
    expect(screen.queryByTestId('calm.list.rows.retry')).toBeNull();
  });

  it('counts a page as read whose entries the search leaves out', () => {
    const onLoadMore = vi.fn();
    const props: Partial<FullListPageProps<Sub>> = { text, hasMore: true, onLoadMore };
    const view = mount(page({ ...props, items: SUBS.slice(0, 1) }), 'en', '/all#q=nothing');
    readOn('calm.list.rows');
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    // the read brought an entry, though none is shown: no failure, the list reads on
    view.update(page({ ...props, items: SUBS.slice(0, 2) }));
    expect(screen.queryByTestId('calm.list.rows.retry')).toBeNull();
    readOn('calm.list.rows');
    expect(onLoadMore).toHaveBeenCalledTimes(2);
    // the next one brought none at all: a failure only where the caller says so
    view.update(page({ ...props, items: SUBS.slice(0, 2), loading: true }));
    view.update(page({ ...props, items: SUBS.slice(0, 2), loading: false }));
    expect(screen.queryByTestId('calm.list.rows.retry')).toBeNull();
    view.update(page({ ...props, items: SUBS.slice(0, 2), loading: false, failed: true }));
    expect(screen.getByTestId('calm.list.rows.retry')).toBeInTheDocument();
  });

  it('says in German that no loaded entry matches', () => {
    mount(page({ text, hasMore: true }), 'de', '/all#q=nichts');
    expect(screen.getByTestId('calm.list.none-loaded')).toHaveTextContent(
      /^Kein bisher geladener Eintrag passt zu dieser Auswahl\.$/,
    );
  });
});
