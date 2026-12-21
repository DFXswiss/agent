// The one entry "Pull Requests" of an organization (owner decision of 2026-12-19, ADR-1516 section 5): the landing page
// `/o/:org/pulls` is the open pull request overview of the organization's setting (ADR-1516 section 4), every
// repository of it is `/o/:org/pulls/repos` and one repository's open pull requests `/o/:org/pulls/repos/:owner/:name`,
// loaded lazily; a page of the category "Tasks" (ADR-642); no feature switch. The former addresses of the overview,
// `/o/:org/open-pulls` and `/o/:org/open-pulls/all`, are replaced by their addresses here, query and fragment kept. The
// pages of a workgroup (`/o/:org/w/:wg/pulls` and the default workgroup's sub-pages) stay in `../pulls/routes.tsx`.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const OpenPullsScreen = lazyScreen(() => import('./OpenPullsScreen'), 'OpenPullsScreen');
const AllOpenPullsScreen = lazyScreen(() => import('./OpenPullsScreen'), 'AllOpenPullsScreen');
const FormerOpenPulls = lazyScreen(() => import('./OpenPullsScreen'), 'FormerOpenPulls');
const FormerAllOpenPulls = lazyScreen(() => import('./OpenPullsScreen'), 'FormerAllOpenPulls');
const RepoPullsScreen = lazyScreen(() => import('./RepoPullsScreen'), 'RepoPullsScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/pulls', element: <OpenPullsScreen /> },
  { path: '/o/:org/pulls/repos', element: <AllOpenPullsScreen /> },
  { path: '/o/:org/pulls/repos/:owner/:name', element: <RepoPullsScreen /> },
  { path: '/o/:org/open-pulls', element: <FormerOpenPulls /> },
  { path: '/o/:org/open-pulls/all', element: <FormerAllOpenPulls /> },
];
