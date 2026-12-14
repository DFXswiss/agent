// The public landing page at `/` (06-web.md section 2.4a, KONZEPT E-42) on the desktop and both phone projects: visible
// without sign-in under the hub CSP, in English and German, with the layout, touch-target and accessibility checks of
// the other anonymous pages (text only, KONZEPT E-46: no screenshots); "Sign in" leads to the passkey sign-in and from
// there into the app, an unlocked browser gets "Open app" instead. Parallelism comes first (KONZEPT E-84 point 8); the offers
// and the calculator show what the real public hub route `GET /v1/public/vm-offers` of the test hub answers (ADR-1085
// D14; no price list in force there, so the prices of the list of 2026-12-14 with `charged` false), and a neutral
// notice while the route does not answer.
import type { Page } from '@playwright/test';
import { CONTENT_SECURITY_POLICY } from './fixtures/headers.ts';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { layoutProblems } from './helpers/layout-checks.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';

const LANGUAGES = [
  {
    locale: 'en-US',
    lang: 'en',
    signin: 'Sign in',
    title: 'Many AI agents at once – around the clock instead of a handful on your laptop',
  },
  {
    locale: 'de-CH',
    lang: 'de',
    signin: 'Anmelden',
    title: 'Viele KI-Agenten gleichzeitig – rund um die Uhr statt einer Handvoll auf dem Laptop',
  },
] as const;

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

test('parallelism comes first, the offers and the calculator show the route', async ({ page }) => {
  const asked = watchOffers(page);
  await page.goto('/');
  // the order is read once the page has rendered its sections
  await expect(page.getByTestId('landing.cta')).toBeAttached();
  const sections = await page
    .locator('main > section[data-testid]')
    .evaluateAll((all) => all.map((section) => section.getAttribute('data-testid')));
  expect(sections.slice(0, 3)).toEqual(['landing.parallel', 'landing.environments', 'landing.offers']);
  const offers = page.getByTestId('landing.offer');
  // the five sizes of class M6 (1, 2, 4, 8 and 12 cores), 2 GiB RAM per core also for 12 cores
  await expect(offers).toHaveCount(5);
  const cores = await offers.evaluateAll((all) => all.map((row) => row.getAttribute('data-cores')));
  expect(cores).toEqual(['1', '2', '4', '8', '12']);
  await offers.last().scrollIntoViewIfNeeded();
  await expect(offers.last().getByTestId('landing.offer.memory')).toHaveText('24 GiB');
  await expect(offers.last().getByTestId('landing.offer.disk')).toHaveText('180 GiB');
  await expect(offers.last().getByTestId('landing.offer.price')).toHaveText('$0.8640');
  // the route bills by the millisecond (to the second as well) and charges nothing while no price list is in force
  await expect(page.getByTestId('landing.offers.billing')).toContainText('Ubuntu VMs are billed to the second.');
  await expect(page.getByTestId('landing.offers.not-charged')).toBeVisible();
  // calm pages C3: one table of the five sizes, each tbody at most ten rows
  await expect(page.getByTestId('landing.offers.table')).toHaveCount(1);
  for (const rows of await page.locator('main tbody').evaluateAll((all) => all.map((body) => body.children.length))) {
    expect(rows).toBeLessThanOrEqual(10);
  }
  await expect(page.getByTestId('landing.offers.mac.price')).toContainText('$0.8640');
  await expect(page.getByTestId('landing.offers.mac.price')).toContainText('as much as an Ubuntu VM with 12 CPU cores');
  await expect(page.getByTestId('landing.offers.mac.minimum')).toContainText('24 hours');
  await expect(page.getByTestId('landing.offers.mac.minimum')).toContainText('$20.74');
  await expect(page.getByTestId('landing.calc.total')).toHaveText('40');
  await page.getByTestId('landing.calc.ram').selectOption('4');
  await page.getByTestId('landing.calc.agents').fill('30');
  await page.getByTestId('landing.calc.submit').click();
  await expect(page.getByTestId('landing.calc.total')).toHaveText('60');
  await expect(page.getByTestId('landing.calc.rounded')).toHaveCount(0);
  // 6 GiB needs 3 cores: the route rounds up to 4, and the page says so
  await page.getByTestId('landing.calc.ram').selectOption('6');
  await page.getByTestId('landing.calc.submit').click();
  await expect(page.getByTestId('landing.calc.total')).toHaveText('120');
  await expect(page.getByTestId('landing.calc.rounded')).toHaveText('Rounded up to the next size offered.');
  expect(asked).toEqual([
    ['8', '10'],
    ['4', '30'],
    ['6', '30'],
  ]);
  expect(await layoutProblems(page)).toEqual([]);
});

test('without an answer of the route the prices show a neutral notice', async ({ page }) => {
  await page.route(OFFERS_ROUTE, (route) => route.fulfill({ status: 503, json: { error: 'unavailable' } }));
  await page.goto('/');
  await expect(page.getByTestId('landing.offers.unavailable')).toBeVisible();
  await expect(page.getByTestId('landing.offer')).toHaveCount(0);
  await expect(page.getByTestId('landing.calc')).toHaveCount(0);
});

for (const { locale, lang, signin, title } of LANGUAGES) {
  test.describe(`in ${lang}`, () => {
    test.use({ locale });

    test('shows the platform without sign-in and passes the layout checks', async ({ page }) => {
      const response = await page.goto('/');
      expect(response?.headers()['content-security-policy']).toBe(CONTENT_SECURITY_POLICY);
      await expect(page).toHaveURL(/\/$/);
      await expect(page.locator('html')).toHaveAttribute('lang', lang);
      await expect(page.getByRole('heading', { level: 1 })).toHaveText(title);
      await expect(page.getByTestId('landing.header.signin')).toHaveText(signin);
      await expect(page.getByTestId('landing.header.signin')).toBeInViewport();
      await expect(page.getByTestId('shell.layout')).toHaveCount(0);
      await expect(page.getByTestId('landing.footer')).toBeVisible();
      expect(await layoutProblems(page)).toEqual([]);
    });
  });
}

test('the header button sits top right, after the logo', async ({ page }) => {
  await page.goto('/');
  const brand = (await page.getByTestId('landing.brand').boundingBox())!;
  const button = (await page.getByTestId('landing.header.signin').boundingBox())!;
  const width = page.viewportSize()!.width;
  expect(button.x).toBeGreaterThan(brand.x + brand.width);
  // at the right end of the header's content column (centred at most 72 rem wide, like the sections below it)
  expect(button.x + button.width).toBeGreaterThan(width * 0.85);
  expect(button.y).toBeLessThan(40);
});

test('the skip link and the focus ring stay readable on the navy page', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByTestId('landing.header.signin')).toBeVisible();
  await page.keyboard.press('Tab');
  const skip = page.getByTestId('shell.skip');
  await expect(skip).toBeFocused();
  // dark text on the white box of the focused skip link (gray-900), not the page's light text
  expect(await skip.evaluate((element) => getComputedStyle(element).color)).toBe('rgb(11, 20, 38)');
  await page.getByTestId('landing.header.signin').focus();
  await page.keyboard.press('Shift+Tab');
  await page.keyboard.press('Tab');
  const ring = await page
    .getByTestId('landing.header.signin')
    .evaluate((element) => [getComputedStyle(element).outlineStyle, getComputedStyle(element).outlineColor]);
  expect(ring).toEqual(['solid', 'rgb(255, 255, 255)']);
});

test('"Sign in" leads to the passkey sign-in and from there into the app', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  const done = await onboard(page, { origin: baseURL!, code: false });
  // a new load of the page: the identity is locked again until the passkey opens it
  await page.goto('/');
  await page.getByTestId('landing.header.signin').click();
  await expect(page).toHaveURL(/\/login$/);
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(new RegExp(`/o/${done.org}$`));
});

test('an unlocked browser gets "Open app", which leads into its organization', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  const done = await onboard(page, { origin: baseURL!, code: false });
  await navigateInApp(page, '/');
  const open = page.getByTestId('landing.header.open-app');
  await expect(open).toHaveText('Open app');
  await expect(page.getByTestId('landing.header.signin')).toHaveCount(0);
  await expect(page).toHaveURL(/\/$/);
  await open.click();
  await expect(page).toHaveURL(new RegExp(`/o/${done.org}$`));
  await expect(page.getByTestId('shell.layout')).toBeVisible();
});

test('the ways into the app stay: /app and the not-found page lead to the sign-in', async ({ page }) => {
  // the hub serves `/app` as a route of the app, not as an unknown path
  expect((await page.goto('/app'))?.status()).toBe(200);
  await expect(page).toHaveURL(/\/login$/);
  await page.goto('/no/such/page');
  await page.getByTestId('notfound.home').click();
  await expect(page).toHaveURL(/\/login$/);
});
