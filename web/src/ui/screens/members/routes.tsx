// Members and rights of an organization (06-web.md section 7.1): the page `/o/:org/members` with the first ten of each
// list, and its list pages - every member, every current invitation, and
// every passkey, agent or session of one member.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const MembersScreen = lazyScreen(() => import('./MembersScreen'), 'MembersScreen');
const AllMembersScreen = lazyScreen(() => import('./AllMembersScreen'), 'AllMembersScreen');
const MemberInvitesScreen = lazyScreen(() => import('./MemberInvitesScreen'), 'MemberInvitesScreen');
const MemberAccessScreen = lazyScreen(() => import('./MemberAccessScreen'), 'MemberAccessScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/members', element: <MembersScreen /> },
  { path: '/o/:org/members/all', element: <AllMembersScreen /> },
  { path: '/o/:org/members/invites', element: <MemberInvitesScreen /> },
  { path: '/o/:org/members/:member/access/:kind', element: <MemberAccessScreen /> },
];
