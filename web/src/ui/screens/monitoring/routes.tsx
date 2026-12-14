// Monitoring of an organization (06-web.md section 9.1), routes `/o/:org/monitoring` and the subpage of the entries not
// assigned to a listed device or VM, `/o/:org/monitoring/unassigned`, and - only while the hub has the device capacity
// charts on - the full list of "Who used how much", `/o/:org/monitoring/runner-usage`.
import type { RouteObject } from 'react-router-dom';
import { DEVICE_CAPACITY_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const MonitoringScreen = lazyScreen(() => import('./MonitoringScreen'), 'MonitoringScreen');
const UnassignedScreen = lazyScreen(() => import('./UnassignedScreen'), 'UnassignedScreen');
const RunnerUsageScreen = lazyScreen(() => import('./RunnerUsageScreen'), 'RunnerUsageScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/monitoring', element: <MonitoringScreen /> },
  { path: '/o/:org/monitoring/unassigned', element: <UnassignedScreen /> },
  { path: '/o/:org/monitoring/runner-usage', element: <RunnerUsageScreen />, handle: DEVICE_CAPACITY_ROUTE },
];
