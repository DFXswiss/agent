// Volume gate (ADR-086 §4): the repository overview of the volume org (ADR-1035). The watched list is an
// administrative set of at most 50 entries per org (`agent_hub.repos.store.WATCH_MAX`) and the lane runs no central
// executor that reads GitHub, so the seed adds no entries: the manage page adds one through its own form (an admin,
// the founder), and the pages are measured with that entry and the org's membership, workgroups and devices at volume.
// The tests run in this order in the project's one worker.
import { expect, orgPath, test, type VolumeUser } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/repos',
  'route:/o/:org/repos/manage',
  'list:repos.watches',
  'route:/o/:org/repos/all',
  'list:repos.all',
  'route:/o/:org/repos/:watch',
  'list:repos.pulls',
];

/** The repository the spec watches (sealed in the page; never read on GitHub in the lane). */
const REPO = 'volume-org/volume-repo';

/** Adds the spec's entry through the manage page unless it is listed already; returns the path of its page. */
async function watched(volume: VolumeUser): Promise<string> {
  const page = volume.page;
  await volume.open(orgPath(volume.data, '/repos/manage'));
  await expect(page.getByTestId('repos.manage.form')).toBeVisible();
  const listed = page.getByTestId('repos.manage.item').filter({ hasText: REPO });
  if ((await listed.count()) === 0) {
    await page.getByTestId('repos.manage.name').fill(REPO);
    await page.getByTestId('repos.manage.add').click();
    await expect(listed).toHaveCount(1);
  }
  const watch = await listed.getAttribute('data-watch');
  return orgPath(volume.data, `/repos/${watch}`);
}

test('route:/o/:org/repos', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/repos',
    path: orgPath(volume.data, '/repos'),
    ready: (page) => page.getByTestId('repos.empty').or(page.getByTestId('repos.table')),
    primary: (page) => page.getByTestId('repos.manage'),
  });
});

test('route:/o/:org/repos/manage', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/repos/manage',
    path: orgPath(volume.data, '/repos/manage'),
    ready: (page) => page.getByTestId('repos.empty').or(page.getByTestId('repos.manage.item').first()),
    primary: (page) => page.getByTestId('repos.manage.name'),
    also: ['list:repos.watches'],
  });
  await watched(volume);
});

test('route:/o/:org/repos/all', async ({ volume }, info) => {
  await watched(volume);
  await openView(volume, info, {
    id: 'route:/o/:org/repos/all',
    path: orgPath(volume.data, '/repos/all'),
    ready: (page) => page.getByTestId('repos.all.row').first(),
    primary: (page) => page.getByTestId('repos.all.back'),
    also: ['list:repos.all'],
  });
});

test('route:/o/:org/repos/:watch', async ({ volume }, info) => {
  const path = await watched(volume);
  await openView(volume, info, {
    id: 'route:/o/:org/repos/:watch',
    path,
    ready: (page) => page.getByTestId('repos.repo.empty').or(page.getByTestId('repos.pull').first()),
    primary: (page) => page.getByTestId('repos.repo.release'),
    also: ['list:repos.pulls'],
  });
});
