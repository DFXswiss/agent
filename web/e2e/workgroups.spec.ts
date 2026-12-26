// Workgroups (06-web.md section 7.2) against the real hub: an admin creates a workgroup with a member grant in one
// batch, renames and archives it; the default workgroup cannot be archived. The unique name of the organization
// (ADR-2813): set there, it stands in the address and in every link at once, and links with the ID and with a former
// name keep leading to the organization.
import { WG } from '../src/core/log/state';
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { joinWithCode } from './helpers/members.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';
import { PageUser } from './helpers/user.ts';
import { openPage } from './helpers/nav.ts';

test('an admin creates, renames and archives a workgroup @R-2.4 @R-8.2', async ({ page, baseURL, newContext }) => {
  const origin = baseURL!;
  await addAuthenticator(page);
  const ada = await onboard(page, { origin, name: 'Ada Admin' });
  const adaUser = await PageUser.open(page, ada.recoveryCode);
  // a second member to grant access to (joined through the API; the member screen's invitation is used)
  await openPage(page, 'members');
  await page.getByTestId('members.invite.open').click();
  await page.getByTestId('members.invite.name').fill('Invited person');
  await page.getByTestId('members.invite.submit').click();
  const code = (await page.getByTestId('members.invite.code').textContent())!;
  await page.getByTestId('members.invite.done').click();
  const other = await (await newContext()).newPage();
  await addAuthenticator(other);
  const bob = await onboard(other, { origin, name: 'Bob Member' });
  const bobUser = await PageUser.open(other, bob.recoveryCode);
  await joinWithCode(bobUser, origin, code, 'Bob Member');
  await expect(page.getByTestId('members.item')).toHaveCount(2);

  await openPage(page, 'workgroups');
  await expect(page.getByTestId('workgroups.item')).toHaveCount(1);
  const standard = page.getByTestId('workgroups.item').first();
  await expect(standard.getByTestId('workgroups.item.archive')).toHaveCount(0);
  await expect(standard.getByTestId('workgroups.item.access')).toHaveText('Write');

  await page.getByTestId('workgroups.create.open').click();
  await expect(page.getByTestId('workgroups.create.confirm')).toBeDisabled();
  await page.getByTestId('workgroups.create.name').fill('Research');
  await page.getByTestId(`workgroups.create.member.${bobUser.userId}`).selectOption('read');
  await page.getByTestId('workgroups.create.confirm').click();
  await expect(page.getByTestId('workgroups.create')).toHaveCount(0);
  const research = page.getByTestId('workgroups.item').filter({ hasText: 'Research' });
  await expect(research.getByTestId('workgroups.item.access')).toHaveText('Write');
  const wg = (await research.getAttribute('data-wg'))!;
  let log = await adaUser.log(ada.org);
  expect(log.state.wgAccess(bobUser.userId, wg)).toBe('read');
  expect(log.state.epoch(WG, wg)).toBe(1);
  // Bob received WK_1 in the same batch
  const wraps = (await bobUser.request('GET', `/v1/wraps?scope=wg&scope_id=${wg}`)) as { wraps: unknown[] };
  expect(wraps.wraps).toHaveLength(1);

  await research.getByTestId('workgroups.item.menu.more').click();
  await research.getByTestId('workgroups.item.rename').click();
  await expect(page.getByTestId('workgroups.rename.name')).toHaveValue('Research');
  await page.getByTestId('workgroups.rename.name').fill('Research & Development');
  await page.getByTestId('workgroups.rename.confirm').click();
  const renamed = page.getByTestId('workgroups.item').filter({ hasText: 'Research & Development' });
  await expect(renamed).toHaveCount(1);

  await renamed.getByTestId('workgroups.item.menu.more').click();
  await renamed.getByTestId('workgroups.item.archive').click();
  await page.getByTestId('workgroups.archive.confirm').click();
  await expect(renamed.getByTestId('workgroups.item.archived')).toBeVisible();
  await expect(renamed.getByTestId('workgroups.item.rename')).toHaveCount(0);
  log = await adaUser.log(ada.org);
  expect(log.state.writable(wg)).toBe(false);
  // the workgroup link leads to its task list
  await renamed.getByTestId('workgroups.item.name').click();
  await expect(page).toHaveURL(new RegExp(`/o/${ada.org}/w/${wg}$`));
});

test('an admin gives the organization a unique name, and its addresses carry it', async ({ page, baseURL }) => {
  await addAuthenticator(page);
  const { org } = await onboard(page, { origin: baseURL!, name: 'Ada Admin', code: false });
  // names are never given twice, also not between the runs against one hub
  const first = `e2e-${org.slice(-12)}`;
  const second = `${first}-b`;
  await openPage(page, 'workgroups');
  await expect(page).toHaveURL(new RegExp(`/o/${org}/workgroups$`));
  const set = async (name: string) => {
    await page.getByTestId('workgroups.unique-name.open').click();
    await page.getByTestId('workgroups.unique-name.name').fill(name);
    await page.getByTestId('workgroups.unique-name.confirm').click();
  };
  await set('not_a_name');
  await expect(page.getByTestId('workgroups.unique-name.error')).toHaveAttribute('data-code', 'params_invalid');
  await page.getByTestId('workgroups.unique-name.cancel').click();

  const entries = await page.evaluate(() => history.length);
  await set(first.toUpperCase());
  await expect(page.getByTestId('workgroups.unique-name')).toHaveCount(0);
  await expect(page).toHaveURL(new RegExp(`/o/${first}/workgroups$`));
  expect(await page.evaluate(() => history.length)).toBe(entries);
  await expect(page.getByTestId('workgroups.item.name').first()).toHaveAttribute('href', new RegExp(`^/o/${first}/w/`));
  await set(second);
  await expect(page).toHaveURL(new RegExp(`/o/${second}/workgroups$`));
  // an old link with the ID, a link with the former name
  for (const segment of [org, first]) {
    await navigateInApp(page, `/o/${segment}/members?a=1`);
    await expect(page.getByTestId('members.item')).toHaveCount(1);
    await expect(page).toHaveURL(new RegExp(`/o/${second}/members\\?a=1$`));
  }

  // removed: the ID stands in the address again, and the names keep leading here
  await openPage(page, 'workgroups');
  await page.getByTestId('workgroups.unique-name.open').click();
  await expect(page.getByTestId('workgroups.unique-name.former')).toContainText(first);
  await page.getByTestId('workgroups.unique-name.remove').click();
  await page.getByTestId('workgroups.unique-name-remove.confirm').click();
  await expect(page).toHaveURL(new RegExp(`/o/${org}/workgroups$`));
  await navigateInApp(page, `/o/${second}/members`);
  await expect(page.getByTestId('members.item')).toHaveCount(1);
  await expect(page).toHaveURL(new RegExp(`/o/${org}/members$`));
});
