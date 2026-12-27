// The GitHub-shaped deep link of one pull request (PR-DEEP-LINK, 06-web.md sections 2.4 and 5.6b): `/github/:owner/
// :repo/pull/:number` opens the overview of exactly that pull request inside the app, its sub-page `.../all` every
// link of it, its sub-page `.../notes/:org` every note of tasks about it in one organization (ADR-2925), its sub-page
// `.../ci-starts/:wg` every start of checks of it in one workgroup
// (docs/platform/pull-request-records.md, "The comments end"), its sub-page `.../merge-history/:org/:wg` every
// transition of its newest merge by the hub in one workgroup (ADR-1660) and, for a release, its sub-pages
// `.../release/:org/:wg` everything it brings, `.../release-steps/:org/:wg` every step of its rollout and
// `.../release-sign/:org/:wg` the page it is approved on (ADR-1821) (right `user`; a locked or anonymous browser
// signs in first and comes back, `ui/shell/guard.ts`); loaded lazily like the other screens.
// The paths stay literals: the registries and the hub's route test read them from this file, and the screens' first
// load must not import the lookup (`DEEP_LINK_ROUTE` of `core/pulls/deeplink.ts` names the same path).
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const PullDeepLinkScreen = lazyScreen(() => import('./PullDeepLinkScreen'), 'PullDeepLinkScreen');
const PullDeepLinkAllScreen = lazyScreen(() => import('./PullDeepLinkScreen'), 'PullDeepLinkAllScreen');
const CiStartsAllScreen = lazyScreen(() => import('../../cistart/CiStartsAll'), 'CiStartsAllScreen');
const PullNotesAllScreen = lazyScreen(() => import('../../records/PullNotesAll'), 'PullNotesAllScreen');
const MergeHistoryAllScreen = lazyScreen(() => import('../../merges/MergeHistoryAll'), 'MergeHistoryAllScreen');
const ReleaseListAllScreen = lazyScreen(() => import('../../release/ReleaseListAll'), 'ReleaseListAllScreen');
const ReleaseSignScreen = lazyScreen(() => import('../../release/ReleaseSign'), 'ReleaseSignScreen');
const RolloutStepsAllScreen = lazyScreen(() => import('../../release/RolloutStepsAll'), 'RolloutStepsAllScreen');

export const routes: RouteObject[] = [
  { path: '/github/:owner/:repo/pull/:number', element: <PullDeepLinkScreen /> },
  { path: '/github/:owner/:repo/pull/:number/all', element: <PullDeepLinkAllScreen /> },
  { path: '/github/:owner/:repo/pull/:number/ci-starts/:wg', element: <CiStartsAllScreen /> },
  { path: '/github/:owner/:repo/pull/:number/notes/:org', element: <PullNotesAllScreen /> },
  { path: '/github/:owner/:repo/pull/:number/merge-history/:org/:wg', element: <MergeHistoryAllScreen /> },
  { path: '/github/:owner/:repo/pull/:number/release/:org/:wg', element: <ReleaseListAllScreen /> },
  { path: '/github/:owner/:repo/pull/:number/release-steps/:org/:wg', element: <RolloutStepsAllScreen /> },
  { path: '/github/:owner/:repo/pull/:number/release-sign/:org/:wg', element: <ReleaseSignScreen /> },
];
