// The sub-pages of the status board of a topic (ADR-906 sections 3 and 10, "Calm pages without an allow-list entry";
// calm pages C3 and C4; work package WM-20): `/o/:org/topics/:topic/board/columns/:column` - every card of one column,
// whose board shows the first ten - and `/o/:org/topics/:topic/board/lanes` - every lane of the board's swimlane, whose
// board shows the first ten. The topic shell finds the topic and frames the pages as it frames the views
// (`TopicShell.tsx`). Routes of work management (`WORK_ROUTE`): while the hub has it off the addresses are the not-found
// page.
import type { RouteObject } from 'react-router-dom';
import { WORK_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const TopicShell = lazyScreen(() => import('../topics/TopicShell'), 'TopicShell');
const BoardColumnScreen = lazyScreen(() => import('./BoardColumnScreen'), 'BoardColumnScreen');
const BoardLanesScreen = lazyScreen(() => import('./BoardLanesScreen'), 'BoardLanesScreen');

export const routes: RouteObject[] = [
  {
    path: '/o/:org/topics/:topic/board/columns/:column',
    element: <TopicShell />,
    handle: WORK_ROUTE,
    children: [{ index: true, element: <BoardColumnScreen />, handle: WORK_ROUTE }],
  },
  {
    path: '/o/:org/topics/:topic/board/lanes',
    element: <TopicShell />,
    handle: WORK_ROUTE,
    children: [{ index: true, element: <BoardLanesScreen />, handle: WORK_ROUTE }],
  },
];
