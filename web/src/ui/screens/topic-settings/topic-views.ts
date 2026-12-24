// The view of a topic this package builds (ADR-906 sections 1, 2 and 10; work package WM-19b): the settings, below the
// topic shell at `/o/:org/topics/:topic/settings` (`ui/work/topicViews.tsx`). The full list of its types is the route
// of `routes.tsx`.
import { lazyScreen } from '../../lazy/screen';
import type { TopicView } from '../../work/topicViews';

export const topicViews: TopicView[] = [
  {
    id: 'settings',
    // the last view of a topic, after the board, the backlog, the timeline and the reports
    order: 90,
    path: 'settings',
    labelKey: 'worknav.view.settings',
    Screen: lazyScreen(() => import('./TopicSettingsScreen'), 'TopicSettingsScreen'),
  },
];
