// The operations sources (06-web.md section 7.7): the list page `/platform/operations/sources`.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const PlatformOpsSourcesScreen = lazyScreen(() => import('./PlatformOpsSourcesScreen'), 'PlatformOpsSourcesScreen');

export const routes: RouteObject[] = [{ path: '/platform/operations/sources', element: <PlatformOpsSourcesScreen /> }];
