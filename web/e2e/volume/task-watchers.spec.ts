// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the full lists of the watchers and of the work logs of a task
// (work management, WM-17, `/o/:org/t/:task/watchers` and `/o/:org/t/:task/worklogs`) of the big task, which the volume
// data set gives the hub's bound of watchers and more work logs than one page of the hub (`watchers` and `worklogs` of
// `scripts/hub_test_volume.py`: 200 and 250, read in pages of 200); and the full to-do list of a task (pull request
// records, `/o/:org/t/:task/todos`, a route of the switch `task_todos`, served by the test hub, which runs with every
// feature on, `scripts/hub_test_server.py`) of the small task, which the data set gives more to-dos than two pages of
// the hub (`todos`: 120, read in pages of 50, each with its sealed text).
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/t/:task/watchers',
  'list:task.watchers',
  'route:/o/:org/t/:task/worklogs',
  'list:task.worklogs',
  'route:/o/:org/t/:task/todos',
  'list:task.todos',
];

test('route:/o/:org/t/:task/watchers', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/watchers',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/watchers`),
    ready: (page) => page.getByTestId('task.watchers.page.rows').getByTestId('task.watchers.item').first(),
    primary: (page) => page.getByTestId('task.watchers.page.back'),
    also: ['list:task.watchers'],
  });
});

test('route:/o/:org/t/:task/worklogs', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/worklogs',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/worklogs`),
    ready: (page) => page.getByTestId('task.worklogs.page.rows').getByTestId('task.worklogs.item').first(),
    primary: (page) => page.getByTestId('task.worklogs.page.back'),
    also: ['list:task.worklogs'],
  });
});

test('route:/o/:org/t/:task/todos', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/todos',
    path: orgPath(volume.data, `/t/${volume.data.small_task}/todos`),
    ready: (page) => page.getByTestId('task.todos.page.rows').getByTestId('todos.row').first(),
    primary: (page) => page.getByTestId('task.todos.page.back'),
    also: ['list:task.todos'],
  });
});
