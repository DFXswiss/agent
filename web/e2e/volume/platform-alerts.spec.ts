// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the alert rules of the platform of a user with the platform
// role inviter (a platform admin). The volume hub evaluates the rules itself within its first minute, so every rule has
// its row.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/platform/alerts', 'list:platform.alerts'];

test('route:/platform/alerts', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/platform/alerts',
    path: '/platform/alerts',
    ready: (page) => page.getByTestId('platform-alerts.row').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:platform.alerts'],
  });
});
