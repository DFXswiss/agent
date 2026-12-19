// Volume gate (ADR-086 §4): the open pull request overview of the volume org and its setting (ADR-1516), since the
// owner's decision of 2026-12-19 the landing page of the one entry "Pull Requests". The seed gives the volume org a
// setting of the most repositories it may hold (`pull_overview` of `scripts/hub_test_volume.py`), and the lane runs no
// GitHub reader, so most counts are a dash: the landing page is measured as a calm page without any exception (owner
// decision of 2026-12-18) - its summary and the first ten rows -, the sub-page with the whole table, the page of the
// first repository (no current read: no row), the former addresses that lead there and the setting page with the long
// list, beside the org's membership, workgroups and devices at volume.
// The tests run in this order in the project's one worker.
import { orgPath, test } from './fixtures.ts';
import { openView, type ViewSpec } from './views.ts';

export const COVERS = [
  'route:/o/:org/pulls',
  'route:/o/:org/pulls/repos',
  'list:open-pulls.all',
  'route:/o/:org/pulls/repos/:owner/:name',
  'list:open-pulls.repo',
  'route:/o/:org/open-pulls',
  'route:/o/:org/open-pulls/all',
  'route:/o/:org/settings/pull-overview',
];

const landing: Pick<ViewSpec, 'primary' | 'ready'> = {
  primary: (page) => page.getByTestId('open-pulls.title'),
  ready: (page) => page.getByTestId('open-pulls.empty').or(page.getByTestId('open-pulls.table')),
};

const all: Pick<ViewSpec, 'primary' | 'ready'> = {
  primary: (page) => page.getByTestId('open-pulls.all.back'),
  ready: (page) => page.getByTestId('open-pulls.empty').or(page.getByTestId('open-pulls.all.row').first()),
};

test('route:/o/:org/pulls', async ({ volume }, info) => {
  await openView(volume, info, { id: 'route:/o/:org/pulls', path: orgPath(volume.data, '/pulls'), ...landing });
});

test('route:/o/:org/pulls/repos', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/pulls/repos',
    path: orgPath(volume.data, '/pulls/repos'),
    ...all,
    also: ['list:open-pulls.all'],
  });
});

test('route:/o/:org/pulls/repos/:owner/:name', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/pulls/repos/:owner/:name',
    path: orgPath(volume.data, '/pulls/repos/DFXswiss/agent'),
    primary: (page) => page.getByTestId('open-pulls.repo.back'),
    ready: (page) => page.getByTestId('open-pulls.repo.empty').or(page.getByTestId('open-pulls.repo.rows')),
    also: ['list:open-pulls.repo'],
  });
});

// the former addresses are replaced by the ones above
test('route:/o/:org/open-pulls', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/open-pulls',
    path: orgPath(volume.data, '/open-pulls'),
    ...landing,
  });
});

test('route:/o/:org/open-pulls/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/open-pulls/all',
    path: orgPath(volume.data, '/open-pulls/all'),
    ...all,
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
