// The switch of the start page of net free in the browsers of the suites (ADR-1189, `fixtures/switch.ts`): off in
// every context a spec opens – the default page, the `newContext` fixture, `browser.newContext` and
// `browser.newPage` –, while the hub's configuration has every feature on; on in each of them for a spec that sets it.
// The platform E2E suite extends these fixtures (`e2e/platform/fixtures/test.ts`).
import type { Page } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';

/** The features of the hub's configuration as the page reads them. */
async function features(page: Page): Promise<Record<string, unknown>> {
  await page.goto('/v1/health');
  return page.evaluate(
    async () => ((await (await fetch('/v1/config')).json()) as { features: Record<string, unknown> }).features,
  );
}

/** The switch in every kind of context of the spec, with the hub's other features as the hub says. */
async function everyContext(
  page: Page,
  newContext: () => Promise<{ newPage: () => Promise<Page> }>,
  browser: {
    newContext: () => Promise<{ newPage: () => Promise<Page>; close: () => Promise<void> }>;
    newPage: () => Promise<Page>;
  },
): Promise<unknown[]> {
  const opened = await browser.newContext();
  const pages = [page, await (await newContext()).newPage(), await opened.newPage(), await browser.newPage()];
  const read = [];
  for (const each of pages) {
    const shown = await features(each);
    // the hub's own answer passes: its other switches stay as the hub has them (every feature on)
    expect(shown.work_management).toBe(true);
    read.push(shown.start_net_free);
  }
  await pages[3]!.close();
  await opened.close();
  return read;
}

test('reads the start page of net free off in every context unless the spec sets it', async ({
  page,
  newContext,
  browser,
}) => {
  expect(await everyContext(page, newContext, browser)).toEqual([false, false, false, false]);
});

test.describe('a spec that sets it', () => {
  test.use({ startNetFree: true });

  test('reads it on in every context', async ({ page, newContext, browser }) => {
    expect(await everyContext(page, newContext, browser)).toEqual([true, true, true, true]);
  });
});
