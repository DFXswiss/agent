// The "Pull requests" pages of a workgroup (KOR-48, ADR-084; calm pages WP-6, ADR-796): the landing page of a workgroup
// `/o/:org/w/:wg/pulls`, and below it its full list `.../all`, every responsible person of its pull requests
// `.../people` (PR-STALE-BY-PERSON) and its list of the merged pull requests whose reviews or fixes are pending
// `.../obligations` (ADR-1153), loaded lazily like the other screens; and every approval key of the person
// `.../release-keys` (ADR-1821 section 2), the full list of the card "Production release", which is no list of pull
// requests and stands at its address whatever `pulls_one_page` says. Since the owner's decision of 2026-12-19 these are
// secondary routes of the one entry "Pull Requests", whose landing page `/o/:org/pulls` is the organization's overview
// (`../open-pulls/routes.tsx`). The default workgroup's former addresses `/o/:org/pulls/all`, `/o/:org/pulls/people`
// and `/o/:org/pulls/obligations` lead to the same page of the default workgroup, query and fragment kept, so a link
// of before with its filters opens what it opened.
//
// While the hub has the feature `pulls_one_page` on (ADR-1516 sections 9 and 12) the landing page of a workgroup leads
// to the one page `/o/:org/pulls` with the workgroup in its query `wg`, the query and the fragment kept, and the three
// sub-pages are the list pages its "Show all {n}" leads to (`PullsHubLists.tsx`). They have no defaults: an address
// that names no person and no age shows everything.
import { Navigate, useLocation, useParams, type RouteObject } from 'react-router-dom';
import { pullsOnePageOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { lazyScreen } from '../../lazy/screen';
import { useAppEnv } from '../../shell/context';
import { onePageAddress, sectionOf } from '../open-pulls/onePage';
import { useOrgView } from '../tasks/hooks';
import type { PullsPage } from './parts';

const PullsScreen = lazyScreen(() => import('./PullsScreen'), 'PullsScreen');
const PullsAllScreen = lazyScreen(() => import('./PullsAllScreen'), 'PullsAllScreen');
const PullsPeopleScreen = lazyScreen(() => import('./PullsPeopleScreen'), 'PullsPeopleScreen');
const PullsObligationsScreen = lazyScreen(() => import('./PullsObligationsScreen'), 'PullsObligationsScreen');
const ReleaseKeysScreen = lazyScreen(() => import('./ReleaseKeysScreen'), 'ReleaseKeysScreen');

/** The landing page of a workgroup: the one page with that workgroup while the feature is on, else the page of before. */
function Landing() {
  const { org = '', wg = '' } = useParams();
  const { search, hash } = useLocation();
  const { app } = useAppEnv();
  const on = useStore(pullsOnePageOn, app.store);
  return on ? <Navigate to={onePageAddress(org, wg, search, hash, sectionOf(hash))} replace /> : <PullsScreen />;
}

/** A former address of the default workgroup's sub-page `page`: replaced by the same page of the default workgroup once
 *  the organization's verified log names it. */
function DefaultWorkgroup({ page }: { readonly page: PullsPage }) {
  const { org = '' } = useParams();
  const { search, hash } = useLocation();
  const { state } = useOrgView(org);
  if (state === null) return <p className="p-4" data-testid="pulls.redirecting" />;
  const base = `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(state.defaultWg)}/pulls/${page}`;
  return <Navigate to={`${base}${search}${hash}`} replace />;
}

export const routes: RouteObject[] = [
  { path: '/o/:org/w/:wg/pulls', element: <Landing /> },
  { path: '/o/:org/pulls/all', element: <DefaultWorkgroup page="all" /> },
  { path: '/o/:org/w/:wg/pulls/all', element: <PullsAllScreen /> },
  { path: '/o/:org/pulls/people', element: <DefaultWorkgroup page="people" /> },
  { path: '/o/:org/w/:wg/pulls/people', element: <PullsPeopleScreen /> },
  { path: '/o/:org/pulls/obligations', element: <DefaultWorkgroup page="obligations" /> },
  { path: '/o/:org/w/:wg/pulls/obligations', element: <PullsObligationsScreen /> },
  { path: '/o/:org/w/:wg/pulls/release-keys', element: <ReleaseKeysScreen /> },
];
