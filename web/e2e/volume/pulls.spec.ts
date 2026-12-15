// Volume gate (ADR-086 §4): the pull requests of the volume workgroup (1 000 links over the hub's cursor pages) – the
// default workgroup's landing page, the same page by its workgroup, the full list of each (calm pages WP-6, ADR-796),
// the sub-page of every responsible person of the old ones of each, the list of each of the merged pull requests whose
// reviews or fixes are pending (ADR-1153), and the "Pull requests" tab of the big task (750 links).
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/pulls',
  'route:/o/:org/w/:wg/pulls',
  'route:/o/:org/pulls/all',
  'route:/o/:org/w/:wg/pulls/all',
  'route:/o/:org/pulls/obligations',
  'route:/o/:org/w/:wg/pulls/obligations',
  'list:pulls',
  'route:/o/:org/pulls/people',
  'route:/o/:org/w/:wg/pulls/people',
  'list:pulls.people',
  'tab:pulls',
  'list:task.pulls',
];

test('route:/o/:org/pulls', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/pulls',
    path: orgPath(volume.data, '/pulls'),
    ready: (page) => page.getByTestId('pulls.item').first(),
    // "Link a pull request": the one control that opens the form
    primary: (page) => page.getByTestId('pulls.link.open'),
  });
});

test('route:/o/:org/w/:wg/pulls', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/pulls',
    path: orgPath(volume.data, `/w/${volume.data.wg}/pulls`),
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
    ready: (page) => page.getByTestId('pulls.people.row').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:pulls.people'],
  });
});

test('route:/o/:org/w/:wg/pulls/people', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/pulls/people',
    path: orgPath(volume.data, `/w/${volume.data.wg}/pulls/people`),
    ready: (page) => page.getByTestId('pulls.people.row').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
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

test('route:/o/:org/w/:wg/pulls/obligations', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/pulls/obligations',
    path: orgPath(volume.data, `/w/${volume.data.wg}/pulls/obligations`),
    ready: (page) => page.getByTestId('pulls.obligations.title'),
    primary: (page) => page.getByTestId('calm.filter.search'),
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
