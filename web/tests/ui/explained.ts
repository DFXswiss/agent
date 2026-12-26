// The explanation behind an (i) (`src/ui/calm/Info.tsx`) as a person reads it: opened, read and closed again.
import { fireEvent, screen, within } from '@testing-library/react';

/** Opens the (i) `testId` (inside `where`, by default anywhere), closes it again and gives the text it showed. */
export function explained(testId: string, where: HTMLElement = document.body): string {
  fireEvent.click(within(where).getByTestId(testId));
  const text = screen.getByTestId(`${testId}.text`).textContent ?? '';
  fireEvent.click(screen.getByTestId(`${testId}.close`));
  return text;
}

/** The same as its paragraphs, for an explanation of several. */
export function infoTexts(testId: string, where: HTMLElement = document.body): string[] {
  fireEvent.click(within(where).getByTestId(testId));
  const paragraphs = [...screen.getByTestId(`${testId}.text`).querySelectorAll('p')].map((item) => item.textContent);
  fireEvent.click(screen.getByTestId(`${testId}.close`));
  return paragraphs;
}
