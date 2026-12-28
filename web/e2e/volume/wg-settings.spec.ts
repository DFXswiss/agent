// Volume gate (ADR-086 §4): the settings of the big workgroup (its scope holds over 100 000 events), and the list pages
// of its production log queries (ADR-775 section 3; the data set holds 500 of them, `log_queries` of
// scripts/hub_test_volume.py) and of its rights profiles.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/w/:wg/settings',
  'route:/o/:org/w/:wg/settings/logs',
  'route:/o/:org/w/:wg/settings/profiles',
  'list:wg-settings.logs',
  'list:wg-settings.profiles',
];

test('route:/o/:org/w/:wg/settings', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/settings',
    path: orgPath(volume.data, `/w/${volume.data.wg}/settings`),
    ready: (page) => page.getByTestId('wg-settings.form'),
    primary: (page) => page.getByTestId('wg-settings.save'),
  });
});

test('route:/o/:org/w/:wg/settings/logs', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/settings/logs',
    path: orgPath(volume.data, `/w/${volume.data.wg}/settings/logs`),
    ready: (page) => page.getByTestId('wg-settings.logs.query').first(),
    primary: (page) => page.getByTestId('wg-settings.logs.all.back'),
    also: ['list:wg-settings.logs'],
  });
});

test('route:/o/:org/w/:wg/settings/profiles', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/settings/profiles',
    path: orgPath(volume.data, `/w/${volume.data.wg}/settings/profiles`),
    ready: (page) => page.getByTestId('wg-settings.profile').first(),
    primary: (page) => page.getByTestId('wg-settings.profiles.all.back'),
    also: ['list:wg-settings.profiles'],
  });
});
