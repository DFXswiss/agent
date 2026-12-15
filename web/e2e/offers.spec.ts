// The public page of the offers and prices at `/offers` (06-web.md section 2.4b, KONZEPT E-84 point 8) on the desktop
// and both phone projects, without sign-in: the offers and the calculator show what the real public hub route
// `GET /v1/public/vm-offers` of the test hub answers (ADR-1085 D14; no price list in force there, so the prices of the
// list of 2026-12-14 with `charged` false; the Mac as the test hub's switch `mac_booking` says), and a neutral notice
// while the route does not answer.
import type { Page } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';
import { layoutProblems } from './helpers/layout-checks.ts';

/** The route of the offers on the hub. */
const OFFERS_ROUTE = '**/v1/public/vm-offers?*';

/** Records the values of every request of the page to the real route, which answers unchanged. */
function watchOffers(page: Page): string[][] {
  const asked: string[][] = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.pathname !== '/v1/public/vm-offers') return;
    asked.push([url.searchParams.get('agent_ram_gib') ?? '', url.searchParams.get('agents') ?? '']);
  });
  return asked;
}

test('the offers, the Mac and the calculator show the route', async ({ page }) => {
  const asked = watchOffers(page);
  expect((await page.goto('/offers'))?.status()).toBe(200);
  await expect(page.getByTestId('offers.screen')).toBeVisible();
  const offers = page.getByTestId('offers.offer');
  // the five sizes of class M6 (1, 2, 4, 8 and 12 cores), 2 GiB RAM per core also for 12 cores
  await expect(offers).toHaveCount(5);
  const cores = await offers.evaluateAll((all) => all.map((row) => row.getAttribute('data-cores')));
  expect(cores).toEqual(['1', '2', '4', '8', '12']);
  await offers.last().scrollIntoViewIfNeeded();
  await expect(offers.last().getByTestId('offers.offer.memory')).toHaveText('24 GiB');
  await expect(offers.last().getByTestId('offers.offer.disk')).toHaveText('180 GiB');
  await expect(offers.last().getByTestId('offers.offer.price')).toHaveText('$0.8640');
  // the route bills by the millisecond (to the second as well) and charges nothing while no price list is in force
  await expect(page.getByTestId('offers.billing')).toContainText('Ubuntu VMs are billed to the second.');
  await expect(page.getByTestId('offers.not-charged')).toBeVisible();
  // calm pages C3: one table of the five sizes, each tbody at most ten rows
  await expect(page.getByTestId('offers.table')).toHaveCount(1);
  for (const rows of await page.locator('main tbody').evaluateAll((all) => all.map((body) => body.children.length))) {
    expect(rows).toBeLessThanOrEqual(10);
  }
  await expect(page.getByTestId('offers.mac.price')).toContainText('$0.8640');
  await expect(page.getByTestId('offers.mac.price')).toContainText('as much as an Ubuntu VM with 12 CPU cores');
  // the Mac follows the test hub's switch `mac_booking` (`GET /v1/config`): on, the workgroup booking; off, the Mac of
  // a task or session; its minimum shows either way: on, the 24 hours of a booking (the macOS licence), off, those of
  // an assignment under the price list of 2026-12-14
  const config = (await (await page.request.get('/v1/config')).json()) as { features?: Record<string, boolean> };
  if (config.features?.mac_booking === true) {
    await expect(page.getByTestId('offers.mac.booking')).toBeVisible();
  } else {
    await expect(page.getByTestId('offers.mac.task')).toBeVisible();
  }
  await expect(page.getByTestId('offers.mac.minimum')).toContainText('24 hours');
  await expect(page.getByTestId('offers.mac.minimum')).toContainText('$20.74');
  // the calculator's heading stands open, its fields and figures are closed until they are asked for (calm pages C2)
  const calcToggle = page.getByTestId('offers.calc.disclosure.toggle');
  await expect(calcToggle).toHaveAttribute('aria-expanded', 'false');
  await expect(page.getByTestId('offers.calc.total')).toHaveCount(0);
  await calcToggle.click();
  await expect(page.getByTestId('offers.calc.total')).toHaveText('40');
  await page.getByTestId('offers.calc.ram').selectOption('4');
  await page.getByTestId('offers.calc.agents').fill('30');
  await page.getByTestId('offers.calc.submit').click();
  await expect(page.getByTestId('offers.calc.total')).toHaveText('60');
  await expect(page.getByTestId('offers.calc.rounded')).toHaveCount(0);
  // 6 GiB needs 3 cores: the route rounds up to 4, and the page says so
  await page.getByTestId('offers.calc.ram').selectOption('6');
  await page.getByTestId('offers.calc.submit').click();
  await expect(page.getByTestId('offers.calc.total')).toHaveText('120');
  await expect(page.getByTestId('offers.calc.rounded')).toHaveText('Rounded up to the next size offered.');
  expect(asked).toEqual([
    ['8', '10'],
    ['4', '30'],
    ['6', '30'],
  ]);
  expect(await layoutProblems(page)).toEqual([]);
});

test('without an answer of the route the prices show a neutral notice', async ({ page }) => {
  await page.route(OFFERS_ROUTE, (route) => route.fulfill({ status: 503, json: { error: 'unavailable' } }));
  await page.goto('/offers');
  await expect(page.getByTestId('offers.unavailable')).toBeVisible();
  await expect(page.getByTestId('offers.offer')).toHaveCount(0);
  await expect(page.getByTestId('offers.calc')).toHaveCount(0);
});
