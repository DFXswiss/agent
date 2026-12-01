// Volume gate (ADR-086 §4): the home screen of an org whose default workgroup holds 5 000 tasks.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/o/:org'];

test('route:/o/:org', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org',
    // the tile "No agent" of the one overview: the volume tasks lie idle, so its list holds the most of them (the
    // first tile, "Needs a decision", holds none)
    path: orgPath(volume.data, '?show=no_agent'),
    ready: (page) => page.getByTestId('attention.item').first(),
    primary: (page) => page.getByTestId('composer.prompt'),
  });
});
