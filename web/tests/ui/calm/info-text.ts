// Reads the explanation behind an (i) (`calm/Info.tsx`) the way a person does: opens it, takes its paragraphs and closes
// it again, so the page is as before.
import { fireEvent, screen, within } from '@testing-library/react';

/** The paragraphs behind the (i) `testId` (the `index`th of that test ID), joined with a space. */
export function infoText(testId: string, index = 0): string {
  fireEvent.click(screen.getAllByTestId(testId)[index]!);
  const text = screen.getByTestId(`${testId}.text`);
  const paragraphs = within(text)
    .getAllByText((_, element) => element?.tagName === 'P')
    .map((item) => item.textContent)
    .join(' ');
  fireEvent.click(screen.getByTestId(`${testId}.close`));
  return paragraphs;
}
