// The automation pages (ADR-906 sections 8 and 10; work package WM-15a): the organization's rules
// `/o/:org/settings/automation` with their full list, the page of one rule with the full list of its runs, and the full
// list of a topic's rules below the topic shell (the topic's view "Automation" is `topic-views.ts`). Every route is one
// of work management (`WORK_ROUTE`): while the hub has it off the router leaves them out and their addresses show the
// not-found page.
import type { RouteObject } from 'react-router-dom';
import { WORK_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const AutomationScreen = lazyScreen(() => import('./RulesScreen'), 'AutomationScreen');
const AutomationAllScreen = lazyScreen(() => import('./RulesScreen'), 'AutomationAllScreen');
const TopicAutomationAllScreen = lazyScreen(() => import('./RulesScreen'), 'TopicAutomationAllScreen');
const RuleScreen = lazyScreen(() => import('./RuleScreen'), 'RuleScreen');
const RuleRunsScreen = lazyScreen(() => import('./RuleScreen'), 'RuleRunsScreen');
const TopicShell = lazyScreen(() => import('../topics/TopicShell'), 'TopicShell');

export const routes: RouteObject[] = [
  { path: '/o/:org/settings/automation', element: <AutomationScreen />, handle: WORK_ROUTE },
  { path: '/o/:org/settings/automation/all', element: <AutomationAllScreen />, handle: WORK_ROUTE },
  { path: '/o/:org/settings/automation/rules/:rule', element: <RuleScreen />, handle: WORK_ROUTE },
  { path: '/o/:org/settings/automation/rules/:rule/runs', element: <RuleRunsScreen />, handle: WORK_ROUTE },
  {
    path: '/o/:org/topics/:topic/automation/all',
    element: <TopicShell />,
    handle: WORK_ROUTE,
    children: [{ index: true, element: <TopicAutomationAllScreen />, handle: WORK_ROUTE }],
  },
];
