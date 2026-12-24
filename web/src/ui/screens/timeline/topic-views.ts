// The view of a topic this package builds (ADR-906 sections 5 and 10; work package WM-22): the timeline, below the
// topic shell at `/o/:org/topics/:topic/timeline` (`ui/work/topicViews.tsx`). Its full list is the route of
// `routes.tsx`.
import { lazyScreen } from '../../lazy/screen';
import type { TopicView } from '../../work/topicViews';

export const topicViews: TopicView[] = [
  {
    id: 'timeline',
    // after the board (WM-20) and the backlog (WM-21), before the reports (WM-13) and the settings (WM-19)
    order: 30,
    path: 'timeline',
    labelKey: 'worknav.view.timeline',
    Screen: lazyScreen(() => import('./TimelineScreen'), 'TimelineScreen'),
  },
];
