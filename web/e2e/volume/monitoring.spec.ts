// Volume gate (ADR-086 §4): monitoring of the org (the active sessions of the data set on its platform device), the
// subpage of the entries not assigned to a listed device or VM, and the admin page "Device load" (DEVICE-LOAD, the view
// `?view=load` of the monitoring route; the volume user is an admin of the volume org).
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/monitoring',
  'route:/o/:org/monitoring/unassigned',
  'list:monitoring.tree',
  'view:/o/:org/monitoring?view=load',
  'list:monitoring.load',
];

test('route:/o/:org/monitoring', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/monitoring',
    path: orgPath(volume.data, '/monitoring'),
    // loaded: the screen without its loading line
    primary: (page) => page.locator('[data-testid="monitoring.screen"]:not(:has([data-testid="monitoring.loading"]))'),
    also: ['list:monitoring.tree'],
  });
});

test('route:/o/:org/monitoring/unassigned', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/monitoring/unassigned',
    path: orgPath(volume.data, '/monitoring/unassigned'),
    // loaded: the subpage without its loading line
    primary: (page) =>
      page.locator('[data-testid="monitoring.unassigned.screen"]:not(:has([data-testid="monitoring.loading"]))'),
  });
});

test('view:/o/:org/monitoring?view=load', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'view:/o/:org/monitoring?view=load',
    path: orgPath(volume.data, '/monitoring?view=load'),
    // loaded: the page with its rows (every device of the overview is a row), not its loading line
    primary: (page) => page.locator('[data-testid="load.screen"]:has([data-testid="load.device"])'),
    also: ['list:monitoring.load'],
  });
});
