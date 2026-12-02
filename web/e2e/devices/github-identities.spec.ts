// GitHub identities (ADR-078, KM-35) against the real hub with the device double: the user's primary account through
// the device flow, a further own account stored by the user's browser under the user's CK, the list in the settings
// with the primary badge, "make primary" and the disconnect of a further account; a company account connected by the
// admin – the device answers the credential body, the browser seals it under a fresh epoch of the organization's
// credential key for its devices only and the hub holds nothing readable – listed by metadata on the organization's
// GitHub screen and removed again.
import { uuid7 } from '../../src/core/encoding/ids';
import { formatTime } from '../../src/core/encoding/time';
import { bodyJson } from '../../src/core/encoding/json';
import { newHeader, sealCredential } from '../../src/core/crypto/credential';
import { unwrapKey } from '../../src/core/crypto/wrap';
import { expect, test } from '../fixtures/test.ts';
import { answerRequest } from '../helpers/operations.ts';
import { appendPlatform } from '../helpers/platform.ts';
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
  await navigateInApp(page, '/settings');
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

test('connects a company account for the devices of the organization only', async ({ page, baseURL }) => {
  const user = await freshUser(page, baseURL!);
  const api = await PageUser.open(page, user.recoveryCode);
  // the same certified platform device is available for the person's own connection
  await navigateInApp(page, '/settings');
  await page.getByTestId('github.connect').click();
  await expect(page.getByTestId('github.devices.select')).toHaveValue(user.device);
  await page.getByTestId('github.flow.close').click();
  await navigateInApp(page, `/o/${user.org}/github`);
  await expect(page.getByTestId('company-github.private')).toContainText('Company accounts cannot be used here');
  await expect(page.getByTestId('company-github.add')).toHaveCount(0);
  await page.getByTestId('org-switcher.current').click();
  await page.getByTestId('org-switcher.create.open').click();
  await page.getByTestId('org-switcher.create.name').fill('Acme AG');
  await page.getByTestId('org-switcher.create.confirm').click();
  await expect(page.getByTestId('org-switcher.current')).toHaveText('Acme AG');
  const org = /\/o\/([0-9a-f-]{36})$/.exec(page.url())![1]!;
  const me = (await api.request('GET', '/v1/me')) as {
    orgs: { org_id: string; default_wg: string; private: boolean }[];
  };
  const companyOrg = me.orgs.find((item) => item.org_id === org)!;
  expect(companyOrg.private).toBe(false);
  const wg = companyOrg.default_wg;
  await page.getByTestId('shell.nav.devices').click();
  await expect(page.getByTestId('devices.platform.denied')).toBeVisible();
  await appendPlatform(baseURL!, [{ type: 'org_platform_access', org, granted: true }]);
  await page.reload();
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('devices.assign.open')).toBeVisible();
  await page.getByTestId('devices.assign.open').click();
  await page.getByTestId('devices.assign.wg').selectOption(wg);
  const candidate = page.locator(`[data-testid="devices.assign.candidate"][data-device="${user.device}"]`);
  await expect(candidate).toHaveAttribute('data-verified', 'true');
  await expect(page.getByTestId('devices.assign.confirm')).toBeDisabled();
  await candidate.getByRole('radio').check();
  await page.getByTestId('devices.assign.confirm').click();
  await expect(page.getByTestId('devices.assign')).toHaveCount(0);
  const log = await api.log(org);
  expect(log.state.assigned(user.device, wg)).toBe(true);
  expect(log.state.member(user.device)!.platformSeq).not.toBeNull();
  const missing = await api.request('GET', `/v1/orgs/${org}/catch-up`);
  expect(JSON.stringify(missing)).not.toContain(user.device);
  const sameNamedWg = await api.createWorkgroup(org, 'Acme AG');
  await navigateInApp(page, `/o/${org}/github`);
  await expect(page.getByTestId('company-github.empty')).toBeVisible();
  await page.getByTestId('company-github.add').click();
  await page.getByTestId('company-github.add-panel.device-flow').click();
  await expect(page.getByTestId('github.devices.select')).toHaveValue(user.device);
  await page.getByTestId('github.start').click();
  await expect(page.getByTestId('github.waiting')).toBeVisible();
  const opened = await answerRequest(user.device, [
    {
      body: {
        step: 'done',
        login: 'acme-bot',
        scopes: ['repo'],
        source: 'device_flow',
        body: { ...BODY, login: 'acme-bot', created_at: formatTime(Date.now()) },
      },
      final: true,
    },
  ]);
  expect(opened).toMatchObject({ kind: 'github.connect', body: { org_id: org } });
  const item = page.getByTestId('company-github.item');
  await expect(item.getByTestId('company-github.label')).toContainText('acme-bot');
  const listed = (await api.request('GET', '/v1/me/github-identities')) as {
    identities: { id: string; owner_id: string; owner_kind: string; epoch: number }[];
  };
  const company = listed.identities.find((identity) => identity.owner_kind === 'org' && identity.owner_id === org)!;
  expect(company).toMatchObject({ owner_id: org, owner_kind: 'org', epoch: 1 });
  expect(JSON.stringify(listed)).not.toContain('acme-bot');
  await expect(item.getByTestId('company-github.workgroups')).toContainText('Not enabled');
  await item.getByTestId('company-github.workgroups.edit').click();
  const workgroupForm = item.getByTestId('company-github.workgroups.form');
  const workgroupOptions = item.getByTestId('company-github.workgroups.option');
  await expect(workgroupOptions).toHaveCount(2);
  await expect(workgroupForm.getByText('Acme AG', { exact: true })).toHaveCount(2);
  await expect(workgroupOptions.first()).toHaveAttribute('data-wg', [sameNamedWg, wg].sort()[0]!);
  await item.locator(`[data-testid="company-github.workgroups.option"][data-wg="${wg}"]`).check();
  await item.getByTestId('company-github.workgroups.save').click();
  await expect(item.getByTestId('company-github.workgroups.form')).toHaveCount(0);
  await expect(item.getByTestId('company-github.workgroups')).not.toContainText('Not enabled');
  // the workgroup's default: a company account enabled for this workgroup (ADR-113 section 3)
  await navigateInApp(page, `/o/${org}/w/${wg}/settings`);
  const select = page.getByTestId('wg-settings.github.select');
  await select.selectOption(company.id);
  await expect(select).toHaveValue(company.id);
  await select.selectOption('');
  await expect(select).toHaveValue('');
  await navigateInApp(page, `/o/${org}/github`);
  await item.getByTestId('company-github.remove').click();
  await page.getByTestId('company-github.remove.confirm').click();
  await expect(page.getByTestId('company-github.empty')).toBeVisible();
});
