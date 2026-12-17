// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the full list of the children of a task (work management,
// WM-08, `/o/:org/t/:task/children`) of the big task, which the volume data set makes an epic with the hub's bound of
// children (`children` of `scripts/hub_test_volume.py`: 500, read in pages of 200 by rank).
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/o/:org/t/:task/children', 'list:task.children'];

test('route:/o/:org/t/:task/children', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/children',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/children`),
    ready: (page) => page.getByTestId('task.children.page.rows').getByTestId('task.children.item').first(),
    primary: (page) => page.getByTestId('task.children.page.back'),
    also: ['list:task.children'],
  });
});
