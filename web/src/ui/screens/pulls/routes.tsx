// The "Pull requests" pages of a workgroup (KOR-48, ADR-084; calm pages WP-6, ADR-796): the landing page of a workgroup
// `/o/:org/w/:wg/pulls`, and below it its full list `.../all`, every responsible person of the pull requests older than
// 24 hours `.../people` (PR-STALE-BY-PERSON) and its list of the merged pull requests whose reviews or fixes are pending
// `.../obligations` (ADR-1153), loaded lazily like the other screens; and every approval key of the person
// `.../release-keys` (ADR-1821 section 2), the full list of the card "Production release", which is no reduced view of the
// pull requests and so stands at its address whatever `pulls_one_page` says. Since the owner's decision of 2026-12-19 these are
// secondary routes of the one entry "Pull Requests", whose landing page `/o/:org/pulls` is the organization's overview
// (`../open-pulls/routes.tsx`). The default workgroup's former addresses `/o/:org/pulls/all`, `/o/:org/pulls/people`
// and `/o/:org/pulls/obligations` lead to the same page of the default workgroup, query and fragment kept, so a link
// of before with its filters opens what it opened.
//
// While the hub has the feature `pulls_one_page` on (the owner's order of 2026-12-21, ADR-1516 section 9), every one of
// the other addresses leads to the one page `/o/:org/pulls` with the workgroup in its query `wg` (the default workgroup for
// the addresses without `:wg`), the query kept (state, age, auto, sort, person) and the fragment of the section
// (`#list`, `#people`, `#obligations`; the landing page none), so no reduced view of the pull requests remains. A
// sub-page promises every pull request of its kind, so a filter its address does not name becomes `all`; the former
// landing page names none and gets the defaults of the one page (`core/pulls/filters.ts`).
import type { ReactNode } from 'react';
import { Navigate, useLocation, useParams, type RouteObject } from 'react-router-dom';
import { withEverything } from '../../../core/pulls/filters';
import { pullsAgeFilterActive, pullsOnePageOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { lazyScreen } from '../../lazy/screen';
import { useAppEnv } from '../../shell/context';
import { onePageAddress, type Section } from '../open-pulls/onePage';
import { useOrgView } from '../tasks/hooks';

const PullsScreen = lazyScreen(() => import('./PullsScreen'), 'PullsScreen');
const PullsAllScreen = lazyScreen(() => import('./PullsAllScreen'), 'PullsAllScreen');
const PullsPeopleScreen = lazyScreen(() => import('./PullsPeopleScreen'), 'PullsPeopleScreen');
const PullsObligationsScreen = lazyScreen(() => import('./PullsObligationsScreen'), 'PullsObligationsScreen');
const ReleaseKeysScreen = lazyScreen(() => import('./ReleaseKeysScreen'), 'ReleaseKeysScreen');

/** The section of the one page each sub-page leads to. */
const SECTION: Readonly<Record<'all' | 'people' | 'obligations', Section>> = {
  all: 'list',
  people: 'people',
  obligations: 'obligations',
};

/** While the one page is on, the address leads there (module comment); else `children`, the page of before. */
function OnePage({ section, children }: { readonly section: Section | null; readonly children: ReactNode }) {
  const { app } = useAppEnv();
  const on = useStore(pullsOnePageOn, app.store);
  return on ? <ToOnePage section={section} /> : <>{children}</>;
}

/** The redirect to the one page, once the workgroup is known (the default one from the organization's verified log). */
function ToOnePage({ section }: { readonly section: Section | null }) {
  const { org = '', wg } = useParams();
  const { search, hash } = useLocation();
  const { app } = useAppEnv();
  const aged = useStore(pullsAgeFilterActive, app.store);
  const { state } = useOrgView(org);
  const target = wg ?? state?.defaultWg;
  if (target === undefined) return <p className="p-4" data-testid="pulls.redirecting" />;
  const query = section === null ? search : withEverything(search, aged);
  return <Navigate to={onePageAddress(org, target, query, hash, section)} replace />;
}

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

/** The element of a sub-page `page`: `screen` (with `:wg`), or the default workgroup's former address without it. */
const sub = (page: 'all' | 'people' | 'obligations', screen?: ReactNode) => (
  <OnePage section={SECTION[page]}>{screen ?? <DefaultWorkgroup page={page} />}</OnePage>
);

export const routes: RouteObject[] = [
  {
    path: '/o/:org/w/:wg/pulls',
    element: (
      <OnePage section={null}>
        <PullsScreen />
      </OnePage>
    ),
  },
  { path: '/o/:org/pulls/all', element: sub('all') },
  { path: '/o/:org/w/:wg/pulls/all', element: sub('all', <PullsAllScreen />) },
  { path: '/o/:org/pulls/people', element: sub('people') },
  { path: '/o/:org/w/:wg/pulls/people', element: sub('people', <PullsPeopleScreen />) },
  { path: '/o/:org/pulls/obligations', element: sub('obligations') },
  { path: '/o/:org/w/:wg/pulls/obligations', element: sub('obligations', <PullsObligationsScreen />) },
  { path: '/o/:org/w/:wg/pulls/release-keys', element: <ReleaseKeysScreen /> },
];
