// View types of the UI health report (ADR-086 section 5): the closed list of `contracts/enums/ui-views.json`, never an
// ID or a path. `VIEW_PATTERNS` mirrors the contract's `patterns` as data (core does not import the UI; a test compares
// both with the contract and with the routes of `ui/screens/*/routes.tsx`): a pattern is a route of the router, with
// `#<tab>` for a tab of the task page or the session detail (`?tab=`; an absent or unknown tab is the first tab listed,
// as the tab bar resolves it). Every other location – the landing page, the way into the app, the not-found page – is
// `other`.

export const VIEW_PATTERNS = {
  home: [
    '/o/:org',
    '/o/:org/situation',
    '/o/:org/situation/organizations',
    '/o/:org/people',
    '/o/:org/people/:person',
    '/o/:org/deploys',
    '/o/:org/github-quota',
  ],
  tasks: ['/o/:org/w/:wg', '/o/:org/w/:wg/all'],
  'tasks.overview': ['/o/:org/tasks', '/o/:org/tasks/all'],
  'task.details': ['/o/:org/t/:task#details'],
  'task.terminal': ['/o/:org/t/:task#terminal'],
  'task.chat': ['/o/:org/t/:task#chat'],
  'task.sessions': ['/o/:org/t/:task#sessions'],
  'task.pulls': ['/o/:org/t/:task#pulls'],
  'task.ci': ['/o/:org/t/:task#ci'],
  'task.operations': ['/o/:org/t/:task#operations'],
  'task.consumption': ['/o/:org/t/:task#consumption'],
  'task.charges': ['/o/:org/t/:task#charges'],
  'task.people': ['/o/:org/t/:task#people'],
  'task.whiteboard': ['/o/:org/t/:task#whiteboard'],
  'task.history': ['/o/:org/t/:task#history'],
  'task.audit': ['/o/:org/t/:task#audit'],
  'session.chat': ['/o/:org/s/:session#chat'],
  'session.children': ['/o/:org/s/:session#children'],
  'session.browser': ['/o/:org/s/:session#browser'],
  'session.details': ['/o/:org/s/:session#details'],
  whiteboard: ['/o/:org/whiteboard', '/o/:org/w/:wg/whiteboard'],
  notifications: ['/notifications'],
  community: ['/community'],
  members: [
    '/o/:org/members',
    '/o/:org/members/:member/access/:kind',
    '/o/:org/members/all',
    '/o/:org/members/invites',
  ],
  devices: [
    '/o/:org/devices',
    '/o/:org/devices/all',
    '/o/:org/devices/invites',
    '/o/:org/devices/:device',
    '/o/:org/devices/:device/vms',
  ],
  github: ['/o/:org/github', '/o/:org/github/all'],
  workgroups: ['/o/:org/workgroups', '/o/:org/workgroups/:wg/vms'],
  pulls: [
    '/o/:org/pulls',
    '/o/:org/pulls/open',
    '/o/:org/pulls/repos',
    '/o/:org/pulls/repos/:owner/:name',
    '/o/:org/w/:wg/pulls',
    '/o/:org/pulls/all',
    '/o/:org/w/:wg/pulls/all',
    '/o/:org/pulls/people',
    '/o/:org/w/:wg/pulls/people',
    '/o/:org/pulls/obligations',
    '/o/:org/w/:wg/pulls/obligations',
    '/o/:org/w/:wg/pulls/release-keys',
  ],
  starts: ['/o/:org/starts'],
  'wg-settings': [
    '/o/:org/w/:wg/settings',
    '/o/:org/w/:wg/settings/logs',
    '/o/:org/w/:wg/settings/profiles',
    '/o/:org/w/:wg/settings/merge-grants',
    '/o/:org/w/:wg/settings/merge-managers',
    '/o/:org/w/:wg/settings/deploy-targets',
    '/o/:org/w/:wg/settings/deploy-targets/:target/people',
  ],
  monitoring: ['/o/:org/monitoring'],
  'monitoring.unassigned': ['/o/:org/monitoring/unassigned'],
  'monitoring.runners': ['/o/:org/monitoring/runner-usage'],
  // the cost monitoring (ADR-1010, 06-web.md section 9.3)
  costs: ['/o/:org/costs'],
  'costs.people': ['/o/:org/costs/people'],
  'costs.person': ['/o/:org/costs/people/:user', '/o/:org/costs/people/:user/tasks'],
  'costs.tasks': ['/o/:org/costs/tasks'],
  'costs.models': ['/o/:org/costs/models'],
  'costs.person-models': ['/o/:org/costs/people/:user/models'],
  // the AI value overview (ADR-1164, 06-web.md section 9.3a)
  'costs.value': ['/o/:org/costs/value'],
  'costs.value-tasks': ['/o/:org/costs/value/tasks'],
  'costs.value-people': ['/o/:org/costs/value/people'],
  'costs.value-models': ['/o/:org/costs/value/models'],
  'costs.value-assumptions': ['/o/:org/costs/value/assumptions'],
  'costs.value-subscriptions': ['/o/:org/costs/value/subscriptions'],
  audit: ['/o/:org/audit'],
  settings: [
    '/settings',
    '/settings/passkeys',
    '/settings/confirmations',
    '/settings/agents',
    '/settings/activity',
    '/settings/preferences',
    '/settings/preferences/push',
    '/settings/connections',
    '/settings/connections/github',
    '/settings/connections/mailboxes',
    '/settings/connections/mailboxes/workgroups',
    '/settings/connections/vault',
    '/settings/connections/vault/workgroups',
    '/subscriptions',
    '/subscriptions/all',
    '/subscriptions/orgs',
    '/subscriptions/paused',
    '/subscriptions/limits/:subscription',
    '/subscriptions/usage',
    '/subscriptions/usage/people',
    '/subscriptions/usage/all',
    '/subscriptions/usage/:subscription',
    '/subscriptions/usage/:subscription/people/:person',
    '/subscriptions/manage',
    '/subscriptions/manage/all',
    '/subscriptions/access',
    '/subscriptions/access/kas',
    '/o/:org/billing',
    '/o/:org/billing/credits',
    '/o/:org/billing/days',
    '/o/:org/billing/workgroups',
    '/o/:org/billing/people',
    '/o/:org/billing/prices',
    '/o/:org/billing/market-prices',
    '/o/:org/skills',
    '/o/:org/settings/task-handling',
    '/o/:org/settings/pull-overview',
    '/o/:org/settings/merge-rules',
    '/o/:org/settings/merge-rules/all',
  ],
  'platform-invites': ['/platform/invites', '/platform/invites/all'],
  'platform-fleet': [
    '/platform/fleet',
    '/platform/fleet/all',
    '/platform/fleet/work-starts',
    '/platform/fleet/:device',
    '/platform/fleet/:device/vms',
    '/platform/fleet/:device/orgs',
  ],
  'platform-alerts': ['/platform/alerts'],
  'platform-operations': ['/platform/operations', '/platform/operations/all'],
  'platform-ops-sources': ['/platform/operations/sources'],
  security: ['/security'],
  invite: ['/invite'],
  login: ['/login'],
  recover: ['/recover'],
  connect: ['/connect'],
  // the support area of DFX support persons (ADR-096) is reported as `other`: a view type of its own would need the hub;
  // so is the menu entry "Orchestrator" (ADR-320), a passage that opens the hosted orchestrator's task, and so are the
  // pages of the central repository overview (ADR-1035), of the direct messages (ADR-1050), of the milestones
  // (ADR-1049), the page "Monitors" (ADR-940 P4), the full list of a task's pull requests at a glance (TASK-GLANCE)
  // and the full list of a task's children (WM-08) until the hub knows a view type of their own
  other: [
    '/',
    '*',
    '/support',
    '/support/:org/:wg',
    '/support/:org/:wg/:task',
    '/support/:org/:wg/:task/sessions/:session/files',
    '/support/:org/:wg/:task/operations/:operation/result',
    '/orchestrator',
    '/app',
    '/o/:org/repos',
    '/o/:org/repos/all',
    '/o/:org/repos/measuring',
    '/o/:org/repos/measuring/runs/all',
    '/o/:org/repos/measuring/nights/all',
    '/o/:org/repos/measuring/given/all',
    '/o/:org/open-pulls',
    '/o/:org/open-pulls/all',
    '/o/:org/repos/:owner/:name',
    '/o/:org/repos/:owner/:name/pulls',
    '/o/:org/repos/:owner/:name/branches',
    '/o/:org/repos/:former',
    '/o/:org/messages',
    '/o/:org/messages/all',
    '/o/:org/messages/:member',
    '/o/:org/messages/:member/all',
    '/o/:org/milestones',
    '/o/:org/milestones/all',
    '/o/:org/milestones/new',
    '/o/:org/milestones/:milestone',
    '/o/:org/milestones/:milestone/edit',
    '/o/:org/milestones/:milestone/prs',
    '/o/:org/milestones/:milestone/tasks',
    '/o/:org/milestones/:milestone/items',
    '/monitors',
    '/monitors/all',
    '/o/:org/t/:task/pulls',
    '/o/:org/t/:task/pulls/linked',
    '/o/:org/t/:task/ci',
    '/o/:org/t/:task/ci/checks',
    '/o/:org/t/:task/ci/waiting',
    '/o/:org/t/:task/links',
    '/o/:org/t/:task/fields',
    '/o/:org/t/:task/labels',
    '/o/:org/t/:task/queue',
    '/o/:org/t/:task/operations',
    '/o/:org/t/:task/sessions',
    '/o/:org/t/:task/sessions/:session/record',
    '/o/:org/t/:task/charges',
    '/o/:org/t/:task/charges/people',
    '/o/:org/t/:task/consumption/sessions',
    '/o/:org/t/:task/consumption/machines',
    '/o/:org/t/:task/sessions/:session/files',
    '/o/:org/t/:task/operations/:operation/result',
    '/o/:org/t/:task/people',
    '/o/:org/t/:task/history',
    '/o/:org/t/:task/whiteboard',
    '/o/:org/t/:task/whiteboard/:entry/history',
    '/o/:org/whiteboard/:entry/history',
    '/o/:org/w/:wg/whiteboard/:entry/history',
    '/community/mutes',
    '/o/:org/t/:task/children',
    '/o/:org/t/:task/watchers',
    '/o/:org/t/:task/worklogs',
    // the full list of the runs of the rules on a task (WM-15b, behind the switch `work_management`)
    '/o/:org/t/:task/rule-runs',
    // the full to-do list of a task (pull request records, behind the switch `task_todos`)
    '/o/:org/t/:task/todos',
    // the navigation of work management (WM-18): the list of topics and the shell of a topic
    '/o/:org/topics',
    '/o/:org/topics/all',
    '/o/:org/topics/:topic',
    // the full list of the timeline of a topic (WM-22)
    '/o/:org/topics/:topic/timeline/all',
    // the full list of a column of a topic's status board and the list of its lanes (WM-20)
    '/o/:org/topics/:topic/board/columns/:column',
    '/o/:org/topics/:topic/board/lanes',
    // the full lists of a sprint and of the backlog proper of a topic's board (WM-21)
    '/o/:org/topics/:topic/backlog/sprints/:sprint',
    '/o/:org/topics/:topic/backlog/tasks',
    // the full list of the types a topic offers (WM-19b)
    '/o/:org/topics/:topic/settings/types',
    // the organization's configuration of work management (WM-19a): the issue types and the resolutions
    '/o/:org/settings/issue-types',
    '/o/:org/settings/issue-types/all',
    '/o/:org/settings/resolutions',
    '/o/:org/settings/resolutions/all',
    // the automation rules (WM-15a): the organization's page and its full list, the page of a rule and the full list of
    // its runs, and the full list of a topic's rules
    '/o/:org/settings/automation',
    '/o/:org/settings/automation/all',
    '/o/:org/settings/automation/rules/:rule',
    '/o/:org/settings/automation/rules/:rule/runs',
    '/o/:org/topics/:topic/automation/all',
    // the public page of the offers and prices (KONZEPT E-84 point 8)
    '/offers',
    // the GitHub-shaped deep link of one pull request (PR-DEEP-LINK)
    '/github/:owner/:repo/pull/:number',
    '/github/:owner/:repo/pull/:number/all',
    // every start of checks of that pull request in one workgroup (docs/platform/pull-request-records.md)
    '/github/:owner/:repo/pull/:number/ci-starts/:wg',
    // every note of tasks about that pull request in one organization (ADR-2925)
    '/github/:owner/:repo/pull/:number/notes/:org',
    // every transition of its newest merge by the hub in one workgroup (ADR-1660)
    '/github/:owner/:repo/pull/:number/merge-history/:org/:wg',
    // everything a release brings and every step of its rollout, in one workgroup (ADR-1821)
    '/github/:owner/:repo/pull/:number/release/:org/:wg',
    '/github/:owner/:repo/pull/:number/release-steps/:org/:wg',
    // the page a release is approved on: every line of its text, and as steps the open checks and the approvals
    '/github/:owner/:repo/pull/:number/release-sign/:org/:wg',
    // the overview page of a GitHub owner and the lists behind its figures (ADR-2895)
    '/github/:owner',
    '/github/:owner/tests',
    '/github/:owner/endpoints',
    '/github/:owner/ignored',
    '/github/:owner/ignored/repositories',
    // the approval page of a production deploy request (ADR-849 section 7)
    '/deploy/:target/:request',
    '/deploy/:target/:request/keys',
  ],
} as const satisfies Record<string, readonly string[]>;

export type ViewName = keyof typeof VIEW_PATTERNS;

/** The view types in the order of the contract. */
export const VIEW_NAMES = Object.keys(VIEW_PATTERNS) as ViewName[];

/** The view type of every location no pattern names. */
export const FALLBACK: ViewName = 'other';

const segments = (path: string): string[] => path.split('/').filter((part) => part !== '');

const ENTRIES = VIEW_NAMES.flatMap((view) =>
  (VIEW_PATTERNS[view] as readonly string[])
    .filter((pattern) => pattern !== '*')
    .map((pattern) => {
      const [route, tab] = pattern.split('#');
      return { view, pattern: segments(route!), tab: tab ?? null };
    }),
);

function matches(pattern: readonly string[], path: readonly string[]): boolean {
  return pattern.length === path.length && pattern.every((part, i) => part.startsWith(':') || part === path[i]);
}

/** The view type of a location (`location.pathname`, `location.search`). */
export function viewOf(pathname: string, search: string): ViewName {
  const path = segments(pathname);
  const found = ENTRIES.filter((entry) => matches(entry.pattern, path));
  const wanted = new URLSearchParams(search).get('tab');
  return (found.find((entry) => entry.tab === wanted) ?? found[0])?.view ?? FALLBACK;
}

/** Whether a string is one of the view types. */
export const isViewName = (value: string): value is ViewName => Object.hasOwn(VIEW_PATTERNS, value);
