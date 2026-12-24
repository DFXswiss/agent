// The first use of the one-step production release against the real hub with Chromium's virtual authenticators
// (ADR-849 section 5, `ui/release`): the card "Production release" shows only with a live release grant of
// DFXswiss/agent into `main`; a person with no approval key creates the one a release needs in one step, after a
// confirmation with the sign-in passkey and with user verification; the key never signs in, and its fingerprint and
// line sit under the operator's details. The two key steps of a deploy request: `deploy-approval.spec.ts`.
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { onboard } from './helpers/onboard.ts';
import { PageUser } from './helpers/user.ts';
import { visit } from './helpers/whiteboard.ts';

test('a person with a release grant sets up the one approval key in one step', async ({ page, baseURL }) => {
  const platform = await addAuthenticator(page);
  const done = await onboard(page, { origin: baseURL! });
  const user = await PageUser.open(page, done.recoveryCode);
  const me = (await user.request('GET', '/v1/me')) as { orgs: { org_id: string; default_wg: string }[] };
  const wg = me.orgs.find((item) => item.org_id === done.org)!.default_wg;

  // without a grant there is no entry: the release flow is not offered
  // the one Pull Requests page with the workgroup, where the workgroup's former page `/o/:org/w/:wg/pulls` leads
  // (ADR-1516 section 9)
  const pulls = `/o/${done.org}/pulls?wg=${wg}`;
  // every reload locks the identity again and signs in with the platform passkey (before any approval key exists)
  await visit(page, pulls);
  await expect(page.getByTestId('pulls.screen')).toBeVisible();
  await expect(page.getByTestId('pulls.lookup')).toBeVisible();
  await expect(page.getByTestId('release.card')).toHaveCount(0);

  // an ordinary grant into develop opens nothing; a release grant of DFXswiss/agent into main does
  await user.request('POST', `/v1/orgs/${done.org}/merge-managers`, { person_id: user.userId });
  await user.request('POST', `/v1/workgroups/${wg}/merge-grants`, {
    person_id: user.userId,
    repo: 'dfxswiss/agent',
    base: 'develop',
    release: false,
  });
  await visit(page, pulls);
  await expect(page.getByTestId('pulls.lookup')).toBeVisible();
  await expect(page.getByTestId('release.card')).toHaveCount(0);
  await user.request('POST', `/v1/workgroups/${wg}/merge-grants`, {
    person_id: user.userId,
    repo: 'dfxswiss/agent',
    base: 'main',
    release: true,
  });
  await visit(page, pulls);
  await page.getByTestId('release.keys.open').click();
  const keys = page.getByTestId('release.keys');
  await expect(keys).toHaveAttribute('data-step', 'only');
  await expect(keys).toHaveAttribute('data-count', '0');
  await expect(page.getByTestId('release.keys.details')).toHaveCount(0);

  // the one step, on this device; the platform passkey confirms, then the same authenticator creates the key
  await page.getByTestId('release.keys.create').click();
  await expect(keys).toHaveAttribute('data-step', 'done');
  await expect(keys).toHaveAttribute('data-count', '1');
  await expect(page.getByTestId('release.keys.ready')).toBeVisible();
  await expect(page.getByTestId('release.keys.create')).toHaveCount(0);
  expect(await platform.credentials()).toHaveLength(2);

  // the operator's details: closed by default, the key's fingerprint and line
  const details = page.getByTestId('release.keys.details');
  await expect(details).toHaveAttribute('data-open', 'false');
  await expect(page.getByTestId('release.keys.notice')).toHaveCount(0);
  await page.getByTestId('release.keys.details.toggle').click();
  await expect(details).toHaveAttribute('data-open', 'true');
  const item = page.getByTestId('release.keys.list.item');
  await expect(item).toHaveCount(1);
  await expect(item).toHaveAttribute('data-fingerprint', /^SHA256:[A-Za-z0-9+/]{43}$/);
  await expect(page.getByTestId('release.keys.line')).toContainText(
    'namespaces="dfx-deploy-prd" sk-ecdsa-sha2-nistp256@openssh.com ',
  );

  // the key is no sign-in passkey of the account
  const listed = (await user.request('GET', '/v1/me')) as { passkeys: { credential_id: string }[] };
  const approval = (await user.request('GET', '/v1/me/approval-passkeys')) as {
    approval_passkeys: { credential_id: string }[];
  };
  const signIn = new Set(listed.passkeys.map((item) => item.credential_id));
  expect(approval.approval_passkeys).toHaveLength(1);
  for (const key of approval.approval_passkeys) expect(signIn.has(key.credential_id)).toBe(false);
});
