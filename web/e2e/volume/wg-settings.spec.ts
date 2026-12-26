// Volume gate (ADR-086 §4): the settings of the big workgroup (its scope holds over 100 000 events), with the record
// of its production log queries (ADR-775 section 3; the data set holds 500 of them, `log_queries` of
// scripts/hub_test_volume.py).
import { staysBelow } from './below.ts';
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/o/:org/w/:wg/settings', 'list:wg-settings.logs'];

test('route:/o/:org/w/:wg/settings', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/settings',
    path: orgPath(volume.data, `/w/${volume.data.wg}/settings`),
    ready: (page) => page.getByTestId('wg-settings.form'),
    primary: (page) => page.getByTestId('wg-settings.save'),
    also: ['list:wg-settings.logs'],
  });
});

// the deploy targets, the support and the merge grants stand below the record of the queries
test('route:/o/:org/w/:wg/settings keeps what stands below its list', async ({ volume }) => {
  await volume.open(orgPath(volume.data, `/w/${volume.data.wg}/settings`));
  await staysBelow(volume.page.getByTestId('wg-settings.logs.queries'), volume.page.getByTestId('release.targets'));
});
