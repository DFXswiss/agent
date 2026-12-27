// Workgroup settings (06-web.md sections 2.4 and 8.1), route `/o/:org/w/:wg/settings`, with the list pages of its
// production log queries and its rights profiles.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const WgSettingsScreen = lazyScreen(() => import('./WgSettingsScreen'), 'WgSettingsScreen');

const ProductionLogsScreen = lazyScreen(() => import('./ProductionLogsScreen'), 'ProductionLogsScreen');
const ProfilesScreen = lazyScreen(() => import('./ProfilesScreen'), 'ProfilesScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/w/:wg/settings', element: <WgSettingsScreen /> },
  { path: '/o/:org/w/:wg/settings/logs', element: <ProductionLogsScreen /> },
  { path: '/o/:org/w/:wg/settings/profiles', element: <ProfilesScreen /> },
];
