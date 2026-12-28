// U-WEB-ui-picker (ADR-086 section 1): the searchable picker of dialog choices – at most `limit` rows rendered, a search
// field only when there are more items, matching case-insensitively anywhere in the item's text, the number of matches
// always said, every chosen item named also while the search hides it, no control for further rows, the best match first
// and items of one text told apart by a number. And the check boxes of names built on it (`CheckPicker`).
import { fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { I18nProvider } from '../../../src/ui/i18n';
import { CheckPicker } from '../../../src/ui/lists/CheckPicker';
import { noneChosen, Picker, PICKER_LIMIT } from '../../../src/ui/lists/Picker';

interface Item {
  readonly id: string;
  readonly name: string;
}

const Row = ({ item }: { readonly item: Item }) => <span data-testid="pick.row">{item.name}</span>;
const make = (count: number): Item[] =>
  Array.from({ length: count }, (_, index) => ({ id: `id${index}`, name: `Name ${index}` }));
const shown = () => screen.queryAllByTestId('pick.row').map((node) => node.textContent);

function mount(items: readonly Item[], limit?: number, locale: 'en' | 'de' = 'en') {
  return render(
    <I18nProvider value={createI18n(locale)}>
      <Picker
        items={items}
        getKey={(item) => item.id}
        text={(item) => item.name}
        Row={Row}
        testId="pick"
        label="Search names"
        chosen={noneChosen}
        {...(limit === undefined ? {} : { limit })}
      />
    </I18nProvider>,
  );
}

describe('Picker', () => {
  it('shows every item without a search when they fit', () => {
    mount(make(PICKER_LIMIT));
    expect(PICKER_LIMIT).toBe(10);
    expect(shown()).toHaveLength(10);
    expect(screen.queryByTestId('pick.count')).toBeNull();
    expect(screen.queryByTestId('pick.search')).toBeNull();
    expect(screen.queryByTestId('pick.more')).toBeNull();
    expect(screen.queryByTestId('pick.none')).toBeNull();
  });

  it('renders at most the default limit and narrows the list by search', () => {
    mount(make(1234));
    expect(shown()).toHaveLength(PICKER_LIMIT);
    // rows that hold no choice: no line of chosen ones
    expect(screen.queryByTestId('pick.chosen')).toBeNull();
    expect(screen.getByTestId('pick.more')).toHaveTextContent('Showing 10 of 1,234 – type to narrow the list');
    const search = screen.getByTestId('pick.search');
    expect(search).toHaveAccessibleName('Search names');
    expect(search).toHaveAttribute('placeholder', 'Search');
    fireEvent.change(search, { target: { value: '  NAME 123' } });
    expect(shown()).toEqual(['Name 123', 'Name 1230', 'Name 1231', 'Name 1232', 'Name 1233']);
    expect(screen.queryByTestId('pick.more')).toBeNull();
    // how many match is said as well when all of them are shown, politely after each change
    expect(screen.getByTestId('pick.count')).toHaveTextContent('Matches: 5');
    expect(screen.getByTestId('pick.count').parentElement).toHaveAttribute('aria-live', 'polite');
    fireEvent.change(search, { target: { value: 'nobody' } });
    expect(shown()).toEqual([]);
    expect(screen.getByTestId('pick.none')).toHaveTextContent('Nothing matches the search');
    fireEvent.change(search, { target: { value: '' } });
    expect(shown()).toHaveLength(PICKER_LIMIT);
  });

  it('takes its own limit and the German texts', () => {
    mount(make(5), 2, 'de');
    expect(shown()).toEqual(['Name 0', 'Name 1']);
    expect(screen.getByTestId('pick.more')).toHaveTextContent('2 von 5 angezeigt – zum Eingrenzen tippen');
    expect(screen.getByTestId('pick.search')).toHaveAttribute('placeholder', 'Suchen');
    fireEvent.change(screen.getByTestId('pick.search'), { target: { value: 'name 4' } });
    expect(screen.getByTestId('pick.count')).toHaveTextContent('Treffer: 1');
  });

  it('says that nothing is there without a search', () => {
    mount([]);
    expect(screen.queryByTestId('pick.search')).toBeNull();
    expect(screen.getByTestId('pick.none')).toBeInTheDocument();
  });

  it('never sends the form around it by Enter in the search', () => {
    mount(make(11));
    const search = screen.getByTestId('pick.search');
    expect(fireEvent.keyDown(search, { key: 'Enter' })).toBe(false);
    expect(fireEvent.keyDown(search, { key: 'a' })).toBe(true);
  });

  it('keeps the search while a text is set, also when the list got short enough to need none', () => {
    const element = (count: number) => (
      <I18nProvider value={createI18n('en')}>
        <Picker
          items={make(count)}
          getKey={(item) => item.id}
          text={(item) => item.name}
          Row={Row}
          testId="pick"
          label="Search names"
          chosen={noneChosen}
        />
      </I18nProvider>
    );
    const { rerender } = render(element(11));
    fireEvent.change(screen.getByTestId('pick.search'), { target: { value: 'name 1' } });
    expect(shown()).toEqual(['Name 1', 'Name 10']);
    rerender(element(10));
    expect(screen.getByTestId('pick.search')).toHaveValue('name 1');
    expect(shown()).toEqual(['Name 1']);
    expect(screen.getByTestId('pick.count')).toHaveTextContent('Matches: 1');
    fireEvent.change(screen.getByTestId('pick.search'), { target: { value: '' } });
    expect(screen.queryByTestId('pick.search')).toBeNull();
    expect(shown()).toHaveLength(10);
  });

  /** "Team 10" to "Team 19", then `rest`. */
  const teams = (...rest: readonly Item[]): Item[] => [
    ...Array.from({ length: 10 }, (_, index) => ({ id: `t${index}`, name: `Team ${10 + index}` })),
    ...rest,
  ];
  const find = (text: string) => fireEvent.change(screen.getByTestId('pick.search'), { target: { value: text } });

  it('shows the item named exactly so first, although more than ten names before it hold the text', () => {
    mount(teams({ id: 'one', name: 'Team 1' }));
    // without a search the order of the source stays
    expect(shown()).not.toContain('Team 1');
    find('team 1');
    expect(shown()[0]).toBe('Team 1');
    expect(shown().slice(1)).toEqual(Array.from({ length: 9 }, (_, index) => `Team ${10 + index}`));
  });

  it('ranks whole text, whole words, the start of a word, then any place, each in the order of the source', () => {
    const names = ['Interop', 'Main shop', 'Opsgenie', 'Dev ops', 'Ops', 'Top secret', 'Ops team', 'My opera'];
    mount([...make(10), ...names.map((name) => ({ id: name, name }))]);
    find('ops');
    expect(shown()).toEqual(['Ops', 'Dev ops', 'Ops team', 'Opsgenie']);
    find('op');
    expect(shown()).toEqual([
      'Opsgenie',
      'Dev ops',
      'Ops',
      'Ops team',
      'My opera',
      'Interop',
      'Main shop',
      'Top secret',
    ]);
  });

  it('numbers items of one name by their keys, beside the row and in the search', () => {
    const same = Array.from({ length: 12 }, (_, index) => ({
      id: `s${String(12 - index).padStart(2, '0')}`,
      name: index === 0 ? 'OPS' : 'Ops',
    }));
    mount([...same, { id: 'x', name: 'Ops team' }]);
    find('ops');
    expect(shown()).toHaveLength(10);
    // more of one name than are shown: the number finds each of them
    find('ops – no. 1');
    // the number typed in full comes first
    expect(screen.getAllByTestId('pick.number').map((node) => node.textContent)).toEqual([
      'no. 1',
      'no. 12',
      'no. 11',
      'no. 10',
    ]);
    find('no. 12');
    expect(shown()).toEqual(['OPS']);
    expect(within(screen.getByRole('group', { name: 'OPS – no. 12' })).getByTestId('pick.row')).toBeInTheDocument();
    find('team');
    expect(screen.queryByTestId('pick.number')).toBeNull();
    expect(screen.queryByRole('group')).toBeNull();
  });

  it('numbers items of one name without a search as well, in German', () => {
    mount([...make(2), { id: 'b', name: 'Name 0' }], undefined, 'de');
    expect(screen.queryByTestId('pick.search')).toBeNull();
    expect(screen.getAllByRole('group').map((node) => node.getAttribute('aria-label'))).toEqual([
      'Name 0 – Nr. 2',
      'Name 0 – Nr. 1',
    ]);
  });

  it.each([
    ['en', 'no.'],
    ['de', 'Nr.'],
  ] as const)('leaves out a number whose name another item really has, in %s', (locale, word) => {
    const names = ['Ops', `OPS –  ${word} 1`, 'Ops', `Ops – ${word} 3`, ' ops'];
    mount([...names.map((name, index) => ({ id: `k${index}`, name })), ...make(8)], undefined, locale);
    const numbers = () => screen.queryAllByTestId('pick.number').map((node) => node.textContent);
    expect(numbers()).toEqual([`${word} 2`, `${word} 4`, `${word} 5`]);
    // each number finds its one item, and each real name the item called so
    for (const number of [2, 4, 5]) {
      find(`ops – ${word} ${number}`);
      expect(numbers()).toEqual([`${word} ${number}`]);
      expect(shown()).toHaveLength(1);
    }
    find(`ops – ${word} 3`);
    expect(shown()).toEqual([`Ops – ${word} 3`]);
    expect(numbers()).toEqual([]);
  });

  it('numbers items whose names differ in white space alone, which look the same', () => {
    mount([
      { id: 'a', name: 'Ops team' },
      { id: 'b', name: 'Ops  team' },
    ]);
    expect(screen.getAllByTestId('pick.number').map((node) => node.textContent)).toEqual(['no. 1', 'no. 2']);
  });

  it('finds a name by what the page shows of it, whatever white space it or the search holds', () => {
    mount([...make(10), { id: 'a', name: 'Ops team' }, { id: 'b', name: 'Ops  team' }, { id: 'c', name: 'Dev\tteam' }]);
    const numbers = () => screen.queryAllByTestId('pick.number').map((node) => node.textContent);
    find('ops team');
    expect(numbers()).toEqual(['no. 1', 'no. 2']);
    find('Ops team – no. 2');
    expect(numbers()).toEqual(['no. 2']);
    find('dev   team');
    expect(shown()).toEqual(['Dev\tteam']);
  });

  it('offers no control for further rows', () => {
    mount(make(50));
    expect(screen.queryAllByRole('button')).toEqual([]);
  });

  it('is a named list where its rows are no form controls', () => {
    render(
      <I18nProvider value={createI18n('en')}>
        <Picker
          items={make(12)}
          getKey={(item) => item.id}
          text={(item) => item.name}
          Row={Row}
          testId="pick"
          label="Search names"
          chosen={noneChosen}
          list="Names"
        />
      </I18nProvider>,
    );
    const list = screen.getByRole('list', { name: 'Names' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(10);
    // the search stands beside the list, not in it
    expect(list).not.toContainElement(screen.getByTestId('pick.search'));
  });
});

/** Check boxes over `count` names, the last one ticked first. */
function Checks({ count, seen }: { readonly count: number; readonly seen?: (chosen: readonly string[]) => void }) {
  const options = make(count);
  const [chosen, setChosen] = useState<readonly string[]>(count === 0 ? [] : [`id${count - 1}`]);
  return (
    <CheckPicker
      options={options}
      chosen={chosen}
      onToggle={(id) => {
        const next = chosen.includes(id) ? chosen.filter((item) => item !== id) : [...chosen, id];
        seen?.(next);
        setChosen(next);
      }}
      attributes={(id) => ({ 'data-testid': `check.${id}` })}
      testId="checks"
      label="Search names"
    />
  );
}

const mountChecks = (count: number, seen?: (chosen: readonly string[]) => void) =>
  render(
    <I18nProvider value={createI18n('en')}>
      <Checks count={count} {...(seen === undefined ? {} : { seen })} />
    </I18nProvider>,
  );

describe('CheckPicker', () => {
  it('shows a few names as check boxes alone, and nothing without a name', () => {
    const few = mountChecks(3);
    expect(screen.getAllByRole('checkbox')).toHaveLength(3);
    expect(screen.getByRole('checkbox', { name: 'Name 2' })).toBeChecked();
    expect(screen.queryByTestId('checks.search')).toBeNull();
    expect(screen.queryByTestId('checks.chosen')).toBeNull();
    few.unmount();
    const { container } = mountChecks(0);
    expect(container).toBeEmptyDOMElement();
  });

  it('names every chosen entry, also while the search hides it, and keeps the choice', () => {
    const seen = vi.fn();
    mountChecks(30, seen);
    // the chosen one is not among the first ten: the line names it
    expect(screen.queryByTestId('check.id29')).toBeNull();
    expect(screen.getByTestId('checks.chosen')).toHaveTextContent('Chosen (1): Name 29');
    fireEvent.change(screen.getByTestId('checks.search'), { target: { value: 'name 12' } });
    fireEvent.click(screen.getByTestId('check.id12'));
    expect(seen).toHaveBeenLastCalledWith(['id29', 'id12']);
    // in the order of the names, not of the choice
    expect(screen.getByTestId('checks.chosen')).toHaveTextContent('Chosen (2): Name 12, Name 29');
    fireEvent.change(screen.getByTestId('checks.search'), { target: { value: 'nothing like it' } });
    expect(screen.queryAllByRole('checkbox')).toEqual([]);
    expect(screen.getByTestId('checks.chosen')).toHaveTextContent('Chosen (2): Name 12, Name 29');
    // unticked again, nothing chosen is no line
    for (const id of ['12', '29']) {
      fireEvent.change(screen.getByTestId('checks.search'), { target: { value: `name ${id}` } });
      fireEvent.click(screen.getByTestId(`check.id${id}`));
    }
    expect(seen).toHaveBeenLastCalledWith([]);
    expect(screen.queryByTestId('checks.chosen')).toBeNull();
  });

  it('names a chosen entry with its number where another one has the same name', () => {
    render(
      <I18nProvider value={createI18n('en')}>
        <CheckPicker
          options={[...make(10), { id: 'z1', name: 'Twin' }, { id: 'z2', name: 'Twin' }]}
          chosen={['z2']}
          onToggle={() => undefined}
          attributes={(id) => ({ 'data-testid': `check.${id}` })}
          testId="checks"
          label="Search names"
        />
      </I18nProvider>,
    );
    expect(screen.getByTestId('checks.chosen')).toHaveTextContent('Chosen (1): Twin – no. 2');
    fireEvent.change(screen.getByTestId('checks.search'), { target: { value: 'twin – no. 2' } });
    expect(screen.getAllByRole('checkbox')).toEqual([screen.getByTestId('check.z2')]);
  });
});
