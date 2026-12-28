// U-WEB-not-compared (ADR-1882): the note names the first ten subscriptions that do not open in this browser and, when
// there are more, how many there are in all.
import { screen, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import { NotComparedNote } from '../../src/ui/subscriptions/NotComparedNote';
import { mount } from './calm/harness';

const items = (count: number) =>
  Array.from({ length: count }, (_, index) => ({
    id: `0190f000-0000-7000-8000-${String(index).padStart(12, '0')}`,
    provider: 'openai' as const,
    code: 'decrypt_failed',
  }));

it('names at most ten and the number of all', () => {
  const { unmount } = mount(<NotComparedNote text="Unknown:" items={items(10)} testId="note" />);
  expect(within(screen.getByTestId('note')).getAllByRole('listitem')).toHaveLength(10);
  expect(screen.queryByTestId('note.count')).toBeNull();
  unmount();
  mount(<NotComparedNote text="Unknown:" items={items(12)} testId="note" />);
  expect(within(screen.getByTestId('note')).getAllByRole('listitem')).toHaveLength(10);
  expect(screen.getByTestId('note.count')).toHaveTextContent('10 of 12 entries');
});
