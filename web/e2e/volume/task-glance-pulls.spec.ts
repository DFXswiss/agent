// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the full list of the pull requests of the task at a glance
// (TASK-GLANCE, `/o/:org/t/:task/pulls`) of the big task, whose core pull requests the volume data set seeds by the
// title rule (`core_pulls` of `scripts/hub_test_volume.py`: more than the hub's cap of 100, merged ones with stages).
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/o/:org/t/:task/pulls', 'list:task.glance.pulls'];

test('route:/o/:org/t/:task/pulls', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/pulls',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/pulls`),
    ready: (page) => page.getByTestId('glance.pulls.page.rows').getByTestId('glance.pull').first(),
    primary: (page) => page.getByTestId('glance.pulls.page.back'),
    also: ['list:task.glance.pulls'],
  });
});
