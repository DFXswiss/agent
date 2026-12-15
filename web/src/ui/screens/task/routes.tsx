// Task page (06-web.md section 2.4), route `/o/:org/t/:task`; the frame of WEB-04, extended by WEB-05. Below it the
// full list of the task's pull requests at a glance, `/o/:org/t/:task/pulls` (TASK-GLANCE, calm pages C4).
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const TaskScreen = lazyScreen(() => import('./TaskScreen'), 'TaskScreen');
const GlancePullsScreen = lazyScreen(() => import('./glance/GlancePullsScreen'), 'GlancePullsScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/t/:task', element: <TaskScreen /> },
  { path: '/o/:org/t/:task/pulls', element: <GlancePullsScreen /> },
];
