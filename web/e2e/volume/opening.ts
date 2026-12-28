// A list with its newest entry at the bottom, below the head of its page (`headAbove` of `WindowedList`): however many
// entries it has, the page opens at its head and nothing moves by itself; older entries come one page at a time, when
// the reader comes back to the top of the list, and the head stays where it is.
import { expect, type Locator } from '@playwright/test';

/** Rows such a list shows at first, on both pages that have one. */
const FIRST = 100;
/** How long nothing may move after the page opened: a list that brings rows by itself does it at once. */
const STILL_MS = 1500;

interface Place {
  /** The scroll offset of the box or page the list scrolls in. */
  readonly offset: number;
  readonly first: string | null;
  readonly shown: number;
}

/** Where the list stands, after its box or page was scrolled to `to` (null: as it is). */
const at = (list: Locator, to: number | null = null): Promise<Place> =>
  list.evaluate((element, offset) => {
    let box: Element = document.scrollingElement!;
    for (let parent = element.parentElement; parent !== null; parent = parent.parentElement) {
      const { overflowY } = getComputedStyle(parent);
      if (!['auto', 'scroll'].includes(overflowY) || parent.scrollHeight <= parent.clientHeight) continue;
      box = parent;
      break;
    }
    if (offset !== null) box.scrollTo(0, offset);
    return {
      offset: box.scrollTop,
      first: element.querySelector<HTMLElement>('[data-key]')?.dataset.key ?? null,
      shown: Number((element as HTMLElement).dataset.shown),
    };
  }, to);

/** Checks the opened page: `head` is what stands above the list. */
export async function opensAtItsHead(list: Locator, head: Locator): Promise<void> {
  await expect(list).toBeVisible({ timeout: 120_000 });
  const total = async () => Number(await list.getAttribute('data-total'));
  await expect.poll(total, { timeout: 60_000 }).toBeGreaterThan(FIRST);
  await expect(list).toHaveAttribute('data-shown', String(FIRST));
  const opened = await at(list);
  await list.page().waitForTimeout(STILL_MS);
  expect(await at(list)).toEqual(opened);
  expect(opened.offset).toBe(0);
  await expect(head).toBeInViewport();
  // down into the list and back to its top: one page of older entries, below the head
  expect((await at(list, 3000)).offset).toBeGreaterThan(1000);
  await list.page().waitForTimeout(1000);
  expect((await at(list)).first).toBe(opened.first);
  await at(list, 0);
  await expect.poll(async () => (await at(list)).first).not.toBe(opened.first);
  await list.page().waitForTimeout(STILL_MS);
  const back = await at(list);
  expect(back.offset).toBe(0);
  expect(back.shown).toBeGreaterThan(opened.shown);
  expect(back.shown).toBeLessThanOrEqual(opened.shown + 50);
  await expect(head).toBeInViewport();
}
