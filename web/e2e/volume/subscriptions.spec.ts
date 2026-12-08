// Volume gate (ADR-086 §4): the page "My subscriptions" (KOR-68) and its sub-page "Who used how much" (ADR-103) for a
// member of a large org – its own data only, so the size of the org must not slow them down – and the list of the
// shared subscriptions, every one of them (ADR-788 section 2 l: 400 in the data set), windowed per group.
import { test } from './fixtures.ts';
import { measureHere, openView } from './views.ts';

export const COVERS = ['route:/subscriptions', 'route:/subscriptions/usage', 'list:subscriptions.shared'];

test('route:/subscriptions', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions',
    path: '/subscriptions',
    ready: (page) => page.getByTestId('subscriptions.page'),
    primary: (page) => page.getByTestId('subscriptions.add'),
  });
  // the shared subscriptions are inside the category "DFX Workspace": opened by its line, as a person does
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

test('route:/subscriptions/usage', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions/usage',
    path: '/subscriptions/usage',
    ready: (page) => page.getByTestId('subusage.section'),
    primary: (page) => page.getByTestId('subusage.period.week'),
  });
});
