// /settings (06-web.md sections 2.5, 2.6): the language is saved in the user's settings and follows the account;
// sign-out ends the session at the hub and deletes the session entries of IndexedDB; the fallback settings of the model
// access are saved for the account and the organization's model access and quotas are read from the hub (ADR-081).
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { contrastRatio } from './helpers/contrast.ts';
import { onboard } from './helpers/onboard.ts';

test('the language is saved for the account', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  await page.getByTestId('shell.settings').click();
  await expect(page.getByTestId('settings.page')).toContainText('Settings');
  await page.getByTestId('settings.language.select').selectOption('de');
  await expect(page.getByTestId('settings.language.saved')).toHaveText('Gespeichert');
  await expect(page.getByTestId('settings.page')).toContainText('Einstellungen');
  expect(await page.evaluate(() => document.documentElement.lang)).toBe('de');
  await page.reload();
  await expect(page.getByTestId('login.page')).toContainText('Sign in');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('settings.page')).toContainText('Einstellungen');
});

test('the fallback settings are saved for the account and the model access of the organization is shown', async ({
  page,
  baseURL,
}) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  await page.getByTestId('shell.settings').click();
  const own = page.getByTestId('model.fallback.own');
  await expect(own).not.toBeChecked();
  await expect(page.getByTestId('model.fallback.platform')).toBeChecked();
  await own.check();
  await page.getByTestId('model.save').click();
  await expect(page.getByTestId('model.saved')).toBeVisible();
  // a new user has no subscription: the one count of the subscriptions is the card "My subscriptions", which says
  // so (ADR-091 section 3b); the section has no count of its own
  const section = page.getByTestId('model-quotas.section');
  await expect(section.getByTestId('subscriptions.card.empty')).toBeVisible();
  await expect(section.getByTestId('model-quotas.summary')).toHaveCount(0);
  await expect(page.getByTestId('model-quotas.own.none')).toBeVisible();
  await expect(page.getByTestId('model-quotas.platform')).toBeVisible();
  await page.reload();
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('model.fallback.own')).toBeChecked();
});

test('settings opened directly show the quotas of an organization without a further step', async ({
  page,
  baseURL,
}) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  // a direct load of the address (as in a fresh tab): the page starts without an active organization
  await page.goto('/settings');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('settings.page')).toBeVisible();
  // the landing org is active and named in place; nothing waits for a choice
  await expect(page.getByTestId('model-quotas.own.none')).toBeVisible();
  await expect(page.getByTestId('model-quotas.org.select')).not.toHaveValue('');
  await expect(page.getByTestId('billing.loading')).toHaveCount(0);
  await expect(page.getByTestId('quotas.intro')).toBeVisible();
});

test('the welcome subscription link opens its settings heading', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  await page.getByTestId('home.welcome.subscription').click();
  await expect(page).toHaveURL(/\/settings#settings-subscription-logins$/);
  const heading = page.locator('#settings-subscription-logins');
  await expect(heading).toBeFocused();
  await expect(heading).toBeInViewport();
});

test('the exhausted credit presentation has readable contrast', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  await expect(page.getByTestId('shell.sidebar')).toBeVisible();
  const utilities = page.getByTestId('shell.sidebar.utilities');
  await expect(utilities).toBeAttached();
  // SignedClient rejects an unsigned successful route stub. The unit test binds these classes to the exhausted
  // CreditBadge; Chromium verifies their actual presentation in the badge's real sidebar container here.
  await utilities.evaluate((container) => {
    const link = document.createElement('a');
    link.className = 'dw-btn dw-btn-ghost min-h-11 font-semibold text-red-700';
    link.dataset.testid = 'credit.badge.contrast';
    link.href = '/settings#billing';
    link.textContent = 'Credit used up';
    container.append(link);
  });
  const exhausted = page.getByTestId('credit.badge.contrast');
  await expect(exhausted).toHaveText('Credit used up');
  await expect(exhausted).toHaveCSS('color', 'rgb(185, 28, 28)');
  await expect(exhausted).toHaveCSS('background-color', 'rgb(255, 255, 255)');
  expect(await contrastRatio(exhausted)).toBeGreaterThanOrEqual(4.5);
});

test('a refused save is reported', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  await page.getByTestId('shell.settings').click();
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
  const ended = page.waitForResponse((response) => response.url().endsWith('/v1/session/end'));
  await page.getByTestId('settings.sign-out').click();
  expect((await ended).status()).toBe(200);
  await expect(page).toHaveURL(/\/login$/);
  expect(await sessions()).toBe(0);
  await page.goto('/settings');
  await expect(page).toHaveURL(/\/login\?next=%2Fsettings$/);
});
