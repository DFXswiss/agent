// Volume gate (ADR-086 §4): the platform overview of devices and VMs of a user with the platform role inviter (a
// platform admin), over every device of the volume hub.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/platform/fleet', 'list:platform.fleet'];

test('route:/platform/fleet', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/platform/fleet',
    path: '/platform/fleet',
    ready: (page) => page.getByTestId('platform-fleet.devices').or(page.getByTestId('platform-fleet.empty')),
    // the account entry of the header: the category "Platform" (ADR-765) is hidden on the phone project
    primary: (page) => page.getByTestId('shell.settings'),
    also: ['list:platform.fleet'],
  });
});
