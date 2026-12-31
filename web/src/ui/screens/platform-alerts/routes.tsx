// The alert rules of the platform for platform admins (06-web.md section 7.6a, ADR-4754): one list page.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const PlatformAlertsScreen = lazyScreen(() => import('./PlatformAlertsScreen'), 'PlatformAlertsScreen');

export const routes: RouteObject[] = [{ path: '/platform/alerts', element: <PlatformAlertsScreen /> }];
