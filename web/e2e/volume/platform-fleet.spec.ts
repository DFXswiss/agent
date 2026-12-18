// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the platform overview of devices and VMs of a user with
// the platform role inviter (a platform admin), over every device of the volume hub – the landing page with one row
// per device, every device on its full list, every device with central work starts, and one device with its VMs in
// groups.
import { test } from './fixtures.ts';
import { measureHere, openView } from './views.ts';

export const COVERS = [
  'route:/platform/fleet',
  'route:/platform/fleet/all',
  'route:/platform/fleet/:device',
  'route:/platform/fleet/work-starts',
  'list:platform.fleet',
  'list:platform.fleet.vms',
  'list:platform.fleet.work-starts',
];

test('route:/platform/fleet/work-starts', async ({ volume }, info) => {
  // every device with central work starts (WORK-DISK): its rows, or the sentence that none waits or that the hub does
  // not report them
  await openView(volume, info, {
    id: 'route:/platform/fleet/work-starts',
    path: '/platform/fleet/work-starts',
    ready: (page) =>
      page
        .getByTestId('platform-fleet.work-starts.row')
        .first()
        .or(page.getByTestId('platform-fleet.work-starts.empty')),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:platform.fleet.work-starts'],
  });
});

test('route:/platform/fleet', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/platform/fleet',
    path: '/platform/fleet',
    ready: (page) => page.getByTestId('platform-fleet.overview').or(page.getByTestId('platform-fleet.empty')),
    // the account entry of the header: the category "Platform" (ADR-765) is hidden on the phone project
    primary: (page) => page.getByTestId('shell.settings'),
  });
});

test('route:/platform/fleet/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/platform/fleet/all',
    path: '/platform/fleet/all',
    ready: (page) => page.getByTestId('platform-fleet.device').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:platform.fleet'],
  });
});

test('route:/platform/fleet/:device', async ({ volume }, info) => {
  // the address of a device is read from the full list, the one with the most VMs first
  await openView(volume, info, {
    id: 'list:platform.fleet',
    path: '/platform/fleet/all?sort=vms',
    ready: (page) => page.getByTestId('platform-fleet.device').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
  });
  const path = await volume.page.getByTestId('platform-fleet.device.link').first().getAttribute('href');
  if (path === null) throw new Error('the full list of the platform overview names no device');
  await openView(volume, info, {
    id: 'route:/platform/fleet/:device',
    path,
    ready: (page) => page.getByTestId('platform-fleet.groups'),
    primary: (page) => page.getByTestId('platform-fleet.vms.filter.search'),
  });
  // the VMs of a group: closed until asked for, unless the group needs attention
  const page = volume.page;
  const agents = page.locator('[data-testid="platform-fleet.group"][data-group="agent"]');
  const since = Date.now();
  if ((await agents.getByTestId('platform-fleet.group.vms').getAttribute('data-open')) !== 'true')
    await agents.getByTestId('platform-fleet.group.vms.toggle').click({ timeout: 30_000 });
  await measureHere(volume, info, since, {
    id: 'list:platform.fleet.vms',
    ready: () => agents.getByTestId('platform-fleet.vm').first(),
    primary: () => agents.getByTestId('platform-fleet.group.vms.toggle'),
  });
});
