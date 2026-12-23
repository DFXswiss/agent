// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the full lists of the watchers and of the work logs of a task
// (work management, WM-17, `/o/:org/t/:task/watchers` and `/o/:org/t/:task/worklogs`) of the big task, which the volume
// data set gives the hub's bound of watchers and more work logs than one page of the hub (`watchers` and `worklogs` of
// `scripts/hub_test_volume.py`: 200 and 250, read in pages of 200).
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/t/:task/watchers',
  'list:task.watchers',
  'route:/o/:org/t/:task/worklogs',
  'list:task.worklogs',
  // seeded by no data set yet (gaps.ts UNSEEDABLE): the full to-do list of a task, a route of the switch `task_todos`,
  // which is off in every environment of the hub, also the local one of the volume lanes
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
