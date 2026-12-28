// Volume gate (ADR-086 §4) and calm-page guard (ADR-796) of "Manage subscriptions" (KOR-69): the full list with the
// user's subscriptions of the large data set – every subscription as a row with its actions, searched and filtered –
// and the page of an active admin who manages an organization's subscriptions below the own ones (ADR-1892, ADR-1882 as
// amended on 2026-12-25): the landing page with both sections, and the organization's full list.
import { addOrgSubscriptions } from '../helpers/orgsubs.ts';
import { PageUser } from '../helpers/user.ts';
import { director } from './data.ts';
import { expect, test } from './fixtures.ts';
import { measureHere, openView } from './views.ts';

export const COVERS = [
  'route:/subscriptions/manage/all',
  'list:subscriptions.manage',
  'route:/subscriptions/manage (organization)',
  'list:subscriptions.manage.org',
];

/** As many as the longest list of a calm page shows (ADR-796 C3). */
const ORG_SUBSCRIPTIONS = 10;

test('route:/subscriptions/manage/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions/manage/all',
    path: '/subscriptions/manage/all',
    ready: (page) => page.locator('[data-testid="submanage.all.rows"] [data-testid^="subcard."]').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:subscriptions.manage'],
  });
});

test('route:/subscriptions/manage (organization)', async ({ volume }, info) => {
  await volume.open('/subscriptions/manage');
  await volume.page.getByTestId('submanage.add').waitFor({ timeout: 120_000 });
  // the volume user's private organization: its founder's browser holds every key. The records go again at the end, so
  // the other views keep the data set as it is seeded
  const user = await PageUser.open(volume.page, volume.recoveryCode);
  const me = (await user.request('GET', '/v1/me')) as { orgs: { org_id: string; private: boolean }[] };
  const org = me.orgs.find((item) => item.private)!.org_id;
  const added = await addOrgSubscriptions(user, org, ORG_SUBSCRIPTIONS);
  try {
    // the hub lists a subscription only with the outcome of its first measurement (ADR-1892 section 6d)
    await director('POST', '/volume/measured', { owner_id: org });
    await volume.open('/subscriptions/manage');
    const page = volume.page;
    const own = page.locator('[data-testid="submanage.list"] [data-testid^="subcard."]').first();
    await own.waitFor({ timeout: 120_000 });
    // admin of the volume org as well: one is chosen first, then the choice is closed again (nothing expanded)
    const choice = page.getByTestId('orgmanage.choose.toggle');
    await choice.click();
    const since = Date.now();
    await page.getByTestId(`orgmanage.pick.${org}`).check();
    await choice.click();
    await expect(page.getByTestId('orgmanage.pick')).toHaveCount(0);
    await measureHere(volume, info, since, {
      id: 'route:/subscriptions/manage (organization)',
      ready: (shown) => shown.getByTestId('orgmanage.overview.show-all'),
      primary: (shown) => shown.getByTestId('orgmanage.add'),
    });
    const all = volume.page.getByTestId('orgmanage.overview.show-all');
    const opened = Date.now();
    await all.click();
    await measureHere(volume, info, opened, {
      id: 'list:subscriptions.manage.org',
      ready: (shown) => shown.locator('[data-testid="orgmanage.all.rows"] [data-testid^="subcard."]').first(),
      primary: (shown) => shown.getByTestId('calm.filter.search'),
    });
    await expect(volume.page.getByTestId('orgmanage.all.rows')).toHaveAttribute('data-total', String(added.length));
  } finally {
    for (const id of added) await user.request('DELETE', `/v1/subscriptions/${id}`);
  }
});
