// Monitoring of an organization (06-web.md section 9.1), routes `/o/:org/monitoring` and the subpage of the entries not
// assigned to a listed device or VM, `/o/:org/monitoring/unassigned`.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const MonitoringScreen = lazyScreen(() => import('./MonitoringScreen'), 'MonitoringScreen');
const UnassignedScreen = lazyScreen(() => import('./UnassignedScreen'), 'UnassignedScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/monitoring', element: <MonitoringScreen /> },
  { path: '/o/:org/monitoring/unassigned', element: <UnassignedScreen /> },
];
