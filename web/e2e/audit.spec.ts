// The audit screen (06-web.md section 9.2, 03-api.md section 4.11) against the real hub: the admin of a private org
// sees the org's rows newest first with times as local HH:MM:SS and the actor's display name, filters by action group,
// actor and time (the hub applies the time window `from`/`to`, rule E-58) and verifies the audit chain.
// Paging is covered by the task tab (e2e/devices/audit.spec.ts), where the device double writes many rows.
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { onboard } from './helpers/onboard.ts';
import { PageUser } from './helpers/user.ts';
import { openPage } from './helpers/nav.ts';
import { pick } from './helpers/picker.ts';

test('lists, filters, pages and verifies the audit rows of the org @R-7.6', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  const ada = await onboard(page, { origin: baseURL!, name: 'Ada Lovelace' });
  const api = await PageUser.open(page, ada.recoveryCode);

  await openPage(page, 'audit');
  await expect(page).toHaveURL(new RegExp(`/o/${ada.org}/audit$`));
  const rows = page.getByTestId('audit.row');
  await expect(page.locator('[data-testid="audit.row"][data-action="log.genesis"]')).toBeVisible();
  const seqs = await rows.evaluateAll((items) => items.map((item) => Number(item.getAttribute('data-seq'))));
  expect(seqs).toEqual([...seqs].sort((a, b) => b - a));
  // a log's time: the kit's absolute local HH:MM:SS, never milliseconds
  await expect(rows.first().getByTestId('audit.row.time')).toHaveAttribute('data-variant', 'log');
  await expect(rows.first().getByTestId('audit.row.time')).toHaveText(/\d{2}:\d{2}:\d{2}$/);
  await expect(page.getByTestId('audit.more')).toHaveCount(0);

  // the action group "log": only membership-log rows, with the founder's name
  await pick(page, 'audit.filter.action', 'log');
  await expect(page).toHaveURL(/\?action=log$/);
  const genesis = page.locator('[data-testid="audit.row"][data-action="log.genesis"]');
  const actions = () => rows.evaluateAll((items) => items.map((item) => item.getAttribute('data-action')));
  await expect.poll(async () => (await actions()).every((action) => action!.startsWith('log.'))).toBe(true);
  await expect(genesis.getByTestId('audit.row.actor')).toHaveText('Ada Lovelace');
  // the result as the ring with its word of the DFX Work design (#1608: `result.ok` reads "Passed")
  await expect(genesis.getByTestId('audit.row.result')).toHaveText('Passed');
  await expect(page.getByTestId('audit.more')).toHaveCount(0);

  // a malformed ID of the further filters blocks the filter
  await page.getByTestId('audit.filter.more').locator('summary').click();
  await page.getByTestId('audit.filter.session').fill('nope');
  await expect(page.getByTestId('audit.filter.invalid')).toBeVisible();
  await page.getByTestId('audit.filter.session').fill('');

  // the actor filter and a time window in the future (the hub finds nothing)
  await page.getByTestId('audit.filter.reset').click();
  await expect(page).toHaveURL(new RegExp(`/o/${ada.org}/audit$`));
  await expect(page.getByTestId('audit.filter.action')).toHaveAttribute('data-value', '');
  await pick(page, 'audit.filter.actor', 'Ada Lovelace');
  await expect(page).toHaveURL(new RegExp(`actor=${api.userId}`));
  await expect(rows.first().getByTestId('audit.row.actor')).toHaveText('Ada Lovelace');
  const later = new Date(Date.now() + 3600_000);
  const local = (d: Date) =>
    `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}T${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}:00`;
  if ((await page.getByTestId('audit.filter.more').getAttribute('open')) === null)
    await page.getByTestId('audit.filter.more').locator('summary').click();
  await page.getByTestId('audit.filter.from').fill(local(later));
  await expect(page.getByTestId('audit.empty')).toBeVisible();
  await expect(page).toHaveURL(/from=/);
  await page.getByTestId('audit.filter.from').fill('');
  await page.getByTestId('audit.filter.to').fill(local(later));
  await expect(rows.first()).toBeVisible();

  // the chain verification (admin)
  await page.getByTestId('audit.verify.run').click();
  const result = page.getByTestId('audit.verify.result');
  await expect(result).toHaveAttribute('data-ok', 'true');
  // the hub answers what its job audit.verify verified and stored (ADR-1191): intact once every row is verified,
  // before that "no broken row found so far" with the rows not verified yet
  await expect(result).toHaveAttribute('data-state', /^(intact|pending)$/);
  await expect(page.getByTestId('audit.verify.verdict')).toHaveText(
    /^(The audit chain is intact\.|No broken row found so far; the hub has not verified every row yet\.)$/,
  );
  await expect(page.getByTestId('audit.verify.verified')).toBeVisible();
  await expect(page.getByTestId('audit.verify.unverified')).toBeVisible();
  await expect(page.getByTestId('audit.verify.swept')).toBeVisible();
  await expect(page.getByTestId('audit.verify.head')).toContainText(/Head: row \d+, hash [0-9a-f]{16}…/);
  await expect(page.getByTestId('audit.verify.checkpoint')).toBeVisible();
});
