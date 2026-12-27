// The overview page of a GitHub owner (ADR-2895): `/github/:owner`, and its lists of test runs, endpoints, ignored
// entries and ignored numbers per repository (right `user`; a locked or anonymous browser signs in first and comes
// back, `ui/shell/guard.ts`); loaded lazily like the other screens. A pull request's address has more parts
// (`github-pull/routes.tsx`).
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const OwnerScreen = lazyScreen(() => import('./OwnerScreen'), 'OwnerScreen');
const TestsScreen = lazyScreen(() => import('./EntriesScreen'), 'TestsScreen');
const EndpointsScreen = lazyScreen(() => import('./EntriesScreen'), 'EndpointsScreen');
const IgnoredScreen = lazyScreen(() => import('./EntriesScreen'), 'IgnoredScreen');
const ByRepoScreen = lazyScreen(() => import('./ByRepoScreen'), 'ByRepoScreen');

export const routes: RouteObject[] = [
  { path: '/github/:owner', element: <OwnerScreen /> },
  { path: '/github/:owner/tests', element: <TestsScreen /> },
  { path: '/github/:owner/endpoints', element: <EndpointsScreen /> },
  { path: '/github/:owner/ignored', element: <IgnoredScreen /> },
  { path: '/github/:owner/ignored-by-repo', element: <ByRepoScreen /> },
];
