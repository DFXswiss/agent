// Home of an organization (06-web.md sections 2.4, 4.0 and 4.1), route `/o/:org`: the situation view with the
// first-task composer, loaded lazily like the other screens (the sign-in screen does not wait for its code), and its
// sub-pages `/o/:org/situation` with every task of one situation (below it `/organizations`: the other organizations
// with such tasks) and `/o/:org/people` with every person of the view "By person" (below it `/:person`: every open main
// agent of one person; calm pages, ADR-796), and `/o/:org/deploys` with every open deploy request that waits for
// the user (ADR-849 section 7), and `/o/:org/github-quota` with the free share of every GitHub identity of the platform
// (platform admins only). While the hub has the start page of net free on (`start_net_free`, ADR-1189) the
// route shows that page instead (`NetFreeScreen.tsx`, a chunk of its own); the sub-pages stay.
import type { RouteObject } from 'react-router-dom';
import { startNetFreeOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { lazyScreen } from '../../lazy/screen';
import { useAppEnv } from '../../shell/context';

const HomeScreen = lazyScreen(() => import('./HomeScreen'), 'HomeScreen');
const HomeNetFreeScreen = lazyScreen(() => import('./NetFreeScreen'), 'HomeNetFreeScreen');
const HomeSituationScreen = lazyScreen(() => import('./HomeScreen'), 'HomeSituationScreen');
const HomePeopleScreen = lazyScreen(() => import('./people/PeopleScreen'), 'HomePeopleScreen');
const HomePersonScreen = lazyScreen(() => import('./people/PersonAgentsScreen'), 'HomePersonScreen');
const HomeElsewhereScreen = lazyScreen(() => import('./ElsewhereScreen'), 'HomeElsewhereScreen');
const DeploysScreen = lazyScreen(() => import('./DeploysScreen'), 'DeploysScreen');
const GitHubQuotaScreen = lazyScreen(() => import('./GitHubQuotaScreen'), 'GitHubQuotaScreen');

/** The start page the hub's switch names: only the chosen one's chunk is loaded. */
export function StartScreen() {
  const { app } = useAppEnv();
  return useStore(startNetFreeOn, app.store) ? <HomeNetFreeScreen /> : <HomeScreen />;
}

export const routes: RouteObject[] = [
  { path: '/o/:org', element: <StartScreen /> },
  { path: '/o/:org/situation', element: <HomeSituationScreen /> },
  { path: '/o/:org/situation/organizations', element: <HomeElsewhereScreen /> },
  { path: '/o/:org/people', element: <HomePeopleScreen /> },
  { path: '/o/:org/people/:person', element: <HomePersonScreen /> },
  { path: '/o/:org/deploys', element: <DeploysScreen /> },
  { path: '/o/:org/github-quota', element: <GitHubQuotaScreen /> },
];
