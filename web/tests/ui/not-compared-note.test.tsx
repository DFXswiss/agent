// U-WEB-not-compared (ADR-1882): the note names the subscriptions that do not open in this browser, ten at a time and
// every one of them reachable in its place, with the number of all.
import { fireEvent, screen, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import { NotComparedNote } from '../../src/ui/subscriptions/NotComparedNote';
import { mount } from './calm/harness';

const items = (count: number) =>
  Array.from({ length: count }, (_, index) => ({
    id: `0190f000-0000-7000-8000-${String(index).padStart(12, '0')}`,
    provider: 'openai' as const,
    code: 'decrypt_failed',
  }));

it('names ten at a time and leads to every other one without leaving the page', () => {
  const { unmount } = mount(<NotComparedNote text="Unknown:" items={items(10)} testId="note" />);
  const listed = () => within(screen.getByTestId('note')).getAllByRole('listitem');
  expect(listed()).toHaveLength(10);
  expect(screen.queryByTestId('note.pages.next')).toBeNull();
  unmount();
  mount(<NotComparedNote text="Unknown:" items={items(12)} testId="note" />);
  expect(listed()).toHaveLength(10);
  expect(screen.getByTestId('note.pages.range')).toHaveTextContent(/1.*10.*12/);
  fireEvent.click(screen.getByTestId('note.pages.next'));
  // the eleventh and the twelfth with their ID, provider and reason
  expect(listed()).toHaveLength(2);
  expect(screen.getAllByTestId('note.provider')).toHaveLength(2);
  expect(listed()[1]).toHaveAttribute('data-code', 'decrypt_failed');
  fireEvent.click(screen.getByTestId('note.pages.back'));
  expect(listed()).toHaveLength(10);
});
