// Platform invitations of inviters (06-web.md section 7.4): the page `/platform/invites` with the ten newest, and the
// list page of all of them.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const PlatformInvitesScreen = lazyScreen(() => import('./PlatformInvitesScreen'), 'PlatformInvitesScreen');
const PlatformInvitesAllScreen = lazyScreen(() => import('./PlatformInvitesAllScreen'), 'PlatformInvitesAllScreen');

export const routes: RouteObject[] = [
  { path: '/platform/invites', element: <PlatformInvitesScreen /> },
  { path: '/platform/invites/all', element: <PlatformInvitesAllScreen /> },
];
