// Volume gate (ADR-086 §4): the repository overview of the volume org (ADR-1035 section 7 as ADR-1137 sections 7 and 9
// keep it). The lane runs no GitHub reader; the seed writes the one core repository of the volume org, `dfxswiss/agent`,
// with the pull requests of the big task (`core_pulls` of `scripts/hub_test_volume.py`, TASK-GLANCE), as the pull
// reader of ADR-1137 writes them: the landing page and the full list show it beside the org's membership, workgroups
// and devices at volume, the page of one repository shows its first five open pull requests, and their list page shows
// all of them (`list:repos.pulls`).
// The tests run in this order in the project's one worker.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/repos',
  'route:/o/:org/repos/all',
  'list:repos.all',
  'route:/o/:org/repos/measuring',
  'route:/o/:org/repos/measuring/runs/all',
  'list:repos.measuring',
  'route:/o/:org/repos/measuring/nights/all',
  'list:repos.measuring.nights',
  'route:/o/:org/repos/measuring/given/all',
  'list:repos.measuring.given',
  'route:/o/:org/repos/:owner/:name',
  'route:/o/:org/repos/:owner/:name/pulls',
  'list:repos.pulls',
  'route:/o/:org/repos/:owner/:name/branches',
  'list:repos.branches',
  'route:/o/:org/repos/:former',
];

/** The repository of the page of one repository: the core repository the seed gives the volume org, with its open pull
 *  requests (`core_pulls` of `scripts/hub_test_volume.py`). */
const REPO = 'dfxswiss/agent';

test('route:/o/:org/repos', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/repos',
    path: orgPath(volume.data, '/repos'),
    ready: (page) => page.getByTestId('repos.empty').or(page.getByTestId('repos.table')),
    primary: (page) => page.getByTestId('repos.title'),
  });
});

test('route:/o/:org/repos/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/repos/all',
    path: orgPath(volume.data, '/repos/all'),
    ready: (page) => page.getByTestId('repos.empty').or(page.getByTestId('repos.all.row').first()),
    primary: (page) => page.getByTestId('repos.all.back'),
    also: ['list:repos.all'],
  });
});

test('route:/o/:org/repos/measuring', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/repos/measuring',
    path: orgPath(volume.data, '/repos/measuring'),
    ready: (page) => page.getByTestId('measuring.run').first(),
    primary: (page) => page.getByTestId('measuring.back'),
  });
});

test('route:/o/:org/repos/measuring/runs/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/repos/measuring/runs/all',
    path: orgPath(volume.data, '/repos/measuring/runs/all'),
    ready: (page) => page.getByTestId('measuring.run').first(),
    primary: (page) => page.getByTestId('measuring.all.back'),
    also: ['list:repos.measuring'],
  });
});

test('route:/o/:org/repos/measuring/nights/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/repos/measuring/nights/all',
    path: orgPath(volume.data, '/repos/measuring/nights/all'),
    ready: (page) => page.getByTestId('measuring.night').first(),
    primary: (page) => page.getByTestId('measuring.nights.all.back'),
    also: ['list:repos.measuring.nights'],
  });
});

test('route:/o/:org/repos/measuring/given/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/repos/measuring/given/all',
    path: orgPath(volume.data, '/repos/measuring/given/all'),
    ready: (page) => page.getByTestId('measuring.given').first(),
    primary: (page) => page.getByTestId('measuring.given.all.back'),
    also: ['list:repos.measuring.given'],
  });
});

test('route:/o/:org/repos/:owner/:name', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/repos/:owner/:name',
    path: orgPath(volume.data, `/repos/${REPO}`),
    // its open pull requests: the list must show rows
    ready: (page) => page.getByTestId('repos.pull').first(),
    primary: (page) => page.getByTestId('repos.repo.release'),
  });
});

test('route:/o/:org/repos/:owner/:name/pulls', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/repos/:owner/:name/pulls',
    path: orgPath(volume.data, `/repos/${REPO}/pulls`),
    ready: (page) => page.getByTestId('repos.pull').first(),
    primary: (page) => page.getByTestId('repos.repo.all.back'),
    also: ['list:repos.pulls'],
  });
});

test('route:/o/:org/repos/:owner/:name/branches', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/repos/:owner/:name/branches',
    path: orgPath(volume.data, `/repos/${REPO}/branches`),
    // the seed writes no red branch: the list says that nothing stands behind one
    ready: (page) => page.getByTestId('repos.evidence.empty').or(page.getByTestId('repos.evidence').first()),
    primary: (page) => page.getByTestId('repos.evidence.all.back'),
    also: ['list:repos.branches'],
  });
});

test('route:/o/:org/repos/:former', async ({ volume }, info) => {
  // the retired manage page of before leads to the landing page
  await openView(volume, info, {
    id: 'route:/o/:org/repos/:former',
    path: orgPath(volume.data, '/repos/manage'),
    ready: (page) => page.getByTestId('repos.empty').or(page.getByTestId('repos.table')),
    primary: (page) => page.getByTestId('repos.title'),
  });
});
