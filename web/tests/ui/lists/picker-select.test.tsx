// U-WEB-ui-picker-select (ADR-086 section 1): the one choice of a form field – a native select up to ten options, beyond
// that a combobox that is searched: at most ten matches, their number said, the chosen name kept in view, by mouse,
// touch and keyboard, closing with Escape without closing the dialog around it, marking the chosen option as it opens,
// keeping the marked one in the window and through a live update, taking a pasted text as the search, showing the best
// match first and telling options of one name apart by a number.
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { I18nProvider } from '../../../src/ui/i18n';
import { type PickerOption, PickerSelect, type PickerSelectProps } from '../../../src/ui/lists/PickerSelect';
import { choose } from './choose';

const make = (count: number): PickerOption[] =>
  Array.from({ length: count }, (_, index) => ({ value: `v${index}`, label: `Name ${index}` }));

type Extra = Partial<Omit<PickerSelectProps, 'options' | 'value' | 'onChange' | 'testId' | 'className'>>;

function Field({
  options,
  first = 'v0',
  seen,
  ...rest
}: {
  readonly options: readonly PickerOption[];
  readonly first?: string;
  readonly seen: (value: string) => void;
} & Extra) {
  const [value, setValue] = useState(first);
  return (
    <>
      <label htmlFor="field">Person</label>
      <PickerSelect
        id="field"
        className="field"
        options={options}
        value={value}
        onChange={(next) => {
          seen(next);
          setValue(next);
        }}
        testId="pick"
        {...rest}
      />
    </>
  );
}

function mount(
  options: readonly PickerOption[],
  extra: { readonly first?: string } & Extra = {},
  locale: 'en' | 'de' = 'en',
) {
  const seen = vi.fn();
  const submit = vi.fn((event: { preventDefault: () => void }) => event.preventDefault());
  const outer = vi.fn();
  const element = (shown: readonly PickerOption[], more: Extra = {}) => (
    <I18nProvider value={createI18n(locale)}>
      <form onSubmit={submit} onKeyDown={(event) => outer(event.key)}>
        <Field options={shown} seen={seen} {...extra} {...more} />
      </form>
    </I18nProvider>
  );
  const view = render(element(options));
  const show = (shown: readonly PickerOption[], more?: Extra) => view.rerender(element(shown, more));
  return { seen, submit, outer, show };
}

const field = () => screen.getByTestId<HTMLInputElement>('pick');
const shown = () => screen.queryAllByTestId('pick.option').map((node) => node.textContent);
const key = (name: string, extra: object = {}) => fireEvent.keyDown(field(), { key: name, ...extra });
/** The text of the option the arrow keys are at. */
const marked = () => document.getElementById(field().getAttribute('aria-activedescendant')!)!.textContent;

afterEach(() => {
  // jsdom has none; one test gives the elements one
  delete (Element.prototype as Partial<Element>).scrollIntoView;
});

describe('PickerSelect', () => {
  it('is the native select up to ten options', () => {
    const { seen } = mount([...make(9), { value: 'off', label: 'Offline', disabled: true }], { invalid: true });
    expect(field().tagName).toBe('SELECT');
    expect(screen.getByLabelText('Person')).toBe(field());
    expect(field()).toHaveAttribute('aria-invalid', 'true');
    expect(within(field()).getAllByRole('option')).toHaveLength(10);
    expect(within(field()).getByRole('option', { name: 'Offline' })).toBeDisabled();
    fireEvent.change(field(), { target: { value: 'v3' } });
    expect(seen).toHaveBeenCalledWith('v3');
    expect(field()).toHaveValue('v3');
  });

  it('is a closed field with the chosen name beyond ten options, and opens on a click', () => {
    const { seen } = mount(make(34), { first: 'v20' });
    expect(screen.getByRole('combobox', { name: 'Person' })).toBe(field());
    expect(field()).toHaveValue('Name 20');
    expect(field()).toHaveAttribute('data-value', 'v20');
    expect(field()).toHaveAttribute('aria-expanded', 'false');
    expect(shown()).toEqual([]);
    fireEvent.click(field());
    expect(field()).toHaveAttribute('aria-expanded', 'true');
    // at most ten, how many there are, and the chosen one named although it is none of the ten
    expect(shown()).toHaveLength(10);
    expect(screen.getByTestId('pick.more')).toHaveTextContent('Showing 10 of 34 – type to narrow the list');
    expect(screen.getByTestId('pick.chosen')).toHaveTextContent('Chosen (1): Name 20');
    expect(field()).toHaveValue('');
    expect(field()).toHaveAttribute('aria-controls', screen.getByRole('listbox', { name: 'Choices' }).id);
    // a further click keeps what is typed
    fireEvent.change(field(), { target: { value: ' NAME 3' } });
    fireEvent.click(field());
    expect(shown()).toEqual(['Name 3', 'Name 30', 'Name 31', 'Name 32', 'Name 33']);
    expect(screen.getByTestId('pick.count')).toHaveTextContent('Matches: 5');
    // a press on an option leaves the focus in the field
    const option = screen.getAllByTestId('pick.option')[2]!;
    expect(fireEvent.mouseDown(option)).toBe(false);
    fireEvent.click(option);
    expect(seen).toHaveBeenCalledExactlyOnceWith('v31');
    expect(shown()).toEqual([]);
    expect(field()).toHaveValue('Name 31');
  });

  it('is worked by the keyboard, and Enter never sends the form', () => {
    const { seen, submit } = mount(make(12));
    // closed: the arrow keys and Enter open it, the space bar as well without typing a space
    expect(key('Enter')).toBe(false);
    expect(shown()).toHaveLength(10);
    key('Escape');
    expect(key(' ')).toBe(false);
    expect(shown()).toHaveLength(10);
    key('Escape');
    key('ArrowDown');
    expect(marked()).toBe('Name 0');
    key('ArrowDown');
    expect(marked()).toBe('Name 1');
    key('ArrowUp');
    key('ArrowUp');
    expect(marked()).toBe('Name 9');
    key('ArrowDown');
    expect(marked()).toBe('Name 0');
    key('ArrowDown');
    expect(key('Enter')).toBe(false);
    expect(seen).toHaveBeenCalledExactlyOnceWith('v1');
    expect(field()).toHaveValue('Name 1');
    // the chosen one again closes only: opened, the field marks it
    key('ArrowUp');
    expect(screen.getAllByTestId('pick.option')[1]).toHaveAttribute('aria-selected', 'true');
    expect(marked()).toBe('Name 1');
    key('Enter');
    expect(shown()).toEqual([]);
    expect(seen).toHaveBeenCalledTimes(1);
    expect(submit).not.toHaveBeenCalled();
  });

  it('starts a search by typing in place of the chosen name', () => {
    mount(make(12));
    // the browser puts the key into the then empty field
    expect(key('n')).toBe(true);
    expect(field()).toHaveValue('');
    expect(shown()).toHaveLength(10);
    key('Escape');
    // a shortcut and a key without a character open nothing
    for (const extra of [{ ctrlKey: true }, { metaKey: true }, { altKey: true }]) key('c', extra);
    key('Tab');
    expect(shown()).toEqual([]);
    // a text that arrives without a key (dictation, a phone's keyboard) searches as well
    fireEvent.change(field(), { target: { value: 'name 11' } });
    expect(shown()).toEqual(['Name 11']);
  });

  it('says that nothing matches, and the keys then choose nothing', () => {
    const { seen } = mount(make(12));
    fireEvent.change(field(), { target: { value: 'nobody' } });
    expect(screen.getByTestId('pick.none')).toHaveTextContent('Nothing matches the search');
    expect(field()).not.toHaveAttribute('aria-activedescendant');
    key('ArrowDown');
    key('Enter');
    expect(seen).not.toHaveBeenCalled();
  });

  it('closes with Escape before the dialog around it, and when the focus leaves', () => {
    const { outer } = mount(make(12));
    fireEvent.click(field());
    key('Escape');
    expect(shown()).toEqual([]);
    expect(field()).toHaveValue('Name 0');
    expect(outer).not.toHaveBeenCalled();
    key('Escape');
    expect(outer).toHaveBeenCalledExactlyOnceWith('Escape');
    fireEvent.click(field());
    fireEvent.blur(field());
    expect(shown()).toEqual([]);
  });

  it('shows a disabled option and does not choose it, and a disabled field opens nothing', () => {
    const { seen } = mount([{ value: 'off', label: 'Offline', disabled: true }, ...make(12)], { first: '' });
    // no choice yet: no name, no line of a chosen one
    expect(field()).toHaveValue('');
    fireEvent.click(field());
    expect(screen.queryByTestId('pick.chosen')).toBeNull();
    const [off] = screen.getAllByTestId('pick.option');
    expect(off).toHaveAttribute('aria-disabled', 'true');
    fireEvent.click(off!);
    key('Enter');
    expect(seen).not.toHaveBeenCalled();
    expect(shown()).toHaveLength(10);
  });

  it('closes when it is disabled while it is open, and stays closed when it can be used again', () => {
    const { show } = mount(make(12));
    fireEvent.click(field());
    expect(shown()).toHaveLength(10);
    show(make(12), { disabled: true });
    expect(field()).toBeDisabled();
    expect(field()).toHaveValue('Name 0');
    expect(field()).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('listbox')).toBeNull();
    show(make(12));
    expect(field()).toBeEnabled();
    expect(shown()).toEqual([]);
  });

  it('searches a text pasted into the closed field alone, not behind the chosen name', async () => {
    const user = userEvent.setup();
    const { seen } = mount(make(12));
    // the focus without a click or a key: the field stays closed
    field().focus();
    expect(shown()).toEqual([]);
    expect([field().selectionStart, field().selectionEnd]).toEqual([0, 'Name 0'.length]);
    await user.paste('name 11');
    expect(field()).toHaveValue('name 11');
    expect(shown()).toEqual(['Name 11']);
    // chosen: the field is closed and keeps the focus, and the next text takes the place of the new name
    key('Enter');
    expect(seen).toHaveBeenCalledExactlyOnceWith('v11');
    expect(field()).toHaveValue('Name 11');
    expect(field()).toHaveFocus();
    await user.paste('name 3');
    expect(field()).toHaveValue('name 3');
    expect(shown()).toEqual(['Name 3']);
    // closed by Escape as well
    key('Escape');
    expect([field().selectionStart, field().selectionEnd]).toEqual([0, 'Name 11'.length]);
  });

  it('marks the chosen option when it opens, so Enter twice changes nothing', () => {
    const { seen } = mount(make(34), { first: 'v7' });
    key('Enter');
    expect(marked()).toBe('Name 7');
    key('Enter');
    expect(shown()).toEqual([]);
    expect(field()).toHaveValue('Name 7');
    expect(seen).not.toHaveBeenCalled();
    // a search marks its first match, a search that is empty again the chosen option
    fireEvent.change(field(), { target: { value: 'name 1' } });
    expect(marked()).toBe('Name 1');
    fireEvent.change(field(), { target: { value: '' } });
    expect(marked()).toBe('Name 7');
  });

  it('marks nothing when the chosen option is not among the ten shown, until an arrow key or a search', () => {
    const { seen } = mount(make(34), { first: 'v20' });
    key('Enter');
    expect(shown()).toHaveLength(10);
    expect(field()).not.toHaveAttribute('aria-activedescendant');
    // Enter chooses nothing and keeps the choices open
    key('Enter');
    expect(shown()).toHaveLength(10);
    expect(seen).not.toHaveBeenCalled();
    key('ArrowUp');
    expect(marked()).toBe('Name 9');
    key('Escape');
    key('ArrowDown');
    expect(field()).not.toHaveAttribute('aria-activedescendant');
    key('ArrowDown');
    expect(marked()).toBe('Name 0');
    key('Enter');
    expect(seen).toHaveBeenCalledExactlyOnceWith('v0');
  });

  it('keeps the marked option in the window while the keys move it', () => {
    const scrolled: [string | null, unknown][] = [];
    Element.prototype.scrollIntoView = function (this: Element, how) {
      scrolled.push([this.textContent, how]);
    };
    mount(make(12));
    key('Enter');
    key('ArrowDown');
    // a key that moves nothing scrolls nothing
    key('Shift');
    key('ArrowUp');
    key('ArrowUp');
    const nearest = { block: 'nearest' };
    expect(scrolled).toEqual([
      ['Name 0', nearest],
      ['Name 1', nearest],
      ['Name 0', nearest],
      ['Name 9', nearest],
    ]);
  });

  it('closes after a press beside it is over, so what follows does not move under the pointer', async () => {
    mount(make(12));
    fireEvent.click(field());
    // a press on the choices is none beside them
    fireEvent.mouseDown(screen.getByTestId('pick.list'));
    fireEvent.mouseUp(screen.getByTestId('pick.list'));
    fireEvent.mouseDown(document.body);
    fireEvent.blur(field());
    expect(shown()).toHaveLength(10);
    fireEvent.mouseUp(document.body);
    await waitFor(() => expect(shown()).toEqual([]));
  });

  it('closes by Tab after a press beside it whose release never came', () => {
    mount(make(12));
    // the press left the focus in the field
    fireEvent.click(field());
    fireEvent.mouseDown(document.body);
    key('Tab');
    expect(shown()).toHaveLength(10);
    fireEvent.blur(field());
    expect(shown()).toEqual([]);
    // the press took the focus from the field
    fireEvent.click(field());
    fireEvent.mouseDown(document.body);
    fireEvent.blur(field());
    expect(shown()).toHaveLength(10);
    fireEvent.keyDown(document.body, { key: 'Tab' });
    expect(shown()).toEqual([]);
  });

  it('names the group of an option: around it in the native select, before it in the searched field', () => {
    const grouped = (count: number): PickerOption[] => [
      { value: '', label: 'Personal' },
      ...make(count).map((option, index) => ({ ...option, group: index < 2 ? 'Acme' : 'Umbrella' })),
    ];
    const { show } = mount(grouped(4), { first: 'v1' });
    const groups = within(field()).getAllByRole('group');
    expect(groups.map((group) => [group.getAttribute('label'), group.children.length])).toEqual([
      ['Acme', 2],
      ['Umbrella', 2],
    ]);
    expect(field().children[0]).toHaveTextContent('Personal');
    show(grouped(12));
    expect(field()).toHaveValue('Acme – Name 1');
    fireEvent.change(field(), { target: { value: 'acme' } });
    expect(shown()).toEqual(['Acme – Name 0', 'Acme – Name 1']);
  });

  it.each([3, 12])('passes on its name, description, focus and attributes with %i options', (count) => {
    const options = make(count).map((option): PickerOption => ({
      ...option,
      title: `About ${option.label}`,
      ...(option.value === 'v1' && { attributes: { 'data-testid': 'own', 'data-state': 'new' } }),
    }));
    mount(options, { label: 'Owner', describedBy: 'hint', autoFocus: true, attributes: { 'data-key': 'owner' } });
    expect(field()).toHaveAttribute('aria-label', 'Owner');
    expect(field()).toHaveAttribute('aria-describedby', 'hint');
    expect(field()).toHaveAttribute('data-key', 'owner');
    expect(field()).toHaveFocus();
    fireEvent.click(field());
    expect(screen.getByTestId('own')).toHaveAttribute('data-state', 'new');
    expect(screen.getByTestId('own')).toHaveAttribute('title', 'About Name 1');
  });

  it('opens in the flow of a form, and over the page in a row of filters', () => {
    mount(make(12));
    fireEvent.click(field());
    expect(screen.getByTestId('pick.list').parentElement).not.toHaveClass('absolute');
    cleanup();
    mount(make(12), { overlay: true });
    fireEvent.click(field());
    expect(screen.getByTestId('pick.list').parentElement).toHaveClass('absolute');
  });

  it('keeps the mark at its option through a live update, and marks none when that option is gone', () => {
    const { seen, show } = mount(make(14));
    const without = (...gone: readonly string[]) => make(14).filter((option) => !gone.includes(option.value));
    fireEvent.change(field(), { target: { value: 'name 1' } });
    expect(shown()).toEqual(['Name 1', 'Name 10', 'Name 11', 'Name 12', 'Name 13']);
    key('ArrowDown');
    key('ArrowDown');
    expect(marked()).toBe('Name 11');
    // one before it leaves, then one comes in before it: the mark stays at its option
    show(without('v10'));
    expect(marked()).toBe('Name 11');
    show([{ value: 'new', label: 'Name 1 new' }, ...make(14)]);
    expect(marked()).toBe('Name 11');
    // the marked one leaves: Enter chooses none of the others
    show(without('v11'));
    expect(field()).not.toHaveAttribute('aria-activedescendant');
    key('Enter');
    expect(seen).not.toHaveBeenCalled();
    expect(shown()).toEqual(['Name 1', 'Name 10', 'Name 12', 'Name 13']);
    key('ArrowDown');
    expect(marked()).toBe('Name 1');
  });

  const teams = Array.from({ length: 10 }, (_, index) => ({ value: `t${index}`, label: `Team ${10 + index}` }));

  it('marks and shows the option named exactly so first, although ten names before it hold the text', () => {
    const { seen } = mount([...teams, { value: 'one', label: 'Team 1' }], { first: 't0' });
    fireEvent.change(field(), { target: { value: 'team 1' } });
    expect(shown()).toHaveLength(10);
    expect(shown()[0]).toBe('Team 1');
    expect(marked()).toBe('Team 1');
    key('Enter');
    expect(seen).toHaveBeenCalledExactlyOnceWith('one');
  });

  it('finds an option of a group by its own name before the longer names of the group', () => {
    const grouped = [...teams, { value: 'one', label: 'Team 1' }].map((option) => ({ ...option, group: 'Acme' }));
    mount(grouped, { first: 't0' });
    fireEvent.change(field(), { target: { value: 'team 1' } });
    expect(shown()[0]).toBe('Acme – Team 1');
  });

  it('reaches every option of one name by its number, also beyond ten of them', () => {
    const same = Array.from({ length: 12 }, (_, index) => ({
      value: `v${String(index + 1).padStart(2, '0')}`,
      label: 'Ops',
    }));
    const { seen } = mount(same, { first: 'v01' });
    expect(field()).toHaveValue('Ops – no. 1');
    fireEvent.click(field());
    expect(screen.getByTestId('pick.chosen')).toHaveTextContent('Chosen (1): Ops – no. 1');
    expect(shown()).toEqual(Array.from({ length: 10 }, (_, index) => `Ops – no. ${index + 1}`));
    fireEvent.change(field(), { target: { value: 'ops – no. 12' } });
    expect(shown()).toEqual(['Ops – no. 12']);
    key('Enter');
    expect(seen).toHaveBeenCalledExactlyOnceWith('v12');
    expect(field()).toHaveValue('Ops – no. 12');
  });

  it.each([
    ['en', 'no.', 0],
    ['en', 'no.', 10],
    ['de', 'Nr.', 0],
    ['de', 'Nr.', 10],
  ] as const)(
    'keeps every option apart from one really called like a number, in %s (%s, %i more)',
    (locale, word, more) => {
      // the names of the review: two called "Ops" beside one called "Ops – no. 1"
      const options: PickerOption[] = [
        { value: 'a', label: 'Ops' },
        { value: 'b', label: 'Ops' },
        { value: 'c', label: `Ops – ${word} 1` },
        ...make(more),
      ];
      const { seen } = mount(options, { first: 'c' }, locale);
      const native = more === 0;
      const wanted = { a: `Ops – ${word} 2`, b: `Ops – ${word} 3`, c: `Ops – ${word} 1` };
      if (native) expect([...field().children].map((node) => node.textContent)).toEqual(Object.values(wanted));
      else {
        fireEvent.change(field(), { target: { value: 'ops' } });
        expect(shown()).toEqual(Object.values(wanted));
        key('Escape');
      }
      for (const [value, name] of Object.entries(wanted)) {
        choose(field(), name);
        if (native) expect(field()).toHaveValue(value);
        else expect(field()).toHaveValue(name);
      }
      expect(seen.mock.calls.flat()).toEqual(['a', 'b', 'c']);
    },
  );

  it('numbers options of one name in the native select, but not the same name in two groups', () => {
    const two = (group?: string): PickerOption[] => [
      { value: 'b', label: 'Ops' },
      { value: 'a', label: 'Ops', ...(group !== undefined && { group }) },
    ];
    const { show } = mount(two(), { first: 'a' });
    const labels = () =>
      within(field())
        .getAllByRole('option')
        .map((node) => node.textContent);
    // counted by the values, whatever the order of the options
    expect(labels()).toEqual(['Ops – no. 2', 'Ops – no. 1']);
    show(two('Acme'));
    expect(labels()).toEqual(['Ops', 'Ops']);
  });
});
