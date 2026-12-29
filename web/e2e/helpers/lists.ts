// The shared windowed list (`src/ui/lists/WindowedList.tsx`) as a reader uses it: it has no control for further rows, they
// come by themselves when an end of the list is scrolled near the visible part.
import type { Locator } from '@playwright/test';

/** Scrolls the list `testId` within `inside` to its last (`older`) or first (`newer`) row shown, in the box of its own
 *  too where a capped table has one. Nothing happens where that end has nothing
 *  further. */
export async function scrollToListEnd(inside: Locator, testId: string, end: 'older' | 'newer'): Promise<void> {
  await inside.evaluate(
    (node, [id, name]) => {
      const list = node.querySelector(`[data-testid="${id}"]`)!;
      const root = list.closest('[data-list]')!;
      const mark = root.querySelector(`[data-list-end="${name}"]`);
      if (mark === null) return;
      const rows = [...list.querySelectorAll('[data-key]')];
      const first = Boolean(mark.compareDocumentPosition(list) & Node.DOCUMENT_POSITION_FOLLOWING);
      rows.at(first ? 0 : -1)?.scrollIntoView({ block: 'nearest' });
      mark.scrollIntoView({ block: 'nearest' });
    },
    [testId, end] as const,
  );
}
