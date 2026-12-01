// Org switcher (06-web.md section 7.5) against the real hub: the user creates a non-private organization (ADR-026
// note), the switcher lists both with their decrypted names, and switching reconnects the live channel with the other
// `org` parameter.
import type { Route } from '@playwright/test';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { contrastRatio } from './helpers/contrast.ts';
import { onboard } from './helpers/onboard.ts';
import { PageUser } from './helpers/user.ts';

test('creating an organization and switching between organizations @R-2.4', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL!, name: 'Ada Lovelace' });
  const streams: string[] = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.pathname === '/v1/stream') streams.push(url.searchParams.get('org')!);
  });
  await expect(page.getByTestId('org-switcher.current')).toHaveText('Privat Ada Lovelace');
  await expect(page.getByTestId('org-switcher.current')).toHaveCSS('border-radius', '8px');
  await page.getByTestId('org-switcher.current').click();
  await expect(page.getByTestId('org-switcher.item')).toHaveCount(1);
  await expect(page.getByTestId('org-switcher.item')).toHaveCSS('border-radius', '8px');
  const privateLabel = page.getByTestId('org-switcher.private');
  await expect(privateLabel).toBeVisible();
  expect(await contrastRatio(privateLabel)).toBeGreaterThanOrEqual(4.5);
  await page.getByTestId('org-switcher.create.open').click();
  await expect(page.getByTestId('org-switcher.create.platform-note')).toBeVisible();
  await expect(page.getByTestId('org-switcher.create.display-name')).toHaveValue('Ada Lovelace');
  await expect(page.getByTestId('org-switcher.create.confirm')).toBeDisabled();
  await page.getByTestId('org-switcher.create.name').fill('Acme AG');
  await page.getByTestId('org-switcher.create.display-name').fill('Ada L.');
  const profileKinds = 'org.profile,wg.profile,member.profile,member.name';
  const failedProfilePulls: { readonly org: string; readonly signature: string }[] = [];
  const newOrgProfilePull = (url: URL) => {
    const matched = /^\/v1\/scopes\/([0-9a-f-]{36})\/events$/.exec(url.pathname);
    return matched !== null && matched[1] !== ada.org && url.searchParams.get('kinds') === profileKinds;
  };
  const failNewOrgProfilePull = (route: Route) => {
    const request = route.request();
    const url = new URL(request.url());
    const org = /^\/v1\/scopes\/([0-9a-f-]{36})\/events$/.exec(url.pathname)?.[1];
    const signature = request.headers()['agent-signature'];
    if (
      request.method() !== 'GET' ||
      org === undefined ||
      org === ada.org ||
      url.searchParams.get('kinds') !== profileKinds ||
      !signature ||
      (failedProfilePulls.length > 0 && failedProfilePulls[0]!.org !== org)
    ) {
      return route.continue();
    }
    failedProfilePulls.push({ org, signature });
    return route.abort('connectionreset');
  };
  await page.route(newOrgProfilePull, failNewOrgProfilePull);
  await page.getByTestId('org-switcher.create.confirm').click();
  await page.waitForURL((url) => {
    const matched = /^\/o\/([0-9a-f-]{36})$/.exec(url.pathname);
    return matched !== null && matched[1] !== ada.org;
  });
  const acme = /\/o\/([0-9a-f-]{36})$/.exec(page.url())![1]!;
  await expect(page.getByTestId('shell.naming.failed')).toBeVisible();
  expect(failedProfilePulls.length).toBeGreaterThanOrEqual(1);
  expect(new Set(failedProfilePulls.map(({ org }) => org))).toEqual(new Set([acme]));
  expect(failedProfilePulls.every(({ signature }) => signature.length > 0)).toBe(true);
  await expect(page.getByTestId('org-switcher.current')).toBeEnabled();
  const user = await PageUser.open(page, ada.recoveryCode);
  const me = (await user.request('GET', '/v1/me')) as { orgs: { org_id: string; private: boolean; role: string }[] };
  expect(me.orgs).toEqual(
    expect.arrayContaining([
      expect.objectContaining({ org_id: acme, private: false, role: 'admin' }),
      expect.objectContaining({ org_id: ada.org, private: true }),
    ]),
  );
  // switch back: the stream reconnects with the other org
  await page.getByTestId('org-switcher.current').click();
  await expect(page.getByTestId('org-switcher.item')).toHaveCount(2);
  await page.getByTestId('org-switcher.item').filter({ hasText: 'Privat Ada Lovelace' }).click();
  await expect(page).toHaveURL(new RegExp(`/o/${ada.org}$`));
  await expect(page.getByTestId('shell.naming.failed')).toBeHidden();
  await expect(page.getByTestId('org-switcher.current')).toHaveText('Privat Ada Lovelace');
  await expect.poll(() => streams.at(-1)).toBe(ada.org);
  expect(streams).toContain(acme);
  await page.getByTestId('org-switcher.current').click();
  await expect(page.getByTestId('org-switcher.item')).toHaveCount(2);
  await expect(page.getByTestId('org-switcher.item').filter({ hasText: 'Privat Ada Lovelace' })).toBeVisible();
  const recoveredAcmeProfile = page.waitForResponse((response) => {
    const request = response.request();
    const url = new URL(response.url());
    return (
      response.status() === 200 &&
      request.method() === 'GET' &&
      url.pathname === `/v1/scopes/${acme}/events` &&
      url.searchParams.get('kinds') === profileKinds &&
      Boolean(request.headers()['agent-signature'])
    );
  });
  await page.unroute(newOrgProfilePull, failNewOrgProfilePull);
  await page.locator(`[data-testid="org-switcher.item"][data-org="${acme}"]`).click();
  const recoveredProfile = await recoveredAcmeProfile;
  expect(recoveredProfile.status()).toBe(200);
  expect(recoveredProfile.request().headers()['agent-signature']).toBeTruthy();
  expect(recoveredProfile.headers()['agent-hub-signature']).toBeTruthy();
  await expect(page).toHaveURL(new RegExp(`/o/${acme}$`));
  await expect(page.getByTestId('shell.naming.failed')).toHaveCount(0);
  await expect(page.getByTestId('org-switcher.current')).toHaveText('Acme AG');
  await expect(page.getByTestId('home.org')).toHaveText('Acme AG');
});
