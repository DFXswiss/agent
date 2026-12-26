// U-WEB-ui-picker-select (ADR-086 section 1): the one choice of a form field – a native select up to ten options, beyond
// that a combobox that is searched: at most ten matches, their number said, the chosen name kept in view, by mouse,
// touch and keyboard, closing with Escape without closing the dialog around it.
import { fireEvent, render, screen, within } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { I18nProvider } from '../../../src/ui/i18n';
import { type PickerOption, PickerSelect } from '../../../src/ui/lists/PickerSelect';

const make = (count: number): PickerOption[] =>
  Array.from({ length: count }, (_, index) => ({ value: `v${index}`, label: `Name ${index}` }));

function Field({
  options,
  first = 'v0',
  seen,
  disabled,
  invalid,
}: {
  readonly options: readonly PickerOption[];
  readonly first?: string;
  readonly seen: (value: string) => void;
  readonly disabled?: boolean;
  readonly invalid?: boolean;
}) {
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
        {...(disabled === undefined ? {} : { disabled })}
        {...(invalid === undefined ? {} : { invalid })}
      />
    </>
  );
}

function mount(
  options: readonly PickerOption[],
  extra: { first?: string; disabled?: boolean; invalid?: boolean } = {},
) {
  const seen = vi.fn();
  const submit = vi.fn((event: { preventDefault: () => void }) => event.preventDefault());
  const outer = vi.fn();
  const element = (shown: readonly PickerOption[]) => (
    <I18nProvider value={createI18n('en')}>
      <form onSubmit={submit} onKeyDown={(event) => outer(event.key)}>
        <Field options={shown} seen={seen} {...extra} />
      </form>
    </I18nProvider>
  );
  const view = render(element(options));
  return { seen, submit, outer, show: (shown: readonly PickerOption[]) => view.rerender(element(shown)) };
}

const field = () => screen.getByTestId<HTMLInputElement>('pick');
const shown = () => screen.queryAllByTestId('pick.option').map((node) => node.textContent);
const key = (name: string, extra: object = {}) => fireEvent.keyDown(field(), { key: name, ...extra });
/** The text of the option the arrow keys are at. */
const marked = () => document.getElementById(field().getAttribute('aria-activedescendant')!)!.textContent;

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
    // the chosen one again closes only
    key('ArrowUp');
    expect(screen.getAllByTestId('pick.option')[1]).toHaveAttribute('aria-selected', 'true');
    key('ArrowDown');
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

  it('can be disabled', () => {
    mount(make(12), { disabled: true });
    expect(field()).toBeDisabled();
  });

  it('keeps the marked option within a list that got shorter', () => {
    const { show } = mount(make(12));
    fireEvent.change(field(), { target: { value: 'name 1' } });
    expect(shown()).toEqual(['Name 1', 'Name 10', 'Name 11']);
    key('ArrowUp');
    expect(marked()).toBe('Name 11');
    show(make(11));
    expect(marked()).toBe('Name 10');
  });
});
