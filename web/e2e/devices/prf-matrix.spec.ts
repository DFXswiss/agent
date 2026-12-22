// The automatable rows of the PRF device matrix (06-web.md section 12.7, ADR-006, WP-M3-06; results in
// docs/platform/manual-checks/): Chromium on the desktop and with the Pixel 7 and iPhone 15 emulation, each with the
// CDP virtual authenticator as platform passkey with PRF, as platform passkey without PRF, and as a roaming security
// key (`transport: "usb"`) with PRF. Per row one test walks the matrix columns against the real hub with the device
// double: registration, login, PRF (unlock without the recovery code, or the `prf_missing` path), recovery after losing
// the passkey, countdown to "working" and the text protocol of the session. Without PRF (KOR-22) a new account and the new
// passkey of a recovery are refused and made again with a PRF passkey; the row then signs in to the existing account
// from an authenticator without PRF (`withoutPrf`) and takes the `prf_missing` path. Real platforms (iCloud Keychain, Google Password
// Manager, Windows Hello, password managers, hardware keys) need a human; their rows stay open in the checklist.
import { devices, type Page } from '@playwright/test';
import { expect, test } from '../fixtures/test.ts';
import {
  addAuthenticator,
  type AuthenticatorOptions,
  type VirtualAuthenticator,
  withoutPrf,
} from '../helpers/authenticator.ts';
import { recoverAfterFailedSignIn } from '../helpers/cancel.ts';
import { mainSession, newDevice, walk } from '../helpers/director.ts';
import { onboard, type Onboarded } from '../helpers/onboard.ts';
import { outputEvent, sessionEvents } from '../helpers/sessions.ts';
import { sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { navigateInApp } from '../helpers/whiteboard.ts';

/** A device profile without its browser type (a describe group cannot switch it; the matrix runs on Chromium, the
 *  iPhone profile as well, like the phone projects of playwright.config.ts). */
function emulate(name: string) {
  const { defaultBrowserType: _browser, ...use } = devices[name]!;
  return use;
}
const PROFILES = [
  { name: 'desktop', use: {} },
  { name: 'pixel-7', use: emulate('Pixel 7') },
  { name: 'iphone-15', use: emulate('iPhone 15') },
] as const;
const AUTHENTICATORS: readonly { name: string; options: Partial<AuthenticatorOptions> }[] = [
  { name: 'platform passkey with PRF', options: {} },
  { name: 'platform passkey without PRF', options: { hasPrf: false } },
  { name: 'security key (usb) with PRF', options: { transport: 'usb' } },
];

async function signOut(page: Page): Promise<void> {
  await page.getByTestId('shell.settings').click();
  await page.getByTestId('shell.account.profile').click();
  await page.getByTestId('settings.sign-out').click();
  await expect(page).toHaveURL(/\/login$/);
}

/** Login after sign-out: with PRF the passkey alone unlocks; without PRF the recovery code does (`prf_missing`). */
async function login(page: Page, done: Onboarded, prf: boolean): Promise<void> {
  await page.getByTestId('login.submit').click();
  if (!prf) {
    await expect(page.getByTestId('prf-missing.explain')).toBeVisible();
    await page.getByTestId('prf-missing.recovery.input').fill(done.recoveryCode);
    await page.getByTestId('prf-missing.recovery.submit').click();
  }
  await expect(page).toHaveURL(new RegExp(`/o/${done.org}$`));
}

/** Recovery after losing every passkey: the code registers a replacement passkey and issues a new code; the old code
 *  is refused afterwards. */
async function recover(
  page: Page,
  lost: VirtualAuthenticator,
  done: Onboarded,
  options: Partial<AuthenticatorOptions>,
) {
  await signOut(page);
  await lost.cdp.send('WebAuthn.removeVirtualAuthenticator', { authenticatorId: lost.id });
  let replacement = await addAuthenticator(page, options);
  await recoverAfterFailedSignIn(page);
  await page.getByTestId('recover.code').fill(done.recoveryCode);
  await page.getByTestId('recover.submit').click();
  await page.getByTestId('recover.create-passkey').click();
  await page.getByTestId('recover.unlock').click();
  if (options.hasPrf === false) {
    // refused; the same code begins again with a PRF passkey
    await expect(page.getByTestId('prf-required')).toBeVisible();
    await replacement.cdp.send('WebAuthn.removeVirtualAuthenticator', { authenticatorId: replacement.id });
    replacement = await addAuthenticator(page);
    await page.getByTestId('prf-required.retry').click();
    await page.getByTestId('recover.submit').click();
    await page.getByTestId('recover.create-passkey').click();
    await page.getByTestId('recover.unlock').click();
  }
  const fresh = (await page.getByTestId('recovery-code.code').textContent())!;
  expect(fresh).not.toBe(done.recoveryCode);
  await page.getByTestId('recovery-code.continue').click();
  await expect(page).toHaveURL(new RegExp(`/o/${done.org}$`));
  expect(await replacement.credentials()).toHaveLength(1);
  // the old recovery code is gone
  await signOut(page);
  await page.goto('/recover');
  await page.getByTestId('recover.code').fill(done.recoveryCode);
  await page.getByTestId('recover.submit').click();
  await expect(page.getByTestId('recover.notice')).toHaveText(
    'No account was found for this recovery code. Check the code.',
  );
}

/** First task from the org home (signed in): the countdown runs through the start steps to "Ready in", then the
 *  session detail shows its text protocol (in-app navigation: a reload would need the unlock again). */
async function countdownAndProtocol(page: Page): Promise<void> {
  const task = await sendPrompt(page, 'What is 2+2?');
  await expect(page.getByTestId('countdown.digits')).toBeVisible();
  const session = await mainSession(task);
  await walk(session.session_id, [...START_STEPS, 'working'], { intervalMs: 50 });
  await expect(page.getByTestId('countdown.summary')).toHaveText(/^Ready in \d+\.\d s$/);
  await sessionEvents(session.session_id, [outputEvent('matrix row')]);
  await navigateInApp(page, `${new URL(page.url()).pathname.replace(/\/t\/.*$/, '')}/s/${session.session_id}`);
  await expect(page.getByTestId('session.tabs.chat')).toHaveAttribute('aria-current', 'page');
  await expect(page.getByTestId('chat.output')).toContainText('matrix row');
}

for (const profile of PROFILES) {
  test.describe(`PRF matrix on ${profile.name}`, () => {
    test.use(profile.use);
    for (const authenticator of AUTHENTICATORS) {
      const prf = authenticator.options.hasPrf !== false;
      test(`${authenticator.name}: registration, login, PRF, recovery, countdown, protocol`, async ({
        page,
        baseURL,
      }) => {
        test.setTimeout(120_000);
        let first = await addAuthenticator(page, authenticator.options);
        await newDevice({ poolReady: 2 });
        // registration (without PRF refused, then made with a PRF passkey)
        const retry = async () => {
          await first.cdp.send('WebAuthn.removeVirtualAuthenticator', { authenticatorId: first.id });
          first = await addAuthenticator(page);
        };
        const done = await onboard(page, { origin: baseURL!, ...(prf ? {} : { retry }) });
        expect(await first.credentials()).toHaveLength(1);
        // the passkey list records that the credential delivered PRF output at registration
        await page.getByTestId('shell.settings').click();
        await page.getByTestId('shell.account.profile').click();
        await expect(page.getByTestId('passkeys.item')).toHaveAttribute('data-prf', 'true');
        // without PRF: the existing account signs in from an authenticator without PRF
        if (!prf) first = await withoutPrf(page, first);
        // login
        await signOut(page);
        await login(page, done, prf);
        // countdown and the text protocol of the session
        await countdownAndProtocol(page);
        // recovery
        await recover(page, first, done, authenticator.options);
      });
    }
  });
}
