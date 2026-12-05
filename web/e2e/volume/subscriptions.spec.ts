// Volume gate (ADR-086 §4): the page "My subscriptions" (KOR-68) and its sub-page "Who used how much" (ADR-103) for a
// member of a large org – its own data only, so the size of the org must not slow them down.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/subscriptions', 'route:/subscriptions/usage'];

test('route:/subscriptions', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions',
    path: '/subscriptions',
    ready: (page) => page.getByTestId('subscriptions.page'),
    primary: (page) => page.getByTestId('subscriptions.add'),
  });
});

test('route:/subscriptions/usage', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions/usage',
    path: '/subscriptions/usage',
    ready: (page) => page.getByTestId('subusage.section'),
    primary: (page) => page.getByTestId('subusage.period.week'),
  });
});
