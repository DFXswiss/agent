// A page that shows something below a list whose entries are not all there (the form `byHand` of `WindowedList`): the
// rows come on request only, so what stands below stays where it is while the reader scrolls to it, the Tab key gets
// past the list in a few stops, and a place the address leads to stays in view (review of pull request 2819).
import { expect, type Locator } from '@playwright/test';

/** How long nothing may move: a list that brings rows by itself does it at once and reads a page within this time. */
const STILL_MS = 1500;
/** The most stops of the Tab key from the last row shown to what stands below its list. */
const STOPS = 10;

/** How far `below` stands under the start of `list`, and how many entries the list holds. */
async function place(list: Locator, below: Locator): Promise<{ readonly under: number; readonly total: number }> {
  const start = await list.evaluate((element) => element.getBoundingClientRect().top + window.scrollY);
  const target = await below.evaluate((element) => element.getBoundingClientRect().top + window.scrollY);
  return { under: Math.round(target - start), total: Number(await list.getAttribute('data-total')) };
}

/** Scrolls from the start of `list` to `below` as a reader does, then waits. */
async function scrollTo(list: Locator, below: Locator): Promise<void> {
  const page = list.page();
  await list.evaluate((element) => element.scrollIntoView({ block: 'start' }));
  const step = Math.round(page.viewportSize()!.height / 2);
  for (let steps = 0; steps < 200; steps += 1) {
    const top = await below.evaluate((element) => element.getBoundingClientRect().top);
    if (top < step) break;
    await page.evaluate((by) => window.scrollBy(0, by), step);
    await page.waitForTimeout(50);
  }
  await page.waitForTimeout(STILL_MS);
}

/** Checks the opened page: `below` is the first thing under `list`, the rows of a list with more than it shows. */
export async function staysBelow(list: Locator, below: Locator): Promise<void> {
  const page = list.page();
  await expect(list).toBeVisible({ timeout: 120_000 });
  await expect(below).toBeAttached({ timeout: 60_000 });
  const control = list.locator('xpath=ancestor::*[@data-list][1]').locator('button[data-testid$=".older"]');
  await expect(control).toBeVisible();
  // the first way down lays every row out; the second one moves nothing
  await scrollTo(list, below);
  const first = await place(list, below);
  await scrollTo(list, below);
  const second = await place(list, below);
  expect(second.total).toBe(first.total);
  expect(Math.abs(second.under - first.under)).toBeLessThanOrEqual(2);
  await expect(below).toBeInViewport();
  // the address leads there: the place stays where it came into view
  const top = () => below.evaluate((element) => Math.round(element.getBoundingClientRect().top));
  await below.evaluate((element) => element.scrollIntoView({ block: 'start' }));
  const shown = await top();
  await page.waitForTimeout(STILL_MS);
  expect(Math.abs((await top()) - shown)).toBeLessThanOrEqual(2);
  // the keyboard: from the last row past the list
  await list.locator('[data-key]').last().focus();
  const past = () =>
    list.evaluate((element) => {
      const now = document.activeElement!;
      const root = element.closest('[data-list]')!;
      return !root.contains(now) && Boolean(root.compareDocumentPosition(now) & Node.DOCUMENT_POSITION_FOLLOWING);
    });
  let stops = 0;
  while (!(await past()) && stops <= STOPS) {
    await page.keyboard.press('Tab');
    stops += 1;
  }
  expect(stops).toBeLessThanOrEqual(STOPS);
  expect((await place(list, below)).total).toBe(first.total);
}
