// The choice of an option of a `PickerSelect` in a unit test, as a person makes it: from the native select while the
// options are few, by a search in the field when there are more than ten (the browser tests: `e2e/helpers/picker.ts`).
import { fireEvent, within } from '@testing-library/react';

/** The choices of the open searched `field`. */
export const choices = (field: HTMLElement): HTMLElement[] =>
  within(document.getElementById(field.getAttribute('aria-controls')!)!).queryAllByRole('option');

/** Chooses the option named exactly `name` of `field`. */
export function choose(field: HTMLElement, name: string): void {
  const search = field.tagName !== 'SELECT';
  if (search) {
    // opened first: the closed field shows the chosen name, and typing that very name into it would change nothing
    fireEvent.click(field);
    fireEvent.change(field, { target: { value: name } });
  }
  const options = search ? choices(field) : within(field).getAllByRole('option');
  const option = options.find((item) => item.textContent === name);
  if (option === undefined) throw new Error(`no option "${name}"`);
  if (search) fireEvent.click(option);
  else fireEvent.change(field, { target: { value: (option as HTMLOptionElement).value } });
}
