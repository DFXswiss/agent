// The open pull request overview of an organization (ADR-1516), route `/o/:org/open-pulls`: a page of the category
// "Tasks" (ADR-642); its repositories are the organization's setting (`/o/:org/settings/pull-overview`); no feature
// switch (the hub's routes of ADR-1516 have none).
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const OpenPullsScreen = lazyScreen(() => import('./OpenPullsScreen'), 'OpenPullsScreen');

export const routes: RouteObject[] = [{ path: '/o/:org/open-pulls', element: <OpenPullsScreen /> }];
