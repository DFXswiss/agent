// The operations page for platform admins (06-web.md section 7.8): `/platform/operations` with the numbers per colour
// and the ten worst items, and the list page of every item.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const PlatformOperationsScreen = lazyScreen(() => import('./PlatformOperationsScreen'), 'PlatformOperationsScreen');
const PlatformOperationsAllScreen = lazyScreen(
  () => import('./PlatformOperationsAllScreen'),
  'PlatformOperationsAllScreen',
);

export const routes: RouteObject[] = [
  { path: '/platform/operations', element: <PlatformOperationsScreen /> },
  { path: '/platform/operations/all', element: <PlatformOperationsAllScreen /> },
];
