// Volume gate (ADR-086 §4): the repository overview of the volume org (ADR-1035 section 7 as ADR-1137 sections 7 and 9
// keep it). The core repositories come from `src/agent_hub/pulls/core_repos.json` for the organization of
// `AGENT_HUB_CORE_REPOS_ORG` only, and the lane runs no GitHub reader, so the volume org lists none: the pages are
// measured with their empty answers and the org's membership, workgroups and devices at volume, the page of one
// repository with a repository the hub keeps no pull request of.
// The tests run in this order in the project's one worker.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/repos',
  'route:/o/:org/repos/all',
  'list:repos.all',
  'route:/o/:org/repos/:owner/:name',
  'list:repos.pulls',
  'route:/o/:org/repos/:former',
];

/** A repository of the page of one repository (no core repository of the volume org: its list is empty). */
const REPO = 'volume-org/volume-repo';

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

test('route:/o/:org/repos/:owner/:name', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/repos/:owner/:name',
    path: orgPath(volume.data, `/repos/${REPO}`),
    ready: (page) => page.getByTestId('repos.repo.empty').or(page.getByTestId('repos.pull').first()),
    primary: (page) => page.getByTestId('repos.repo.release'),
    also: ['list:repos.pulls'],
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
