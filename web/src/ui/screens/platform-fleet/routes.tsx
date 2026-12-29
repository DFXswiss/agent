// The platform overview of devices and VMs of platform admins (06-web.md section 7.6): the landing page
// `/platform/fleet` and its sub-pages (calm pages, ADR-796) – every device `/platform/fleet/all` and one device with
// its VMs `/platform/fleet/:device`, whose VMs and
// organizations have the list pages `/platform/fleet/:device/vms` and `/platform/fleet/:device/orgs` – and every device
// with central work starts `/platform/fleet/work-starts`
// (WORK-DISK, scheduling apart from the host values).
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const PlatformFleetScreen = lazyScreen(() => import('./PlatformFleetScreen'), 'PlatformFleetScreen');
const PlatformFleetAllScreen = lazyScreen(() => import('./PlatformFleetScreen'), 'PlatformFleetAllScreen');
const PlatformFleetWorkStartsScreen = lazyScreen(
  () => import('./PlatformFleetScreen'),
  'PlatformFleetWorkStartsScreen',
);
const PlatformFleetDeviceScreen = lazyScreen(() => import('./PlatformFleetScreen'), 'PlatformFleetDeviceScreen');
const PlatformFleetOrgsScreen = lazyScreen(() => import('./PlatformFleetScreen'), 'PlatformFleetOrgsScreen');
const PlatformFleetVmsScreen = lazyScreen(() => import('./PlatformFleetScreen'), 'PlatformFleetVmsScreen');

export const routes: RouteObject[] = [
  { path: '/platform/fleet', element: <PlatformFleetScreen /> },
  { path: '/platform/fleet/all', element: <PlatformFleetAllScreen /> },
  { path: '/platform/fleet/work-starts', element: <PlatformFleetWorkStartsScreen /> },
  { path: '/platform/fleet/:device', element: <PlatformFleetDeviceScreen /> },
  { path: '/platform/fleet/:device/vms', element: <PlatformFleetVmsScreen /> },
  { path: '/platform/fleet/:device/orgs', element: <PlatformFleetOrgsScreen /> },
];
