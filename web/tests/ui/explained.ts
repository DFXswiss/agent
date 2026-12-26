// What a page explains behind an (i) (`src/ui/calm/Info.tsx`): opens the symbol with this test id, reads its text and
// closes it again. The text is not on the page before; a test that expects it visible would hold the page to a sentence
// the calm pages keep behind the symbol.
import { fireEvent, screen } from '@testing-library/react';
import { expect } from 'vitest';

export function explained(testId: string): string {
  expect(screen.queryByTestId(`${testId}.sheet`)).toBeNull();
  fireEvent.click(screen.getByTestId(testId));
  const text = screen.getByTestId(`${testId}.text`).textContent;
  fireEvent.click(screen.getByTestId(`${testId}.close`));
  expect(screen.queryByTestId(`${testId}.sheet`)).toBeNull();
  return text;
}
