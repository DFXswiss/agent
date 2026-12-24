// The full list of the types a topic offers (ADR-906 sections 2 and 10, "Calm pages without an allow-list entry"; calm
// pages C3 and C4; work package WM-19b): `/o/:org/topics/:topic/settings/types`, below the topic's settings, whose
// view shows the first ten. The topic shell finds the topic and frames the page as it frames the views
// (`TopicShell.tsx`). A route of work management (`WORK_ROUTE`): while the hub has it off the address is the not-found
// page.
import type { RouteObject } from 'react-router-dom';
import { WORK_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const TopicShell = lazyScreen(() => import('../topics/TopicShell'), 'TopicShell');
const TopicTypesAllScreen = lazyScreen(() => import('./TopicSettingsScreen'), 'TopicTypesAllScreen');

export const routes: RouteObject[] = [
  {
    path: '/o/:org/topics/:topic/settings/types',
    element: <TopicShell />,
    handle: WORK_ROUTE,
    children: [{ index: true, element: <TopicTypesAllScreen />, handle: WORK_ROUTE }],
  },
];
