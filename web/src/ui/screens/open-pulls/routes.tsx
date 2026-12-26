// The one entry "Pull Requests" of an organization (owner decision of 2026-12-19, ADR-1516 section 5): the landing page
// `/o/:org/pulls` is the open pull request overview of the organization's setting (ADR-1516 section 4), every
// repository of it is `/o/:org/pulls/repos` and one repository's open pull requests `/o/:org/pulls/repos/:owner/:name`,
// loaded lazily; a page of the category "Tasks" (ADR-642). The former addresses of the overview,
// `/o/:org/open-pulls` and `/o/:org/open-pulls/all`, are replaced by their addresses here, query and fragment kept. The
// pages of a workgroup (`/o/:org/w/:wg/pulls` and the default workgroup's sub-pages) stay in `../pulls/routes.tsx`.
//
// While the hub has the feature `pulls_one_page` on (the owner's order of 2026-12-21, ADR-1516 section 9),
// `/o/:org/pulls` is the one complete page of every view of the pull requests (`OnePullsPage.tsx`), and
// `/o/:org/pulls/repos` leads to its section `#repos`, query kept and a filter it does not name set to `all`, because it
// promises every repository's whole count and the page has defaults (`core/pulls/filters.ts`); one repository's page
// stays as it is.
import { Navigate, useLocation, useParams, type RouteObject } from 'react-router-dom';
import { withEverything } from '../../../core/pulls/filters';
import { pullsAgeFilterActive, pullsOnePageOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { lazyScreen } from '../../lazy/screen';
import { useAppEnv } from '../../shell/context';
import { onePageAddress } from './onePage';

const OpenPullsScreen = lazyScreen(() => import('./OpenPullsScreen'), 'OpenPullsScreen');
const OnePullsPage = lazyScreen(() => import('./OnePullsPage'), 'OnePullsPage');
const AllOpenPullsScreen = lazyScreen(() => import('./OpenPullsScreen'), 'AllOpenPullsScreen');
const FormerOpenPulls = lazyScreen(() => import('./OpenPullsScreen'), 'FormerOpenPulls');
const FormerAllOpenPulls = lazyScreen(() => import('./OpenPullsScreen'), 'FormerAllOpenPulls');
const RepoPullsScreen = lazyScreen(() => import('./RepoPullsScreen'), 'RepoPullsScreen');

/** Whether the hub has the one page on (the feature `pulls_one_page`). */
function useOnePage(): boolean {
  const { app } = useAppEnv();
  return useStore(pullsOnePageOn, app.store);
}

/** `/o/:org/pulls`: the one page while the feature is on, else the overview of before. */
function PullsEntry() {
  return useOnePage() ? <OnePullsPage /> : <OpenPullsScreen />;
}

/** `/o/:org/pulls/repos`: the section `#repos` of the one page while the feature is on, else the sub-page of before. */
function AllRepos() {
  const { org = '' } = useParams();
  const { search, hash } = useLocation();
  const { app } = useAppEnv();
  const aged = useStore(pullsAgeFilterActive, app.store);
  if (!useOnePage()) return <AllOpenPullsScreen />;
  return <Navigate to={onePageAddress(org, null, withEverything(search, aged), hash, 'repos')} replace />;
}

export const routes: RouteObject[] = [
  { path: '/o/:org/pulls', element: <PullsEntry /> },
  { path: '/o/:org/pulls/repos', element: <AllRepos /> },
  { path: '/o/:org/pulls/repos/:owner/:name', element: <RepoPullsScreen /> },
  { path: '/o/:org/open-pulls', element: <FormerOpenPulls /> },
  { path: '/o/:org/open-pulls/all', element: <FormerAllOpenPulls /> },
];
