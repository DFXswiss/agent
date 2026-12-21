// Cancelled passkey ceremonies: the next `create()`/`get()` of the page rejects like a dismissed browser dialog
// (`NotAllowedError`), later ones reach the virtual authenticator. Injected before the app's scripts run (CDP init
// script, not subject to the page's CSP), at the WebAuthn API boundary only.
import { expect, type Page } from '@playwright/test';

/**
 * On `/login`: one sign-in whose passkey dialog is dismissed, in the page as it is (no reload), so the page offers
 * "Recover your account" beside the error; then that link is followed to `/recover`.
 */
export async function recoverAfterFailedSignIn(page: Page): Promise<void> {
  await expect(page.getByTestId('login.submit')).toBeEnabled();
  await expect(page.getByTestId('login.recover')).toHaveCount(0);
  const restore = await page.evaluateHandle(() => {
    const credentials = navigator.credentials;
    const original = credentials.get;
    credentials.get = () => {
      credentials.get = original;
      return Promise.reject(new DOMException('cancelled', 'NotAllowedError'));
    };
    // a sign-in that failed before its dialog leaves no dismissal behind for a later ceremony of the page
    return () => {
      credentials.get = original;
    };
  });
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('login.error')).toBeVisible();
  await restore.evaluate((undo) => undo());
  await restore.dispose();
  await page.getByTestId('login.recover').click();
}

export async function cancelNext(page: Page, method: 'create' | 'get', times = 1): Promise<void> {
  await page.addInitScript(
    ({ method, times }) => {
      const credentials = navigator.credentials;
      const original = credentials[method].bind(credentials);
      let left = times;
      credentials[method] = (options?: CredentialCreationOptions & CredentialRequestOptions) => {
        if (left > 0) {
          left -= 1;
          return Promise.reject(
            new DOMException('The operation either timed out or was not allowed.', 'NotAllowedError'),
          );
        }
        return original(options);
      };
    },
    { method, times },
  );
}
