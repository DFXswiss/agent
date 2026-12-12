// The page "Monitors" (ADR-940 P4, calm pages ADR-796): the landing page `/monitors` and its full list
// `/monitors/all` (right `user`); loaded lazily like the other screens.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const MonitorsScreen = lazyScreen(() => import('./MonitorsScreen'), 'MonitorsScreen');
const MonitorsAllScreen = lazyScreen(() => import('./MonitorsScreen'), 'MonitorsAllScreen');

export const routes: RouteObject[] = [
  { path: '/monitors', element: <MonitorsScreen /> },
  { path: '/monitors/all', element: <MonitorsAllScreen /> },
];
