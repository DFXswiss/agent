// Devices of an organization (06-web.md section 7.3): the page `/o/:org/devices` with the newest ten of each list, its
// list pages - every device (`?state=retired`: the retired ones) and every open device invitation -, and the page of
// one device with its VMs.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const DevicesScreen = lazyScreen(() => import('./DevicesScreen'), 'DevicesScreen');
const AllDevicesScreen = lazyScreen(() => import('./AllDevicesScreen'), 'AllDevicesScreen');
const DeviceInvitesScreen = lazyScreen(() => import('./DeviceInvitesScreen'), 'DeviceInvitesScreen');
const DeviceScreen = lazyScreen(() => import('./DeviceScreen'), 'DeviceScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/devices', element: <DevicesScreen /> },
  { path: '/o/:org/devices/all', element: <AllDevicesScreen /> },
  { path: '/o/:org/devices/invites', element: <DeviceInvitesScreen /> },
  { path: '/o/:org/devices/:device', element: <DeviceScreen /> },
];
