// The task pages (06-web.md sections 2.4, 5.1 and 5.1a): the tasks of a workgroup, `/o/:org/w/:wg` and
// `/o/:org/w/:wg/all` (a landing page and the sub-page of its full list, ADR-796), and the tasks of every readable
// workgroup (KOR-32, ADR-108): the one Tasks page of the DFX Work design (the prototype's README: "the same Tasks
// page"), at `/o/:org/tasks` and at `/o/:org/tasks/all`, the address of its full list of before, so links keep working.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const OverviewScreen = lazyScreen(() => import('./OverviewScreen'), 'OverviewScreen');
const TaskListScreen = lazyScreen(() => import('./TaskListScreen'), 'TaskListScreen');
const TaskListAllScreen = lazyScreen(() => import('./TaskListScreen'), 'TaskListAllScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/w/:wg', element: <TaskListScreen /> },
  { path: '/o/:org/w/:wg/all', element: <TaskListAllScreen /> },
  { path: '/o/:org/tasks', element: <OverviewScreen /> },
  { path: '/o/:org/tasks/all', element: <OverviewScreen /> },
];
