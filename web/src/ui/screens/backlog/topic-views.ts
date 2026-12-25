// The view of a topic this package builds (ADR-906 sections 4 and 10; work package WM-21): the backlog with the sprints,
// below the topic shell at `/o/:org/topics/:topic/backlog` (`ui/work/topicViews.tsx`). The full list of a sprint and of
// the backlog proper are the routes of `routes.tsx`.
import { lazyScreen } from '../../lazy/screen';
import type { TopicView } from '../../work/topicViews';

export const topicViews: TopicView[] = [
  {
    id: 'backlog',
    // after the board (10), before the timeline (30)
    order: 20,
    path: 'backlog',
    labelKey: 'worknav.view.backlog',
    Screen: lazyScreen(() => import('./BacklogScreen'), 'BacklogScreen'),
  },
];
