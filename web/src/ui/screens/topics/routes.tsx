// The navigation of work management (ADR-906 section 10; work package WM-18): the list of topics `/o/:org/topics` with
// its full list `/o/:org/topics/all`, and the shell of an open topic `/o/:org/topics/:topic` with the topic's views as
// its children (`ui/work/topicViews.tsx`). Every route is one of work management (`WORK_ROUTE`): while the hub has it
// off the router leaves them out and their addresses show the not-found page.
import type { RouteObject } from 'react-router-dom';
import { WORK_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';
import { topicViewRoutes, topicViews } from '../../work/topicViews';

const TopicsScreen = lazyScreen(() => import('./TopicsScreen'), 'TopicsScreen');
const TopicsAllScreen = lazyScreen(() => import('./TopicsScreen'), 'TopicsAllScreen');
const TopicShell = lazyScreen(() => import('./TopicShell'), 'TopicShell');

export const routes: RouteObject[] = [
  { path: '/o/:org/topics', element: <TopicsScreen />, handle: WORK_ROUTE },
  { path: '/o/:org/topics/all', element: <TopicsAllScreen />, handle: WORK_ROUTE },
  {
    path: '/o/:org/topics/:topic',
    element: <TopicShell />,
    handle: WORK_ROUTE,
    children: topicViewRoutes(topicViews()),
  },
];
