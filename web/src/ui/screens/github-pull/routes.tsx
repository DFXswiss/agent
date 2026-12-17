// The GitHub-shaped deep link of one pull request (PR-DEEP-LINK, 06-web.md sections 2.4 and 5.6b): `/github/:owner/
// :repo/pull/:number` opens the overview of exactly that pull request inside the app (right `user`; a locked or
// anonymous browser signs in first and comes back, `ui/shell/guard.ts`); loaded lazily like the other screens.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const PullDeepLinkScreen = lazyScreen(() => import('./PullDeepLinkScreen'), 'PullDeepLinkScreen');

export const routes: RouteObject[] = [{ path: '/github/:owner/:repo/pull/:number', element: <PullDeepLinkScreen /> }];
