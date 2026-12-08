// The title pulls of a page (`core/tasks/list.ts` `titles`: `GET …/events?kinds=task.meta…`), for the quiet windows of
// the volume specs of `e2e/devices/` (KOR-39, KOR-52): a windowed list pulls the titles of its shown rows `TITLES_MS`
// after its window rests and verifies a page of title events in one task (about 200 ms at slowdown 1.0). That is
// loading, not idle work, so a quiet window starts once everything is shown, these titles too.
import { expect, type Page, type Request } from '@playwright/test';

/** The page's title pulls in flight. */
const inFlight = new WeakMap<Page, Set<Request>>();

/** Whether a request is a title pull (the URL `eventsTarget` of `core/net/pages.ts` builds for `task.meta`). */
export const isTitlePull = (request: Request): boolean => /\/events\?(.*&)?kinds=task\.meta(&|$)/.test(request.url());

/** Follows the page's title pulls from now on (call once, before the page loads). */
export function watchTitlePulls(page: Page): void {
  const pulls = new Set<Request>();
  inFlight.set(page, pulls);
  page.on('request', (request) => {
    if (isTitlePull(request)) pulls.add(request);
  });
  const done = (request: Request) => pulls.delete(request);
  page.on('requestfinished', done);
  page.on('requestfailed', done);
}

/**
 * Waits until the shown rows' titles are loaded: past the rest of the window (`TITLES_MS`, 500 ms: the rows are rendered
 * and their pull has started), no title pull in flight, and two frames painted (the answer of the last pull is read in a
 * task before them). A title that never arrives (a task without sealed events) does not hold it up.
 */
export async function titlesSettled(page: Page): Promise<void> {
  const pulls = inFlight.get(page);
  if (pulls === undefined) throw new Error('watchTitlePulls was not called for this page');
  await page.waitForTimeout(1000);
  await expect.poll(() => pulls.size, { timeout: 60_000 }).toBe(0);
  await page.evaluate(
    () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve(null)))),
  );
}
