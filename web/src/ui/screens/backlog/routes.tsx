// The sub-pages of the backlog of a topic (ADR-906 sections 4 and 10, "Calm pages without an allow-list entry"; calm
// pages C3 and C4; work package WM-21): `/o/:org/topics/:topic/backlog/sprints/:sprint` - every task of one sprint, whose
// backlog shows the first three - and `/o/:org/topics/:topic/backlog/tasks` - every task of the backlog proper, whose
// backlog shows the first ten. The topic shell finds the topic and frames the pages as it frames the views
// (`TopicShell.tsx`). Routes of work management (`WORK_ROUTE`): while the hub has it off the addresses are the not-found
// page.
import type { RouteObject } from 'react-router-dom';
import { WORK_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const TopicShell = lazyScreen(() => import('../topics/TopicShell'), 'TopicShell');
const BacklogPartScreen = lazyScreen(() => import('./BacklogPartScreen'), 'BacklogPartScreen');

export const routes: RouteObject[] = [
  {
    path: '/o/:org/topics/:topic/backlog/sprints/:sprint',
    element: <TopicShell />,
    handle: WORK_ROUTE,
    children: [{ index: true, element: <BacklogPartScreen />, handle: WORK_ROUTE }],
  },
  {
    path: '/o/:org/topics/:topic/backlog/tasks',
    element: <TopicShell />,
    handle: WORK_ROUTE,
    children: [{ index: true, element: <BacklogPartScreen />, handle: WORK_ROUTE }],
  },
];
