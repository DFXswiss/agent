// The public landing page at `/` (06-web.md section 2.4a, KONZEPT E-42 and E-84 point 8) on the desktop and both phone
// projects: visible without sign-in under the hub CSP, in English and German, with the layout, touch-target and
// accessibility checks of the other anonymous pages (text only, KONZEPT E-46: no screenshots); "Sign in" leads to the
// passkey sign-in and from there into the app, an unlocked browser gets "Open app" instead; the hero and the header
// lead to the page of the offers and prices (`offers.spec.ts`).
import { CONTENT_SECURITY_POLICY } from './fixtures/headers.ts';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { layoutProblems } from './helpers/layout-checks.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';

const LANGUAGES = [
  { locale: 'en-US', lang: 'en', signin: 'Sign in', title: 'Many AI agents at once – around the clock' },
  { locale: 'de-CH', lang: 'de', signin: 'Anmelden', title: 'Viele KI-Agenten gleichzeitig – rund um die Uhr' },
] as const;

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

test('the hero leads to the page of the offers and prices', async ({ page }) => {
  await page.goto('/');
  await page.getByTestId('landing.hero.offers').click();
  await expect(page).toHaveURL(/\/offers$/);
  await expect(page.getByTestId('offers.screen')).toBeVisible();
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
