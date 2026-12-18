// The settings (06-web.md sections 2.5, 2.6, ADR-642: the pages of the category "Account" and the page "Model access"
// of the category "AI subscriptions"): the language is saved in the user's settings and follows the account;
// sign-out ends the session at the hub and deletes the session entries of IndexedDB; the fallback settings of the model
// access are saved for the account and the organization's model access is read from the hub (ADR-081).
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { openPage } from './helpers/nav.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';

test('the language is saved for the account', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  await page.getByTestId('shell.settings').click();
  await page.getByTestId('shell.account.profile').click();
  await expect(page.getByTestId('settings.page')).toContainText('Account and security');
  await page.getByTestId('shell.subnav.settings-preferences').click();
  await expect(page.getByTestId('settings.page')).toContainText('Preferences');
  await page.getByTestId('settings.language.select').selectOption('de');
  await expect(page.getByTestId('settings.language.saved')).toHaveText('Gespeichert');
  await expect(page.getByTestId('settings.page')).toContainText('Präferenzen');
  expect(await page.evaluate(() => document.documentElement.lang)).toBe('de');
  await page.reload();
  await expect(page.getByTestId('login.page')).toContainText('Sign in');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('settings.page')).toContainText('Präferenzen');
});

test('the fallback settings are saved for the account and the model access of the organization is shown', async ({
  page,
  baseURL,
}) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  await openPage(page, 'subscriptions-access');
  const own = page.getByTestId('model.fallback.own');
  await expect(own).not.toBeChecked();
  await expect(page.getByTestId('model.fallback.platform')).toBeChecked();
  await own.check();
  await page.getByTestId('model.save').click();
  await expect(page.getByTestId('model.saved')).toBeVisible();
  // the subscriptions are on their overview only (ADR-642): the section links it and has no count of its own
  const section = page.getByTestId('model-quotas.section');
  await expect(section.getByTestId('model-quotas.subscriptions')).toHaveAttribute('href', '/subscriptions');
  await expect(section.getByTestId('model-quotas.summary')).toHaveCount(0);
  await expect(page.getByTestId('model-quotas.platform')).toBeVisible();
  await page.reload();
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('model.fallback.own')).toBeChecked();
});

test('the model access opened directly shows the organization without a further step', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  // a direct load of the address (as in a fresh tab): the page starts without an active organization
  await page.goto('/subscriptions/access');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('settings.page')).toHaveAttribute('data-page', 'access');
  // the landing org is active and named in place; nothing waits for a choice
  await expect(page.getByTestId('model-quotas.platform')).toBeVisible();
  await expect(page.getByTestId('model-quotas.org.select')).not.toHaveValue('');
});

test('a former address of a settings section leads to its new page', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  // a link of a mail or an old bookmark, opened in the signed-in app
  await navigateInApp(page, '/settings#billing');
  await expect(page).toHaveURL(/\/o\/[^/]+\/billing#settings-billing$/);
  await expect(page.getByTestId('settings.billing')).toBeVisible();
  await expect(page.getByTestId('shell.subnav.billing')).toHaveAttribute('aria-current', 'page');
});

test('a refused save is reported', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  await page.getByTestId('shell.settings').click();
  await page.getByTestId('shell.account.profile').click();
  await page.getByTestId('shell.subnav.settings-preferences').click();
  await page.route('**/v1/me/settings', (route) => route.fulfill({ status: 503, json: { error: 'unavailable' } }));
  await page.getByTestId('settings.language.select').selectOption('de');
  await expect(page.getByTestId('settings.language.error')).toBeVisible();
});

test('sign-out ends the session at the hub and clears the browser', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  const sessions = () =>
    page.evaluate(
      () =>
        new Promise<number>((resolve, reject) => {
          const open = indexedDB.open('agent-platform');
          open.onerror = () => reject(open.error);
          open.onsuccess = () => {
            const request = open.result.transaction('session').objectStore('session').count();
            request.onsuccess = () => {
              open.result.close();
              resolve(request.result);
            };
          };
        }),
    );
  expect(await sessions()).toBe(1);
  await page.getByTestId('shell.settings').click();
  await page.getByTestId('shell.account.profile').click();
  const ended = page.waitForResponse((response) => response.url().endsWith('/v1/session/end'));
  await page.getByTestId('settings.sign-out').click();
  expect((await ended).status()).toBe(200);
  await expect(page).toHaveURL(/\/login$/);
  expect(await sessions()).toBe(0);
  await page.goto('/settings');
  await expect(page).toHaveURL(/\/login\?next=%2Fsettings$/);
});
