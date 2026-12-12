// The organization's task handling (ADR-1012, 06-web.md section 8.6), route `/o/:org/settings/task-handling`: a page
// of the category "Organization" (ADR-642), only while the hub has the feature `task_handling` on (the router leaves
// the route out otherwise, ADR-906 section 11).
import type { RouteObject } from 'react-router-dom';
import { TASK_HANDLING_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const TaskHandlingScreen = lazyScreen(() => import('./TaskHandlingScreen'), 'TaskHandlingScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/settings/task-handling', element: <TaskHandlingScreen />, handle: TASK_HANDLING_ROUTE },
];
