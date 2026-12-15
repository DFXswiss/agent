// The public page of the offers and prices (06-web.md section 2.4b, KONZEPT E-84 point 8), route `/offers`
// (anonymous), linked from the landing page. Loaded lazily (06-web.md section 12.2).
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const OffersScreen = lazyScreen(() => import('./OffersScreen'), 'OffersScreen');

export const routes: RouteObject[] = [{ path: '/offers', element: <OffersScreen /> }];
