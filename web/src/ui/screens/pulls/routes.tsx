// The "Pull requests" pages of a workgroup (KOR-48, ADR-084; calm pages WP-6, ADR-796): the landing page of a workgroup
// `/o/:org/w/:wg/pulls`, and below it and below the default workgroup's address its full list `.../all`, every
// responsible person of the pull requests older than 24 hours `.../people` (PR-STALE-BY-PERSON) and its list of the
// merged pull requests whose reviews or fixes are pending `.../obligations` (ADR-1153), loaded lazily like the other
// screens. Since the owner's decision of 2026-12-19 these are secondary routes of the one entry "Pull Requests", whose
// landing page `/o/:org/pulls` is the organization's overview (`../open-pulls/routes.tsx`).
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const PullsScreen = lazyScreen(() => import('./PullsScreen'), 'PullsScreen');
const PullsAllScreen = lazyScreen(() => import('./PullsAllScreen'), 'PullsAllScreen');
const PullsPeopleScreen = lazyScreen(() => import('./PullsPeopleScreen'), 'PullsPeopleScreen');
const PullsObligationsScreen = lazyScreen(() => import('./PullsObligationsScreen'), 'PullsObligationsScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/w/:wg/pulls', element: <PullsScreen /> },
  { path: '/o/:org/pulls/all', element: <PullsAllScreen /> },
  { path: '/o/:org/w/:wg/pulls/all', element: <PullsAllScreen /> },
  { path: '/o/:org/pulls/people', element: <PullsPeopleScreen /> },
  { path: '/o/:org/w/:wg/pulls/people', element: <PullsPeopleScreen /> },
  { path: '/o/:org/pulls/obligations', element: <PullsObligationsScreen /> },
  { path: '/o/:org/w/:wg/pulls/obligations', element: <PullsObligationsScreen /> },
];
