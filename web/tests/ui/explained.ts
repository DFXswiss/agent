// Reads an explanation behind its (i) (`src/ui/calm/Info.tsx`, 06-web.md section 12.3c): the tests of the pages open
// the (i) as a person does, take its paragraphs and close it again, so the page stays as it was.
import { fireEvent, screen, within } from '@testing-library/react';

/** The paragraphs behind the (i) `testId` inside `root` (default: the whole page). */
export function explained(testId: string, root: HTMLElement = document.body): string[] {
  fireEvent.click(within(root).getByTestId(testId));
  const paragraphs = [...screen.getByTestId(`${testId}.text`).querySelectorAll('p')].map((item) => item.textContent);
  fireEvent.click(screen.getByTestId(`${testId}.close`));
  return paragraphs;
}
