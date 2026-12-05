// Volume gate (ADR-086 §4): the home screen of an org whose default workgroup holds 5 000 tasks.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/o/:org'];

test('route:/o/:org', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org',
    // the tile "Result ready" of the one overview (HOT-53): the volume tasks lie idle, so its list holds the most of
    // them (the first tile, "Waiting for an answer", holds none)
    path: orgPath(volume.data, '?show=result'),
    ready: (page) => page.getByTestId('attention.item').first(),
    primary: (page) => page.getByTestId('composer.prompt'),
  });
});
