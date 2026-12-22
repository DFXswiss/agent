// The view of a topic this package builds itself (ADR-906 section 10; work package WM-18): the summary, the index of the
// topic shell. Every other view of a topic is registered by the package that builds it, in its own
// `screens/<area>/topic-views.ts` (`ui/work/topicViews.tsx`).
import { lazyScreen } from '../../lazy/screen';
import type { TopicView } from '../../work/topicViews';

export const topicViews: TopicView[] = [
  {
    id: 'summary',
    order: 0,
    path: '',
    labelKey: 'worknav.view.summary',
    Screen: lazyScreen(() => import('./TopicSummary'), 'TopicSummary'),
  },
];
