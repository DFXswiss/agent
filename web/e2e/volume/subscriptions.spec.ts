// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the page "My subscriptions" (KOR-68) with its full list and
// the page "Who used how much" (ADR-103) for a member of a large org with many subscriptions – its own data only, so
// the size of the org must not slow them down – and, on the full list, the list of the shared subscriptions, every one
// of them (ADR-788 section 2 l: 400 in the data set), windowed per group. The landing pages are measured once their
// overview is shown: on "My subscriptions" the figures and the open charts with the list closed, on "Who used how
// much" the figures and the first ten rows. "Who used how much" is measured with the names of the
// organization known, as its rows name people.
import { orgPath, test } from './fixtures.ts';
import { measureHere, openView } from './views.ts';

export const COVERS = [
  'route:/subscriptions',
  'route:/subscriptions/all',
  'route:/subscriptions/usage',
  'list:subscriptions.shared',
  'list:subscriptions.waiting',
  // seeded by no data set yet (gaps.ts UNSEEDABLE): the waiting subscriptions of an organization (ADR-1892)
  'list:subscriptions.org-waiting',
  // seeded by no data set (gaps.ts UNSEEDABLE): the addresses the own writes of the page could not store (ADR-1892)
  'list:subscriptions.address-outcomes',
];

test('route:/subscriptions', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions',
    path: '/subscriptions',
    // the charts open at the top (owner, 2026-12-11), measured once the course is drawn; the list is closed
    ready: (page) => page.getByTestId('subscriptions.history').getByTestId('monitoring.chart'),
    primary: (page) => page.getByTestId('subscriptions.add'),
  });
});

test('route:/subscriptions/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions/all',
    path: '/subscriptions/all',
    ready: (page) => page.getByTestId('subscriptions.sections'),
    primary: (page) => page.getByTestId('subscriptions.all.sort'),
  });
  // the shared subscriptions are inside the category "DFX Workspace" of the full list: opened by its line, as a
  // person does (the calm landing page shows the ten least free ones only, ADR-796)
  const page = volume.page;
  const workspace = page.locator('[data-testid="subscriptions.section"][data-category="workspace"]');
  const since = Date.now();
  await workspace.locator('[aria-expanded]').first().click();
  await measureHere(volume, info, since, {
    id: 'list:subscriptions.shared',
    ready: (shown) => shown.getByTestId('subscriptions.shared.list').first(),
    primary: (shown) => shown.getByTestId('subscriptions.account.toggle').first(),
  });
});

// the full list of exactly the subscriptions waiting for their owner (`?waiting=1`, ADR-796 C3): the address "Show all
// {n}" of the waiting list of the landing page opens, measured once it states their number
test('list:subscriptions.waiting', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'list:subscriptions.waiting',
    path: '/subscriptions/all?waiting=1',
    ready: (page) => page.getByTestId('subscriptions.waiting.count'),
    primary: (page) => page.getByTestId('subscriptions.all.back'),
  });
});

test('route:/subscriptions/usage', async ({ volume }, info) => {
  // measured as a member in daily use sees it: the volume org is the active one, so the rows name its people (the long
  // display names of the data set). Opened first in a fresh browser the page would say "Name not known yet" for each
  // of them and be shorter, and the result would depend on which view was measured before
  await volume.open(orgPath(volume.data, '/workgroups'));
  await volume.page.getByTestId('workgroups.item').first().waitFor({ timeout: 60_000 });
  await openView(volume, info, {
    id: 'route:/subscriptions/usage',
    path: '/subscriptions/usage',
    ready: (page) => page.getByTestId('subusage.overview'),
    primary: (page) => page.getByTestId('subusage.period.week'),
  });
});
