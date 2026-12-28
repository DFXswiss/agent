// Volume gate (ADR-086 §4): the org's devices (150 org devices and the platform device) and device invitations: the
// page "Devices" with its first ten of each, their list pages, and the page of one device with its first VMs and
// the list page of them.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/devices',
  'route:/o/:org/devices/all',
  'route:/o/:org/devices/invites',
  'route:/o/:org/devices/:device',
  'route:/o/:org/devices/:device/vms',
  'list:devices',
  'list:devices.invites',
  'list:devices.vms',
];

test('route:/o/:org/devices', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/devices',
    path: orgPath(volume.data, '/devices'),
    ready: (page) => page.getByTestId('devices.item').first(),
    primary: (page) => page.getByTestId('devices.add.open'),
  });
});

test('route:/o/:org/devices/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/devices/all',
    path: orgPath(volume.data, '/devices/all'),
    ready: (page) => page.getByTestId('devices.item').first(),
    primary: (page) => page.getByTestId('devices.all.back'),
    also: ['list:devices'],
  });
});

test('route:/o/:org/devices/invites', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/devices/invites',
    path: orgPath(volume.data, '/devices/invites'),
    ready: (page) => page.getByTestId('devices.invites.item').first(),
    primary: (page) => page.getByTestId('devices.invites-all.back'),
    also: ['list:devices.invites'],
  });
});

test('route:/o/:org/devices/:device', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/devices/:device',
    path: orgPath(volume.data, `/devices/${volume.data.device}`),
    ready: (page) => page.getByTestId('devices.item').first(),
    primary: (page) => page.getByTestId('devices.device.back'),
  });
});

test('route:/o/:org/devices/:device/vms', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/devices/:device/vms',
    path: orgPath(volume.data, `/devices/${volume.data.device}/vms`),
    ready: (page) => page.getByTestId('devices.vms.title'),
    primary: (page) => page.getByTestId('devices.vms.back'),
    also: ['list:devices.vms'],
  });
});
