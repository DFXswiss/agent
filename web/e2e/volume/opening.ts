// How a page with a long list opens: at its head, and nothing moves by itself, however many entries the list has.
// - `opensAtItsHead`: a list with its newest entry at the bottom, below the head of its page (`headAbove` of
//   `WindowedList`); older entries come one page at a time, when the reader comes back to the top of the list, and the
//   head stays where it is.
// - `opensAtItsNewest`: a full list with its newest entry at the top (`FullListPage`); older entries come below when
//   the reader comes near the end of the list, and its top stays where it is.
import { expect, type Locator } from '@playwright/test';

/** Rows a list below its head shows at first. */
const FIRST = 100;
/** Entries of the first page the hub answers for a full list, and the rows of them it shows at first. */
const LOADED = 100;
const SHOWN = 50;
/** A scroll offset beyond the end of every list. */
const END = 10_000_000;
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

/** Checks the opened page of a list with its newest entry at the bottom: `head` is what stands above the list. */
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

/** Checks the opened page of a full list with its newest entry at the top: `head` is what stands above the list. */
export async function opensAtItsNewest(list: Locator, head: Locator): Promise<void> {
  await expect(list).toBeVisible({ timeout: 120_000 });
  const total = async () => Number(await list.getAttribute('data-total'));
  await expect.poll(total, { timeout: 60_000 }).toBe(LOADED);
  const opened = await at(list);
  expect(opened).toMatchObject({ offset: 0, shown: SHOWN });
  await list.page().waitForTimeout(STILL_MS);
  expect(await at(list)).toEqual(opened);
  expect(await total()).toBe(LOADED);
  await expect(head).toBeInViewport();
  // down to the end of the list, again and again: the rows loaded, then the next page of the hub, below the first row
  const further = async () => {
    await at(list, END);
    return total();
  };
  await expect.poll(further, { timeout: 60_000 }).toBeGreaterThan(LOADED);
  const below = await at(list);
  expect(below.offset).toBeGreaterThan(1000);
  expect(below.shown).toBeGreaterThan(SHOWN);
  expect(below.first).toBe(opened.first);
  // and back to its top: the newest entry is still the first one, below the head
  await at(list, 0);
  await list.page().waitForTimeout(STILL_MS);
  expect(await at(list)).toMatchObject({ offset: 0, first: opened.first });
  await expect(head).toBeInViewport();
}
