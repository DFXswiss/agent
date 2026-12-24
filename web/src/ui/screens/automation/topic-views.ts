// The view of a topic this package builds (ADR-906 sections 8 and 10; work package WM-15a): the automation rules that
// act on the topic's tasks, below the topic shell at `/o/:org/topics/:topic/automation` (`ui/work/topicViews.tsx`). Its
// full list is the route of `routes.tsx`.
import { lazyScreen } from '../../lazy/screen';
import type { TopicView } from '../../work/topicViews';

export const topicViews: TopicView[] = [
  {
    id: 'automation',
    // after the board, the backlog, the timeline and the reports, before the settings (WM-19)
    order: 80,
    path: 'automation',
    labelKey: 'worknav.view.automation',
    Screen: lazyScreen(() => import('./RulesScreen'), 'TopicAutomationScreen'),
  },
];
