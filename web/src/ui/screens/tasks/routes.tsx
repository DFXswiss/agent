// The task pages (06-web.md sections 2.4, 5.1 and 5.1a), calm pages with a landing page and the sub-page of its full
// list each (ADR-796): the tasks of a workgroup, `/o/:org/w/:wg` and `/o/:org/w/:wg/all`, and the tasks of every
// readable workgroup (KOR-32, ADR-108), `/o/:org/tasks` and `/o/:org/tasks/all`.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const OverviewScreen = lazyScreen(() => import('./OverviewScreen'), 'OverviewScreen');
const TasksLandingScreen = lazyScreen(() => import('./TasksLandingScreen'), 'TasksLandingScreen');
const TaskListScreen = lazyScreen(() => import('./TaskListScreen'), 'TaskListScreen');
const TaskListAllScreen = lazyScreen(() => import('./TaskListScreen'), 'TaskListAllScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/w/:wg', element: <TaskListScreen /> },
  { path: '/o/:org/w/:wg/all', element: <TaskListAllScreen /> },
  { path: '/o/:org/tasks', element: <TasksLandingScreen /> },
  { path: '/o/:org/tasks/all', element: <OverviewScreen /> },
];
