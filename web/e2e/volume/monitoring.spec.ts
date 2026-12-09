// Volume gate (ADR-086 §4): monitoring of the org (its warnings over the active sessions of the data set on its platform
// device) and the subpage of the entries not assigned to a listed device or VM, the one place of the list
// `monitoring.tree` (the VMs of a device are rows of `devices` below its card, ADR-760).
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/o/:org/monitoring', 'route:/o/:org/monitoring/unassigned', 'list:monitoring.tree'];

test('route:/o/:org/monitoring', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/monitoring',
    path: orgPath(volume.data, '/monitoring'),
    // loaded: the screen without its loading line
    primary: (page) => page.locator('[data-testid="monitoring.screen"]:not(:has([data-testid="monitoring.loading"]))'),
  });
});

test('route:/o/:org/monitoring/unassigned', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/monitoring/unassigned',
    path: orgPath(volume.data, '/monitoring/unassigned'),
    // loaded: the subpage without its loading line
    primary: (page) =>
      page.locator('[data-testid="monitoring.unassigned.screen"]:not(:has([data-testid="monitoring.loading"]))'),
    also: ['list:monitoring.tree'],
  });
});
