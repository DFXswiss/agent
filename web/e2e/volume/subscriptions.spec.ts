// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the page "My subscriptions" (KOR-68) with its full list and
// the page "Who used how much" (ADR-103) for a member of a large org with many subscriptions – its own data only, so
// the size of the org must not slow them down. The landing pages are measured once their overview is shown: the
// figures and the first ten rows.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/subscriptions', 'route:/subscriptions/all', 'route:/subscriptions/usage'];

test('route:/subscriptions', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions',
    path: '/subscriptions',
    ready: (page) => page.getByTestId('subscriptions.list'),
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
});

test('route:/subscriptions/usage', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions/usage',
    path: '/subscriptions/usage',
    ready: (page) => page.getByTestId('subusage.overview'),
    primary: (page) => page.getByTestId('subusage.period.week'),
  });
});
