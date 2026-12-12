// Volume gate (ADR-086 §4): the home screen of an org whose default workgroup holds 5 000 tasks, and the sub-page
// with every task of one situation (calm pages, ADR-796).
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/o/:org', 'route:/o/:org/situation', 'list:attention.list'];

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
