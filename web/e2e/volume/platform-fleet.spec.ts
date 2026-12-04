// Volume gate (ADR-086 §4): the platform overview of devices and VMs of a user with the platform role inviter (a
// platform admin), over every device of the volume hub.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/platform/fleet', 'list:platform.fleet'];

test('route:/platform/fleet', async ({ volume }, info) => {
  // On a phone the fleet link sits in the More sheet, so measure the More control a phone shows.
  const mobile = info.project.name.endsWith('-mobile');
  await openView(volume, info, {
    id: 'route:/platform/fleet',
    path: '/platform/fleet',
    ready: (page) => page.getByTestId('platform-fleet.devices').or(page.getByTestId('platform-fleet.empty')),
    primary: (page) => page.getByTestId(mobile ? 'shell.bottom.more' : 'shell.platform-fleet'),
    also: ['list:platform.fleet'],
  });
});
