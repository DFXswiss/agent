// Home of an organization (06-web.md sections 2.4, 4.0 and 4.1), route `/o/:org`: the situation view with the
// first-task composer, loaded lazily like the other screens (the sign-in screen does not wait for its code), and its
// sub-pages `/o/:org/situation` with every task of one situation and `/o/:org/people` with every person of the view
// "By person" (calm pages, ADR-796).
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const HomeScreen = lazyScreen(() => import('./HomeScreen'), 'HomeScreen');
const HomeSituationScreen = lazyScreen(() => import('./HomeScreen'), 'HomeSituationScreen');
const HomePeopleScreen = lazyScreen(() => import('./people/PeopleScreen'), 'HomePeopleScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org', element: <HomeScreen /> },
  { path: '/o/:org/situation', element: <HomeSituationScreen /> },
  { path: '/o/:org/people', element: <HomePeopleScreen /> },
];
