// Volume gate (ADR-086 §4): the menu entry "Orchestrator" (ADR-320, ADR-432 §7) for a member of a large org – it reads
// only the user's own hosted orchestrators (`GET /v1/me/orchestrator`), so the size of the org must not slow it down.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/orchestrator'];

test('route:/orchestrator', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/orchestrator',
    path: '/orchestrator',
    primary: (page) => page.getByTestId('hosted.title'),
  });
});
