// Volume gate (ADR-086 §4): the settings of the big workgroup (its scope holds over 100 000 events), and the list pages
// of its production log queries (ADR-775 section 3; the data set holds 500 of them, `log_queries` of
// scripts/hub_test_volume.py), of its rights profiles, of its merge grants, of the merge managers of the organization
// (`merges` there, each more than one page of the hub), of its deploy targets (`deploy_retired`, more than one page as
// well) and of the people to ask of one of them.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/w/:wg/settings',
  'route:/o/:org/w/:wg/settings/logs',
  'route:/o/:org/w/:wg/settings/profiles',
  'list:wg-settings.logs',
  'list:wg-settings.profiles',
  'route:/o/:org/w/:wg/settings/merge-grants',
  'list:merge.grants',
  'route:/o/:org/w/:wg/settings/merge-managers',
  'list:merge.managers',
  'route:/o/:org/w/:wg/settings/deploy-targets',
  'list:deploy.targets',
  'route:/o/:org/w/:wg/settings/deploy-targets/:target/people',
  'list:deploy.people',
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

test('route:/o/:org/w/:wg/settings/merge-grants', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/settings/merge-grants',
    path: orgPath(volume.data, `/w/${volume.data.wg}/settings/merge-grants`),
    ready: (page) => page.getByTestId('merge.grants.row').first(),
    primary: (page) => page.getByTestId('merge.grants.all.back'),
    also: ['list:merge.grants'],
  });
});

test('route:/o/:org/w/:wg/settings/merge-managers', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/settings/merge-managers',
    path: orgPath(volume.data, `/w/${volume.data.wg}/settings/merge-managers`),
    ready: (page) => page.getByTestId('merge.managers.row').first(),
    primary: (page) => page.getByTestId('merge.managers.all.back'),
    also: ['list:merge.managers'],
  });
});

test('route:/o/:org/w/:wg/settings/deploy-targets', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/settings/deploy-targets',
    path: orgPath(volume.data, `/w/${volume.data.wg}/settings/deploy-targets`),
    ready: (page) => page.getByTestId('release.targets.item').first(),
    primary: (page) => page.getByTestId('release.targets.all.back'),
    also: ['list:deploy.targets'],
  });
});

test('route:/o/:org/w/:wg/settings/deploy-targets/:target/people', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/settings/deploy-targets/:target/people',
    path: orgPath(volume.data, `/w/${volume.data.wg}/settings/deploy-targets/${volume.data.deploy_target}/people`),
    ready: (page) => page.getByTestId('release.targets.person').first(),
    primary: (page) => page.getByTestId('release.targets.people.back'),
    also: ['list:deploy.people'],
  });
});
