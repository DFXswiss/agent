// The repository overview of an organization (ADR-1035 section 7 as ADR-1137 section 9 keeps it): `/o/:org/repos`
// (the landing page), `/o/:org/repos/all` (every core repository), `/o/:org/repos/measuring` (the measuring runs of
// develop, ADR-2852), `/o/:org/repos/measuring/runs/all` (every one of them; a third segment, since `measuring/all`
// may be the name of a repository), `/o/:org/repos/measuring/nights/all` (every night without a run),
// `/o/:org/repos/measuring/given/all` (every row that needs a person),
// `/o/:org/repos/:owner/:name` (one repository with its first pull requests),
// `/o/:org/repos/:owner/:name/pulls` (all of them) and `/o/:org/repos/:owner/:name/branches` (everything behind its red
// branches, ADR-4679); loaded lazily. No feature switch: the hub's routes of ADR-1137
// section 7 have none. The addresses of before with one segment - the watched repository `/o/:org/repos/:watch` and
// the retired manage page `/o/:org/repos/manage` (ADR-1137 section 9) - lead to the landing page (REVIEW.md "Every
// view in one place").
import { Navigate, useParams, type RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const ReposScreen = lazyScreen(() => import('./ReposScreen'), 'ReposScreen');
const AllReposScreen = lazyScreen(() => import('./ReposScreen'), 'AllReposScreen');
const MeasuringScreen = lazyScreen(() => import('./MeasuringScreen'), 'MeasuringScreen');
const AllMeasuringScreen = lazyScreen(() => import('./AllMeasuringScreen'), 'AllMeasuringScreen');
const AllNightsScreen = lazyScreen(() => import('./AllNightsScreen'), 'AllNightsScreen');
const AllGivenUpScreen = lazyScreen(() => import('./AllGivenUpScreen'), 'AllGivenUpScreen');
const RepoScreen = lazyScreen(() => import('./RepoScreen'), 'RepoScreen');
const RepoListScreen = lazyScreen(() => import('./RepoListScreen'), 'RepoListScreen');
const BranchListScreen = lazyScreen(() => import('./BranchListScreen'), 'BranchListScreen');

/** An address of before with one segment below `/repos`: replaced by the landing page. */
function FormerRepos() {
  const { org = '' } = useParams();
  return <Navigate to={`/o/${encodeURIComponent(org)}/repos`} replace />;
}

export const routes: RouteObject[] = [
  { path: '/o/:org/repos', element: <ReposScreen /> },
  { path: '/o/:org/repos/all', element: <AllReposScreen /> },
  { path: '/o/:org/repos/measuring', element: <MeasuringScreen /> },
  { path: '/o/:org/repos/measuring/runs/all', element: <AllMeasuringScreen /> },
  { path: '/o/:org/repos/measuring/nights/all', element: <AllNightsScreen /> },
  { path: '/o/:org/repos/measuring/given/all', element: <AllGivenUpScreen /> },
  { path: '/o/:org/repos/:owner/:name', element: <RepoScreen /> },
  { path: '/o/:org/repos/:owner/:name/pulls', element: <RepoListScreen /> },
  { path: '/o/:org/repos/:owner/:name/branches', element: <BranchListScreen /> },
  { path: '/o/:org/repos/:former', element: <FormerRepos /> },
];
