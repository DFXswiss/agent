// U-WEB-calm-filter (ADR-796): the filter bar of a calm sub-page – at most three visible controls (the search counts),
// the rest behind "More filters" with the number of active hidden filters, a chip per active filter, "Reset" while any
// is set, and the state in the address.
import { fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { FilterBar, type FilterBarProps, type FilterDef, VISIBLE_CONTROLS } from '../../../src/ui/calm/FilterBar';
import { Info } from '../../../src/ui/calm/Info';
import { useUrlFilters } from '../../../src/ui/calm/useQuery';
import { choose } from '../lists/choose';
import { address, mount } from './harness';

const filter = (key: string, label: string, ...options: [string, string][]): FilterDef => ({
  key,
  label,
  options: options.map(([value, text]) => ({ value, label: text })),
});

const STATE = filter('state', 'State', ['open', 'Open'], ['closed', 'Closed']);
const OWNER = filter('owner', 'Owner', ['me', 'Mine'], ['others', 'Others']);
const KIND = filter('kind', 'Kind', ['own', 'Own'], ['shared', 'Shared']);
const PLAN = filter('plan', 'Plan', ['max', 'Max'], ['pro', 'Pro']);
const SEARCH = { label: 'Search subscriptions' };

function bar(props: Partial<FilterBarProps>) {
  const onChange = vi.fn();
  const onReset = vi.fn();
  return {
    onChange,
    onReset,
    node: <FilterBar filters={[]} values={{}} onChange={onChange} onReset={onReset} {...props} />,
  };
}

const selects = () => screen.queryAllByTestId('calm.filter.select').map((node) => node.getAttribute('data-key'));

describe('FilterBar', () => {
  it('shows the search and two filters as its three controls, nothing else while nothing is set', () => {
    const { node, onChange } = bar({ search: SEARCH, filters: [STATE, OWNER] });
    mount(node);
    expect(VISIBLE_CONTROLS).toBe(3);
    expect(screen.getByRole('group', { name: 'Filters' })).toBe(screen.getByTestId('calm.filter'));
    const search = screen.getByRole('searchbox', { name: 'Search subscriptions' });
    expect(search).toHaveAttribute('placeholder', 'Search');
    expect(search).toHaveValue('');
    expect(selects()).toEqual(['state', 'owner']);
    expect(screen.queryByTestId('calm.filter.more')).toBeNull();
    expect(screen.queryByTestId('calm.filter.chips')).toBeNull();
    expect(screen.queryByTestId('calm.filter.reset')).toBeNull();
    const state = screen.getByLabelText('State');
    expect(
      within(state)
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['All', 'Open', 'Closed']);
    fireEvent.change(state, { target: { value: 'closed' } });
    expect(onChange).toHaveBeenLastCalledWith('state', 'closed');
    fireEvent.change(search, { target: { value: 'max' } });
    expect(onChange).toHaveBeenLastCalledWith('q', 'max');
  });

  it('searches the options of a filter with more than ten: over the page in the bar, in the flow in the sheet', () => {
    const many = (key: string) =>
      filter(key, key, ...Array.from({ length: 12 }, (_, index): [string, string] => [`v${index}`, `Name ${index}`]));
    const { node, onChange } = bar({ search: SEARCH, filters: [many('one'), many('two'), many('three')] });
    mount(node);
    const field = screen.getByLabelText('one');
    expect(field).toHaveValue('All');
    choose(field, 'Name 11');
    expect(onChange).toHaveBeenLastCalledWith('one', 'v11');
    fireEvent.click(field);
    expect(screen.getByTestId('calm.filter.select.list').parentElement).toHaveClass('absolute');
    fireEvent.keyDown(field, { key: 'Escape' });
    fireEvent.click(screen.getByTestId('calm.filter.more'));
    fireEvent.click(within(screen.getByRole('dialog')).getByLabelText('two'));
    expect(screen.getByTestId('calm.filter.select.list').parentElement).not.toHaveClass('absolute');
  });

  it('says what the empty value means where it is not "All"', () => {
    mount(bar({ filters: [{ ...STATE, emptyLabel: 'Newest' }] }).node);
    const options = within(screen.getByLabelText('State')).getAllByRole('option');
    expect(options.map((option) => option.textContent)).toEqual(['Newest', 'Open', 'Closed']);
  });

  it('gives the caller the value of a filter for "All", from the select and from its chip', () => {
    const { node, onChange } = bar({
      filters: [{ ...OWNER, all: 'all' }, STATE],
      values: { owner: 'me', state: 'open' },
    });
    mount(node);
    fireEvent.change(screen.getByLabelText('Owner'), { target: { value: '' } });
    expect(onChange).toHaveBeenLastCalledWith('owner', 'all');
    fireEvent.change(screen.getByLabelText('State'), { target: { value: '' } });
    expect(onChange).toHaveBeenLastCalledWith('state', '');
    const [owner, state] = screen.getAllByTestId('calm.filter.chip');
    fireEvent.click(owner!);
    expect(onChange).toHaveBeenLastCalledWith('owner', 'all');
    fireEvent.click(state!);
    expect(onChange).toHaveBeenLastCalledWith('state', '');
  });

  it('sets the (i) of the filters after the last control, and nothing without one', () => {
    const { node } = bar({
      filters: [STATE],
      info: (
        <Info topic="Filters" testId="bar.info">
          The state narrows the list.
        </Info>
      ),
    });
    const view = mount(node);
    const button = screen.getByRole('button', { name: 'About “Filters”' });
    expect(button.parentElement!.previousElementSibling).toContainElement(screen.getByLabelText('State'));
    expect(screen.queryByText('The state narrows the list.')).toBeNull();
    fireEvent.click(button);
    expect(screen.getByTestId('bar.info.text')).toHaveTextContent('The state narrows the list.');
    view.update(bar({ filters: [STATE] }).node);
    expect(screen.queryByRole('button')).toBeNull();
    expect(screen.getByLabelText('State').parentElement!.nextElementSibling).toBeNull();
  });

  it('puts the filters that do not fit behind "More filters" with the number of active ones', async () => {
    const user = userEvent.setup();
    const { node, onChange } = bar({
      search: { ...SEARCH, placeholder: 'Name or owner' },
      filters: [STATE, OWNER, KIND, PLAN],
      values: { q: '', state: 'open', owner: 'me', plan: 'pro' },
    });
    mount(node);
    expect(screen.getByTestId('calm.filter.search')).toHaveAttribute('placeholder', 'Name or owner');
    // the search, one filter and "More filters": three controls
    expect(selects()).toEqual(['state']);
    const more = screen.getByTestId('calm.filter.more');
    expect(more).toHaveTextContent(/^More filters \(2 active\)$/);
    expect(more).toHaveAttribute('data-active', '2');
    expect(more).toHaveAttribute('aria-haspopup', 'dialog');
    expect(screen.queryByRole('dialog')).toBeNull();
    await user.click(more);
    const sheet = screen.getByRole('dialog', { name: 'More filters' });
    expect(sheet).toBe(screen.getByTestId('calm.filter.sheet'));
    expect(
      within(sheet)
        .getAllByTestId('calm.filter.select')
        .map((node) => [node.getAttribute('data-key'), (node as HTMLSelectElement).value]),
    ).toEqual([
      ['owner', 'me'],
      ['kind', ''],
      ['plan', 'pro'],
    ]);
    fireEvent.change(within(sheet).getByLabelText('Kind'), { target: { value: 'shared' } });
    expect(onChange).toHaveBeenLastCalledWith('kind', 'shared');
    await user.click(screen.getByTestId('calm.filter.done'));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(more).toHaveFocus();
    // Escape closes the sheet as well
    await user.keyboard('{Enter}');
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('shows two filters and "More filters" without a search', () => {
    const { node } = bar({ filters: [STATE, OWNER, KIND, PLAN] });
    mount(node);
    expect(screen.queryByTestId('calm.filter.search')).toBeNull();
    expect(selects()).toEqual(['state', 'owner']);
    expect(screen.getByTestId('calm.filter.more')).toHaveTextContent(/^More filters$/);
    expect(screen.getByTestId('calm.filter.more')).toHaveAttribute('data-active', '0');
    expect(screen.getByTestId('calm.filter')).toHaveAttribute('data-active', '0');
  });

  it('shows three filters without a search and no "More filters"', () => {
    const { node } = bar({ filters: [STATE, OWNER, KIND] });
    mount(node);
    expect(selects()).toEqual(['state', 'owner', 'kind']);
    expect(screen.queryByTestId('calm.filter.more')).toBeNull();
  });

  it('shows every active filter as a chip that removes it, and "Reset"', () => {
    const { node, onChange, onReset } = bar({
      search: SEARCH,
      filters: [STATE, OWNER, KIND, PLAN],
      values: { state: 'open', plan: 'gone', q: 'abc' },
    });
    mount(node);
    expect(screen.getByRole('group', { name: 'Active filters' })).toBe(screen.getByTestId('calm.filter.chips'));
    const chips = screen.getAllByTestId('calm.filter.chip');
    expect(chips.map((chip) => [chip.getAttribute('data-key'), chip.textContent])).toEqual([
      ['state', 'State: Open'],
      // a value of an old link that is no choice any more
      ['plan', 'Plan: gone'],
    ]);
    expect(chips[0]).toHaveAccessibleName('Remove the filter State: Open');
    expect(screen.getByTestId('calm.filter')).toHaveAttribute('data-active', '2');
    fireEvent.click(chips[1]!);
    expect(onChange).toHaveBeenLastCalledWith('plan', '');
    fireEvent.click(screen.getByRole('button', { name: 'Reset' }));
    expect(onReset).toHaveBeenCalledTimes(1);
  });

  it('offers "Reset" for a search alone', () => {
    const { node } = bar({ search: SEARCH, filters: [STATE], values: { q: 'abc' } });
    mount(node);
    expect(screen.getByTestId('calm.filter.search')).toHaveValue('abc');
    expect(screen.queryAllByTestId('calm.filter.chip')).toEqual([]);
    expect(screen.getByTestId('calm.filter.reset')).toBeInTheDocument();
  });

  describe('with filters of the caller', () => {
    const controls = (
      <label>
        Labels
        <input data-testid="page.labels" />
      </label>
    );

    it('puts the controls of the caller behind "More filters", which then always takes one of the three places', async () => {
      const user = userEvent.setup();
      const { node } = bar({ search: SEARCH, filters: [STATE, OWNER], custom: { controls, chips: [] } });
      mount(node);
      // the search, one filter and "More filters": the second filter would be a fourth control
      expect(selects()).toEqual(['state']);
      const more = screen.getByTestId('calm.filter.more');
      expect(more).toHaveTextContent(/^More filters$/);
      expect(more).toHaveAttribute('data-active', '0');
      expect(screen.queryByTestId('page.labels')).toBeNull();
      // nothing is set: no chips and no "Reset"
      expect(screen.queryByTestId('calm.filter.chips')).toBeNull();
      await user.click(more);
      const sheet = screen.getByRole('dialog', { name: 'More filters' });
      // the dialog's head with its title (the design's one dialog pattern), then in its body the bar's own hidden filter
      // first, then the controls of the caller, then "Done"
      expect(sheet.children[0]).toHaveAttribute('data-testid', 'calm.filter.sheet.head');
      const body = sheet.children[1]!;
      expect([...body.children].map((child) => (child as HTMLElement).dataset.testid ?? child.tagName)).toEqual([
        'SPAN',
        'calm.filter.custom',
        'calm.filter.done',
      ]);
      expect(within(sheet).getByTestId('calm.filter.select')).toHaveAttribute('data-key', 'owner');
      expect(screen.getByTestId('calm.filter.custom')).toContainElement(screen.getByTestId('page.labels'));
      await user.click(screen.getByTestId('calm.filter.done'));
      expect(screen.queryByRole('dialog')).toBeNull();
    });

    it('offers "More filters" for the controls of the caller alone', () => {
      const { node } = bar({ custom: { controls, chips: [] } });
      mount(node);
      expect(selects()).toEqual([]);
      fireEvent.click(screen.getByTestId('calm.filter.more'));
      const sheet = screen.getByRole('dialog');
      expect(within(sheet).queryByTestId('calm.filter.select')).toBeNull();
      expect(within(sheet).getByTestId('page.labels')).toBeInTheDocument();
    });

    it('counts the active filters of the caller, shows each as a chip after its own and has one "Reset"', () => {
      const removeLabels = vi.fn();
      const removeRepo = vi.fn();
      const { node, onChange, onReset } = bar({
        search: SEARCH,
        filters: [STATE, OWNER, KIND],
        values: { state: 'open', kind: 'own' },
        custom: {
          controls,
          chips: [
            { key: 'labels', label: 'Labels', value: '2 chosen', onRemove: removeLabels },
            { key: 'repo', label: 'Repository', value: 'web', onRemove: removeRepo },
          ],
        },
      });
      mount(node);
      // one hidden filter of the bar and the two of the caller
      const more = screen.getByTestId('calm.filter.more');
      expect(more).toHaveTextContent(/^More filters \(3 active\)$/);
      expect(more).toHaveAttribute('data-active', '3');
      expect(screen.getByTestId('calm.filter')).toHaveAttribute('data-active', '4');
      const chips = screen.getAllByTestId('calm.filter.chip');
      expect(chips.map((chip) => [chip.getAttribute('data-key'), chip.textContent])).toEqual([
        ['state', 'State: Open'],
        ['kind', 'Kind: Own'],
        ['labels', 'Labels: 2 chosen'],
        ['repo', 'Repository: web'],
      ]);
      expect(chips[2]).toHaveAccessibleName('Remove the filter Labels: 2 chosen');
      fireEvent.click(chips[3]!);
      expect(removeRepo).toHaveBeenCalledTimes(1);
      // the removal gets no event
      expect(removeRepo).toHaveBeenCalledWith();
      expect(removeLabels).not.toHaveBeenCalled();
      expect(onChange).not.toHaveBeenCalled();
      expect(screen.getAllByRole('button', { name: 'Reset' })).toHaveLength(1);
      fireEvent.click(screen.getByTestId('calm.filter.reset'));
      expect(onReset).toHaveBeenCalledTimes(1);
    });

    it('offers "Reset" for a filter of the caller that another place of the page names', () => {
      const { node, onReset } = bar({
        search: SEARCH,
        filters: [STATE],
        custom: { controls, chips: [], active: true },
      });
      const view = mount(node);
      expect(screen.queryAllByTestId('calm.filter.chip')).toEqual([]);
      expect(screen.getByTestId('calm.filter.more')).toHaveTextContent(/^More filters$/);
      fireEvent.click(screen.getByTestId('calm.filter.reset'));
      expect(onReset).toHaveBeenCalledTimes(1);
      view.update(bar({ search: SEARCH, filters: [STATE], custom: { controls, chips: [], active: false } }).node);
      expect(screen.queryByTestId('calm.filter.reset')).toBeNull();
    });

    it('takes the open state of "More filters" from the caller that keeps it', () => {
      const onMore = vi.fn();
      const props = { filters: [STATE, OWNER, KIND, PLAN], custom: { controls, chips: [] } };
      const view = mount(bar({ ...props, more: { open: false, onChange: onMore } }).node);
      expect(screen.queryByRole('dialog')).toBeNull();
      fireEvent.click(screen.getByTestId('calm.filter.more'));
      expect(onMore).toHaveBeenLastCalledWith(true);
      // the caller decides: nothing opens before it says so
      expect(screen.queryByRole('dialog')).toBeNull();
      view.update(bar({ ...props, more: { open: true, onChange: onMore } }).node);
      expect(screen.getByRole('dialog', { name: 'More filters' })).toBeInTheDocument();
      fireEvent.click(screen.getByTestId('calm.filter.done'));
      expect(onMore).toHaveBeenLastCalledWith(false);
      fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
      expect(onMore).toHaveBeenCalledTimes(3);
      expect(screen.getByRole('dialog')).toBeInTheDocument();
    });
  });

  it('speaks German, under its own test ids', () => {
    const { node } = bar({
      search: { label: 'Abos durchsuchen' },
      filters: [
        filter('state', 'Zustand', ['open', 'Offen']),
        filter('owner', 'Besitzer', ['me', 'Meine']),
        filter('kind', 'Art', ['own', 'Eigene']),
      ],
      values: { state: 'open', kind: 'own' },
      testId: 'subs.filter',
    });
    mount(node, 'de');
    expect(screen.getByRole('group', { name: 'Filter' })).toBe(screen.getByTestId('subs.filter'));
    expect(screen.getByTestId('subs.filter.search')).toHaveAttribute('placeholder', 'Suchen');
    expect(within(screen.getByLabelText('Zustand')).getAllByRole('option')[0]).toHaveTextContent('Alle');
    expect(screen.getByTestId('subs.filter.more')).toHaveTextContent(/^Weitere Filter \(1 aktiv\)$/);
    expect(screen.getByRole('group', { name: 'Aktive Filter' })).toBeInTheDocument();
    expect(screen.getAllByTestId('subs.filter.chip')[0]).toHaveAccessibleName('Filter Zustand: Offen entfernen');
    expect(screen.getByTestId('subs.filter.reset')).toHaveTextContent('Zurücksetzen');
    fireEvent.click(screen.getByTestId('subs.filter.more'));
    expect(screen.getByRole('dialog', { name: 'Weitere Filter' })).toBeInTheDocument();
    expect(screen.getByTestId('subs.filter.done')).toHaveTextContent('Fertig');
  });

  it('keeps its state in the address through the hook', () => {
    const KEYS = ['q', 'state', 'owner', 'kind'];
    const FILTERS = [STATE, OWNER, KIND];
    function Synced() {
      const filters = useUrlFilters(KEYS);
      return (
        <FilterBar
          search={SEARCH}
          filters={FILTERS}
          values={filters.values}
          onChange={filters.set}
          onReset={filters.reset}
        />
      );
    }
    mount(<Synced />, 'en', '/subs/all?sort=name&kind=shared');
    expect(screen.getByTestId('calm.filter.more')).toHaveTextContent('More filters (1 active)');
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'max' } });
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'open' } });
    expect(address()).toBe('/subs/all?sort=name&kind=shared&state=open#q=max');
    expect(screen.getAllByTestId('calm.filter.chip').map((chip) => chip.textContent)).toEqual([
      'State: Open',
      'Kind: Shared',
    ]);
    fireEvent.click(screen.getAllByTestId('calm.filter.chip')[1]!);
    expect(address()).toBe('/subs/all?sort=name&state=open#q=max');
    expect(screen.getByTestId('calm.filter.more')).toHaveTextContent(/^More filters$/);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    expect(address()).toBe('/subs/all?sort=name');
    expect(screen.getByTestId('calm.filter.search')).toHaveValue('');
    expect(screen.queryByTestId('calm.filter.chips')).toBeNull();
  });
});
