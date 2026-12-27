// The feature switches of the hub in the web client (ADR-906 section 11; work package WM-01). The hub is the switch:
// its versioned file names per environment which features are on, and `GET /v1/config` publishes the result as
// `features`. The client reads it from the checked hub configuration and holds no switch of its own - nothing in a
// build, in the browser's storage or in a setting (KONZEPT E-50) - so a feature is on only where the hub says `true`:
// an older hub that sends no `features`, an unknown feature and any other value are off.
//
// Work management is the first feature. While it is off the client shows none of its entry points:
// - a navigation entry of it names `hidden: workManagementOff` (`ui/nav.ts`);
// - a route of it names `handle: WORK_ROUTE`, and the router leaves such a route out (`ui/router.tsx`), so its
//   address shows the not-found page and its chunk is never loaded;
// - a header action or another control of it asks `workManagementOn` with the store.
import type { PlatformConfig } from '../config/check';
import { isRecord } from '../registry';
import type { StoreState } from '../store';

export const WORK_MANAGEMENT = 'work_management';

/** Whether the hub's configuration has `feature` switched on: only the hub's own `true`. */
export function featureOn(config: PlatformConfig | null, feature: string): boolean {
  const features: unknown = config?.features;
  return isRecord(features) && Object.hasOwn(features, feature) && features[feature] === true;
}

/** Asks whether a feature is on (the router's question for every route that names one). */
export type FeatureCheck = (feature: string) => boolean;

/** The check of one hub configuration. */
export function featureCheck(config: PlatformConfig | null): FeatureCheck {
  return (feature) => featureOn(config, feature);
}

/** Whether this hub has work management switched on. */
export const workManagementOn = (state: StoreState): boolean => featureOn(state.config.config, WORK_MANAGEMENT);

/** `hidden` of a navigation entry of work management: hidden while the hub has it switched off. */
export const workManagementOff = (state: StoreState): boolean => !workManagementOn(state);

/** An admin's private organization uses the accesses of the organizations its owner is an active admin of (ADR-1907):
 *  on, the choice of the organizations a subscription is shared with says that a release to an organization also
 *  serves the private organization of each of its admins (`AdminPrivateNote`). */
export const ADMIN_PRIVATE_ACCESSES = 'admin_private_accesses';

/** The token use per hour of a whole workspace on "My subscriptions" (ADR-896 section 8): on, the bar chart "Token use
 *  per hour" reads `GET /v1/orgs/{org}/usage/hours` of the active organization (`TokenUseChart`). */
export const WORKSPACE_USAGE = 'workspace_usage';

/** Whether this hub has the token use of a whole workspace switched on. */
export const workspaceUsageOn = (state: StoreState): boolean => featureOn(state.config.config, WORKSPACE_USAGE);

/** What a route of a feature carries as its `handle`. */
export interface FeatureHandle {
  readonly feature: string;
}

/** The `handle` of every route of work management. */
export const WORK_ROUTE: FeatureHandle = { feature: WORK_MANAGEMENT };

/** The task handling (ADR-1012, `core/tasks/handling.ts`): the second feature, gated the same way. */
export const TASK_HANDLING = 'task_handling';

/** Whether this hub has the task handling switched on. */
export const taskHandlingOn = (state: StoreState): boolean => featureOn(state.config.config, TASK_HANDLING);

/** `hidden` of a navigation entry of the task handling: hidden while the hub has it switched off. */
export const taskHandlingOff = (state: StoreState): boolean => !taskHandlingOn(state);

/** The `handle` of every route of the task handling. */
export const TASK_HANDLING_ROUTE: FeatureHandle = { feature: TASK_HANDLING };

/** The merges of the hub, merge grants and the merge freeze (ADR-1660, contracts/changes/HUB-MERGE-REQUESTS.md):
 *  the section "Merge by the hub" of a pull request's page and the section "Merge grants" of a workgroup's
 *  settings; both are hidden while the hub has the switch off, and no new route is behind it. */
export const MERGE_REQUESTS = 'merge_requests';

/** Whether this hub has merge requests switched on. */
export const mergeRequestsOn = (state: StoreState): boolean => featureOn(state.config.config, MERGE_REQUESTS);

/** The start of the heavy checks of a head as a platform action (pull-request-records.md, "The comments end"): the
 *  pull request page offers it only while the hub has the switch on. */
export const CI_START_ACTION = 'ci_start_action';

/** Whether this hub has the start of heavy checks switched on. */
export const ciStartOn = (state: StoreState): boolean => featureOn(state.config.config, CI_START_ACTION);

/** Milestones (ADR-1049 section 10): a switch of its own, not part of work management. */
export const MILESTONES = 'milestones';

/** Whether this hub has milestones switched on. */
export const milestonesOn = (state: StoreState): boolean => featureOn(state.config.config, MILESTONES);

/** `hidden` of the navigation entry of milestones: hidden while the hub has them switched off. */
export const milestonesOff = (state: StoreState): boolean => !milestonesOn(state);

/** The `handle` of every route of milestones. */
export const MILESTONE_ROUTE: FeatureHandle = { feature: MILESTONES };

/** The cost monitoring of an organization (ADR-1010): its routes `/o/:org/costs…` and the navigation entry "Costs". */
export const COST_MONITORING = 'cost_monitoring';

/** Whether this hub has the cost monitoring switched on. */
export const costMonitoringOn = (state: StoreState): boolean => featureOn(state.config.config, COST_MONITORING);

/** `hidden` of the navigation entry "Costs": hidden while the hub has the cost monitoring switched off. */
export const costMonitoringOff = (state: StoreState): boolean => !costMonitoringOn(state);

/** The `handle` of every route of the cost monitoring. */
export const COST_ROUTE: FeatureHandle = { feature: COST_MONITORING };

/** The AI value overview of an organization (ADR-1164 section 6): its routes `/o/:org/costs/value…` and the navigation
 *  entry "AI value". A switch of its own: it does not depend on `cost_monitoring`. */
export const AI_VALUE = 'ai_value';

/** Whether this hub has the AI value overview switched on. */
export const aiValueOn = (state: StoreState): boolean => featureOn(state.config.config, AI_VALUE);

/** `hidden` of the navigation entry "AI value": hidden while the hub has the AI value overview switched off. */
export const aiValueOff = (state: StoreState): boolean => !aiValueOn(state);

/** The `handle` of every route of the AI value overview. */
export const AI_VALUE_ROUTE: FeatureHandle = { feature: AI_VALUE };

/** The device capacity charts of the monitoring page (08-monitoring.md section 6.3): the free device capacity over time
 *  and the runner capacity per person, both shown only where the hub has them on. The page asks
 *  `deviceCapacityChartsOn` of `core/monitoring/capacity.ts`, which loads with the page, not with the first load of the
 *  app (06-web.md section 12.2); only the name and the route's `handle` are here, for the router. */
export const DEVICE_CAPACITY_CHARTS = 'device_capacity_charts';

/** The `handle` of every route of the device capacity charts. */
export const DEVICE_CAPACITY_ROUTE: FeatureHandle = { feature: DEVICE_CAPACITY_CHARTS };

/** Direct messages between members of an organization (ADR-1050 section 6): the same three entry points - a navigation
 *  entry with `hidden: directMessagesOff`, routes with `handle: DIRECT_ROUTE` and controls that ask
 *  `directMessagesOn`. */
export const DIRECT_MESSAGES = 'direct_messages';

/** Whether this hub has direct messages switched on. */
export const directMessagesOn = (state: StoreState): boolean => featureOn(state.config.config, DIRECT_MESSAGES);

/** `hidden` of the navigation entry of direct messages: hidden while the hub has them switched off. */
export const directMessagesOff = (state: StoreState): boolean => !directMessagesOn(state);

/** The `handle` of every route of direct messages. */
export const DIRECT_ROUTE: FeatureHandle = { feature: DIRECT_MESSAGES };

/** The automatic resolution of merge conflicts of task pull requests (ADR-1088 section 1): the pull request view shows
 *  its line and switch, and the chat its instruction line, only while the hub has it on. */
export const AUTO_FIX_CONFLICTS = 'auto_fix_conflicts';

/** Whether this hub has the automatic resolution of merge conflicts switched on. */
export const autoFixOn = (state: StoreState): boolean => featureOn(state.config.config, AUTO_FIX_CONFLICTS);

/** The pause of tasks by their urgency while the free subscription quota is low (ADR-1148 section 9): on, the task page
 *  shows the hold the hub names (`UrgencyHoldLine`) and "My subscriptions" how many tasks it holds (`UrgencyHoldsLine`);
 *  off, the hub names neither and the client shows nothing of it. */
export const URGENCY_QUOTA_PAUSE = 'urgency_quota_pause';

/** Whether this hub has the pause by urgency switched on. */
export const urgencyQuotaPauseOn = (state: StoreState): boolean => featureOn(state.config.config, URGENCY_QUOTA_PAUSE);

/** The start page of net free (06-web.md section 4.0, ADR-1189): on, the start page `/o/:org` shows the figure "Net
 *  free (DFX Workspace)" and its course over time from the components of "My subscriptions", the chart in its compact
 *  form, and the overview of the tasks as the hub's numbers per situation without a single task
 *  (`ui/screens/home/NetFreeScreen.tsx`); the badge of the decisions waiting for the user moves from "Home" to "Tasks"
 *  (`ui/screens/home/Badge.tsx`). Off, the start page is the situation view of before (`HomeScreen.tsx`). */
export const START_NET_FREE = 'start_net_free';

/** Whether this hub has the start page of net free switched on. */
export const startNetFreeOn = (state: StoreState): boolean => featureOn(state.config.config, START_NET_FREE);

/** The open pull requests older than 24 hours per responsible person (PR-STALE-BY-PERSON): on, the hub names the person
 *  of every row of a pull-request list, so the filter "Responsible" offers no "nobody" (`ui/screens/pulls`). */
export const PULLS_STALE_BY_PERSON = 'pulls_stale_by_person';

/** The one complete page "Pull Requests" (ADR-1516 section 9, contracts/changes/PULLS-ONE-PAGE.md): on, `/o/:org/pulls`
 *  shows every view of the pull requests of the organization and of a chosen workgroup on one page
 *  (`ui/screens/open-pulls/OnePullsPage.tsx`), the pages of a workgroup lead there, and the page's responsible person
 *  reaches the hub as the query `person` of the workgroup's links. Off, every page is as before. */
export const PULLS_ONE_PAGE = 'pulls_one_page';

/** Whether this hub has the one complete page "Pull Requests" switched on. */
export const pullsOnePageOn = (state: StoreState): boolean => featureOn(state.config.config, PULLS_ONE_PAGE);

/** The age filter of the one page "Pull Requests" (ADR-1516 section 11, contracts/changes/PULLS-AGE-FILTER.md): on, the
 *  filter at the top of `/o/:org/pulls` also offers the age (All, > 24h, > 3d, > 7d), which reaches every read of the
 *  page as the query `age`, and the figure "Older than 24 h" leaves the page. Off, the page is as before. */
export const PULLS_AGE_FILTER = 'pulls_age_filter';

/** Whether this hub has the age filter of the one page "Pull Requests" switched on. */
export const pullsAgeFilterOn = (state: StoreState): boolean => featureOn(state.config.config, PULLS_AGE_FILTER);

/** Whether the age filter acts: it belongs to the one page, so it needs both `pulls_one_page` and `pulls_age_filter`.
 *  With the one page off, the former pages (the landing page, the page of one repository) show no age control and send
 *  no `age`, whatever the address says (ADR-1516 section 11). */
export const pullsAgeFilterActive = (state: StoreState): boolean => pullsOnePageOn(state) && pullsAgeFilterOn(state);

/** The working mode `coordinator` as the chosen default of a new task (ADR-1417 addendum "The chosen default",
 *  contracts/changes/COORDINATOR-DEFAULT.md): on, the field "Working modes" of the composer starts with `coordinator`
 *  ticked while the hub offers it, the person may untick it, and the ticked mode goes with the task as that person's
 *  choice (`ui/composer/Composer.tsx`). Off, the field starts empty. */
export const COORDINATOR_DEFAULT = 'coordinator_default';

/** Whether this hub has the coordinator as the chosen default of a new task switched on. */
export const coordinatorDefaultOn = (state: StoreState): boolean => featureOn(state.config.config, COORDINATOR_DEFAULT);

/** The records of a pull request (docs/platform/pull-request-records.md, "The page"): on, the page
 *  `/github/:owner/:repo/pull/:number` shows per organization that links the pull request the reviews of its head, the
 *  other records of the head and the earlier heads (`ui/records/PullRecords.tsx`). Off, the page is as before; no new
 *  route is behind it. */
export const PULL_RECORDS = 'pull_records';

/** Whether this hub has the records of a pull request switched on. */
export const pullRecordsOn = (state: StoreState): boolean => featureOn(state.config.config, PULL_RECORDS);

/** The records of the pull requests outside the core repositories (docs/platform/pull-request-records.md, "Order of the
 *  work", last step): with `pull_records` on as well, the page of such a pull request shows its head, its counts, its
 *  records and their findings from `GET …/pulls/{owner}/{name}/{number}/records`, whose first page carries the pull
 *  request's row (`pull`). Off, the page of such a pull request is as before. */
export const PULL_RECORDS_ALL_REPOSITORIES = 'pull_records_all_repositories';

/** Whether this hub has the records of the pull requests outside the core repositories switched on: only together with
 *  `pull_records`, as the hub takes them. */
export const pullRecordsAllOn = (state: StoreState): boolean =>
  pullRecordsOn(state) && featureOn(state.config.config, PULL_RECORDS_ALL_REPOSITORIES);

/** The to-do list of a task (docs/platform/pull-request-records.md, "The to-do list of a task"): on, the tab "Details"
 *  of a task shows its to-dos with add, done and drop by the person's rights, and the page of a pull request shows the
 *  to-dos of its task with those it left marked (`ui/records/TodoList.tsx`); the full list of a task is the route
 *  `/o/:org/t/:task/todos` (`TODOS_ROUTE`). Off, none of it is shown and the route is the not-found page. */
export const TASK_TODOS = 'task_todos';

/** Whether this hub has the to-do list of a task switched on. */
export const taskTodosOn = (state: StoreState): boolean => featureOn(state.config.config, TASK_TODOS);

/** The `handle` of the route of the full to-do list of a task. */
export const TODOS_ROUTE: FeatureHandle = { feature: TASK_TODOS };

/** The subscriptions owned by an organization (ADR-1892): the switch the organization's KAS login needs, since an
 *  admin's organizations come from it (`adminOrgIds` of `core/subscriptions/orgs.ts`, which also names the switch), and
 *  the route `/subscriptions/orgs`, the organizations' subscriptions that need an admin. */
export const ORG_SUBSCRIPTIONS_ROUTE: FeatureHandle = { feature: 'org_subscriptions' };

/** The organization's KAS login (ADR-418 as amended on 2026-12-23, `core/credentials/orgkas.ts`, which also names the
 *  switch): its full list `/subscriptions/access/kas` is a route of `ORG_SUBSCRIPTIONS_ROUTE` whose one child names
 *  this, so it exists only while both are on (`servedRoutes` of `ui/router.tsx`). */
export const ORG_KAS_ROUTE: FeatureHandle = { feature: 'org_kas' };

/** The feature a route's `handle` names, null for a route that belongs to none. */
export function routeFeature(handle: unknown): string | null {
  return isRecord(handle) && typeof handle.feature === 'string' ? handle.feature : null;
}
