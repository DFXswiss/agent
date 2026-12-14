// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the page "Monitors" (ADR-940 P4) of the volume user over
// the monitors of the volume organization (more than the hub's cap of 100 are seeded, `scripts/hub_test_volume.py`) -
// the landing page with its first ten rows and the full list.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/monitors', 'route:/monitors/all', 'list:monitors'];

test('route:/monitors', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/monitors',
    path: '/monitors',
    ready: (page) => page.getByTestId('monitors.overview'),
    primary: (page) => page.getByTestId('monitors.overview.show-all'),
  });
});

test('route:/monitors/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/monitors/all',
    path: '/monitors/all',
    ready: (page) => page.getByTestId('monitors.all.rows').locator('[data-task]').first(),
    primary: (page) => page.getByTestId('monitors.all.back'),
    also: ['list:monitors'],
  });
});
