// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the operations sources of a platform admin. The volume hub
// registers none, since a source is an address outside it, so the page is measured with its empty state; at most 20
// sources with 6 results each ever stand on it, and below the result of a run of live tests at most 200 single tests.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/platform/operations/sources', 'list:platform.ops-sources'];

test('route:/platform/operations/sources', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/platform/operations/sources',
    path: '/platform/operations/sources',
    ready: (page) =>
      page.getByTestId('platform-ops-sources.item').first().or(page.getByTestId('platform-ops-sources.empty')),
    primary: (page) => page.getByTestId('shell.settings'),
    also: ['list:platform.ops-sources'],
  });
});
