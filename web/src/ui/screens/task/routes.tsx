// Task page (06-web.md section 2.4), route `/o/:org/t/:task`; the frame of WEB-04, extended by WEB-05. Below it the
// full list of the task's pull requests at a glance, `/o/:org/t/:task/pulls` (TASK-GLANCE, calm pages C4). The full
// list of the children of a task, `/o/:org/t/:task/children` (work management, WM-08, calm pages C4), is a route of the
// feature: the router leaves it out while the hub has work management off. The full to-do list of a task,
// `/o/:org/t/:task/todos` (pull-request-records.md, calm pages C4), is a route of the feature `task_todos`. The full
// list of its linked pull requests, `/o/:org/t/:task/pulls/linked`, those of the runs of the platform's own checks,
// `/o/:org/t/:task/ci`, of the checks of one run, `/o/:org/t/:task/ci/checks` (ADR-691), and of the checks that wait
// for a device, `/o/:org/t/:task/ci/waiting` (CI-WAITS), the full
// list of its links, `/o/:org/t/:task/links` (ADR-455 section 4, calm pages C4), and those of its custom fields,
// `/o/:org/t/:task/fields` (ADR-455 section 2), its labels, `/o/:org/t/:task/labels`, its waiting instructions,
// `/o/:org/t/:task/queue` (ADR-083 section 3), its operations, `/o/:org/t/:task/operations`, what one of them answered with,
// `/o/:org/t/:task/operations/:operation/result`, its sessions,
// `/o/:org/t/:task/sessions`, its costs per session and per person, `/o/:org/t/:task/charges` and
// `/o/:org/t/:task/charges/people`, its consumption per session and per work VM and test run,
// `/o/:org/t/:task/consumption/sessions` and `/o/:org/t/:task/consumption/machines`, its history, `/o/:org/t/:task/history`, and its whiteboard,
// `/o/:org/t/:task/whiteboard`, with the versions of an entry, `/o/:org/t/:task/whiteboard/:entry/history`, belong to
// every hub.
import type { RouteObject } from 'react-router-dom';
import { TODOS_ROUTE, WORK_ROUTE } from '../../../core/work/features';
import { lazyScreen } from '../../lazy/screen';

const TaskScreen = lazyScreen(() => import('./TaskScreen'), 'TaskScreen');
const GlancePullsScreen = lazyScreen(() => import('./glance/GlancePullsScreen'), 'GlancePullsScreen');
const TaskPullsScreen = lazyScreen(() => import('./TaskPullsScreen'), 'TaskPullsScreen');
const CiRunsScreen = lazyScreen(() => import('./CiScreen'), 'CiRunsScreen');
const CiChecksScreen = lazyScreen(() => import('./CiScreen'), 'CiChecksScreen');
const CiWaitingScreen = lazyScreen(() => import('./CiScreen'), 'CiWaitingScreen');
const LinksScreen = lazyScreen(() => import('./LinksScreen'), 'LinksScreen');
const PeopleScreen = lazyScreen(() => import('./PeopleScreen'), 'PeopleScreen');
const CustomFieldsScreen = lazyScreen(() => import('./CustomFieldsScreen'), 'CustomFieldsScreen');
const LabelsScreen = lazyScreen(() => import('./LabelsScreen'), 'LabelsScreen');
const QueueScreen = lazyScreen(() => import('./QueueScreen'), 'QueueScreen');
const OperationsScreen = lazyScreen(() => import('./OperationsScreen'), 'OperationsScreen');
const SessionsScreen = lazyScreen(() => import('./SessionsScreen'), 'SessionsScreen');
const ChargesScreen = lazyScreen(() => import('./ChargesScreen'), 'ChargesScreen');
const ChargesPeopleScreen = lazyScreen(() => import('./ChargesScreen'), 'ChargesPeopleScreen');
const ConsumptionSessionsScreen = lazyScreen(() => import('./ConsumptionScreen'), 'ConsumptionSessionsScreen');
const ConsumptionMachinesScreen = lazyScreen(() => import('./ConsumptionScreen'), 'ConsumptionMachinesScreen');
const BrowserRecordScreen = lazyScreen(() => import('./BrowserRecordScreen'), 'BrowserRecordScreen');
const ResultScreen = lazyScreen(() => import('./ResultScreen'), 'ResultScreen');
const FilesScreen = lazyScreen(() => import('./FilesScreen'), 'FilesScreen');
const HistoryScreen = lazyScreen(() => import('./HistoryScreen'), 'HistoryScreen');
const BoardScreen = lazyScreen(() => import('./BoardScreen'), 'BoardScreen');
const BoardVersionsScreen = lazyScreen(() => import('./BoardScreen'), 'BoardVersionsScreen');
const ChildrenScreen = lazyScreen(() => import('./work/ChildrenScreen'), 'ChildrenScreen');
const WatchersScreen = lazyScreen(() => import('./work/WatchersScreen'), 'WatchersScreen');
const WorkLogsScreen = lazyScreen(() => import('./work/WorkLogsScreen'), 'WorkLogsScreen');
const RuleRunsScreen = lazyScreen(() => import('./work/RuleRunsScreen'), 'RuleRunsScreen');
const TodosScreen = lazyScreen(() => import('./todos/TodosScreen'), 'TodosScreen');

export const routes: RouteObject[] = [
  { path: '/o/:org/t/:task', element: <TaskScreen /> },
  { path: '/o/:org/t/:task/pulls', element: <GlancePullsScreen /> },
  { path: '/o/:org/t/:task/pulls/linked', element: <TaskPullsScreen /> },
  { path: '/o/:org/t/:task/ci', element: <CiRunsScreen /> },
  { path: '/o/:org/t/:task/ci/checks', element: <CiChecksScreen /> },
  { path: '/o/:org/t/:task/ci/waiting', element: <CiWaitingScreen /> },
  { path: '/o/:org/t/:task/links', element: <LinksScreen /> },
  { path: '/o/:org/t/:task/fields', element: <CustomFieldsScreen /> },
  { path: '/o/:org/t/:task/labels', element: <LabelsScreen /> },
  { path: '/o/:org/t/:task/queue', element: <QueueScreen /> },
  { path: '/o/:org/t/:task/operations', element: <OperationsScreen /> },
  { path: '/o/:org/t/:task/operations/:operation/result', element: <ResultScreen /> },
  { path: '/o/:org/t/:task/sessions', element: <SessionsScreen /> },
  { path: '/o/:org/t/:task/charges', element: <ChargesScreen /> },
  { path: '/o/:org/t/:task/charges/people', element: <ChargesPeopleScreen /> },
  { path: '/o/:org/t/:task/consumption/sessions', element: <ConsumptionSessionsScreen /> },
  { path: '/o/:org/t/:task/consumption/machines', element: <ConsumptionMachinesScreen /> },
  { path: '/o/:org/t/:task/sessions/:session/record', element: <BrowserRecordScreen /> },
  { path: '/o/:org/t/:task/sessions/:session/files', element: <FilesScreen /> },
  { path: '/o/:org/t/:task/people', element: <PeopleScreen /> },
  { path: '/o/:org/t/:task/history', element: <HistoryScreen /> },
  { path: '/o/:org/t/:task/whiteboard', element: <BoardScreen /> },
  { path: '/o/:org/t/:task/whiteboard/:entry/history', element: <BoardVersionsScreen /> },
  { path: '/o/:org/t/:task/children', element: <ChildrenScreen />, handle: WORK_ROUTE },
  // the full lists of the watchers and of the work logs of a task (WM-17, calm pages C4), routes of the feature
  { path: '/o/:org/t/:task/watchers', element: <WatchersScreen />, handle: WORK_ROUTE },
  { path: '/o/:org/t/:task/worklogs', element: <WorkLogsScreen />, handle: WORK_ROUTE },
  // the full list of the runs of the rules on a task (WM-15b, calm pages C4), a route of the feature
  { path: '/o/:org/t/:task/rule-runs', element: <RuleRunsScreen />, handle: WORK_ROUTE },
  { path: '/o/:org/t/:task/todos', element: <TodosScreen />, handle: TODOS_ROUTE },
];
