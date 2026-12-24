// The full list of the timeline of a topic (ADR-906 sections 5 and 10, "Calm pages without an allow-list entry";
// calm pages C3 and C4; work package WM-22): `/o/:org/topics/:topic/timeline/all` - every epic of the topic with its
// span, and with `?parent=` every child of one epic -, below the timeline, whose landing page shows the first ten. The
// topic shell finds the topic and frames the page as it frames the views (`TopicShell.tsx`). A route of work management
// (`WORK_ROUTE`): while the hub has it off the address is the not-found page.
import type { RouteObject } from 'react-router-dom';
import { WORK_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const TopicShell = lazyScreen(() => import('../topics/TopicShell'), 'TopicShell');
const TimelineAllScreen = lazyScreen(() => import('./TimelineAllScreen'), 'TimelineAllScreen');

export const routes: RouteObject[] = [
  {
    path: '/o/:org/topics/:topic/timeline/all',
    element: <TopicShell />,
    handle: WORK_ROUTE,
    children: [{ index: true, element: <TimelineAllScreen />, handle: WORK_ROUTE }],
  },
];
