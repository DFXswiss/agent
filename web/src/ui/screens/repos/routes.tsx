// The repository overview of an organization (ADR-1035 section 7 as ADR-1137 section 9 keeps it): `/o/:org/repos`
// (the landing page), `/o/:org/repos/all` (every core repository) and `/o/:org/repos/:owner/:name` (one repository's
// pull requests); loaded lazily. No feature switch: the hub's routes of ADR-1137 section 7 have none.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const ReposScreen = lazyScreen(() => import('./ReposScreen'), 'ReposScreen');
const AllReposScreen = lazyScreen(() => import('./ReposScreen'), 'AllReposScreen');
const RepoScreen = lazyScreen(() => import('./RepoScreen'), 'RepoScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/repos', element: <ReposScreen /> },
  { path: '/o/:org/repos/all', element: <AllReposScreen /> },
  { path: '/o/:org/repos/:owner/:name', element: <RepoScreen /> },
];
