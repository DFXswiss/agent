// Volume gate (ADR-086 §4): the home screen of an org whose default workgroup holds 5 000 tasks, and the sub-page
// with every task of one situation (calm pages, ADR-796).
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org',
  'route:/o/:org/situation',
  'route:/o/:org/people',
  // the second view of the start page, "By person": opened by its address, so it is checked as a calm page as well
  'route:/o/:org?by=person',
  'list:attention.list',
  'list:home.people',
];

test('route:/o/:org', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org',
    // the tile "No agent started" of the one overview (HOT-53, 06-web.md section 4.0): the volume tasks lie idle and
    // never had a main session (`done/unstarted`), so its list holds the most of them (the first tile, "Waiting for an
    // answer", holds none)
    path: orgPath(volume.data, '?show=todo'),
    ready: (page) => page.getByTestId('attention.item').first(),
    // "New task": the one control that opens the composer
    primary: (page) => page.getByTestId('home.new.toggle'),
  });
});

test('route:/o/:org/situation', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/situation',
    path: orgPath(volume.data, '/situation?show=todo'),
    ready: (page) => page.getByTestId('attention.item').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    // the entries of the situation are the shared windowed list
    also: ['list:attention.list'],
  });
});

test('route:/o/:org?by=person', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org?by=person',
    path: orgPath(volume.data, '?by=person'),
    // the first people with open main agents (at most ten on the landing page)
    ready: (page) => page.getByTestId('agents.person').first(),
    primary: (page) => page.getByTestId('home.new.toggle'),
  });
});

test('route:/o/:org/people', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/people',
    path: orgPath(volume.data, '/people'),
    ready: (page) => page.getByTestId('agents.person').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    // every person is a row of the shared windowed list
    also: ['list:home.people'],
  });
});
