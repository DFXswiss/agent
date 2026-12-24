// The theme (06-web.md section 12.3a; ADR-906 section 10, work package WM-04) on the desktop and both phone projects,
// against the real hub (the feature `work_management`, on in the test hub, scripts/hub_test_server.py): the
// pages follow the device until the person chooses, the choice is saved for the account and wins over the device
// after a new sign-in, and the dark pages keep the contrast of WCAG AA (the public landing page, which keeps its own
// look: `shared/theme.spec.ts`).
// The switched-off state has no hub of its own in this suite: `tests/ui/theme.test.tsx` runs the app against a hub
// that has the switch off, and `tests/platform/hub/me/test_me.py` the hub's side of it.
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { axeViolations } from './helpers/layout-checks.ts';
import { DARK, LIGHT, look } from './helpers/look.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';

test('the pages follow the device until the person chooses, and the choice is saved for the account', async ({
  newContext,
  baseURL,
}) => {
  const page = await (await newContext({ colorScheme: 'dark' })).newPage();
  // before the sign-in: nobody chose, so the device decides
  await page.goto('/login');
  await expect(page.getByTestId('login.page')).toBeVisible();
  expect(await look(page)).toEqual(DARK);
  await page.emulateMedia({ colorScheme: 'light' });
  await expect.poll(() => look(page)).toEqual(LIGHT);
  await page.emulateMedia({ colorScheme: 'dark' });
  await expect.poll(() => look(page)).toEqual(DARK);

  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  expect(await look(page)).toEqual(DARK);
  await navigateInApp(page, '/settings/preferences');
  const group = page.getByRole('group', { name: 'Theme of the interface' });
  await expect(group).toBeVisible();
  // the hub's value of a person who chose nothing
  await expect(page.getByTestId('settings.appearance.theme.system')).toHaveAttribute('aria-pressed', 'true');
  expect(await axeViolations(page)).toEqual([]);

  // the choice wins over the device, with the keyboard as with the pointer
  await page.getByTestId('settings.appearance.theme.light').focus();
  await page.keyboard.press('Enter');
  await expect(page.getByTestId('settings.appearance.saved')).toHaveText('Saved');
  await expect(page.getByTestId('settings.appearance.theme.light')).toHaveAttribute('aria-pressed', 'true');
  expect(await look(page)).toEqual(LIGHT);
  expect(await axeViolations(page)).toEqual([]);

  // it is stored at the hub: a reload locks the identity, and the new sign-in reads it again
  await page.reload();
  await expect(page.getByTestId('login.page')).toBeVisible();
  // the hub has not named the choice yet: the device decides
  expect(await look(page)).toEqual(DARK);
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('settings.appearance.theme.light')).toHaveAttribute('aria-pressed', 'true');
  expect(await look(page)).toEqual(LIGHT);

  await page.getByTestId('settings.appearance.theme.dark').click();
  await expect(page.getByTestId('settings.appearance.theme.dark')).toHaveAttribute('aria-pressed', 'true');
  expect(await look(page)).toEqual(DARK);
  // back to the device, which asks for a dark page
  await page.getByTestId('settings.appearance.theme.system').click();
  await expect(page.getByTestId('settings.appearance.theme.system')).toHaveAttribute('aria-pressed', 'true');
  expect(await look(page)).toEqual(DARK);
  await page.emulateMedia({ colorScheme: 'light' });
  await expect.poll(() => look(page)).toEqual(LIGHT);
});

test('the dark pages keep their contrast, and the header shows the logo with light letters', async ({
  newContext,
  baseURL,
}) => {
  const page = await (await newContext({ colorScheme: 'dark' })).newPage();
  await addAuthenticator(page);
  const { org } = await onboard(page, { origin: baseURL! });
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  // the header and the navigation stand on the token `surface` (`--theme-surface: 26 27 30` of the dark theme since the
  // DFX Work design, #1608; tests/build/theme-tokens.test.ts)
  const surface = 'rgb(26, 27, 30)';
  expect(
    await page
      .getByTestId('shell.logo')
      .locator('xpath=ancestor::*[contains(@class, "bg-white")][1]')
      .evaluate((element) => getComputedStyle(element).backgroundColor),
  ).toBe(surface);
  expect(
    await page.getByTestId('shell.logo').evaluate((element) => getComputedStyle(element).backgroundImage),
  ).toContain('dfx-logo-light');
  // a text field stands on the theme's surface, not on the browser's own field colour
  expect(
    await page.getByTestId('composer.prompt').evaluate((element) => getComputedStyle(element).backgroundColor),
  ).toBe(surface);
  const paths = [
    `/o/${org}`,
    // the calm task pages (ADR-796): the sub-page of a situation, the landing page of the tasks and their full list
    `/o/${org}/situation`,
    `/o/${org}/tasks`,
    `/o/${org}/tasks/all`,
    `/o/${org}/members`,
    `/o/${org}/devices`,
    `/o/${org}/billing`,
    `/o/${org}/monitoring`,
    '/settings',
    '/settings/preferences',
    '/subscriptions',
    '/community',
    '/security',
  ];
  for (const path of paths) {
    await navigateInApp(page, path);
    await expect(page).toHaveURL(new RegExp(`${path}$`));
    await expect(page.locator('#content h1').first()).toBeVisible();
    await expect(page.getByTestId('notfound.title')).toHaveCount(0);
    expect(await axeViolations(page), path).toEqual([]);
  }
});
