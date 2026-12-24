// The public landing page at `/` (06-web.md section 2.4a, KONZEPT E-42) on the desktop and both phone projects, through the
// passkey: "Sign in" leads to the passkey sign-in and from there into the app, an unlocked browser gets "Open app"
// instead. What a visitor sees without a passkey is in `shared/landing.spec.ts`.
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';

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
