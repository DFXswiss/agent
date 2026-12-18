// Volume gate (ADR-086 §4): the open pull request overview of the volume org and its setting (ADR-1516). The seed gives
// the volume org a setting of the most repositories it may hold (`pull_overview` of `scripts/hub_test_volume.py`), and
// the lane runs no GitHub reader, so most counts are a dash: the landing page is measured as a calm page without any
// exception (owner decision of 2026-12-18) - its summary and the first ten rows -, the sub-page with the whole table
// and the setting page with the long list, beside the org's membership, workgroups and devices at volume.
// The tests run in this order in the project's one worker.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/open-pulls',
  'route:/o/:org/open-pulls/all',
  'list:open-pulls.all',
  'route:/o/:org/settings/pull-overview',
];

test('route:/o/:org/open-pulls', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/open-pulls',
    path: orgPath(volume.data, '/open-pulls'),
    primary: (page) => page.getByTestId('open-pulls.title'),
    ready: (page) => page.getByTestId('open-pulls.empty').or(page.getByTestId('open-pulls.table')),
  });
});

test('route:/o/:org/open-pulls/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/open-pulls/all',
    path: orgPath(volume.data, '/open-pulls/all'),
    primary: (page) => page.getByTestId('open-pulls.all.back'),
    ready: (page) => page.getByTestId('open-pulls.empty').or(page.getByTestId('open-pulls.all.row').first()),
    also: ['list:open-pulls.all'],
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
