// Volume gate (ADR-086 §4): "Who started whom" (ADR-715) over the volume organization - the start tree of every task
// the volume user reads, read in one request and shown through its windowed list.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/o/:org/starts', 'list:starts.tree'];

test('route:/o/:org/starts', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/starts',
    path: orgPath(volume.data, '/starts'),
    ready: (page) => page.getByTestId('starts.node').first(),
    primary: (page) => page.getByTestId('starts.reload'),
    also: ['list:starts.tree'],
  });
});
