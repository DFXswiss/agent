// The public landing page at `/` (06-web.md section 2.4a, KONZEPT E-42) on the desktop and both phone projects: visible
// without sign-in under the hub CSP, in English and German, with the layout, touch-target and accessibility checks of
// the other anonymous pages (text only, KONZEPT E-46: no screenshots); "Sign in" leads to the passkey sign-in and from
// there into the app, an unlocked browser gets "Open app" instead; the sizes of a VM come from the contract
// `contracts/vm/packages.json` (KONZEPT E-83).
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { WEB_DIR } from './fixtures/env.ts';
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
    title: 'Your AI agents at work – encrypted and always in view',
    sizes: 'VM sizes',
  },
  {
    locale: 'de-CH',
    lang: 'de',
    signin: 'Anmelden',
    title: 'Ihre KI-Agenten bei der Arbeit – verschlüsselt und stets im Blick',
    sizes: 'VM-Grössen',
  },
] as const;

/** The sizes of a VM as the contract defines them (KONZEPT E-83). */
const SIZES = JSON.parse(readFileSync(join(WEB_DIR, '../contracts/vm/packages.json'), 'utf8')) as {
  readonly cores_min: number;
  readonly cores_max: number;
  readonly memory_mib_per_core: number;
  readonly disk_gib_per_core: number;
};

for (const { locale, lang, signin, title, sizes } of LANGUAGES) {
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

    test('lists every VM size of the contract with its cores, RAM and disk space', async ({ page }) => {
      await page.goto('/');
      const list = page.getByTestId('landing.sizes').getByRole('list', { name: sizes });
      const entries = list.getByTestId('landing.size');
      await expect(entries).toHaveCount(SIZES.cores_max - SIZES.cores_min + 1);
      for (const [entry, cores] of [
        [entries.first(), SIZES.cores_min],
        [entries.last(), SIZES.cores_max],
      ] as const) {
        await entry.scrollIntoViewIfNeeded();
        await expect(entry).toBeVisible();
        await expect(entry.getByTestId('landing.size.cores')).toHaveText(String(cores));
        await expect(entry.getByTestId('landing.size.memory')).toHaveText(
          `${(cores * SIZES.memory_mib_per_core) / 1024} GiB`,
        );
        await expect(entry.getByTestId('landing.size.disk')).toHaveText(`${cores * SIZES.disk_gib_per_core} GiB`);
      }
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
