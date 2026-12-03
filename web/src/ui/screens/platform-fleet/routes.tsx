// The platform overview of devices and VMs of platform admins (06-web.md section 7.6), route `/platform/fleet`.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const PlatformFleetScreen = lazyScreen(() => import('./PlatformFleetScreen'), 'PlatformFleetScreen');

export const routes: RouteObject[] = [{ path: '/platform/fleet', element: <PlatformFleetScreen /> }];
