// The choice of an option of a `PickerSelect` in a unit test, as a person makes it: from the native select while the
// options are few, by a search in the field when there are more than ten (the browser tests: `e2e/helpers/picker.ts`).
import { fireEvent, within } from '@testing-library/react';

/** The choices of the open searched `field`. */
export const choices = (field: HTMLElement): HTMLElement[] =>
  within(document.getElementById(field.getAttribute('aria-controls')!)!).queryAllByRole('option');

/** Chooses the option named exactly `name` of `field`. */
export function choose(field: HTMLElement, name: string): void {
  const search = field.tagName !== 'SELECT';
  // opened first: a search for the name that is chosen already is no change of the closed field
  if (search) fireEvent.click(field);
  if (search) fireEvent.change(field, { target: { value: name } });
  const options = search ? choices(field) : within(field).getAllByRole('option');
  const option = options.find((item) => item.textContent === name);
  if (option === undefined) throw new Error(`no option "${name}"`);
  if (search) fireEvent.click(option);
  else fireEvent.change(field, { target: { value: (option as HTMLOptionElement).value } });
}

/** Chooses the option `value` of the searched `field` among those that hold `words`, whatever else its name says (the
 *  hub's count). */
export function chooseValue(field: HTMLElement, value: string, words: string): void {
  fireEvent.click(field);
  fireEvent.change(field, { target: { value: words } });
  fireEvent.click(choices(field).find((option) => option.dataset.value === value)!);
}
