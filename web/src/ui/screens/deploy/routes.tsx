// The approval page of one production deploy request (ADR-849 section 7): `/deploy/:target/:request` and its sub-page
// of every approval key of the person, `.../keys` (calm pages C3 and C4); right `user`: a locked or anonymous browser
// signs in first and comes back, `ui/shell/guard.ts`; a person who does not read the target's workgroup gets
// `forbidden`; loaded lazily like the other screens.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const DeployApprovalScreen = lazyScreen(() => import('./DeployApprovalScreen'), 'DeployApprovalScreen');
const DeployKeysScreen = lazyScreen(() => import('./DeployApprovalScreen'), 'DeployKeysScreen');

export const routes: RouteObject[] = [
  { path: '/deploy/:target/:request', element: <DeployApprovalScreen /> },
  { path: '/deploy/:target/:request/keys', element: <DeployKeysScreen /> },
];
