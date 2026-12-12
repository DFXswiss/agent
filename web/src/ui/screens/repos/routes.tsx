// The repository overview of an organization (ADR-1035 section 7): `/o/:org/repos` (the landing page),
// `/o/:org/repos/all` (every watched repository), `/o/:org/repos/manage` (the watched list of an org admin) and
// `/o/:org/repos/:watch` (one repository's pull requests); loaded lazily, only where the hub has the feature on.
import type { RouteObject } from 'react-router-dom';
import { REPO_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const ReposScreen = lazyScreen(() => import('./ReposScreen'), 'ReposScreen');
const AllReposScreen = lazyScreen(() => import('./ReposScreen'), 'AllReposScreen');
const ManageScreen = lazyScreen(() => import('./ManageScreen'), 'ManageScreen');
const RepoScreen = lazyScreen(() => import('./RepoScreen'), 'RepoScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/repos', element: <ReposScreen />, handle: REPO_ROUTE },
  { path: '/o/:org/repos/all', element: <AllReposScreen />, handle: REPO_ROUTE },
  { path: '/o/:org/repos/manage', element: <ManageScreen />, handle: REPO_ROUTE },
  { path: '/o/:org/repos/:watch', element: <RepoScreen />, handle: REPO_ROUTE },
];
