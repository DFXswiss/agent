// GitHub identities (ADR-078, KM-35) against the real hub with the device double: the user's primary account through
// the device flow, a further own account stored by the user's browser under the user's CK, the list in the settings
// with the primary badge, "make primary" and the disconnect of a further account; the organization's GitHub screen
// shows the admin how to register a GitHub App as company account (ADR-681) and offers no connection of a token.
import { uuid7 } from '../../src/core/encoding/ids';
import { formatTime } from '../../src/core/encoding/time';
import { bodyJson } from '../../src/core/encoding/json';
import { newHeader, sealCredential } from '../../src/core/crypto/credential';
import { unwrapKey } from '../../src/core/crypto/wrap';
import { expect, test } from '../fixtures/test.ts';
import { answerRequest } from '../helpers/operations.ts';
import { freshUser } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';
import { navigateInApp } from '../helpers/whiteboard.ts';

const BODY = { token: 'gho_not_a_real_token', login: 'octo-two', user_id: 4242, scopes: ['repo'] };

/** A further own account sealed under the user's current CK and stored by the user (`PUT /v1/github-identities`). */
async function storeOwn(api: PageUser): Promise<string> {
  const listed = (await api.request('GET', `/v1/wraps?scope=cred&scope_id=${api.userId}`)) as {
    wraps: { epoch: number; recipient_id: string; wrapped_by: string; wrap: string }[];
  };
  const wrap = listed.wraps
    .filter((item) => item.recipient_id === api.userId && item.wrapped_by === api.userId)
    .sort((a, b) => b.epoch - a.epoch)[0]!;
  const slot = { scope: 'cred', scope_id: api.userId, epoch: wrap.epoch, recipient: api.userId };
  const key = await unwrapKey(api.identity.kem, slot, wrap.wrap);
  const id = uuid7();
  const header = newHeader({
    id,
    owner: api.userId,
    kind: 'github',
    version: 1,
    epoch: wrap.epoch,
    author: api.userId,
    ts: formatTime(Date.now()),
  });
  const body = bodyJson({ ...BODY, created_at: formatTime(Date.now()) });
  const record = await sealCredential(key, header, body, api.identity.sig.privateKey);
  await api.request('PUT', `/v1/github-identities/${id}`, { owner_id: api.userId, record, expected_version: 0 });
  return id;
}

test('lists own accounts, makes a further one primary and disconnects it', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!);
  const api = await PageUser.open(page, user.recoveryCode);
  await navigateInApp(page, '/settings/connections');
  await page.getByTestId('github.connect').click();
  await expect(page.getByTestId('github.devices.select')).toHaveValue(user.device);
  await page.getByTestId('github.start').click();
  await expect(page.getByTestId('github.waiting')).toBeVisible();
  await answerRequest(user.device, [
    { body: { step: 'done', login: 'octo-cat' }, final: true, store: { login: 'octo-cat' } },
  ]);
  await expect(page.getByTestId('github.connected')).toHaveText('Connected as octo-cat');
  await expect(page.getByTestId('github.accounts.item')).toHaveCount(1);
  await expect(page.getByTestId('github.accounts.primary')).toBeVisible();
  const second = await storeOwn(api);
  await page.reload();
  await page.getByTestId('login.submit').click();
  const item = page.locator(`[data-testid="github.accounts.item"][data-identity="${second}"]`);
  await expect(item.getByTestId('github.accounts.login')).toHaveText('octo-two');
  await expect(item).toHaveAttribute('data-status', 'verified');
  // the hub holds the further account only encrypted
  const stored = await api.request('GET', `/v1/github-identities/${second}`);
  expect(JSON.stringify(stored)).not.toContain('octo-two');
  await item.getByTestId('github.accounts.make-primary').click();
  await expect(item.getByTestId('github.accounts.primary')).toBeVisible();
  await expect(page.getByTestId('github.connected')).toHaveText('Connected as octo-two');
  const first = page.locator('[data-testid="github.accounts.item"]').filter({ hasText: 'octo-cat' });
  await first.getByTestId('github.accounts.remove').click();
  await page.getByTestId('github.accounts.remove.confirm').click();
  await expect(page.getByTestId('github.accounts.item')).toHaveCount(1);
});

test('shows the registration of a GitHub App as company account, no connection of a token', async ({
  page,
  baseURL,
}) => {
  // ADR-681: a company account is a GitHub App the agent tool registers; the browser connects none. Company accounts
  // belong to a team organization: the new user's own organization is private, where every action uses the own account
  // of the person (#379), so the admin founds a team organization first
  const user = await freshUser(page, baseURL!);
  await navigateInApp(page, `/o/${user.org}/github`);
  await expect(page.getByTestId('company-github.private')).toBeVisible();
  await page.getByTestId('org-switcher.current').click();
  await page.getByTestId('org-switcher.create.open').click();
  await page.getByTestId('org-switcher.create.name').fill('Acme AG');
  await page.getByTestId('org-switcher.create.confirm').click();
  await expect(page.getByTestId('org-switcher.current')).toHaveText('Acme AG');
  const team = /\/o\/([0-9a-f-]{36})/.exec(page.url())![1]!;
  await navigateInApp(page, `/o/${team}/github`);
  await expect(page.getByTestId('company-github.empty')).toBeVisible();
  await page.getByTestId('company-github.register.open').click();
  await expect(page.getByTestId('company-github.register.command')).toHaveText(
    `agent-platform github connect --org ${team} --app-id <app_id> --private-key <file>`,
  );
  await expect(page.getByTestId('company-github.register.guide')).toHaveAttribute(
    'href',
    'https://github.com/DFXswiss/agent/blob/develop/docs/github-app-company-identity.md',
  );
  await expect(page.getByTestId('company-github.add')).toHaveCount(0);
});
