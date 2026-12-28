// Volume gate (ADR-086 §4): monitoring of the org (its warnings over the active sessions of the data set on its platform
// device) and the subpage of the entries not assigned to a listed device or VM, the one place of the list
// `monitoring.tree` (the VMs of a device are rows of `devices` below its card, ADR-760), and the full list of the runner
// usage over 90 days, the one place of the list `monitoring.runners` (08-monitoring.md section 6.3; the page states the
// hub's answer: its rows, or that nobody used measurable capacity).
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/monitoring',
  'route:/o/:org/monitoring/unassigned',
  'list:monitoring.tree',
  'route:/o/:org/monitoring/runner-usage',
  'list:monitoring.runners',
];

test('route:/o/:org/monitoring/runner-usage', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/monitoring/runner-usage',
    path: orgPath(volume.data, '/monitoring/runner-usage?runners_range=90d'),
    ready: (page) =>
      page.locator('[data-testid="monitoring.runners.page.rows"], [data-testid="monitoring.runners.empty"]').first(),
    primary: (page) => page.getByTestId('monitoring.runners.range.7d'),
    also: ['list:monitoring.runners'],
  });
});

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
    // loaded: the page of the list without its loading line
    ready: (page) =>
      page.locator('[data-testid="monitoring.unassigned"]:not(:has([data-testid="monitoring.loading"]))'),
    primary: (page) => page.getByTestId('monitoring.unassigned.back'),
    also: ['list:monitoring.tree'],
  });
});
