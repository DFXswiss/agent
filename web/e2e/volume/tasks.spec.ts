// Volume gate (ADR-086 §4): the tasks of a workgroup with 5 000 tasks – the landing page with the ten newest, and
// the full list on its sub-page (pages loaded on request; calm pages, ADR-796).
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/o/:org/w/:wg', 'route:/o/:org/w/:wg/all', 'list:tasks.list'];

test('route:/o/:org/w/:wg', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg',
    path: orgPath(volume.data, `/w/${volume.data.wg}`),
    ready: (page) => page.getByTestId('tasks.row').first(),
    // "New task": the one control that opens the composer and "Capture task"
    primary: (page) => page.getByTestId('tasks.new.toggle'),
  });
});

test('route:/o/:org/w/:wg/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/all',
    path: orgPath(volume.data, `/w/${volume.data.wg}/all`),
    ready: (page) => page.getByTestId('tasks.row').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:tasks.list'],
  });
});
