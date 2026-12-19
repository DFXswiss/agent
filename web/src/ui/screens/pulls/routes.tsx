// The "Pull requests" pages of a workgroup (KOR-48, ADR-084; calm pages WP-6, ADR-796): the landing page of a workgroup
// `/o/:org/w/:wg/pulls`, and below it its full list `.../all`, every responsible person of the pull requests older than
// 24 hours `.../people` (PR-STALE-BY-PERSON) and its list of the merged pull requests whose reviews or fixes are pending
// `.../obligations` (ADR-1153), loaded lazily like the other screens. Since the owner's decision of 2026-12-19 these are
// secondary routes of the one entry "Pull Requests", whose landing page `/o/:org/pulls` is the organization's overview
// (`../open-pulls/routes.tsx`). The default workgroup's former addresses `/o/:org/pulls/all`, `/o/:org/pulls/people`
// and `/o/:org/pulls/obligations` lead to the same page of the default workgroup, query and fragment kept, so a link
// of before with its filters opens what it opened.
import { Navigate, useLocation, useParams, type RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';
import { useOrgView } from '../tasks/hooks';

const PullsScreen = lazyScreen(() => import('./PullsScreen'), 'PullsScreen');
const PullsAllScreen = lazyScreen(() => import('./PullsAllScreen'), 'PullsAllScreen');
const PullsPeopleScreen = lazyScreen(() => import('./PullsPeopleScreen'), 'PullsPeopleScreen');
const PullsObligationsScreen = lazyScreen(() => import('./PullsObligationsScreen'), 'PullsObligationsScreen');

/** A former address of the default workgroup's sub-page `page`: replaced by the same page of the default workgroup once
 *  the organization's verified log names it. */
function DefaultWorkgroup({ page }: { readonly page: 'all' | 'people' | 'obligations' }) {
  const { org = '' } = useParams();
  const { search, hash } = useLocation();
  const { state } = useOrgView(org);
  if (state === null) return <p className="p-4" data-testid="pulls.redirecting" />;
  const base = `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(state.defaultWg)}/pulls/${page}`;
  return <Navigate to={`${base}${search}${hash}`} replace />;
}

export const routes: RouteObject[] = [
  { path: '/o/:org/w/:wg/pulls', element: <PullsScreen /> },
  { path: '/o/:org/pulls/all', element: <DefaultWorkgroup page="all" /> },
  { path: '/o/:org/w/:wg/pulls/all', element: <PullsAllScreen /> },
  { path: '/o/:org/pulls/people', element: <DefaultWorkgroup page="people" /> },
  { path: '/o/:org/w/:wg/pulls/people', element: <PullsPeopleScreen /> },
  { path: '/o/:org/pulls/obligations', element: <DefaultWorkgroup page="obligations" /> },
  { path: '/o/:org/w/:wg/pulls/obligations', element: <PullsObligationsScreen /> },
];
