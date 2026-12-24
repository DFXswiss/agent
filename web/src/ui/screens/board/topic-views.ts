// The view of a topic this package builds (ADR-906 sections 3 and 10; work package WM-20): the status board, below the
// topic shell at `/o/:org/topics/:topic/board` (`ui/work/topicViews.tsx`). The full list of a column and the list of the
// lanes are the routes of `routes.tsx`.
import { lazyScreen } from '../../lazy/screen';
import type { TopicView } from '../../work/topicViews';

export const topicViews: TopicView[] = [
  {
    id: 'board',
    // the first view after the summary: before the backlog (WM-21), the timeline (WM-22), the reports (WM-13) and the
    // settings (WM-19)
    order: 10,
    path: 'board',
    labelKey: 'worknav.view.board',
    Screen: lazyScreen(() => import('./BoardScreen'), 'BoardScreen'),
  },
];
