// The approval page of one production deploy request (ADR-849 section 7): `/deploy/:target/:request` (right `user`: a
// locked or anonymous browser signs in first and comes back, `ui/shell/guard.ts`; a person who does not read the
// target's workgroup gets `forbidden`); loaded lazily like the other screens.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const DeployApprovalScreen = lazyScreen(() => import('./DeployApprovalScreen'), 'DeployApprovalScreen');

export const routes: RouteObject[] = [{ path: '/deploy/:target/:request', element: <DeployApprovalScreen /> }];
