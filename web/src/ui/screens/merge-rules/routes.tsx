// When the hub merges (ADR-1153, amendment of 2026-12-26), route `/o/:org/settings/merge-rules`: a page of the category
// "Organization" (ADR-642); no feature switch (the hub's routes have none).
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const MergeRulesScreen = lazyScreen(() => import('./MergeRulesScreen'), 'MergeRulesScreen');

const MergeRulesAllScreen = lazyScreen(() => import('./MergeRulesScreen'), 'MergeRulesAllScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/settings/merge-rules', element: <MergeRulesScreen /> },
  { path: '/o/:org/settings/merge-rules/all', element: <MergeRulesAllScreen /> },
];
