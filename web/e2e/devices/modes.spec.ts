// Working-mode choice against the real isolated hub: ordinary passkey onboarding, the response-signed catalogue
// route and both compiled branches of the dependency hint in ModeChoice.
import { expect, test } from '../fixtures/test.ts';
import { addAuthenticator } from '../helpers/authenticator.ts';
import { onboard } from '../helpers/onboard.ts';

const BASE = 'fixture_base';
const DEPENDENT = 'fixture_dependent';

test('chooses a working mode with its prerequisite', async ({ page, baseURL }) => {
  const catalogue = page.waitForResponse(
    (response) => response.request().method() === 'GET' && new URL(response.url()).pathname === '/v1/modes',
  );
  await addAuthenticator(page);
  await onboard(page, { origin: baseURL!, code: false });

  const response = await catalogue;
  expect(response.status()).toBe(200);
  expect(response.request().headers()['agent-signature']).toBeTruthy();
  expect(response.headers()['agent-hub-key']).toBe('hub-web-test');
  expect(response.headers()['agent-hub-time']).toBeTruthy();
  expect(response.headers()['agent-hub-signature']).toBeTruthy();
  const body = (await response.json()) as { modes: { name: string }[] };
  expect(body.modes.map((entry) => entry.name)).toEqual([BASE, DEPENDENT]);

  const modes = page.getByTestId('composer.modes');
  const base = modes.locator(`[data-testid="composer.mode"][data-mode="${BASE}"]`);
  const dependent = modes.locator(`[data-testid="composer.mode"][data-mode="${DEPENDENT}"]`);
  await dependent.getByTestId('composer.mode.check').check();
  await expect(dependent.getByTestId('composer.mode.needs')).toBeVisible();

  await dependent.getByTestId('composer.mode.with-needs').click();
  await expect(dependent.getByTestId('composer.mode.needs')).toHaveCount(0);
  await expect(base.getByTestId('composer.mode.check')).toBeChecked();
  await expect(dependent.getByTestId('composer.mode.check')).toBeChecked();
});
