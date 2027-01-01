// Volume gate (ADR-086 §4): the operations page of a platform admin over the devices of the volume data set, which the
// hub's own job collects (ADR-4753): the page with the ten worst items, and the list page of every item.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/platform/operations', 'route:/platform/operations/all', 'list:platform-operations'];

test('route:/platform/operations', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/platform/operations',
    path: '/platform/operations',
    ready: (page) => page.getByTestId('platform-operations.item').first(),
    primary: (page) => page.getByTestId('platform-operations.overview.show-all'),
  });
});

test('route:/platform/operations/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/platform/operations/all',
    path: '/platform/operations/all',
    ready: (page) => page.getByTestId('platform-operations.item').first(),
    primary: (page) => page.getByTestId('platform-operations.all.back'),
    also: ['list:platform-operations'],
  });
});
