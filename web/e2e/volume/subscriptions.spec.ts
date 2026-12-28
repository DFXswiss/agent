// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the page "My subscriptions" (KOR-68), the list "All
// subscriptions" and the page "Who used how much" (ADR-103) for a member of a large org with many subscriptions – its
// own data only, so the size of the org must not slow them down. The list holds the own ones and the shared ones, every
// one of them (ADR-788 section 2 l: 400 in the data set), in one window. The landing pages are measured once their
// overview is shown: on "My subscriptions" the figures and the open charts (it has no list), on "Who used how much" the
// figures and the first ten rows. "Who used how much" is measured with the names of the
// organization known, as its rows name people.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/subscriptions',
  'route:/subscriptions/all',
  'route:/subscriptions/orgs',
  'route:/subscriptions/paused',
  'route:/subscriptions/usage',
  'list:subscriptions.all',
  // seeded by no data set yet (gaps.ts UNSEEDABLE): the waiting subscriptions of an organization (ADR-1892)
  'list:subscriptions.org-waiting',
  'list:subscriptions.paused',
];

test('route:/subscriptions', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions',
    path: '/subscriptions',
    // the charts open at the top (ADR-796 section 8), measured once the course is drawn
    ready: (page) => page.getByTestId('subscriptions.history').getByTestId('monitoring.chart'),
    primary: (page) => page.getByTestId('subscriptions.all.link'),
  });
});

test('route:/subscriptions/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions/all',
    path: '/subscriptions/all',
    // the one list of the page: `?waiting=1` is the same list with fewer of them
    ready: (page) => page.getByTestId('subscriptions.account').first(),
    primary: (page) => page.getByTestId('subscriptions.all.sort'),
    also: ['list:subscriptions.all'],
  });
});

// the page of the organizations' waiting subscriptions; the data set holds none (`gaps.ts`, `subscriptions.org-waiting`)
test('route:/subscriptions/orgs', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions/orgs',
    path: '/subscriptions/orgs',
    ready: (page) => page.getByTestId('orgsubs.empty'),
    primary: (page) => page.getByTestId('orgsubs.back'),
  });
});

// no task of the data set is held by its urgency (`gaps.ts`, `subscriptions.paused`): the page says so
test('route:/subscriptions/paused', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions/paused',
    path: '/subscriptions/paused',
    ready: (page) =>
      page.getByTestId('subscriptions.paused.none').or(page.getByTestId('subscriptions.urgency.org').first()),
    primary: (page) => page.getByTestId('subscriptions.paused.back'),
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
