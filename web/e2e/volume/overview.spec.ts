// Volume gate (ADR-086 §4): the tasks of the org (every readable workgroup; 5 000 tasks in one) – the landing page
// with the summary and the ten newest tasks, and the full list on its sub-page (calm pages, ADR-796).
import { orgPath, test } from './fixtures.ts';
import { measureHere, openView } from './views.ts';

export const COVERS = ['route:/o/:org/tasks', 'route:/o/:org/tasks/all', 'list:tasks.overview', 'view:tasks.board'];

test('route:/o/:org/tasks', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/tasks',
    path: orgPath(volume.data, '/tasks'),
    ready: (page) => page.getByTestId('tasks.row').first(),
    // the one quiet control of the landing page: the situation
    primary: (page) => page.getByTestId('tasks.bar.select'),
  });
});

test('route:/o/:org/tasks/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/tasks/all',
    path: orgPath(volume.data, '/tasks/all'),
    ready: (page) => page.getByTestId('tasks.row').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:tasks.overview'],
  });
});

test('view:tasks.board', async ({ volume }, info) => {
  const since = await volume.open(orgPath(volume.data, '/tasks/all'), true);
  await volume.page.getByTestId('tasks.mode.board').click();
  await measureHere(volume, info, since, {
    id: 'view:tasks.board',
    ready: (page) => page.locator('[data-testid^="tasks.board.column."]:visible').first(),
    primary: (page) => page.getByTestId('tasks.board.window'),
  });
});
