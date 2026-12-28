// Workgroup settings (06-web.md sections 2.4 and 8.1), route `/o/:org/w/:wg/settings`, and below them the list pages of
// its production log queries and its rights profiles, of the merge grants of the workgroup and of the merge managers of
// its organization (ADR-1660), of the deploy targets of the workgroup and of the people to ask of one of them (ADR-849
// section 4).
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const WgSettingsScreen = lazyScreen(() => import('./WgSettingsScreen'), 'WgSettingsScreen');
const MergeGrantsAllScreen = lazyScreen(() => import('../../merges/MergeGrantsAll'), 'MergeGrantsAllScreen');
const MergeManagersAllScreen = lazyScreen(() => import('../../merges/MergeManagersAll'), 'MergeManagersAllScreen');
const DeployTargetsAllScreen = lazyScreen(() => import('../../release/DeployTargetsAll'), 'DeployTargetsAllScreen');
const DeployTargetPeopleScreen = lazyScreen(
  () => import('../../release/DeployTargetPeople'),
  'DeployTargetPeopleScreen',
);
const ProductionLogsScreen = lazyScreen(() => import('./ProductionLogsScreen'), 'ProductionLogsScreen');
const ProfilesScreen = lazyScreen(() => import('./ProfilesScreen'), 'ProfilesScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/w/:wg/settings', element: <WgSettingsScreen /> },
  { path: '/o/:org/w/:wg/settings/logs', element: <ProductionLogsScreen /> },
  { path: '/o/:org/w/:wg/settings/profiles', element: <ProfilesScreen /> },
  { path: '/o/:org/w/:wg/settings/merge-grants', element: <MergeGrantsAllScreen /> },
  { path: '/o/:org/w/:wg/settings/merge-managers', element: <MergeManagersAllScreen /> },
  { path: '/o/:org/w/:wg/settings/deploy-targets', element: <DeployTargetsAllScreen /> },
  { path: '/o/:org/w/:wg/settings/deploy-targets/:target/people', element: <DeployTargetPeopleScreen /> },
];
