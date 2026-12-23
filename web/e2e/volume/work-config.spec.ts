// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the organization's configuration of work management (WM-19a)
// with the data set's own issue types and resolutions (`issue_types` and `resolutions` of `scripts/hub_test_volume.py`:
// 100 each, the stored bound, 50 types and 20 resolutions live) - the two landing pages and their full lists.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/settings/issue-types',
  'route:/o/:org/settings/issue-types/all',
  'list:work.types',
  'route:/o/:org/settings/resolutions',
  'route:/o/:org/settings/resolutions/all',
  'list:work.resolutions',
];

test('route:/o/:org/settings/issue-types', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/settings/issue-types',
    path: orgPath(volume.data, '/settings/issue-types'),
    ready: (page) => page.getByTestId('workconfig.types.list.item').first(),
    primary: (page) => page.getByTestId('workconfig.types.overview.show-all'),
  });
});

test('route:/o/:org/settings/issue-types/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/settings/issue-types/all',
    path: orgPath(volume.data, '/settings/issue-types/all'),
    ready: (page) => page.getByTestId('workconfig.types.page.rows').getByTestId('workconfig.types.item').first(),
    primary: (page) => page.getByTestId('workconfig.types.page.back'),
    also: ['list:work.types'],
  });
});

test('route:/o/:org/settings/resolutions', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/settings/resolutions',
    path: orgPath(volume.data, '/settings/resolutions'),
    ready: (page) => page.getByTestId('workconfig.resolutions.list.item').first(),
    primary: (page) => page.getByTestId('workconfig.resolutions.overview.show-all'),
  });
});

test('route:/o/:org/settings/resolutions/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/settings/resolutions/all',
    path: orgPath(volume.data, '/settings/resolutions/all'),
    ready: (page) =>
      page.getByTestId('workconfig.resolutions.page.rows').getByTestId('workconfig.resolutions.item').first(),
    primary: (page) => page.getByTestId('workconfig.resolutions.page.back'),
    also: ['list:work.resolutions'],
  });
});
