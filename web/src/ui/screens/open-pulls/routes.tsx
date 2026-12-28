// The one entry "Pull Requests" of an organization (owner decision of 2026-12-19, ADR-1516 section 5): the landing page
// `/o/:org/pulls` is the open pull request overview of the organization's setting (ADR-1516 section 4), every
// repository of it is `/o/:org/pulls/repos` and one repository's open pull requests `/o/:org/pulls/repos/:owner/:name`,
// loaded lazily; a page of the category "Tasks" (ADR-642). The former addresses of the overview,
// `/o/:org/open-pulls` and `/o/:org/open-pulls/all`, are replaced by their addresses here, query and fragment kept. The
// pages of a workgroup (`/o/:org/w/:wg/pulls` and the default workgroup's sub-pages) stay in `../pulls/routes.tsx`.
//
// While the hub has the feature `pulls_one_page` on (the owner's order of 2026-12-21, ADR-1516 sections 9 and 12),
// `/o/:org/pulls` is the one page of every view of the pull requests (`OnePullsPage.tsx`), each list with its first ten
// entries, and `/o/:org/pulls/open` the list page of every open pull request (`EveryOpenScreen.tsx`), the release ones
// with `?kind=release`. Without the feature the hub answers no such list, so that address leads to the landing page.
import { Navigate, useParams, type RouteObject } from 'react-router-dom';
import { pullsOnePageOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { lazyScreen } from '../../lazy/screen';
import { useAppEnv } from '../../shell/context';

const OpenPullsScreen = lazyScreen(() => import('./OpenPullsScreen'), 'OpenPullsScreen');
const OnePullsPage = lazyScreen(() => import('./OnePullsPage'), 'OnePullsPage');
const EveryOpenScreen = lazyScreen(() => import('./EveryOpenScreen'), 'EveryOpenScreen');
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

/** `/o/:org/pulls/open`: every open pull request while the feature is on, else the landing page. */
function EveryOpen() {
  const { org = '' } = useParams();
  return useOnePage() ? <EveryOpenScreen /> : <Navigate to={`/o/${encodeURIComponent(org)}/pulls`} replace />;
}

export const routes: RouteObject[] = [
  { path: '/o/:org/pulls', element: <PullsEntry /> },
  { path: '/o/:org/pulls/open', element: <EveryOpen /> },
  { path: '/o/:org/pulls/repos', element: <AllOpenPullsScreen /> },
  { path: '/o/:org/pulls/repos/:owner/:name', element: <RepoPullsScreen /> },
  { path: '/o/:org/open-pulls', element: <FormerOpenPulls /> },
  { path: '/o/:org/open-pulls/all', element: <FormerAllOpenPulls /> },
];
