// The "Pull requests" pages of a workgroup (KOR-48, ADR-084; calm pages WP-6, ADR-796): the landing page
// `/o/:org/pulls` (the default workgroup) and `/o/:org/w/:wg/pulls`, and below each its full list `.../all` and every
// responsible person of the pull requests older than 24 hours `.../people` (PR-STALE-BY-PERSON), loaded lazily like the
// other screens.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const PullsScreen = lazyScreen(() => import('./PullsScreen'), 'PullsScreen');
const PullsAllScreen = lazyScreen(() => import('./PullsAllScreen'), 'PullsAllScreen');
const PullsPeopleScreen = lazyScreen(() => import('./PullsPeopleScreen'), 'PullsPeopleScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/pulls', element: <PullsScreen /> },
  { path: '/o/:org/w/:wg/pulls', element: <PullsScreen /> },
  { path: '/o/:org/pulls/all', element: <PullsAllScreen /> },
  { path: '/o/:org/w/:wg/pulls/all', element: <PullsAllScreen /> },
  { path: '/o/:org/pulls/people', element: <PullsPeopleScreen /> },
  { path: '/o/:org/w/:wg/pulls/people', element: <PullsPeopleScreen /> },
];
