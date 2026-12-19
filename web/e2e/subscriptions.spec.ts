// "My subscriptions" (KOR-68, ADR-091, rule E-30) against the real hub: a new user follows the link "AI subscriptions" of
// the card "Model availability" of the home page to
// the overview of the category "AI subscriptions" (ADR-642: the one place of the subscriptions) and from there to the
// form to add one on "Manage subscriptions", on the desktop and on both phones. The readings of a subscription are in
// `e2e/devices/subscriptions.spec.ts` (the device double logs it in and measures it).
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { onboard } from './helpers/onboard.ts';

test('a new user finds the subscriptions from the home page and the way to add one', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  await expect(page.getByTestId('subscriptions.card')).toHaveCount(0);
  await page.getByTestId('home.availability.subscriptions').click();
  await expect(page.getByTestId('subscriptions.page')).toBeVisible();
  await expect(page.getByTestId('subscriptions.empty')).toBeVisible();
  await page.getByTestId('subscriptions.add').click();
  await expect(page).toHaveURL(/\/subscriptions\/manage$/);
  await page.getByTestId('submanage.add').click();
  await expect(page.getByTestId('subadd.name')).toBeVisible();
});
