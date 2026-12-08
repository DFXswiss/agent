// The platform overview of devices and VMs of platform admins (06-web.md section 7.6): the landing page
// `/platform/fleet` and its sub-pages (calm pages, ADR-796) – every device `/platform/fleet/all` and one device with
// its VMs `/platform/fleet/:device`.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const PlatformFleetScreen = lazyScreen(() => import('./PlatformFleetScreen'), 'PlatformFleetScreen');
const PlatformFleetAllScreen = lazyScreen(() => import('./PlatformFleetScreen'), 'PlatformFleetAllScreen');
const PlatformFleetDeviceScreen = lazyScreen(() => import('./PlatformFleetScreen'), 'PlatformFleetDeviceScreen');

export const routes: RouteObject[] = [
  { path: '/platform/fleet', element: <PlatformFleetScreen /> },
  { path: '/platform/fleet/all', element: <PlatformFleetAllScreen /> },
  { path: '/platform/fleet/:device', element: <PlatformFleetDeviceScreen /> },
];
