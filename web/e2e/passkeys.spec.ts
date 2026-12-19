// Passkeys in /settings (06-web.md section 3.6, 04-crypto.md section 5.6) against the real hub with a second virtual
// authenticator (`transport: "usb"`, a roaming authenticator as the platform offers it "on another device"): the new
// passkey unlocks the same identity on its own, the old one is removed, the last one cannot be removed (also not when
// the list is stale: `last_passkey`), removing the passkey of this session signs out. Every addition is first confirmed
// with a passkey the account has (`get()` restricted to the listed passkeys, 04-crypto.md section 5.6). The refused
// user verification runs last (07-testing.md section 1).
import type { Page } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator, type VirtualAuthenticator } from './helpers/authenticator.ts';
import { onboard } from './helpers/onboard.ts';
import { PageUser } from './helpers/user.ts';

/** The notice that ends an addition: this browser now continues with the session of the new passkey. */
const ADDED = 'The passkey was added. It signs you in and opens your data.';

/** Opens "Add passkey", the dialog of the card's tool "Add a passkey", unless it is open. */
async function openAdd(page: Page): Promise<void> {
  if (!(await page.getByTestId('passkeys.add.dialog').isVisible())) await page.getByTestId('passkeys.add.open').click();
}

/** Closes that dialog when it is open, so the card's rows can be reached. */
async function closeAdd(page: Page): Promise<void> {
  if (await page.getByTestId('passkeys.add.dialog').isVisible()) await page.getByTestId('passkeys.add.close').click();
}

async function remove(authenticator: VirtualAuthenticator): Promise<void> {
  await authenticator.cdp.send('WebAuthn.removeVirtualAuthenticator', { authenticatorId: authenticator.id });
}

test('a second passkey on another device unlocks the same identity, the first is removed', async ({
  page,
  baseURL,
}) => {
  const platform = await addAuthenticator(page);
  const done = await onboard(page, { origin: baseURL! });
  await page.getByTestId('shell.settings').click();
  await page.getByTestId('shell.account.profile').click();
  await expect(page.getByTestId('passkeys.item')).toHaveCount(1);
  await expect(page.getByTestId('passkeys.last')).toBeVisible();
  // The platform passkey (the account's only one) confirms the addition; the roaming authenticator is plugged in once
  // that is done, so the new passkey lands there. A virtual roaming authenticator without a passkey of the account ends
  // the confirmation's get() in Chromium instead of leaving the choice to the person, as a browser's own dialog does.
  const roaming: { authenticator?: VirtualAuthenticator } = {};
  await page.route('**/v1/passkeys/register/begin', async (route) => {
    roaming.authenticator = await addAuthenticator(page, { transport: 'usb' });
    await route.continue();
  });
  await openAdd(page);
  await page.getByTestId('passkeys.add.other-device').click();
  await expect(page.getByTestId('passkeys.add')).toHaveAttribute('data-step', 'confirm');
  await page.unroute('**/v1/passkeys/register/begin');
  const usb = roaming.authenticator!;
  expect(await usb.credentials()).toHaveLength(1);
  expect(await platform.credentials()).toHaveLength(1);
  await page.getByTestId('passkeys.add.confirm').click();
  await expect(page.getByTestId('passkeys.add.notice')).toHaveText(ADDED);
  const items = page.getByTestId('passkeys.item');
  await expect(items).toHaveCount(2);
  await expect(items.and(page.locator('[data-prf="true"]'))).toHaveCount(2);
  // this browser continues with the session of the new passkey
  const current = page.getByTestId('passkeys.item').filter({ has: page.getByTestId('passkeys.item.current') });
  await expect(current).toHaveCount(1);
  const usbId = await current.getAttribute('data-credential');
  // the first passkey is removed (after a confirmation that can be cancelled)
  const first = items.filter({ hasNot: page.getByTestId('passkeys.item.current') });
  await closeAdd(page);
  await first.getByTestId('passkeys.row.more').click();
  await first.getByTestId('passkeys.remove').click();
  await page.getByTestId('passkeys.remove.cancel').click();
  await expect(page.getByTestId('passkeys.remove-dialog')).toHaveCount(0);
  await closeAdd(page);
  await first.getByTestId('passkeys.row.more').click();
  await first.getByTestId('passkeys.remove').click();
  await expect(page.getByTestId('passkeys.remove-dialog')).toContainText('Your other passkeys still sign you in');
  await page.getByTestId('passkeys.remove.confirm').click();
  await expect(page.getByTestId('passkeys.notice')).toHaveText('The passkey was removed.');
  await expect(items).toHaveCount(1);
  await expect(items).toHaveAttribute('data-credential', usbId!);
  await expect(page.getByTestId('passkeys.last')).toBeVisible();
  // without the platform authenticator, the usb passkey alone signs in and unlocks
  await remove(platform);
  await page.getByTestId('settings.sign-out').click();
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(new RegExp(`/o/${done.org}$`));
  await expect(page.getByTestId('prf-missing.page')).toHaveCount(0);
});

test('the hub refuses the last passkey when the list is stale, and removing this session signs out', async ({
  page,
  baseURL,
}) => {
  const platform = await addAuthenticator(page);
  const done = await onboard(page, { origin: baseURL! });
  await page.getByTestId('shell.settings').click();
  await page.getByTestId('shell.account.profile').click();
  // the roaming authenticator is plugged in once the platform passkey has confirmed the addition (first test)
  const roaming: { authenticator?: VirtualAuthenticator } = {};
  await page.route('**/v1/passkeys/register/begin', async (route) => {
    roaming.authenticator = await addAuthenticator(page, { transport: 'usb' });
    await route.continue();
  });
  await openAdd(page);
  await page.getByTestId('passkeys.add.other-device').click();
  await page.getByTestId('passkeys.add.confirm').click();
  // the list shows the new passkey before this browser has switched to its session: wait for the end of the addition
  await expect(page.getByTestId('passkeys.add.notice')).toHaveText(ADDED);
  await page.unroute('**/v1/passkeys/register/begin');
  const usb = roaming.authenticator!;
  await expect(page.getByTestId('passkeys.item')).toHaveCount(2);
  // the roaming authenticator already holds a passkey of the account
  await openAdd(page);
  await page.getByTestId('passkeys.add.other-device').click();
  await expect(page.getByTestId('passkeys.add.notice')).toHaveText(
    'This authenticator already holds a passkey of your account. Use another one.',
  );
  const stale = page.getByTestId('passkeys.item').filter({ hasNot: page.getByTestId('passkeys.item.current') });
  const staleId = (await stale.getAttribute('data-credential'))!;
  // another device removes the first passkey; this page still lists it
  const user = await PageUser.open(page, done.recoveryCode);
  await user.request('DELETE', `/v1/passkeys/${staleId}`);
  const current = page.getByTestId('passkeys.item').filter({ has: page.getByTestId('passkeys.item.current') });
  await closeAdd(page);
  await current.getByTestId('passkeys.row.more').click();
  await current.getByTestId('passkeys.remove').click();
  await expect(page.getByTestId('passkeys.remove-dialog')).toContainText('This passkey signed in this browser.');
  await page.getByTestId('passkeys.remove.confirm').click();
  await expect(page.getByTestId('passkeys.notice')).toHaveText('Last passkey');
  await expect(page.getByTestId('passkeys.item')).toHaveCount(1);
  // a further passkey on a second roaming authenticator; then the passkey of this session goes: the browser signs out.
  // The usb passkey (the account's only one) confirms the addition; once confirmed, its authenticator is unplugged and
  // the second one is plugged in, so the new passkey lands there.
  const spare: { authenticator?: VirtualAuthenticator } = {};
  await page.route('**/v1/passkeys/register/begin', async (route) => {
    await remove(usb);
    spare.authenticator = await addAuthenticator(page, { transport: 'usb' });
    await route.continue();
  });
  await openAdd(page);
  await page.getByTestId('passkeys.add.other-device').click();
  await page.getByTestId('passkeys.add.confirm').click();
  // only once the addition ended is the new passkey the one of this session (the one marked current)
  await expect(page.getByTestId('passkeys.add.notice')).toHaveText(ADDED);
  await page.unroute('**/v1/passkeys/register/begin');
  await expect(page.getByTestId('passkeys.item')).toHaveCount(2);
  expect(await spare.authenticator!.credentials()).toHaveLength(1);
  const now = page.getByTestId('passkeys.item').filter({ has: page.getByTestId('passkeys.item.current') });
  await closeAdd(page);
  await now.getByTestId('passkeys.row.more').click();
  await now.getByTestId('passkeys.remove').click();
  await page.getByTestId('passkeys.remove.confirm').click();
  await expect(page).toHaveURL(/\/login$/);
  expect(await platform.credentials()).toHaveLength(1);
});

test('adding a passkey reports a refused user verification', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL! });
  await page.getByTestId('shell.settings').click();
  await page.getByTestId('shell.account.profile').click();
  // the platform passkey confirms the addition; the refusing authenticator is plugged in once that is done (first
  // test), so it is the one asked to create the new passkey. Last: Chromium keeps a refused user verification for later
  // ceremonies of the page (Spike D)
  const refusing: { authenticator?: VirtualAuthenticator } = {};
  await page.route('**/v1/passkeys/register/begin', async (route) => {
    refusing.authenticator = await addAuthenticator(page, { transport: 'usb', isUserVerified: false });
    await route.continue();
  });
  await openAdd(page);
  await page.getByTestId('passkeys.add.other-device').click();
  await expect(page.getByTestId('passkeys.add.notice')).toHaveText('The passkey ceremony was cancelled – try again.');
  await page.unroute('**/v1/passkeys/register/begin');
  // the confirmation went through: the creation was asked for, and refused
  expect(refusing.authenticator).toBeDefined();
  await expect(page.getByTestId('passkeys.add')).toHaveAttribute('data-step', 'idle');
  expect(await refusing.authenticator!.credentials()).toHaveLength(0);
  await expect(page.getByTestId('passkeys.item')).toHaveCount(1);
});
