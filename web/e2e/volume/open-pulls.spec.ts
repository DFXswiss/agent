// Volume gate (ADR-086 §4): the open pull request overview of the volume org and its setting (ADR-1516). The volume
// org has no setting and the lane runs no GitHub reader, so the page is measured with its empty table and the setting
// page with its empty list, beside the org's membership, workgroups and devices at volume.
// The tests run in this order in the project's one worker.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/o/:org/open-pulls', 'route:/o/:org/settings/pull-overview'];

test('route:/o/:org/open-pulls', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/open-pulls',
    path: orgPath(volume.data, '/open-pulls'),
    primary: (page) => page.getByTestId('open-pulls'),
  });
});

test('route:/o/:org/settings/pull-overview', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/settings/pull-overview',
    path: orgPath(volume.data, '/settings/pull-overview'),
    primary: (page) => page.getByTestId('pull-overview.title'),
    ready: (page) => page.getByTestId('pull-overview.stored'),
  });
});
