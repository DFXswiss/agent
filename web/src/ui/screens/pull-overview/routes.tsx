// The organization's setting of the open pull request overview (ADR-1516 section 1), route
// `/o/:org/settings/pull-overview`: a page of the category "Organization" (ADR-642); no feature switch (the hub's routes
// of ADR-1516 have none).
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const PullOverviewScreen = lazyScreen(() => import('./PullOverviewScreen'), 'PullOverviewScreen');

export const routes: RouteObject[] = [{ path: '/o/:org/settings/pull-overview', element: <PullOverviewScreen /> }];
