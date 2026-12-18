// The open pull request overview of an organization (ADR-1516), a calm page (owner decision of 2026-12-18):
// `/o/:org/open-pulls` (the landing page) and `/o/:org/open-pulls/all` (the whole table), loaded lazily; a page of the
// category "Tasks" (ADR-642); its repositories are the organization's setting (`/o/:org/settings/pull-overview`); no
// feature switch (the hub's routes of ADR-1516 have none).
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const OpenPullsScreen = lazyScreen(() => import('./OpenPullsScreen'), 'OpenPullsScreen');
const AllOpenPullsScreen = lazyScreen(() => import('./OpenPullsScreen'), 'AllOpenPullsScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/open-pulls', element: <OpenPullsScreen /> },
  { path: '/o/:org/open-pulls/all', element: <AllOpenPullsScreen /> },
];
