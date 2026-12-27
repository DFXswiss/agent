// Volume gate (ADR-086 §4): the pull requests of the volume workgroup (1 000 links over the hub's cursor pages) – the
// workgroup's landing page, the full list of each (calm pages WP-6, ADR-796),
// the sub-page of every responsible person of the old ones of each, the list of each of the merged pull requests whose
// reviews or fixes are pending (ADR-1153), every approval key of the person (ADR-1821), and the "Pull requests" tab of
// the big task (750 links).
import { staysBelow } from './below.ts';
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

// the landing page `/o/:org/pulls` is the organization's overview since the owner's decision of 2026-12-19
// (`open-pulls.spec.ts`); the hubs of the end-to-end suites run with every feature on, so it is the one complete page of
// ADR-1516 section 9 (`pulls_one_page`), and every address below leads there with its workgroup (`?wg=`) and the
// fragment of its section: each is measured through that redirect, ready once its section shows on the one page; only
// the page of the approval keys is no view of the pull requests and stands at its own address
export const COVERS = [
  'route:/o/:org/w/:wg/pulls',
  'route:/o/:org/pulls/all',
  'route:/o/:org/w/:wg/pulls/all',
  'route:/o/:org/pulls/obligations',
  'route:/o/:org/w/:wg/pulls/obligations',
  'list:pulls',
  'route:/o/:org/pulls/people',
  'route:/o/:org/w/:wg/pulls/people',
  'list:pulls.people',
  'route:/o/:org/w/:wg/pulls/release-keys',
  'list:release.keys',
  'tab:pulls',
  'list:task.pulls',
];

test('route:/o/:org/w/:wg/pulls', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/pulls',
    // every pull request: without the two filters the page starts with the reader's own older than 24 hours
    path: orgPath(volume.data, `/w/${volume.data.wg}/pulls?person=all&age=all`),
    ready: (page) => page.getByTestId('pulls.item').first(),
    primary: (page) => page.getByTestId('pulls.link.open'),
  });
});

test('route:/o/:org/pulls/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/pulls/all',
    path: orgPath(volume.data, '/pulls/all'),
    ready: (page) => page.getByTestId('pulls.item').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    // every loaded pull request is a row of the shared windowed list
    also: ['list:pulls'],
  });
});

test('route:/o/:org/w/:wg/pulls/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/pulls/all',
    path: orgPath(volume.data, `/w/${volume.data.wg}/pulls/all`),
    ready: (page) => page.getByTestId('pulls.item').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
  });
});

// every responsible person of the pull requests older than 24 hours (PR-STALE-BY-PERSON; half of the volume links are)
test('route:/o/:org/pulls/people', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/pulls/people',
    path: orgPath(volume.data, '/pulls/people'),
    // every person with the hub's numbers below the chart of the one page, each a choice of its filter (the shared list
    // `pulls.people`); the address names no filter, so the way there sets both to `all`
    ready: (page) => page.getByTestId('pulls.one.person').first(),
    primary: (page) => page.getByTestId('pulls.one.title'),
    also: ['list:pulls.people'],
  });
});

test('route:/o/:org/w/:wg/pulls/people', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/pulls/people',
    path: orgPath(volume.data, `/w/${volume.data.wg}/pulls/people`),
    ready: (page) => page.getByTestId('pulls.one.person').first(),
    primary: (page) => page.getByTestId('pulls.one.title'),
  });
});

// the merged pull requests whose reviews or fixes are pending (ADR-1153): the hub's own list (`state=obligation`); the
// page is ready once its heading stands, whether the volume workgroup has such pull requests or not
test('route:/o/:org/pulls/obligations', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/pulls/obligations',
    path: orgPath(volume.data, '/pulls/obligations'),
    ready: (page) => page.getByTestId('pulls.obligations.title'),
    primary: (page) => page.getByTestId('calm.filter.search'),
  });
});

// the page shows more below its long lists: the merged pull requests with pending reviews stand under the open ones
test('route:/o/:org/w/:wg/pulls/all keeps what stands below its list', async ({ volume }) => {
  await volume.open(orgPath(volume.data, `/w/${volume.data.wg}/pulls/all`));
  await staysBelow(volume.page.getByTestId('pulls.all.rows'), volume.page.getByTestId('pulls.obligations.title'));
});

test('route:/o/:org/w/:wg/pulls/obligations', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/pulls/obligations',
    path: orgPath(volume.data, `/w/${volume.data.wg}/pulls/obligations`),
    ready: (page) => page.getByTestId('pulls.obligations.title'),
    primary: (page) => page.getByTestId('calm.filter.search'),
  });
});

// every approval key of the user (`approval_keys` of `scripts/hub_test_volume.py`) as a row of the shared windowed list
test('route:/o/:org/w/:wg/pulls/release-keys', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/pulls/release-keys',
    path: orgPath(volume.data, `/w/${volume.data.wg}/pulls/release-keys`),
    ready: (page) => page.getByTestId('release.keys.fingerprint').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:release.keys'],
  });
});

test('tab:pulls', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'tab:pulls',
    path: `${orgPath(volume.data, `/t/${volume.data.big_task}`)}?tab=pulls`,
    ready: (page) => page.getByTestId('task.pulls').getByTestId('pulls.item').first(),
    primary: (page) => page.getByTestId('task.pulls').getByTestId('pulls.link.input'),
    also: ['list:task.pulls'],
  });
});
