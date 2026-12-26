// The public page of the offers and prices at `/offers` (06-web.md section 2.4b, KONZEPT E-84 point 8) on the desktop and
// both phone projects, without sign-in: the offers and the calculator show what the hub route `GET /v1/public/vm-offers`
// answers. The prices, which follow the price list in force, are in `../offers.spec.ts`.
import { expect, test, topic, type Page } from '../fixtures/environment.ts';
import { layoutProblems } from '../helpers/layout-checks.ts';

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

test(
  'the offers, the Mac and the calculator show the route',
  topic('Start', 'Offers', 'Offers show every machine size and the calculator', 5),
  async ({ page }) => {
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
    // the route bills by the millisecond (to the second as well)
    await expect(page.getByTestId('offers.billing')).toContainText('Ubuntu VMs are billed to the second.');
    // calm pages C3: one table of the five sizes, each tbody at most ten rows
    await expect(page.getByTestId('offers.table')).toHaveCount(1);
    for (const rows of await page.locator('main tbody').evaluateAll((all) => all.map((body) => body.children.length))) {
      expect(rows).toBeLessThanOrEqual(10);
    }
    // the Mac follows the hub's switch `mac_booking` (`GET /v1/config`): on, the workgroup booking; off, the Mac of a task
    // or session
    const config = (await (await page.request.get('/v1/config')).json()) as { features?: Record<string, boolean> };
    await page.getByTestId('offers.mac.info').click();
    await expect(page.getByTestId('offers.mac.info.text')).toContainText(
      config.features?.mac_booking === true ? 'Your workgroup books it' : 'A Mac mini is held for one task or session',
    );
    await page.getByTestId('offers.mac.info.close').click();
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
  },
);
