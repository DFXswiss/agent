// The keys of the one-step production release against the real hub with Chromium's virtual authenticators (ADR-849
// section 5, `ui/release`): the card "Production release" shows only with a live release grant of DFXswiss/agent into
// `main`; the passkey the person signs in with is their key without any step. A person who wants one creates a separate
// key in addition, after a confirmation with the sign-in passkey and with user verification; that key never signs in.
// The kind, the fingerprint and the line of each sit under the operator's details.
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { onboard } from './helpers/onboard.ts';
import { PageUser } from './helpers/user.ts';
import { visit } from './helpers/whiteboard.ts';

test('a person with a release grant approves with their sign-in passkey and may add a separate key', async ({
  page,
  baseURL,
}) => {
  const platform = await addAuthenticator(page);
  const done = await onboard(page, { origin: baseURL! });
  const user = await PageUser.open(page, done.recoveryCode);
  const me = (await user.request('GET', '/v1/me')) as { orgs: { org_id: string; default_wg: string }[] };
  const wg = me.orgs.find((item) => item.org_id === done.org)!.default_wg;

  // without a grant there is no entry: the release flow is not offered
  // the one Pull Requests page with the workgroup, where the workgroup's former page `/o/:org/w/:wg/pulls` leads
  // (ADR-1516 section 9)
  const pulls = `/o/${done.org}/pulls?wg=${wg}`;
  // every reload locks the identity again and signs in with the platform passkey (before any separate key exists)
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
  // the sign-in passkey is the key: no step, and nothing was created
  await expect(keys).toHaveAttribute('data-step', 'done');
  await expect(keys).toHaveAttribute('data-count', '1');
  await expect(page.getByTestId('release.keys.ready')).toBeVisible();
  await expect(page.getByTestId('release.keys.create')).toHaveCount(0);
  expect(await platform.credentials()).toHaveLength(1);

  // the operator's details: closed by default, the key's kind, fingerprint and line
  const details = page.getByTestId('release.keys.details');
  await expect(details).toHaveAttribute('data-open', 'false');
  await page.getByTestId('release.keys.details.toggle').click();
  await expect(details).toHaveAttribute('data-open', 'true');
  const item = page.getByTestId('release.keys.list.item');
  await expect(item).toHaveCount(1);
  await expect(item).toHaveAttribute('data-kind', 'sign-in');
  await expect(item).toHaveAttribute('data-fingerprint', /^SHA256:[A-Za-z0-9+/]{43}$/);
  await expect(page.getByTestId('release.keys.line')).toContainText(
    'namespaces="dfx-deploy-prd" sk-ecdsa-sha2-nistp256@openssh.com ',
  );

  // the quiet option: a separate key on this device, created by the same authenticator after the sign-in passkey confirms
  await page.getByTestId('release.keys.further').click();
  await expect(keys).toHaveAttribute('data-step', 'further');
  await page.getByTestId('release.keys.create').click();
  await expect(keys).toHaveAttribute('data-count', '2');
  await expect(keys).toHaveAttribute('data-step', 'done');
  await expect(page.getByTestId('release.keys.notice')).toBeVisible();
  expect(await platform.credentials()).toHaveLength(2);

  // the separate key is no sign-in passkey of the account, and the hub names each key once with its kind
  const listed = (await user.request('GET', '/v1/me')) as { passkeys: { credential_id: string }[] };
  const approval = (await user.request('GET', '/v1/me/approval-passkeys')) as {
    approval_passkeys: { credential_id: string }[];
    sign_in_passkeys: { credential_id: string }[];
  };
  const signIn = listed.passkeys.map((row) => row.credential_id);
  expect(approval.sign_in_passkeys.map((key) => key.credential_id)).toEqual(signIn);
  expect(approval.approval_passkeys).toHaveLength(1);
  expect(signIn).not.toContain(approval.approval_passkeys[0]!.credential_id);
});
