// The hosted orchestrator's start page (ADR-320 section 1), route `/orchestrator`, loaded lazily like the other screens.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const OrchestratorScreen = lazyScreen(() => import('./OrchestratorScreen'), 'OrchestratorScreen');

export const routes: RouteObject[] = [{ path: '/orchestrator', element: <OrchestratorScreen /> }];
