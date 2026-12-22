// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the navigation of work management (WM-18) with the data set's
// topics (`topics` of `scripts/hub_test_volume.py`: 60, every second one with a key prefix) - the list of topics, its
// full list, the shell of the first topic with its summary, and the two actions of the header, the search and "Create".
import { orgPath, test } from './fixtures.ts';
import { measureHere, openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/topics',
  'route:/o/:org/topics/all',
  'list:topics',
  'route:/o/:org/topics/:topic',
  'header:work',
];

test('route:/o/:org/topics', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics',
    path: orgPath(volume.data, '/topics'),
    ready: (page) => page.getByTestId('topics.list.item').first(),
    primary: (page) => page.getByTestId('topics.overview.show-all'),
  });
});

test('route:/o/:org/topics/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/all',
    path: orgPath(volume.data, '/topics/all'),
    ready: (page) => page.getByTestId('topics.page.rows').getByTestId('topics.item').first(),
    primary: (page) => page.getByTestId('topics.page.back'),
    also: ['list:topics'],
  });
});

test('route:/o/:org/topics/:topic', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic',
    path: orgPath(volume.data, `/topics/${volume.data.topic}`),
    ready: (page) => page.getByTestId('topic.summary.prefix'),
    primary: (page) => page.getByTestId('topic.summary.tasks'),
  });
  // the header's search and "Create" stand on every page of the organization: measured on this one, from the press
  // of "Create" to its form
  const page = volume.page;
  const since = Date.now();
  await page.getByTestId('work.create').click({ timeout: 30_000 });
  await measureHere(volume, info, since, {
    id: 'header:work',
    ready: () => page.getByTestId('tickets.capture.title'),
    primary: () => page.getByTestId('tickets.capture.cancel'),
  });
});
