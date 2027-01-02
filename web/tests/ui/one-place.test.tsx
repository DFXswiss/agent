// U-WEB-one-place (rule E-61, ADR-642, REVIEW.md "Every view in one place"): every view of a thing in the web client
// exists in exactly one place; elsewhere at most a link to it. This check keeps the navigation tree and the rule:
// - every route is a page of exactly one navigation entry (its place in the tree), or one of the named pages outside
//   the main navigation;
// - every navigation entry names a known category, every category of the menu has pages, every settings section is on
//   one page and every such page has its route;
// - every view below is rendered by its one module only (`VIEWS`); a view component rendered by several modules is
//   named with the reason in `SHARED` (the same place at another scope, or a building block that shows nothing of its
//   own), or as a kept overlap in `KEPT` – a new second rendering fails here until it is removed or named;
// - a figure that is no component of its own is shown by its one module only (`FIGURES`);
// - a link to the one place of a view comes only from the places listed in `LINKS` (literal paths, the paths of the
//   link helpers and the settings pages named through `pagePath`).
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { matchPath } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { CATEGORIES } from '../../src/ui/categories';
import { navEntries } from '../../src/ui/nav';
import { settingsSections } from '../../src/ui/registries/settings-sections';
import { screenRoutes } from '../../src/ui/router';
import { SETTINGS_PAGES } from '../../src/ui/settings/pages';
import { WEB_DIR } from '../helpers';

/** The pages outside the main navigation, each with how it is reached. */
const OUTSIDE: Readonly<Record<string, string>> = {
  '/': 'the public landing page',
  '/app': 'the way into the app',
  '/login': 'the sign-in',
  '/recover': 'the recovery',
  '/invite': 'the link of an invitation',
  '/connect': 'the link of a pairing',
  '/security': 'the security page, linked in "More", from the landing page and from the notice of the community',
  '/offers': 'the public page of the offers and prices, linked from the hero and the header of the landing page',
  '*': 'the not-found page',
  '/notifications': 'the bell of the header and the bottom bar',
  '/o/:org/t/:task': 'a task, below the lists of the category "Tasks"',
  '/o/:org/t/:task/pulls': 'the full list of the pull requests of the task at a glance, below its task page',
  '/o/:org/t/:task/pulls/linked':
    'the full list of the linked pull requests of a task: "Show all {n}" of its tab "Pull requests"',
  '/o/:org/t/:task/ci': 'the full list of the runs of the checks of a task: "Show all" of its tab "CI"',
  '/o/:org/t/:task/ci/checks': 'the full list of the checks of one of these runs: "Show all" of the run',
  '/o/:org/t/:task/ci/waiting': 'the full list of the checks of a task that wait for a device: "Show all" of its tab',
  '/o/:org/t/:task/links': 'the full list of the links of a task, below its task page: "Show all {n}" of its links',
  '/o/:org/t/:task/fields': 'the full list of the custom fields of a task, below its task page: "Show all" of them',
  '/o/:org/t/:task/labels': 'the full list of the labels of a task, below its task page: "Show all" of its labels',
  '/o/:org/t/:task/queue':
    'the full list of the waiting instructions of a task, below its task page: "Show all {n}" of the queue of its chat',
  '/o/:org/t/:task/operations':
    'the full list of the operations of a task, below its task page: "Show all {n}" of its tab "Operations"',
  '/o/:org/t/:task/operations/:operation/result':
    'the full list of what an operation of a task answered with: "Show all" of its card in the chat',
  '/o/:org/t/:task/sessions':
    'the full list of the sessions of a task, below its task page: "Show all {n}" of its tab "Sessions"',
  '/o/:org/t/:task/sessions/:session/record':
    'the full action record of the browser of a session, below its page: "Show all" of its tab "Browser"',
  '/o/:org/t/:task/charges':
    'the full list of the charges of a task per session, below its task page: "Show all" of its tab "Costs"',
  '/o/:org/t/:task/charges/people':
    'the full list of the charges of a task per person, below its task page: "Show all" of its tab "Costs"',
  '/o/:org/t/:task/consumption/sessions':
    'the full list of the sessions of a task with their consumption: "Show all {n}" of its tab "Consumption"',
  '/o/:org/t/:task/consumption/machines':
    'the full list of the work VMs and test runs of a task: "Show all" of its tab "Consumption"',
  '/o/:org/t/:task/sessions/:session/files':
    'the full list of a run of file changes of a session: "Show all" of its row in the chat',
  '/o/:org/t/:task/people':
    'the full list of the people of a task, below its task page: "Show all {n}" of its tab "People"',
  '/o/:org/t/:task/history':
    'the full list of the history of a task, below its task page: "Show all" of its tab "History"',
  '/o/:org/t/:task/whiteboard':
    'the whiteboard of a task with every entry, below its task page: "Show all {n}" of its tab "Whiteboard"',
  '/o/:org/t/:task/whiteboard/:entry/history':
    'every version of an entry of the whiteboard of a task: "Show all" of the dialog of its history',
  '/o/:org/whiteboard/:entry/history':
    'every version of an entry of the organization whiteboard: "Show all" of the dialog of its history',
  '/o/:org/w/:wg/whiteboard/:entry/history':
    'every version of an entry of a workgroup whiteboard: "Show all" of the dialog of its history',
  '/o/:org/t/:task/children':
    'the full list of the children of a task (work management, WM-08), below its task page: "Show all {n} children"',
  '/o/:org/t/:task/watchers':
    'the full list of the watchers of a task (work management, WM-17), below its task page: "Show all {n} watchers"',
  '/o/:org/t/:task/worklogs':
    'the full list of the work logs of a task (work management, WM-17), below its task page: "Show all work logs"',
  '/o/:org/t/:task/rule-runs':
    'the full list of the runs of the rules on a task (work management, WM-15b), below its task page: "Show all runs"',
  '/o/:org/t/:task/todos':
    'the full to-do list of a task (switch task_todos, pull-request-records.md), below its task page: "Show all {n}"',
  '/o/:org/s/:session': 'a session, below its task',
  '/support/:org/:wg': 'a released workgroup, below the support page',
  '/support/:org/:wg/:task': 'a task of a released workgroup, below the support page',
  '/support/:org/:wg/:task/sessions/:session/files':
    'the full list of a run of file changes, below that task: "Show all" of its row in the conversation',
  '/support/:org/:wg/:task/operations/:operation/result':
    'the full list of what an operation answered with, below that task: "Show all" of its card in the conversation',
  '/community/mutes':
    'the full list of the muted users of the community, for moderators: "Show all {n}" of its dialog "Muted users"',
  '/monitors': 'the monitors of the user (ADR-940 P4), the link "All monitors" of a task\'s monitor block',
  '/monitors/all': 'the full list of the monitors, below the page "Monitors"',
  '/github/:owner/:repo/pull/:number':
    'the GitHub-shaped deep link of one pull request (PR-DEEP-LINK), reached by its address, which a person pastes',
  '/github/:owner/:repo/pull/:number/all':
    'every link of that pull request, below its overview: "Show all {n}"; with `?list=release` every workgroup of its ' +
    'release action (ADR-1821), below that action on the overview: "Show all"; with `?list=reviews` every organization ' +
    'that keeps the release, below its reviews on the overview: "Show all"',
  '/github/:owner/:repo/pull/:number/ci-starts/:wg':
    'every start of checks of that pull request in one workgroup, below its section "Heavy checks": "Show all {n}"',
  '/github/:owner/:repo/pull/:number/notes/:org':
    'every note of tasks about that pull request in one organization, below its notes card: "Show all {n} notes"',
  '/github/:owner/:repo/pull/:number/merge-history/:org/:wg':
    'every transition of its newest merge in one workgroup, below its card "Merge by the hub": "Show all"',
  '/github/:owner/:repo/pull/:number/release/:org/:wg':
    'everything a release brings in one workgroup, below its release section: "Show all {n}" of each part',
  '/github/:owner/:repo/pull/:number/release-steps/:org/:wg':
    'every step of the rollout of that release, below the same section: "Show all {n}"',
  '/github/:owner/:repo/pull/:number/release-sign/:org/:wg':
    'the page a release is approved on, below the same section: every line of its text, and as steps the open checks',
  '/github/:owner':
    'the overview page of a GitHub owner, reached by its address: that of the owner on GitHub with this host',
  '/github/:owner/tests': 'the test runs behind the figures of that page',
  '/github/:owner/endpoints': 'the endpoints behind the figures of that page',
  '/github/:owner/ignored': 'the ignored entries of both lists, below that page: "Show all {n}"',
  '/github/:owner/ignored/repositories': 'how much each repository ignores, below that page: "Show all {n}"',
  '/deploy/:target/:request':
    'the approval page of one production deploy request (ADR-849 section 7), reached by the link its people receive',
  '/deploy/:target/:request/keys':
    'every approval key of the person, below the approval page: "Show all {n}" of its key list',
};

/** Each view and the one module that renders it. */
const VIEWS: Readonly<Record<string, string>> = {
  // the subscriptions of the user's organizations that wait for an admin (ADR-1892), with the notices of an
  // organization above them: a list of their own (ADR-796 section 13)
  OrgEntryRow: 'src/ui/screens/subscriptions/OrgSubscriptionsScreen.tsx',
  OrgNotices: 'src/ui/screens/subscriptions/OrgSubscriptionsScreen.tsx',
  // the totals of the categories (ADR-796 section 13): on the overview "My subscriptions" only, never above the list
  CategoryTotals: 'src/ui/screens/subscriptions/SubscriptionsScreen.tsx',
  // the course of net free, inside the one section both pages that show it share (`NetFreeChart`, `SHARED`)
  FreeChart: 'src/ui/subscriptions/NetFree.tsx',
  // the token use per hour (SUB-HOURS): its one place is the chooser of WS-HOURS (ADR-896 section 8), which the shared
  // sections of `NetFree.tsx` (`SHARED`) render as `TokenUseChart`
  HoursChart: 'src/ui/subscriptions/WorkspaceHoursChart.tsx',
  TokenUseChart: 'src/ui/subscriptions/NetFree.tsx',
  UsageOverview: 'src/ui/screens/subscriptions/SubscriptionUsageScreen.tsx',
  SubscriptionManager: 'src/ui/settings/sections/subscription-logins/index.tsx',
  AddSubscription: 'src/ui/subscriptions/SubscriptionManager.tsx',
  // the subscriptions of one organization of both providers, for its admins (ADR-1882 as amended on 2026-12-27):
  // below the own ones on "Manage subscriptions", with the one form that adds one; the full list is its sub-page
  OrgManager: 'src/ui/subscriptions/SubscriptionManager.tsx',
  AddOrgSubscription: 'src/ui/subscriptions/OrgManager.tsx',
  AddSeveral: 'src/ui/subscriptions/SubscriptionManager.tsx',
  // the user's Telegram bot (its state, the linked accounts, the link and the notice): the section "Telegram" on
  // "Connections" only; the chat shows at most the mark "via Telegram" of a prompt, no view of the bot
  TelegramView: 'src/ui/settings/sections/telegram/index.tsx',
  TelegramLink: 'src/ui/settings/sections/telegram/TelegramView.tsx',
  // who started whom (ADR-715): the start tree of the organization (one task's is its tab "Sessions")
  StartsScreen: 'src/ui/screens/starts/routes.tsx',
  // the offers of the public page (KONZEPT E-84 point 8, ADR-1085 D14): the sizes with their price, the Mac and the
  // calculator, what the public hub route answers, on the page `/offers` only
  VmOffers: 'src/ui/screens/offers/OffersScreen.tsx',
  TaskModel: 'src/ui/task-tabs/details/DetailsTab.tsx',
  // WM-08 (ADR-906 section 10): the tab "Details" in two columns - the children of a task with their progress and the
  // detail column, on that tab only; the full list of the children is its sub-page
  TaskChildren: 'src/ui/screens/task/work/WorkDetails.tsx',
  DetailColumn: 'src/ui/screens/task/work/WorkDetails.tsx',
  ChildrenPage: 'src/ui/screens/task/work/ChildrenScreen.tsx',
  // WM-17 (ADR-906 section 9): the full lists of the watchers and of the work logs of a task, each its own sub-page;
  // the detail column shows the first of each and links there
  WatchersPage: 'src/ui/screens/task/work/WatchersScreen.tsx',
  WorkLogsPage: 'src/ui/screens/task/work/WorkLogsScreen.tsx',
  // ADR-1012: how a task is handled, its one line and change on the tab "Details"
  TaskHandling: 'src/ui/task-tabs/details/DetailsTab.tsx',
  // ADR-3234: how many measurements and tests each repository ignores, on the overview page of a GitHub owner only; the
  // card of a repository below it names the ignored rows of one list beside its other states, by the owner's order
  IgnoredTable: 'src/ui/screens/github-owner/OwnerScreen.tsx',
  // ADR-1516: GitHub's open pull requests per repository of the organization's setting, on its own page only - a
  // figure of its own, not the count "Open" of the repositories page, so no second rendering and no exception to E-61
  // (owner decision of 2026-12-18) -, and the setting on its page of the category "Organization"
  OpenPullsScreen: 'src/ui/screens/open-pulls/routes.tsx',
  // ADR-1516 sections 9 and 15 (the feature `pulls_one_page`): the overview "Pull Requests" at the address of the entry
  // while the feature is on; the workgroup pages lead there then, and their sub-pages are lists its figures lead to
  OnePullsPage: 'src/ui/screens/open-pulls/routes.tsx',
  // ADR-1516 sections 12 and 15: every open pull request, a list page of the overview
  EveryOpenScreen: 'src/ui/screens/open-pulls/routes.tsx',
  // ADR-1516 section 15: the linked pull requests whose state the hub does not know, `?held=unknown` of the list page
  // of a workgroup's linked ones (`SUB_PAGES`), and the one link that leads there with the hub's number of them
  HubUnknown: 'src/ui/screens/pulls/PullsHubLists.tsx',
  UnknownLink: 'src/ui/screens/pulls/PullsHubLists.tsx',
  PullOverviewScreen: 'src/ui/screens/pull-overview/routes.tsx',
  // ADR-4679: since when and why a branch of a repository is red, on the page of that repository only; the table of the
  // repositories names the causes in a word each
  Lights: 'src/ui/screens/repos/RepoScreen.tsx',
  // ADR-1153 (amendment of 2026-12-26): when the hub merges, on its page of the category "Organization"
  MergeRulesScreen: 'src/ui/screens/merge-rules/routes.tsx',
  MergeRulesAllScreen: 'src/ui/screens/merge-rules/routes.tsx',
  // ADR-3800 (amendment of 2026-12-29): the release branches of the organization, on the landing page of that page only
  ReleaseBranchesCard: 'src/ui/screens/merge-rules/MergeRulesScreen.tsx',
  // ADR-1153 (amendment of 2026-12-30): whether an admin released one pull request, or one task with its pull requests,
  // to merge after Review 1: each on its own page only, the pull request's page and the tab "Details" of the task
  PullMergeAfter: 'src/ui/screens/github-pull/PullDeepLinkScreen.tsx',
  TaskMergeAfter: 'src/ui/task-tabs/details/DetailsTab.tsx',
  // ADR-1811: the accounts and access of the members (`screens/members/AccessParts.tsx`), on the members page only - the
  // summary above the member card and a person's details in the dialog of its row's menu, no second list
  AccessSummary: 'src/ui/screens/members/MembersScreen.tsx',
  AccessDialog: 'src/ui/screens/members/member-org.tsx',
  // ADR-2813: the unique name of an organization in its links, set, changed and removed on the page "Workgroups" only
  UniqueNameDialog: 'src/ui/screens/workgroups/WorkgroupsScreen.tsx',
  // ADR-775: the release of a workgroup for production logs and the record of its log queries
  ProductionLogsSection: 'src/ui/screens/wg-settings/WgSettingsScreen.tsx',
  // ADR-1660: the merge of one pull request by the hub, on that pull request's page only, and the merge grants, the
  // merge freeze and the merge managers (the owner's decision of 2026-12-18) in the settings of a workgroup only
  MergeRequestSection: 'src/ui/screens/github-pull/PullDeepLinkScreen.tsx',
  // docs/platform/pull-request-records.md, "The comments end": starting checks of one pull request head and its newest
  // starts, on that pull request's page only; every start is its sub-page (`CiStartsAllScreen`)
  CiStartSection: 'src/ui/screens/github-pull/PullDeepLinkScreen.tsx',
  CiStartsAllScreen: 'src/ui/screens/github-pull/routes.tsx',
  // ADR-2925: every note of tasks about one pull request, the list page of the notes card of its page
  PullNotesAllScreen: 'src/ui/screens/github-pull/routes.tsx',
  MergeGrantsSection: 'src/ui/screens/wg-settings/WgSettingsScreen.tsx',
  MergeManagersSection: 'src/ui/merges/MergeGrantsSection.tsx',
  // ADR-1821: the one release action of a release pull request of DFXswiss/agent, on that pull request's page only; the
  // card of the first use (`ReleaseCard`) and the person's approval keys are `SHARED`
  ReleaseSections: 'src/ui/screens/github-pull/PullDeepLinkScreen.tsx',
  // docs/a38.md, "Stage 3": the release review and the security review of a release, on that pull request's page only
  ReleaseReviews: 'src/ui/screens/github-pull/PullDeepLinkScreen.tsx',
  // ADR-849 section 4: the deploy targets of a workgroup, in its settings only
  DeployTargetsSection: 'src/ui/screens/wg-settings/WgSettingsScreen.tsx',
  // ADR-695: the auto-merge switch and merge account of a workgroup, and the auto-merge of one linked pull request
  // (its line and settings, a part of the one row of a link)
  AutoMergeSection: 'src/ui/screens/wg-settings/WgSettingsScreen.tsx',
  AutoMergeBlock: 'src/ui/pulls/PullRow.tsx',
  // the owner order of 2026-12-28: whether the hub leads the pull requests of a workgroup, in its settings only
  HubLeadsSection: 'src/ui/screens/wg-settings/WgSettingsScreen.tsx',
  // ADR-1088: the automatic conflict resolution of one linked pull request (its line and its opt-out), a part of the
  // one row of a link
  AutoFixBlock: 'src/ui/pulls/PullRow.tsx',
  // the responsible person of a pull-request link by hand (PR-AGE-RESPONSIBLE), in the details of its one row
  PersonChange: 'src/ui/pulls/PullRow.tsx',
  // PR-STALE-BY-PERSON: the open pull requests older than 24 hours per responsible person, at the figure "Older than
  // 24 h" of the landing page only (the first ten); every person is on its sub-page, whose rows are `StalePersonRow`
  StalePeople: 'src/ui/screens/pulls/PullsScreen.tsx',
  // ADR-1106: the booking of a dedicated Mac by a workgroup (booked, given to an agent and ended by its writers)
  MacBookingSection: 'src/ui/screens/wg-settings/WgSettingsScreen.tsx',
  TaskBoard: 'src/ui/screens/tasks/TaskTable.tsx',
  TaskBoardCard: 'src/ui/screens/tasks/TaskTable.tsx',
  // a device once, as its card on the page "Devices", with its VMs below it (ADR-760); the monitoring page links there
  // both forms of the detail of one device: the dialog of the page "Devices" and the page of the device
  DeviceCard: 'src/ui/screens/devices/DeviceDetail.tsx',
  // ADR-1006: the removals the admins of an organization owe for retired org devices, above the device list only
  RetiredNotices: 'src/ui/screens/devices/DevicesScreen.tsx',
  // ADR-1006 C9: the one place of the retirement on the platform pages is the page of one device, at its end; the
  // landing page of the overview shows what the retirement affected and left owed, once, after it (its confirmation,
  // `RetireDialog`, is kept below: an admin of an organization retires its own devices with the same one)
  RetireSection: 'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx',
  RetireError: 'src/ui/screens/devices/RetireDialog.tsx',
  RetiredNotice: 'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx',
  // WORK-DISK: the central work starts that wait for the devices (`WorkStarts.tsx`), scheduling apart from the host
  // values, at two levels of one presentation (§12.3b): the section of the landing page with its sub-page
  // `/platform/fleet/work-starts` (its rows), and the block of the page of one device (its detail)
  WorkStartsSection: 'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx',
  DeviceWorkStarts: 'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx',
  GithubRelease: 'src/ui/settings/sections/github/index.tsx',
  // the agent vault (ADR-904 S1e): an item with its metadata and actions, only in the section "Agent vault"
  VaultItem: 'src/ui/settings/sections/vault/VaultView.tsx',
  // ADR-1027: the default agent of a workgroup, only in its settings
  AgentDefaultSection: 'src/ui/screens/wg-settings/WgSettingsScreen.tsx',
  // ADR-1027: the agent a task is pinned to and what is missing while it cannot run, only in the head of the task
  // page (its model is the tab "Details", `TaskModel`; the chat's status line names the failure by its title only)
  TaskCombination: 'src/ui/screens/task/TaskAgentParts.tsx',
  // ADR-1027: the model access records of the family google, plus the kept older rows of the family openai (listed and
  // removable only), only on the page "Model access"
  ModelAccess: 'src/ui/settings/sections/credentials/index.tsx',
  // the owner decision of 2026-12-14: the second agent program's subscription login, a record under CK in the section
  // "Credentials" like the first program's
  ProgramSubscription: 'src/ui/settings/sections/credentials/index.tsx',
  // ADR-418 as amended on 2026-12-23: the KAS login of each organization the user is an active admin of (a row that
  // opens its card, `OrgKasCard`), only in the section "Credentials", below the list; every organization on the full
  // list `/subscriptions/access/kas` (`SUB_PAGES`)
  OrgKasLogins: 'src/ui/settings/sections/credentials/index.tsx',
  // ADR-418 as amended on 2026-12-23: the notice and the move of the user's own KAS login from before, only in its row
  // of the credentials list
  KasMove: 'src/ui/settings/sections/credentials/CredentialList.tsx',
  // a task's monitor (ADR-940 P4): its block on the task's tab "Details"; the monitors of the user on the page
  // "Monitors" and its full list (their rows, `MonitorRow`, are rendered by these two pages of one module only); the
  // task list shows at most the chip with the state word
  TaskMonitor: 'src/ui/task-tabs/details/DetailsTab.tsx',
  MonitorsScreen: 'src/ui/screens/monitors/routes.tsx',
  MonitorsAllScreen: 'src/ui/screens/monitors/routes.tsx',
  // ADR-1164: the subscription assumptions of the AI value overview (the tiers with their cost and the assumptions of
  // the period) on its assumptions page only; the overview has one line with the link there
  Tiers: 'src/ui/screens/costs/value/ValueAssumptionsScreen.tsx',
  PeriodAssumptions: 'src/ui/screens/costs/value/ValueAssumptionsScreen.tsx',
  // TASK-GLANCE: the task at a glance, each part in its place of the DFX Work design: the decision it waits for right
  // below the head of the task page (`GlanceWaiting`); its pull requests as cards (`PullCard`) on the sub-page of the
  // tab "Pull requests" (`/o/:org/t/:task/pulls`, which the tab's table links as the way to the cards), the hub's facts of the core pull requests that no other
  // view shows (branches, the A38 review comments on the head, CI, ready to merge, stages on the release branches,
  // revert), around the identity of the pull request that its row renders (`PullName`, `KEPT`); the cards are the one
  // place of the state word and the conflict state of the pull requests they list on that sub-page, and the tab stays
  // the one place of the task's review verdict, the actions, the migration check and the responsible person
  GlanceWaiting: 'src/ui/screens/task/TaskScreen.tsx',
  PullCard: 'src/ui/screens/task/glance/GlancePullsScreen.tsx',
  // one subscription as a row (`subscriptions/SubscriptionRows.tsx`): in the one list of the subscriptions only
  // (ADR-796 section 13), rendered by the row of that list, which also holds the subscriptions without figures
  ListRow: 'src/ui/screens/subscriptions/SubscriptionsAllScreen.tsx',
};

/** Figures that are no component of their own, by the name of their label and test id, with the one module that shows
 *  them (`<name>` or its value text `<name>.value`). */
const FIGURES: Readonly<Record<string, string>> = {
  // the work VM jobs stored before work VMs stopped being logged (ADR-3022): their number by result and run time for a
  // whole task, in the summary of its tab "Consumption" only
  'consumption.jobs': 'src/ui/task-tabs/consumption/ConsumptionTab.tsx',
};

/** Row components that a list renders through its `Row` prop, with the one module that passes them. */
const ROWS: Readonly<Record<string, string>> = {
  MonitorRow: 'src/ui/screens/monitors/MonitorsScreen.tsx',
  // every responsible person of the old pull requests of a workgroup (PR-STALE-BY-PERSON), one row each
  StalePersonRow: 'src/ui/screens/pulls/PullsPeopleScreen.tsx',
  // one subscription as a row, with the hub's figures (`subscriptions/SubscriptionRows.tsx`) or without them
  // (`subscriptions/UnfiguredList.tsx`): in the one list of the subscriptions only (ADR-796 section 13)
  SubscriptionLine: 'src/ui/screens/subscriptions/SubscriptionsAllScreen.tsx',
};

/** View components rendered by several modules, with why that is one place. */
const SHARED: Readonly<Record<string, { readonly modules: readonly string[]; readonly reason: string }>> = {
  // the ten rows of a list of the cost monitoring with the link to their list page (ADR-1010)
  CostList: {
    modules: ['src/ui/screens/costs/CostsPersonScreen.tsx', 'src/ui/screens/costs/CostsScreen.tsx'],
    reason: 'the frame of a list: the people and tasks of the organization, and the tasks of one person',
  },
  // the frame of one provider's plans on the assumptions page of the AI value overview (ADR-1164)
  ProviderGroup: {
    modules: ['src/ui/screens/costs/value/parts.tsx', 'src/ui/screens/costs/value/prices.tsx'],
    reason:
      "the heading of one provider around the tiers of the period and around an admin's price fields: a frame of two " +
      'different lists on one page, no figure of its own',
  },
  // the to-do list of a task (switch task_todos, pull-request-records.md "The to-do list of a task")
  TodoList: {
    modules: ['src/ui/records/PullRecords.tsx', 'src/ui/records/TaskTodos.tsx'],
    reason:
      'the compact to-do list of one task: canonical on the task page (the card "To-dos" of the tab "Details"), and ' +
      'on the page of a pull request the same list of each task that links it, presented with the to-dos that pull ' +
      'request left marked; both show the first ten and lead to the one full list, the sub-page /o/:org/t/:task/todos',
  },
  // the two charts of the subscriptions on the start page (ADR-1189 sections 7 and 11): the course of net free and,
  // below it, the token use per hour stand on the start page as well
  NetFreeChart: {
    modules: ['src/ui/screens/home/ModelAvailability.tsx', 'src/ui/screens/subscriptions/SubscriptionsScreen.tsx'],
    reason:
      'the course of net free and the token use per hour one below the other on "My subscriptions" and (ADR-1189 ' +
      'sections 7 and 11) in the card "Model availability" of the start page: ' +
      'one component with the same reads and one time axis, there in the one period of the page (ADR-3861)',
  },
  TokenUseSection: {
    modules: ['src/ui/screens/home/ModelAvailability.tsx', 'src/ui/screens/subscriptions/SubscriptionsScreen.tsx'],
    reason:
      'the token use per hour alone for a person without a subscription of their own, on the same two pages for the ' +
      'same reason as `NetFreeChart`',
  },
  TaskTable: {
    modules: ['src/ui/screens/tasks/OverviewScreen.tsx', 'src/ui/screens/tasks/TaskListScreen.tsx'],
    reason:
      'the page "All tasks" and its scope of one workgroup – one navigation entry (`tasks`, `also`); each as a ' +
      'landing page with the first ten rows and the sub-page of the full list (ADR-796: the overview is the ' +
      'beginning of the list, not a second form of it); the start page lists no task (ADR-3861)',
  },
  AttentionGroup: {
    modules: ['src/ui/screens/home/HomeScreen.tsx', 'src/ui/screens/tasks/OverviewScreen.tsx'],
    reason:
      'Home lists open tasks by situation (HOT-53); "All tasks" ' +
      'offers the situation ' +
      'filter and, in board mode, the ' +
      "hub's attention.overview columns (ADR-108, E-58) – each classification shown once",
  },
  Board: {
    modules: [
      'src/ui/screens/whiteboard/WhiteboardScreen.tsx',
      'src/ui/task-tabs/whiteboard/WhiteboardTab.tsx',
      'src/ui/screens/task/BoardScreen.tsx',
    ],
    reason:
      'the boards of the organization and its workgroups, and the board of a task – different boards; of the board of a ' +
      'task the tab shows the ten newest entries and the page behind "Show all" every one',
  },
  Timeline: {
    modules: [
      'src/ui/screens/session/SessionScreen.tsx',
      'src/ui/screens/support/SupportScreen.tsx',
      'src/ui/task-tabs/chat/ChatTab.tsx',
      'src/ui/task-tabs/terminal/TerminalTab.tsx',
    ],
    reason:
      'the conversation of one session (session page), of a released task for support persons, and of the task ' +
      'in the two looks the owner chose as tabs of their own (Chat and Claude Code, E-43, ADR-105)',
  },
  ModelAccessCard: {
    modules: ['src/ui/task-tabs/chat/ChatTab.tsx', 'src/ui/task-tabs/terminal/TerminalTab.tsx'],
    reason: 'a notice of the conversation in its two looks (E-43)',
  },
  AttachmentList: {
    modules: ['src/ui/composer/Composer.tsx', 'src/ui/task-tabs/chat/ChatComposer.tsx'],
    reason: 'the files a composer is about to send – a part of each composer',
  },
  // the line chart of the DFX Work design: the days of the billing page and the course of the cost monitoring
  LineChart: {
    modules: ['src/ui/settings/sections/billing/index.tsx', 'src/ui/screens/costs/parts.tsx'],
    reason: 'the line chart building block of the design (it shows the series it is given)',
  },
  // the accessible table of a chart's exact values: of every uPlot chart and of the course of the cost monitoring
  DataTable: {
    modules: ['src/ui/charts/Chart.tsx', 'src/ui/screens/costs/parts.tsx'],
    reason: 'the exact values of the buckets of the chart it stands below (it shows the series it is given)',
  },
  // the course of the cost monitoring (ADR-1010) in its card, open on the overview and on a person's page
  // ADR-1821: the first use of the one-step production release of DFXswiss/agent, on the workgroup's pull request page
  // while the feature `pulls_one_page` is off, on the list of the open release pull requests while it is on (ADR-1516
  // section 15): one component, never on two pages at once
  ReleaseCard: {
    modules: ['src/ui/screens/open-pulls/EveryOpenScreen.tsx', 'src/ui/screens/pulls/PullsScreen.tsx'],
    reason:
      'the entry of the one-step production release: with the release pull requests it merges while the hub has ' +
      '`pulls_one_page` on, else on the pull request page of a workgroup, which leads elsewhere while it is on',
  },
  CourseCard: {
    modules: ['src/ui/screens/costs/CostsScreen.tsx', 'src/ui/screens/costs/CostsPersonScreen.tsx'],
    reason:
      "the course of the overview's figures and the course of one person's figures (the hub's answer of each page), " +
      'one component; never both on one page',
  },
  Chart: {
    modules: [
      // the course of the AI value overview (ADR-1164)
      'src/ui/screens/costs/value/parts.tsx',
      // the free device capacity over time of the monitoring page (08-monitoring.md section 6.3)
      'src/ui/screens/monitoring/CapacityCharts.tsx',
      'src/ui/screens/monitoring/EntityCharts.tsx',
      'src/ui/screens/monitoring/JobMemoryPanel.tsx',
      // the used device capacity per hour (ADR-1291)
      'src/ui/screens/monitoring/RunnerHoursChart.tsx',
      // the open pull requests over time on the Pull Requests page (ADR-1516 section 17)
      'src/ui/screens/open-pulls/OpenPullHistory.tsx',
      // the load of the platform and of one device over time on the platform overview (06-web.md section 7.6)
      'src/ui/screens/platform-fleet/FleetCharts.tsx',
      'src/ui/subscriptions/FreePreview.tsx',
      // the GitHub quota over time of the organization's page
      'src/ui/subscriptions/GitHubQuotaChart.tsx',
      'src/ui/subscriptions/HoursChart.tsx',
      'src/ui/subscriptions/WorkspaceHoursChart.tsx',
    ],
    reason: 'the chart building block (it shows the series it is given)',
  },
  // the device capacity on the start page (ADR-1291): by the owner's order of 2026-12-15 ("das sind die 2 wichtigsten
  // Kernmarken") the devices' course of net free and the hourly charts of the used device capacity stand on the start
  // page as well, from the same components and routes as on the monitoring page, in the one period of the start page
  // (ADR-3861)
  CapacityChart: {
    modules: ['src/ui/screens/monitoring/CapacityCharts.tsx', 'src/ui/screens/monitoring/StartDeviceCapacity.tsx'],
    reason:
      'the course of the free device capacity on the monitoring page (closed until asked for) and, by the ' +
      "owner's order of 2026-12-15, open on the start page while the hub has `start_device_capacity` on (ADR-1291): " +
      'one component with the same read of `GET /v1/monitoring/capacity`, there in the one period of the page (ADR-3861)',
  },
  RunnerHoursChart: {
    modules: ['src/ui/screens/monitoring/MonitoringScreen.tsx', 'src/ui/screens/monitoring/StartDeviceCapacity.tsx'],
    reason:
      'the used device capacity per hour by person and by kind on the monitoring page (closed until asked for) and, ' +
      "by the owner's order of 2026-12-15, open on the start page below the devices' course of net free (ADR-1291): " +
      'one component with the same read of `GET /v1/monitoring/runner-hours`, there in the one period of the page',
  },
  // the organization card of Home in the DFX Work design (`screens/home/OrgCard.tsx`)
  OrgCard: {
    modules: ['src/ui/screens/home/HomeScreen.tsx', 'src/ui/screens/home/NetFreeScreen.tsx'],
    reason:
      'the organization with the five task states as its tiles (the prototype of DFX Work): on the start page of ' +
      'either form the hub switch chooses (`start_net_free`, ADR-1189) - one component with the same counters, never ' +
      'both at once',
  },
  // the answer form of an attention record (`screens/home/Actions.tsx`): the controls of the next step of a task
  Actions: {
    modules: ['src/ui/screens/home/AttentionItem.tsx', 'src/ui/screens/task/glance/TaskGlance.tsx'],
    reason:
      'the one form that answers what a task waits for (the answer field, "Approve" / "Decline", connect, assign, ' +
      'continue): on an entry of the situation view of the start page, and right below the head of the task page where the ' +
      'task at a glance shows the waiting decision (TASK-GLANCE) - the same component and the same record, the ' +
      'next step at the two places where a person decides it',
  },
  // ADR-1821 section 2: the keys the person approves with, shown inline where the release is approved
  ApprovalKeys: {
    modules: [
      'src/ui/release/ReleaseCard.tsx',
      'src/ui/release/ReleaseSection.tsx',
      'src/ui/screens/deploy/DeployApprovalScreen.tsx',
    ],
    reason:
      "the approval keys of the one-step release (no page to manage keys, the owner's order; the page of every key " +
      '`/o/:org/w/:wg/pulls/release-keys` lists them and chooses the one offered first): in the dialog of the ' +
      'entry of the production release (`ReleaseCard`), also while none is open, and inline in the release ' +
      'action of the release pull request, open without a usable key and closed otherwise - one component, the ' +
      'same read of `GET /v1/me/approval-passkeys`, never both on one page; and in the same way on the approval ' +
      'page of a production deploy request (ADR-849 section 7)',
  },
  // the building blocks of calm pages (ADR-796, `ui/calm`): each shows what its caller gives it
  Overview: { modules: [], reason: 'the summary figures and the first rows of a landing page (ADR-796)' },
  OverviewList: { modules: [], reason: 'the at most ten rows of a list on a landing page (ADR-796)' },
  ResponsiveTable: { modules: [], reason: 'the bounded table of a landing page that never scrolls sideways (ADR-796)' },
  ActionGroup: { modules: [], reason: 'the actions of a row, the destructive ones apart (ADR-796)' },
  Card: { modules: [], reason: 'the frame of a block of a page with its title and tools (it shows no data itself)' },
  ToggleGroup: { modules: [], reason: 'the switch building block between the views of a page (it shows no data)' },
  WindowedList: { modules: [], reason: 'the list building block of every list (ADR-086 section 1)' },
};

/** Views that overlap with another view and are kept, with the reason (ADR-642 section 6), and the modules that render
 *  them: the check keeps the list of their places. */
const KEPT: Readonly<Record<string, { readonly modules: readonly string[]; readonly reason: string }>> = {
  ModelChoice: {
    modules: ['src/ui/composer/Composer.tsx', 'src/ui/task-tabs/details/TaskModel.tsx'],
    reason:
      "the select of the organization's models (ADR-641 section 7): choosing the model of a new task, and the " +
      "owner's change of it on the tab Details - the same field of one value",
  },
  // ADR-1012: the three options of how a task is handled (`composer/HandlingChoice.tsx`)
  HandlingChoice: {
    modules: [
      'src/ui/composer/Composer.tsx',
      'src/ui/screens/tasks/CaptureForm.tsx',
      'src/ui/task-tabs/details/TaskHandling.tsx',
      'src/ui/screens/task-handling/TaskHandlingScreen.tsx',
    ],
    reason:
      "one field 'how a task is handled' (ADR-1012): chosen for a new task in the composer and the capture form, " +
      "changed on the tab Details, and preselected for the organization's new tasks on the settings page " +
      '"Task handling" - the same field of one value',
  },
  // ADR-1012: the overview's filter of the handling (`screens/tasks/HandlingFilter.tsx`)
  HandlingSelect: {
    modules: ['src/ui/screens/tasks/HandlingFilter.tsx', 'src/ui/screens/tasks/TableView.tsx'],
    reason:
      'one filter of the handling of the task overview: in "More filters" or in the header of the column ' +
      '"Handling", never both at once',
  },
  // the usage strip (`usage-strip.tsx`), mounted through its slot
  UsageSlot: {
    modules: ['src/ui/task-tabs/chat/ChatTab.tsx'],
    reason:
      'the live status line of the running conversation (tokens, cost and the context share of the main session ' +
      'from the session frames); the tab "Consumption" is the measured account of the task',
  },
  GithubConnect: {
    modules: [
      'src/ui/chat-items/waiting/WaitingCard.tsx',
      'src/ui/claude-items/parts/Waiting.tsx',
      'src/ui/composer/Composer.tsx',
      'src/ui/pulls/PullRow.tsx',
      'src/ui/settings/sections/github/index.tsx',
    ],
    reason:
      'the action "Connect GitHub" where a step needs the connection (KOR-25, ADR-066); the state of the ' +
      'connection and its controls are on the page "Connections"',
  },
  CredentialList: {
    modules: ['src/ui/settings/sections/credentials/index.tsx'],
    reason:
      "the account's credential records one per kind (kind, version, change time, " +
      '"not verifiable", delete) on "Model access"; the sections where a record is used show its use; the Telegram ' +
      'bot only with a link to the section "Telegram", its one place',
  },
  Mailbox: {
    modules: ['src/ui/settings/sections/credentials/index.tsx'],
    reason:
      "a second form of the login's mailbox record, the action at the place of need where the automatic login " +
      'is set up; "Mailboxes" on "Connections" is the place of every mailbox, the login\'s one marked (ADR-099)',
  },
  SessionServed: {
    modules: ['src/ui/screens/session/SessionScreen.tsx'],
    reason:
      'the subscriptions that served one session in its detail page; the tab "Consumption" is the task\'s account ' +
      'of all its sessions (ADR-103 section 5)',
  },
  // ADR-1153: "merged, review pending" / "merged, fix pending" of a link
  MergeObligation: {
    modules: ['src/ui/pulls/PullRow.tsx', 'src/ui/screens/home/PullLine.tsx'],
    reason:
      'a state word of one link, shown where the state of that link is shown: in its one row of the pull-request ' +
      'lists and in the compact line of a situation-view entry, beside the state and conflict words it belongs to',
  },
  PullLine: {
    modules: ['src/ui/screens/home/AttentionItem.tsx'],
    reason:
      'the state of an entry\'s pull requests with "Fix conflicts" where the situation view decides the next step ' +
      '(at most three, "Show all" leads to the tab "Pull requests", the task\'s list of them)',
  },
  SessionTree: {
    modules: ['src/ui/screens/home/AttentionItem.tsx', 'src/ui/screens/home/people/AgentItem.tsx'],
    reason:
      'who works on an entry of the situation view now; the tab "Sessions" is the list where a session is chosen, ' +
      'with its figures',
  },
  CardBody: {
    modules: ['src/ui/chat-items/operation/Card.tsx', 'src/ui/task-tabs/operations/OperationsTab.tsx'],
    reason:
      "an operation as an event of the conversation at its time, and in the task's register of operations with its " +
      'list page and its detail dialog',
  },
  // the memory and CPU timeline of one ended job (JOB-TIMELINE, `screens/monitoring/JobMemory.tsx`); an ended CI check
  // opens its own in the row below its row of the tab "CI" (`JobMemoryButton`, `JobMemoryPanel`, ADR-3757)
  OpenJobMemory: {
    modules: ['src/ui/chat-items/test.run.tsx', 'src/ui/chat-items/workvm.run.tsx'],
    reason:
      'the timeline of a different job, each at the place of that job: an ended test run and an ended command of ' +
      'workvm_exec on their cards of the conversation',
  },
  // the sentence of what is missing for an agent combination (ADR-1027 section 6)
  CombinationUnavailable: {
    modules: ['src/ui/combination/TaskCombination.tsx', 'src/ui/composer/Composer.tsx'],
    reason:
      'a building block of one sentence per missing part, for two different facts: the refusal of a send in the ' +
      "composer (no task exists yet) and the card of an existing task's waiting or failed session in the head of its " +
      'page - the chat names that failure by its title only',
  },
  // the AI value overview (ADR-1164, 06-web.md section 9.3a): its API value is the token value of the cost monitoring,
  // kept by ADR-642 section 6 with the owner's order of 2026-12-14 for the overview as its reason
  ValueHeadline: {
    modules: ['src/ui/screens/costs/value/ValueScreen.tsx'],
    reason:
      'ADR-642 section 6 (added by ADR-1164): the headline API value of `/o/:org/costs/value` repeats the computed ' +
      "token costs of `/o/:org/costs`; the owner's order of 2026-12-14 for the AI value overview asks for the API " +
      'value under one view switch with the subscription value, applied to every figure, and the page must work ' +
      'while `cost_monitoring` is off; while it is on, the page links to `/o/:org/costs`',
  },
  ValueModelsScreen: {
    modules: ['src/ui/screens/costs/routes.tsx'],
    reason:
      'ADR-642 section 6 (added by ADR-1164): `/o/:org/costs/value/models` in the API view repeats the per-model ' +
      "token value and tokens of `/o/:org/costs/models`; the owner's order of 2026-12-14 for the AI value overview " +
      'asks for the breakdown by model under the same view switch, and the page must work while `cost_monitoring` ' +
      'is off; while it is on, the page links to `/o/:org/costs/models`',
  },
  // TASK-GLANCE: the identity of a pull request (`owner/name#n` as the link to GitHub and its title), one component
  PullName: {
    modules: ['src/ui/pulls/PullRow.tsx', 'src/ui/screens/task/glance/GlancePulls.tsx'],
    reason:
      'the identity of a pull request rendered by one component: in its row on the tab "Pull requests" (the list ' +
      'with its verdict and actions) and in its card of the task at a glance, which shows its state and conflict state ' +
      "and the hub's facts no other view shows (branches, the A38 review comments on the head, CI, ready to merge, " +
      'stages, revert); while the head shows the card, the row on the tab leaves the state word and the conflict ' +
      'state out, so each stands once on the page',
  },
  // ADR-5845: the confirmation of a retirement and the counts of its answer (`devices/RetireDialog.tsx`)
  RetireDialog: {
    modules: ['src/ui/screens/devices/device-org.tsx', 'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx'],
    reason:
      'the one confirmation of a retirement: for a platform operator at the end of the page of one device of the ' +
      'platform overview, and for an admin of an organization, who may not open that page, in the row menu of its own ' +
      'devices - the same request with the same warning',
  },
  RetiredCounts: {
    modules: ['src/ui/screens/devices/device-org.tsx', 'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx'],
    reason: 'the sessions and VMs the hub counted, in the one notice each of these two pages shows after a retirement',
  },
  // TASK-GLANCE: the text of a waiting question or approval for a reader of the task, beside the answer form
  Question: {
    modules: ['src/ui/screens/home/Actions.tsx', 'src/ui/screens/task/glance/TaskGlance.tsx'],
    reason:
      'the question of the agent above its answer form (`Actions`), and alone for a reader of the task below the head ' +
      'of the task page, who may not answer - the same component and the same record, never both on one page',
  },
};

/** The names of view components the generic scan looks at: overviews, lists, figures and forms by their names, the
 *  fields of how a task is handled (ADR-1012), the answer form of an attention record (`Actions`, TASK-GLANCE) and the
 *  key steps of the one-step release (`ApprovalKeys`, ADR-1821). */
const VIEW_NAME =
  /(View|List|Table|Overview|Chart|Card|Section|Group|Board|Timeline|Manager|Usage|Tab|Handling|HandlingChoice|HandlingSelect)$|^Actions$|^ApprovalKeys$/;

/** The one places a link may lead to from elsewhere, and the modules that may link there. */
const LINKS: Readonly<Record<string, readonly string[]>> = {
  // the approval page of a production deploy request (ADR-849 section 7): from the open request of a deploy target in
  // the workgroup's settings, the way back from its sub-page /deploy/:target/:request/keys, and the notification
  // `deploy.attention` of an open request, which carries the link to the page (`notificationTarget`)
  '/deploy/:target/:request': [
    'src/ui/release/DeployTargetsSection.tsx',
    'src/ui/screens/deploy/DeployApprovalScreen.tsx',
    'src/ui/screens/notifications/useOpen.ts',
  ],
  '/subscriptions': [
    // "AI subscriptions" in the head of the card "Model availability" of the start page (the prototype's Home)
    'src/ui/screens/home/ModelAvailability.tsx',
    'src/ui/screens/subscriptions/SubscriptionUsageScreen.tsx',
    // the way back of the list of the organizations' subscriptions that wait for an admin
    'src/ui/screens/subscriptions/OrgSubscriptionsScreen.tsx',
    // the way back of the list of the organizations that hold a task by its urgency
    'src/ui/screens/subscriptions/UrgencyHoldsScreen.tsx',
    // a notification that names no subscription
    'src/ui/screens/notifications/useOpen.ts',
    // the account menu of the header (the DFX Work design's shell): "AI subscriptions"
    'src/ui/shell/AccountMenu.tsx',
    // a task that asks for a subscription of the organization (`accessPage`), on the start page and in its chat
    'src/ui/screens/home/Actions.tsx',
    'src/ui/task-tabs/chat/ModelAccessCard.tsx',
  ],
  // the one list of the single subscriptions (ADR-796 section 13). The links of the overview and of a notification
  // with a subscription build their query inside the address, which this check does not read
  '/subscriptions/all': [
    // "Needs a decision": the user's own subscriptions that need them
    'src/ui/screens/home/HomeScreen.tsx',
    // why a session runs on its subscription: the line names the chosen one and counts the others, whose list this is
    // (ADR-818 section 8)
    'src/ui/screens/session/SessionAccess.tsx',
    // "Model access and quotas" of an organization: the subscriptions with what is left
    'src/ui/settings/sections/model-quotas/index.tsx',
    // the way back of the refusals and limits of one subscription
    'src/ui/screens/subscriptions/SubscriptionLimitsScreen.tsx',
    // the login of a row, on the list itself (`loginPath`)
    'src/ui/screens/subscriptions/SubscriptionsAllScreen.tsx',
    'src/ui/subscriptions/ProviderList.tsx',
    // `loginPath` as well; the card links only the subscription of the own sessions, whose place is "Model access"
    'src/ui/subscriptions/SubscriptionCard.tsx',
    // `loginPath` too: the rows of this list while an older hub's figures are not there
    'src/ui/subscriptions/UnfiguredList.tsx',
  ],
  '/subscriptions/usage': [
    'src/ui/screens/subscriptions/SubscriptionsScreen.tsx',
    // the way back of its sub-pages while the subscriptions are read
    'src/ui/screens/subscriptions/SubscriptionUsageScreen.tsx',
    'src/ui/subscriptions/ProviderList.tsx',
    // the cost monitoring: subscription quotas are shares of a flat fee, not costs (ADR-1010 section 2)
    'src/ui/screens/costs/CostsScreen.tsx',
  ],
  // the full list of the people of "Who used how much" (ADR-796): from its landing page and from the people above the
  // bars of a workspace (ADR-896 section 8)
  '/subscriptions/usage/people': [
    'src/ui/subscriptions/UsageOverview.tsx',
    'src/ui/subscriptions/WorkspaceHoursChart.tsx',
  ],
  '/subscriptions/manage': [
    // "Add subscription" of the list
    'src/ui/screens/subscriptions/parts.tsx',
    'src/ui/subscriptions/ProviderList.tsx',
    // "Manage" of a row without figures (an older hub's)
    'src/ui/subscriptions/UnfiguredList.tsx',
    // the way back of its full list
    'src/ui/subscriptions/SubscriptionManager.tsx',
  ],
  '/subscriptions/access': [
    'src/ui/screens/home/Actions.tsx',
    'src/ui/task-tabs/chat/ModelAccessCard.tsx',
    'src/ui/screens/subscriptions/SubscriptionsAllScreen.tsx',
    'src/ui/subscriptions/ProviderList.tsx',
    'src/ui/subscriptions/UnfiguredList.tsx',
    // the subscription of the own sessions of either provider on "Manage subscriptions"
    'src/ui/subscriptions/SubscriptionCard.tsx',
    // the way back of the full list of the organizations' KAS logins
    'src/ui/settings/sections/credentials/OrgKas.tsx',
  ],
  // the attention action "Connect", and the stored-credentials list's link of the Telegram bot to its one place, the
  // section "Telegram" (through the settings pages' `pagePath` and `sectionAnchor`, resolved by `pageLinks`)
  '/settings/connections': [
    'src/ui/screens/home/Actions.tsx',
    'src/ui/settings/sections/credentials/CredentialList.tsx',
    // the way back of the list of the mailboxes
    'src/ui/settings/sections/mailboxes/MailboxesScreen.tsx',
    // the way back of the list of the GitHub accounts
    'src/ui/settings/sections/github/AccountsScreen.tsx',
    // the way back of the list of the workgroups whose release did not follow the primary mark
    'src/ui/settings/sections/github/NotMovedAll.tsx',
  ],
  // the hosted orchestrator's page: the bottom bar, and the link of the section "Telegram" when linking needs it
  '/orchestrator': ['src/ui/responsive/BottomNav.tsx', 'src/ui/settings/sections/telegram/TelegramLink.tsx'],
  // the account menu of the header (the DFX Work design's shell) names the devices of the active organization; the
  // monitoring page, which shows no device (ADR-760), links there from its head
  '/o/:org/devices': [
    // the accounts and access of the members count the workspace's devices apart and lead to their details (ADR-1811)
    'src/ui/screens/members/AccessParts.tsx',
    // the addresses of its own list pages and their way back
    'src/ui/screens/devices/paths.ts',
    'src/ui/screens/home/Actions.tsx',
    'src/ui/screens/monitoring/MonitoringScreen.tsx',
    'src/ui/shell/AccountMenu.tsx',
  ],
  // the one entry "Pull Requests" (ADR-1516 section 5): from the page of its setting, whose list it shows, and the way
  // back of its sub-pages
  '/o/:org/pulls': [
    'src/ui/screens/open-pulls/OpenPullsScreen.tsx',
    'src/ui/screens/pull-overview/PullOverviewScreen.tsx',
  ],
  // every open pull request (ADR-1516 sections 12 and 15): the figures of the overview, through the address the list's
  // module holds (`everyOpenPath`), and each repository of the setting (`repoPullsPath`), whose own page leads there as well while
  // the one page is on
  '/o/:org/pulls/open': [
    'src/ui/screens/open-pulls/EveryOpenPull.tsx',
    'src/ui/screens/open-pulls/OpenPullsScreen.tsx',
  ],
  // the measuring runs (ADR-2852): from the head of the repository overview, and the way back of their three list pages;
  // the page itself builds the addresses of these lists from its own, and `parts.tsx` holds the address; the notice of
  // a run that stands still opens it as well
  '/o/:org/repos/measuring': [
    'src/ui/screens/notifications/useOpen.ts',
    'src/ui/screens/repos/AllGivenUpScreen.tsx',
    'src/ui/screens/repos/AllMeasuringScreen.tsx',
    'src/ui/screens/repos/AllNightsScreen.tsx',
    'src/ui/screens/repos/MeasuringScreen.tsx',
    'src/ui/screens/repos/ReposScreen.tsx',
    'src/ui/screens/repos/parts.tsx',
  ],
  // the full to-do list of a task: "Show all" of the compact list, on the task page and on the page of a pull request
  '/o/:org/t/:task/todos': ['src/ui/records/TodoList.tsx'],
  // the pull requests of a workgroup, a secondary page of that entry: from its landing page, and from the deep link of
  // one pull request to the list of its workgroup
  '/o/:org/w/:wg/pulls': [
    'src/ui/screens/github-pull/PullDeepLinkScreen.tsx',
    'src/ui/screens/open-pulls/OpenPullsScreen.tsx',
  ],
  // the monitoring page: from the device capacity on the start page (ADR-1291), and the way back of its sub-page of
  // the entries assigned to no device
  '/o/:org/monitoring': [
    'src/ui/screens/monitoring/StartDeviceCapacity.tsx',
    'src/ui/screens/monitoring/UnassignedScreen.tsx',
  ],
  '/o/:org/billing': [
    // the addresses of its own list pages and their way back
    'src/ui/settings/sections/billing/paths.ts',
    'src/ui/shell/header/billing.tsx',
    'src/ui/subscriptions/UsageOverview.tsx',
    // the cost monitoring links an admin to the market prices of the span in the section "Credit and usage", their one
    // place with its sources (ADR-1010, ADR-477 section 7)
    'src/ui/screens/costs/parts.tsx',
  ],
  // the notification skills.failed leads to the organization's skill source (ADR-433 section 6)
  '/o/:org/skills': ['src/ui/screens/notifications/useOpen.ts'],
  // the starts of the organization skills are the audit's session.skills rows (ADR-433 section 6)
  // and the newest rows of a task lead to every one of them
  '/o/:org/audit': ['src/ui/settings/sections/org-skills/index.tsx', 'src/ui/task-tabs/audit/AuditTab.tsx'],
  // the tab "Pull requests": the line of the start page and the numbers of the task's pull requests in the sub-line of
  // the task page's head (the DFX Work design), and the way back of the list of its linked pull requests
  '?tab=pulls': [
    'src/ui/screens/home/PullLine.tsx',
    'src/ui/screens/task/TaskHeadLine.tsx',
    'src/ui/screens/task/TaskPullsScreen.tsx',
  ],
  // the tab "Browser" of a session, the one place of the live picture and the record: the cards of the browser in the two
  // looks of the conversation, a question that waits for a sign-in, which mostly stands in that browser (ADR-106), and
  // the way back of the full record
  '?tab=browser': [
    'src/ui/browser/ClaudeState.tsx',
    'src/ui/browser/StateCard.tsx',
    'src/ui/screens/home/Actions.tsx',
    'src/ui/screens/task/BrowserRecordScreen.tsx',
  ],
  // the task's tab "Details": the rows of the task lists
  '?tab=details': [
    'src/ui/screens/tasks/TableView.tsx',
    'src/ui/screens/tasks/TaskCardTable.tsx',
    'src/ui/screens/tasks/TaskItem.tsx',
  ],
  // the charges total of a task (`charges.ts`) in the card "Activity" of the tab "Details", and the way back of
  // the full lists of the charges
  '?tab=charges': ['src/ui/task-tabs/details/charges.ts', 'src/ui/screens/task/ChargesScreen.tsx'],
  // the drill-down of the cost monitoring: person -> tasks -> the task's consumption (ADR-1010 section 7), and the
  // way back of the full lists of the consumption
  '?tab=consumption': [
    'src/ui/screens/costs/parts.tsx',
    'src/ui/task-tabs/details/DetailsTab.tsx',
    'src/ui/screens/task/ConsumptionScreen.tsx',
  ],
  // the tab "Sessions" of a task (the start tree of that task) leads to the one of the organization (ADR-715)
  '/o/:org/starts': ['src/ui/task-tabs/sessions/SessionsTab.tsx'],
  // the page "Monitors" (ADR-940 P4): the link "All monitors" of a task's monitor block, and the way back of its full
  // list
  '/monitors': ['src/ui/task-tabs/details/TaskMonitor.tsx', 'src/ui/screens/monitors/MonitorsScreen.tsx'],
  // the conversation with a member (ADR-1050): from the member list, from a notification `message.direct`, and from the
  // conversations of the organization and the way back of its full list of messages; `paths.ts` holds the link helper
  // `conversationPath` they use
  '/o/:org/messages/:member': [
    'src/ui/screens/members/member-org.tsx',
    'src/ui/screens/notifications/useOpen.ts',
    'src/ui/screens/messages/MessagesScreen.tsx',
    'src/ui/screens/messages/ConversationScreen.tsx',
    'src/ui/screens/messages/paths.ts',
  ],
  // the one place of the milestones (ADR-1049 section 9): the line on Home, and the addresses of their own pages
  // (`milestonePath`, which the task's tab "Details" uses for its links)
  '/o/:org/milestones': ['src/ui/screens/home/MilestoneLine.tsx', 'src/ui/screens/milestones/parts.tsx'],
  // the one Tasks page at both its addresses, which lists every organization of the user unless the address names one
  // (`org`; the filters of the start page's tiles: `TASK_TILES`). The bottom bar and the way back of a task page build
  // the address from a base of their own, which this check does not read
  '/o/:org/tasks': [
    // the tiles "Waiting for you" and "My open tasks" of the start page (ADR-3861)
    'src/ui/screens/home/HomeCards.tsx',
    // "Capture task" of the start page in either form, the capture form of this page
    'src/ui/screens/home/HomeScreen.tsx',
    'src/ui/screens/home/NetFreeScreen.tsx',
    // "All tasks" of the situations
    'src/ui/screens/home/Overview.tsx',
    // the tasks of a topic
    'src/ui/screens/topics/TopicSummary.tsx',
  ],
  '/o/:org/tasks/all': [
    // the five task states of the organization card of the start page (ADR-3861)
    'src/ui/screens/home/OrgCard.tsx',
    // the open tasks by responsible person, from the situations
    'src/ui/screens/home/Overview.tsx',
    // the tasks of a member, from the member list
    'src/ui/screens/members/member-org.tsx',
  ],
  // an address of the situation view of before (`?show=`): Home leads it to the sub-page of that situation; the paused
  // tasks of an organization on "My subscriptions" (ADR-1148 section 7.3)
  '/o/:org?show=': ['src/ui/subscriptions/UrgencyHolds.tsx'],
  // the situations and every task of one of them (their one place, rule E-61): "Situations" of Home in either form
  // (`HomeScreen.tsx`, `NetFreeScreen.tsx`) and Home's redirect of an address of before (`?show=`), and the other
  // organizations of their overview (`Elsewhere.tsx`); the landing page of the tasks links no situation. The open steps
  // of the reader have their full list there as well (`OpenSteps.tsx`, ADR-2911)
  '/o/:org/situation': [
    'src/ui/screens/home/HomeScreen.tsx',
    'src/ui/screens/home/NetFreeScreen.tsx',
    'src/ui/screens/home/OpenSteps.tsx',
    'src/ui/screens/home/Elsewhere.tsx',
    // the way back of the list of the other organizations
    'src/ui/screens/home/ElsewhereScreen.tsx',
  ],
  // every person with open main agents: "By person" of the situations and Home's redirect of `?by=person`
  // (`HomeScreen.tsx`, `NetFreeScreen.tsx`), the other organizations of its own sub-page (`Elsewhere.tsx`), and, while
  // the start page of net free is on (ADR-1189), the link "By person" of the Tasks page
  '/o/:org/people': [
    'src/ui/screens/home/HomeScreen.tsx',
    'src/ui/screens/home/NetFreeScreen.tsx',
    'src/ui/screens/home/Elsewhere.tsx',
    // the ways back of the list of the other organizations and of a person's agents
    'src/ui/screens/home/ElsewhereScreen.tsx',
    'src/ui/screens/home/people/PersonAgentsScreen.tsx',
    'src/ui/screens/tasks/OverviewScreen.tsx',
  ],
};

/** The links of the start page's tiles that count tasks (ADR-3861), whole: each names the organization it counts (`org`)
 *  and the filter of its count, every value put in as `:p`. */
const TASK_TILES: Readonly<Record<string, readonly string[]>> = {
  'src/ui/screens/home/HomeCards.tsx': [
    '/o/:p/tasks?org=:p&mine=1',
    '/o/:p/tasks?org=:p&mine=1&open=1',
    '/o/:p/tasks?org=:p&mine=1&overview=waiting',
  ],
  'src/ui/screens/home/OrgCard.tsx': ['/o/:p/tasks/all?org=:p&done_today=1', '/o/:p/tasks/all?org=:p&work_state=:p'],
};

/** The start page of an organization with one tile open (`/o/:org?show=…`), a place of `LINKS` of its own: the start
 *  page without a tile is linked from everywhere. */
const SHOWN = '/o/:org?show=';

/** The pages of a menu entry, or named pages outside the main navigation, that are nothing but one list: the list page
 *  itself, in the shared shell without a way back (06-web.md section 12.3c). */
const LIST_ROUTES: Readonly<Record<string, string>> = {
  '/o/:org/audit': 'src/ui/screens/audit/AuditScreen.tsx',
  '/o/:org/workgroups': 'src/ui/screens/workgroups/WorkgroupsScreen.tsx',
  // every alert rule of the platform with its state (ADR-4754)
  '/platform/alerts': 'src/ui/screens/platform-alerts/PlatformAlertsScreen.tsx',
  '/platform/operations/sources': 'src/ui/screens/platform-ops-sources/PlatformOpsSourcesScreen.tsx',
};

/** The sub-pages of the calm pages (ADR-796, rule E-70): the one place of a full list, or of the items of one thing,
 *  is a route below its landing page, rendered by one module – with the shared sub-page shell (`FullListPage`) unless
 *  `own` names why the page keeps a presentation of its own. `view` names the modules of the further full lists at the
 *  same address, chosen by the query and rendered by `module`, in the shared shell as well. */
const SUB_PAGES: Readonly<
  Record<
    string,
    {
      readonly landing: string;
      readonly module: string;
      readonly own?: string;
      readonly view?: string | readonly string[];
    }
  >
> = {
  '/subscriptions/all': {
    landing: '/subscriptions',
    // the shared shell around a body of its own: the one windowed list from two reads (ADR-091 section 3, ADR-796
    // section 13)
    module: 'src/ui/screens/subscriptions/SubscriptionsAllScreen.tsx',
  },
  // the subscriptions of the user's organizations that wait for an admin (ADR-1892), linked from the overview
  '/subscriptions/orgs': {
    landing: '/subscriptions',
    module: 'src/ui/screens/subscriptions/OrgSubscriptionsScreen.tsx',
  },
  // the organizations that hold a task by its urgency (ADR-1148), from the card "Model availability"
  '/subscriptions/paused': {
    landing: '/subscriptions',
    module: 'src/ui/screens/subscriptions/UrgencyHoldsScreen.tsx',
  },
  // the refusals and limits of one own subscription (SUB-LIMITS), from its third level on the full list
  '/subscriptions/limits/:subscription': {
    landing: '/subscriptions',
    module: 'src/ui/screens/subscriptions/SubscriptionLimitsScreen.tsx',
  },
  '/subscriptions/usage/people': {
    landing: '/subscriptions/usage',
    module: 'src/ui/screens/subscriptions/SubscriptionUsageScreen.tsx',
  },
  '/subscriptions/usage/all': {
    landing: '/subscriptions/usage',
    module: 'src/ui/screens/subscriptions/SubscriptionUsageScreen.tsx',
  },
  '/subscriptions/usage/:subscription': {
    landing: '/subscriptions/usage',
    module: 'src/ui/screens/subscriptions/SubscriptionUsageScreen.tsx',
  },
  // the sessions of one person on one subscription, from the person's row on the page of the subscription
  '/subscriptions/usage/:subscription/people/:person': {
    landing: '/subscriptions/usage',
    module: 'src/ui/screens/subscriptions/SubscriptionUsageScreen.tsx',
  },
  '/subscriptions/manage/all': {
    landing: '/subscriptions/manage',
    module: 'src/ui/subscriptions/SubscriptionManager.tsx',
  },
  // the KAS login of every organization the user is an active admin of (ADR-418 as amended on 2026-12-23); the section
  // "Credentials" of the landing page shows the first ten
  '/subscriptions/access/kas': {
    landing: '/subscriptions/access',
    module: 'src/ui/settings/sections/credentials/OrgKas.tsx',
  },
  // the full list of a collection of the agent vault (`?collection=`), below the address of the category's pages; it
  // shares its address with the vault's page, the tab "Vault"
  '/settings/connections/vault': {
    landing: '/settings/connections',
    module: 'src/ui/settings/sections/vault/VaultView.tsx',
  },
  // every workgroup one item of the vault may be used in, from the item's "Details"
  '/settings/connections/vault/workgroups': {
    landing: '/settings/connections/vault',
    module: 'src/ui/settings/sections/vault/VaultWorkgroupsScreen.tsx',
  },
  // every row of the lists of an organization's billing, from the cards of its page
  '/o/:org/billing/credits': { landing: '/o/:org/billing', module: 'src/ui/screens/billing/BillingLists.tsx' },
  '/o/:org/billing/days': { landing: '/o/:org/billing', module: 'src/ui/screens/billing/BillingLists.tsx' },
  '/o/:org/billing/workgroups': { landing: '/o/:org/billing', module: 'src/ui/screens/billing/BillingLists.tsx' },
  '/o/:org/billing/people': { landing: '/o/:org/billing', module: 'src/ui/screens/billing/BillingLists.tsx' },
  '/o/:org/billing/prices': { landing: '/o/:org/billing', module: 'src/ui/screens/billing/BillingLists.tsx' },
  '/o/:org/billing/market-prices': { landing: '/o/:org/billing', module: 'src/ui/screens/billing/BillingLists.tsx' },
  // every passkey, every open confirmation, every agent ever connected to the account and every row of its audit, from
  // the cards of the page "Account"
  '/settings/passkeys': { landing: '/settings', module: 'src/ui/settings/sections/passkeys/PasskeysScreen.tsx' },
  '/settings/confirmations': {
    landing: '/settings',
    module: 'src/ui/settings/sections/confirmations/ConfirmationsScreen.tsx',
  },
  '/settings/agents': { landing: '/settings', module: 'src/ui/settings/sections/agents/AgentsScreen.tsx' },
  '/settings/activity': { landing: '/settings', module: 'src/ui/settings/sections/agents/SecurityActivityScreen.tsx' },
  // every GitHub account of the user, from the section "GitHub"; every mailbox of the user and the workgroups one is
  // released to, from the card "Mailboxes"; every push device of
  // the account, from the card "Push notifications"
  '/settings/connections/github': {
    landing: '/settings/connections',
    module: 'src/ui/settings/sections/github/AccountsScreen.tsx',
    // with `?list=release-again` the workgroups whose release did not follow the primary mark
    view: 'src/ui/settings/sections/github/NotMovedAll.tsx',
  },
  '/settings/connections/mailboxes': {
    landing: '/settings/connections',
    module: 'src/ui/settings/sections/mailboxes/MailboxesScreen.tsx',
  },
  '/settings/connections/mailboxes/workgroups': {
    landing: '/settings/connections',
    module: 'src/ui/settings/sections/mailboxes/MailboxWorkgroupsScreen.tsx',
  },
  '/settings/preferences/push': {
    landing: '/settings/preferences',
    module: 'src/ui/settings/sections/push/PushDevicesScreen.tsx',
  },
  // the outdated VMs of one workgroup, from its row and the confirmation of "Switch now"
  '/o/:org/workgroups/:wg/vms': {
    landing: '/o/:org/workgroups',
    module: 'src/ui/screens/workgroups/OutdatedVmsScreen.tsx',
  },
  // the log queries and the rights profiles of a workgroup, from the sections of its settings
  '/o/:org/w/:wg/settings/logs': {
    landing: '/o/:org/w/:wg/settings',
    module: 'src/ui/screens/wg-settings/ProductionLogsScreen.tsx',
  },
  '/o/:org/w/:wg/settings/profiles': {
    landing: '/o/:org/w/:wg/settings',
    module: 'src/ui/screens/wg-settings/ProfilesScreen.tsx',
  },
  // every company GitHub account of an organization, from the card of its page
  '/o/:org/github/all': {
    landing: '/o/:org/github',
    module: 'src/ui/screens/github-accounts/CompanyAccountsAllScreen.tsx',
  },
  // the list pages of the members of an organization (06-web.md section 7.1) and of the platform invitations (7.4)
  '/o/:org/members/all': {
    landing: '/o/:org/members',
    module: 'src/ui/screens/members/AllMembersScreen.tsx',
  },
  '/o/:org/members/invites': {
    landing: '/o/:org/members',
    module: 'src/ui/screens/members/MemberInvitesScreen.tsx',
  },
  '/o/:org/members/:member/access/:kind': {
    landing: '/o/:org/members',
    module: 'src/ui/screens/members/MemberAccessScreen.tsx',
  },
  // every item of the operations page (06-web.md section 7.8). The state of a runner device stands on that page and on
  // the platform overview, the exception to E-61 of ADR-4753: the operations page shows one line of state per item of
  // every kind with the age of its value (an offline device: its last contact), and the line of a device links to its
  // page `/platform/fleet/:device`, the one place of its other values. The line of a registered operations source links
  // to `/platform/operations/sources` in the same way, the one place of its results, and the line of a firing alert to
  // `/platform/alerts`, the one place of every rule
  '/platform/operations/all': {
    landing: '/platform/operations',
    module: 'src/ui/screens/platform-operations/PlatformOperationsAllScreen.tsx',
  },
  '/platform/invites/all': {
    landing: '/platform/invites',
    module: 'src/ui/screens/platform-invites/PlatformInvitesAllScreen.tsx',
  },
  // the list pages of the devices of an organization (06-web.md section 7.3)
  '/o/:org/devices/all': {
    landing: '/o/:org/devices',
    module: 'src/ui/screens/devices/AllDevicesScreen.tsx',
  },
  '/o/:org/devices/invites': {
    landing: '/o/:org/devices',
    module: 'src/ui/screens/devices/DeviceInvitesScreen.tsx',
  },
  // every VM of the reader's workgroups on one device: the page of the device shows the first ten
  '/o/:org/devices/:device/vms': {
    landing: '/o/:org/devices/:device',
    module: 'src/ui/screens/devices/DeviceVmsScreen.tsx',
  },
  // the entries of the monitoring assigned to no listed device or VM (06-web.md section 9.1)
  '/o/:org/monitoring/unassigned': {
    landing: '/o/:org/monitoring',
    module: 'src/ui/screens/monitoring/UnassignedScreen.tsx',
  },
  // the full list of "Who used how much" of the monitoring page, the runner capacity per person (08-monitoring.md
  // section 6.3)
  '/o/:org/monitoring/runner-usage': {
    landing: '/o/:org/monitoring',
    module: 'src/ui/screens/monitoring/RunnerUsageScreen.tsx',
  },
  // the cost monitoring (ADR-1010): every person, the tasks and models of one person, every task and model
  // of the period
  '/o/:org/costs/people': { landing: '/o/:org/costs', module: 'src/ui/screens/costs/CostsPeopleScreen.tsx' },
  '/o/:org/costs/people/:user/tasks': {
    landing: '/o/:org/costs',
    module: 'src/ui/screens/costs/CostsPersonTasksScreen.tsx',
  },
  '/o/:org/costs/tasks': { landing: '/o/:org/costs', module: 'src/ui/screens/costs/CostsTasksScreen.tsx' },
  '/o/:org/costs/models': { landing: '/o/:org/costs', module: 'src/ui/screens/costs/CostsModelsScreen.tsx' },
  '/o/:org/costs/people/:user/models': {
    landing: '/o/:org/costs',
    module: 'src/ui/screens/costs/CostsPersonModelsScreen.tsx',
  },
  // the AI value overview (ADR-1164): every task, person and model of the period, and the counted subscriptions
  '/o/:org/costs/value/tasks': { landing: '/o/:org/costs/value', module: 'src/ui/screens/costs/value/ValueLists.tsx' },
  '/o/:org/costs/value/people': { landing: '/o/:org/costs/value', module: 'src/ui/screens/costs/value/ValueLists.tsx' },
  '/o/:org/costs/value/models': { landing: '/o/:org/costs/value', module: 'src/ui/screens/costs/value/ValueLists.tsx' },
  '/o/:org/costs/value/subscriptions': {
    landing: '/o/:org/costs/value',
    module: 'src/ui/screens/costs/value/ValueSubscriptionsScreen.tsx',
  },
  // direct messages (ADR-1050): the conversations of an organization, and the messages of one conversation
  '/o/:org/messages/all': {
    landing: '/o/:org/messages',
    module: 'src/ui/screens/messages/MessagesScreen.tsx',
  },
  '/o/:org/messages/:member/all': {
    landing: '/o/:org/messages/:member',
    module: 'src/ui/screens/messages/ConversationScreen.tsx',
  },
  '/platform/fleet/all': {
    landing: '/platform/fleet',
    module: 'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx',
  },
  // every device with central work starts (WORK-DISK): the section "Scheduling" of the landing page shows the first ten
  '/platform/fleet/work-starts': {
    landing: '/platform/fleet',
    module: 'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx',
  },
  '/platform/fleet/:device': {
    landing: '/platform/fleet',
    module: 'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx',
    own: "the VMs of one device in the hub's six groups, each a disclosure with its first VMs",
  },
  '/platform/fleet/:device/vms': {
    landing: '/platform/fleet/:device',
    module: 'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx',
  },
  '/platform/fleet/:device/orgs': {
    landing: '/platform/fleet/:device',
    module: 'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx',
  },
  // the muted users: the dialog of the community shows the newest ten
  '/community/mutes': {
    landing: '/community',
    module: 'src/ui/screens/community/MutesScreen.tsx',
  },
  '/monitors/all': {
    landing: '/monitors',
    module: 'src/ui/screens/monitors/MonitorsScreen.tsx',
  },
  // every pull request of the task at a glance (TASK-GLANCE): the head of the task page shows the first ten
  '/o/:org/t/:task/pulls': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/glance/GlancePullsScreen.tsx',
  },
  // every pull request linked to the task: the tab "Pull requests" shows the first ten
  '/o/:org/t/:task/pulls/linked': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/TaskPullsScreen.tsx',
  },
  // every run of the platform's own checks and every check of one run (ADR-691): the tab "CI" shows the first ten
  '/o/:org/t/:task/ci': { landing: '/o/:org/t/:task', module: 'src/ui/screens/task/CiScreen.tsx' },
  '/o/:org/t/:task/ci/checks': { landing: '/o/:org/t/:task', module: 'src/ui/screens/task/CiScreen.tsx' },
  '/o/:org/t/:task/ci/waiting': { landing: '/o/:org/t/:task', module: 'src/ui/screens/task/CiScreen.tsx' },
  // the action record of a session's browser: the tab "Browser" of the session shows the newest ten; its address lies
  // below the task of the session, its way back leads to that tab
  '/o/:org/t/:task/sessions/:session/record': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/BrowserRecordScreen.tsx',
  },
  // the people of a task: the tab "People" shows the first ten
  '/o/:org/t/:task/people': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/PeopleScreen.tsx',
  },
  // what an operation answered with: its card shows the first ten
  '/o/:org/t/:task/operations/:operation/result': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/ResultScreen.tsx',
  },
  // a run of file changes: its row in the chat shows the newest ten
  '/o/:org/t/:task/sessions/:session/files': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/FilesScreen.tsx',
  },
  // the same two lists for a support person, who can read no page of the organization: the pages are rendered by
  // `screens/support/SupportListScreens.tsx` with the reader of the released workgroup
  '/support/:org/:wg/:task/operations/:operation/result': {
    landing: '/support/:org/:wg/:task',
    module: 'src/ui/screens/task/ResultScreen.tsx',
  },
  '/support/:org/:wg/:task/sessions/:session/files': {
    landing: '/support/:org/:wg/:task',
    module: 'src/ui/screens/task/FilesScreen.tsx',
  },
  // every link of a task to another one (ADR-455): the tab "Details" shows the newest ten
  '/o/:org/t/:task/links': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/LinksScreen.tsx',
  },
  '/o/:org/t/:task/fields': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/CustomFieldsScreen.tsx',
  },
  '/o/:org/t/:task/labels': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/LabelsScreen.tsx',
  },
  // every waiting instruction of a task (ADR-083): the tabs "Chat" and "Claude Code" show the first ten
  '/o/:org/t/:task/queue': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/QueueScreen.tsx',
  },
  // every operation of a task: the tab "Operations" shows the ten newest
  '/o/:org/t/:task/operations': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/OperationsScreen.tsx',
  },
  // every session of a task: the tab "Sessions" shows the ten newest, the page of a session links to it as well
  '/o/:org/t/:task/sessions': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/SessionsScreen.tsx',
  },
  // every session and every person of the costs of a task: the tab "Costs" shows the first ten of each
  '/o/:org/t/:task/charges': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/ChargesScreen.tsx',
  },
  '/o/:org/t/:task/charges/people': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/ChargesScreen.tsx',
  },
  // the sessions and the work VMs and test runs a task consumed: the tab "Consumption" shows the ten newest of each
  '/o/:org/t/:task/consumption/sessions': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/ConsumptionScreen.tsx',
  },
  '/o/:org/t/:task/consumption/machines': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/ConsumptionScreen.tsx',
  },
  // every entry of the history of a task: the tab "History" shows the ten newest
  '/o/:org/t/:task/history': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/HistoryScreen.tsx',
  },
  // every entry of the whiteboard of a task (the tab shows the ten newest) and every version of an entry (the dialog of
  // its history shows the ten newest)
  '/o/:org/t/:task/whiteboard': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/BoardScreen.tsx',
  },
  '/o/:org/t/:task/whiteboard/:entry/history': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/whiteboard/VersionsPage.tsx',
  },
  '/o/:org/whiteboard/:entry/history': {
    landing: '/o/:org/whiteboard',
    module: 'src/ui/whiteboard/VersionsPage.tsx',
  },
  '/o/:org/w/:wg/whiteboard/:entry/history': {
    landing: '/o/:org/w/:wg/whiteboard',
    module: 'src/ui/whiteboard/VersionsPage.tsx',
  },
  // every child of a task by rank (WM-08): the tab "Details" shows the first ten
  '/o/:org/t/:task/children': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/work/ChildrenScreen.tsx',
  },
  // every watcher of a task (WM-17): the detail column shows the hub's count and the first five
  '/o/:org/t/:task/watchers': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/work/WatchersScreen.tsx',
  },
  // every work log of a task, live, voided and replaced (WM-17): the detail column shows the newest five
  '/o/:org/t/:task/worklogs': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/work/WorkLogsScreen.tsx',
  },
  // every run of the rules on a task (WM-15b): the detail column shows the newest five
  '/o/:org/t/:task/rule-runs': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/work/RuleRunsScreen.tsx',
  },
  // every to-do of a task, page by page (switch task_todos): the card "To-dos" and the page of a pull request show ten
  '/o/:org/t/:task/todos': {
    landing: '/o/:org/t/:task',
    module: 'src/ui/screens/task/todos/TodosScreen.tsx',
  },
  // every topic of the organization by name (WM-18): the landing page and the sidebar show the first ones
  '/o/:org/topics/all': {
    landing: '/o/:org/topics',
    module: 'src/ui/screens/topics/TopicsScreen.tsx',
  },
  // every epic of a topic on the timeline, or every child of one epic (WM-22): the timeline - the view `timeline` of the
  // topic's shell (`screens/timeline/topic-views.ts`), a child of this route - shows the first ten
  '/o/:org/topics/:topic/timeline/all': {
    landing: '/o/:org/topics/:topic',
    module: 'src/ui/screens/timeline/TimelineAllScreen.tsx',
  },
  // every card of one column of a topic's status board, and every lane of its swimlane (WM-20): the board - the view
  // `board` of the topic's shell (`screens/board/topic-views.ts`), a child of this route - shows the first ten of each
  '/o/:org/topics/:topic/board/columns/:column': {
    landing: '/o/:org/topics/:topic',
    module: 'src/ui/screens/board/BoardColumnScreen.tsx',
  },
  '/o/:org/topics/:topic/board/lanes': {
    landing: '/o/:org/topics/:topic',
    module: 'src/ui/screens/board/BoardLanesScreen.tsx',
  },
  // every task of one sprint of a topic's board, and every task of its backlog proper (WM-21): the backlog - the view
  // `backlog` of the topic's shell (`screens/backlog/topic-views.ts`), a child of this route - shows the first three of a
  // sprint and the first ten of the backlog proper
  '/o/:org/topics/:topic/backlog/sprints/:sprint': {
    landing: '/o/:org/topics/:topic',
    module: 'src/ui/screens/backlog/BacklogPartScreen.tsx',
  },
  '/o/:org/topics/:topic/backlog/tasks': {
    landing: '/o/:org/topics/:topic',
    module: 'src/ui/screens/backlog/BacklogPartScreen.tsx',
  },
  // every type a topic's list names, the hidden ones too (WM-19b): the settings - the view `settings` of the topic's
  // shell (`screens/topic-settings/topic-views.ts`), a child of this route - show the first ten
  '/o/:org/topics/:topic/settings/types': {
    landing: '/o/:org/topics/:topic',
    module: 'src/ui/screens/topic-settings/TopicSettingsScreen.tsx',
  },
  // every own issue type and every resolution of the organization, the archived ones too (WM-19a): the landing pages
  // show the first ten live ones
  '/o/:org/settings/issue-types/all': {
    landing: '/o/:org/settings/issue-types',
    module: 'src/ui/screens/work-config/IssueTypesScreen.tsx',
  },
  // every rule of when the hub merges, with the form that sets one (ADR-1153, amendment of 2026-12-26)
  '/o/:org/settings/merge-rules/all': {
    landing: '/o/:org/settings/merge-rules',
    module: 'src/ui/screens/merge-rules/MergeRulesScreen.tsx',
  },
  '/o/:org/settings/resolutions/all': {
    landing: '/o/:org/settings/resolutions',
    module: 'src/ui/screens/work-config/ResolutionsScreen.tsx',
  },
  // every automation rule of the organization, the archived ones too, and every run of a rule on the tasks of one
  // workgroup (WM-15a): the organization's page and the rule's page show the first ten
  '/o/:org/settings/automation/all': {
    landing: '/o/:org/settings/automation',
    module: 'src/ui/screens/automation/RulesScreen.tsx',
  },
  '/o/:org/settings/automation/rules/:rule/runs': {
    landing: '/o/:org/settings/automation/rules/:rule',
    module: 'src/ui/screens/automation/RuleScreen.tsx',
  },
  // every rule that acts on a topic's tasks, the archived ones too (WM-15a): the view `automation` of the topic's shell
  // (`screens/automation/topic-views.ts`), a child of this route, shows the first ten
  '/o/:org/topics/:topic/automation/all': {
    landing: '/o/:org/topics/:topic',
    module: 'src/ui/screens/automation/RulesScreen.tsx',
  },
  // the task pages (calm pages WP-1): each full list in the shared shell around a body of its own
  '/o/:org/situation': {
    landing: '/o/:org',
    // every task of one situation of the start page: the attention list with its window, searched and ordered. While
    // the start page of net free is on (ADR-1189) its landing page links it from the number of the situation and its
    // way back leads there as well (decided in `HomeSituationScreen`; `LINKS` names every place that links it). With
    // `?show=steps` it is the full list of the reader's open steps (ADR-2911)
    module: 'src/ui/screens/home/HomeScreen.tsx',
    view: 'src/ui/screens/home/OpenSteps.tsx',
  },
  // the other organizations with tasks of a situation, or with open tasks by person: the one link "In other
  // organizations" with their number leads here (`ElsewhereLink`)
  '/o/:org/situation/organizations': {
    landing: '/o/:org/situation',
    module: 'src/ui/screens/home/ElsewhereScreen.tsx',
  },
  // every open main agent of one person: the rows the person's opened row shows the first ten of
  '/o/:org/people/:person': {
    landing: '/o/:org/people',
    module: 'src/ui/screens/home/people/PersonAgentsScreen.tsx',
  },
  '/o/:org/deploys': {
    landing: '/o/:org',
    // every open deploy request that waits for the user (ADR-849 section 7): Home shows their number (ADR-3861)
    module: 'src/ui/screens/home/DeploysScreen.tsx',
  },
  '/o/:org/github-quota': {
    landing: '/o/:org',
    // every GitHub identity with its free share: the rows of the section "GitHub quota", which shows the first ten
    module: 'src/ui/screens/home/GitHubQuotaScreen.tsx',
  },
  '/o/:org/people': {
    landing: '/o/:org',
    // every person with open main agents: the rows of the start page's view "By person", searched and ordered. While
    // the start page of net free is on (ADR-1189) the landing page of the tasks links it and its way back leads there
    module: 'src/ui/screens/home/people/PeopleScreen.tsx',
  },
  '/o/:org/tasks/all': {
    landing: '/o/:org/tasks',
    // every task of the readable workgroups: list, table and board, the saved views and every filter (ADR-108)
    module: 'src/ui/screens/tasks/OverviewScreen.tsx',
    own:
      'the one Tasks page of the DFX Work design at both addresses: the head, the filter card, "More filters and ' +
      'counts", the list with its preview, the table and the board (a full list of its own, `Page` with `fullList`)',
  },
  '/o/:org/w/:wg/all': {
    landing: '/o/:org/w/:wg',
    // every task of one workgroup with its filters
    module: 'src/ui/screens/tasks/TaskListScreen.tsx',
  },
  // the pull requests of a workgroup (calm pages WP-6): every open pull request with search, order and filters; the
  // default workgroup's former addresses below `/o/:org/pulls` lead to these (owner decision of 2026-12-19)
  '/o/:org/w/:wg/pulls/all': {
    landing: '/o/:org/w/:wg/pulls',
    module: 'src/ui/screens/pulls/PullsAllScreen.tsx',
    // the same three addresses while the hub has `pulls_one_page` on, there with `?held=unknown` the linked ones whose
    // state the hub does not know (`HubUnknown`, `VIEWS`); with `?list=involved` every task that worked on the link its
    // epoch and tag name
    view: ['src/ui/screens/pulls/PullsHubLists.tsx', 'src/ui/pulls/InvolvedAll.tsx'],
  },
  // every responsible person of the open pull requests older than 24 hours (PR-STALE-BY-PERSON)
  '/o/:org/w/:wg/pulls/people': {
    landing: '/o/:org/w/:wg/pulls',
    module: 'src/ui/screens/pulls/PullsPeopleScreen.tsx',
  },
  // the merged pull requests whose reviews or fixes are pending (ADR-1153), which the open list never holds
  '/o/:org/w/:wg/pulls/obligations': {
    landing: '/o/:org/w/:wg/pulls',
    module: 'src/ui/screens/pulls/PullsObligationsScreen.tsx',
  },
  // every approval key of the person (ADR-1821 section 2): the operator details of the card "Production release" and of
  // the release pull request show the first ten
  '/o/:org/w/:wg/pulls/release-keys': {
    landing: '/o/:org/w/:wg/pulls',
    module: 'src/ui/screens/pulls/ReleaseKeysScreen.tsx',
  },
  // milestones (ADR-1049 section 9): every milestone, and the three lists of one milestone
  '/o/:org/milestones/all': {
    landing: '/o/:org/milestones',
    module: 'src/ui/screens/milestones/MilestonesScreen.tsx',
  },
  '/o/:org/milestones/:milestone/prs': {
    landing: '/o/:org/milestones/:milestone',
    module: 'src/ui/screens/milestones/MilestoneScreen.tsx',
  },
  '/o/:org/milestones/:milestone/tasks': {
    landing: '/o/:org/milestones/:milestone',
    module: 'src/ui/screens/milestones/MilestoneScreen.tsx',
  },
  '/o/:org/milestones/:milestone/items': {
    landing: '/o/:org/milestones/:milestone',
    module: 'src/ui/screens/milestones/MilestoneScreen.tsx',
  },
  // every link of one pull request opened by its GitHub-shaped address (PR-DEEP-LINK): its overview shows the first ten;
  // with `?list=release` every workgroup of its release action (ADR-1821 section 15), a second list of the same module,
  // with `?list=reviews` every organization that keeps the release, each with its reviews, and of one organization every
  // record of its earlier heads, every finding of one review, every blocker of its stored decision, every task that
  // worked on it in a workgroup, every task that took part whatever its workgroup and everything one act of a person
  // passed over
  '/github/:owner/:repo/pull/:number/all': {
    landing: '/github/:owner/:repo/pull/:number',
    module: 'src/ui/screens/github-pull/PullDeepLinkScreen.tsx',
    view: [
      'src/ui/release/ReleaseReviewsAll.tsx',
      'src/ui/records/RecordLists.tsx',
      'src/ui/pulls/InvolvedAll.tsx',
      'src/ui/pulls/OthersAll.tsx',
      'src/ui/personacts/PassedAll.tsx',
    ],
  },
  // every start of checks of that pull request in one workgroup (docs/platform/pull-request-records.md, "The comments
  // end"): its section "Heavy checks" on the overview shows the newest five
  '/github/:owner/:repo/pull/:number/ci-starts/:wg': {
    landing: '/github/:owner/:repo/pull/:number',
    module: 'src/ui/cistart/CiStartsAll.tsx',
  },
  // every note of tasks about that pull request in one organization (ADR-2925): its notes card shows the newest five
  '/github/:owner/:repo/pull/:number/notes/:org': {
    landing: '/github/:owner/:repo/pull/:number',
    module: 'src/ui/records/PullNotesAll.tsx',
  },
  // every transition of its newest merge by the hub in one workgroup (ADR-1660): the card "Merge by the hub" on the
  // overview shows the newest ten
  '/github/:owner/:repo/pull/:number/merge-history/:org/:wg': {
    landing: '/github/:owner/:repo/pull/:number',
    module: 'src/ui/merges/MergeHistoryAll.tsx',
  },
  // everything a release brings and every step of its rollout in one workgroup (ADR-1821): the release section on the
  // overview shows the first ten of each part and the newest ten steps
  '/github/:owner/:repo/pull/:number/release/:org/:wg': {
    landing: '/github/:owner/:repo/pull/:number',
    module: 'src/ui/release/ReleaseListAll.tsx',
  },
  '/github/:owner/:repo/pull/:number/release-steps/:org/:wg': {
    landing: '/github/:owner/:repo/pull/:number',
    module: 'src/ui/release/RolloutStepsAll.tsx',
  },
  // the page a release is approved on (ADR-1821 section 4): the release section shows the first ten lines of the text;
  // the open checks, the checks GitHub requires and the approvals given are steps of the page, one list each
  '/github/:owner/:repo/pull/:number/release-sign/:org/:wg': {
    landing: '/github/:owner/:repo/pull/:number',
    module: 'src/ui/release/ReleaseSign.tsx',
  },
  // the deploy targets of a workgroup (ADR-849 section 4): its settings show the newest ten, each target the first ten
  // people to ask
  '/o/:org/w/:wg/settings/deploy-targets': {
    landing: '/o/:org/w/:wg/settings',
    module: 'src/ui/release/DeployTargetsAll.tsx',
  },
  '/o/:org/w/:wg/settings/deploy-targets/:target/people': {
    landing: '/o/:org/w/:wg/settings/deploy-targets',
    module: 'src/ui/release/DeployTargetPeople.tsx',
  },
  // the merge grants of a workgroup and the merge managers of its organization (ADR-1660): the merge section of the
  // workgroup's settings shows the newest ten that hold now
  '/o/:org/w/:wg/settings/merge-grants': {
    landing: '/o/:org/w/:wg/settings',
    module: 'src/ui/merges/MergeGrantsAll.tsx',
  },
  '/o/:org/w/:wg/settings/merge-managers': {
    landing: '/o/:org/w/:wg/settings',
    module: 'src/ui/merges/MergeManagersAll.tsx',
  },
  // the rows behind the figures of a GitHub owner's page (ADR-2895)
  '/github/:owner/tests': {
    landing: '/github/:owner',
    module: 'src/ui/screens/github-owner/EntriesScreen.tsx',
  },
  '/github/:owner/endpoints': {
    landing: '/github/:owner',
    module: 'src/ui/screens/github-owner/EntriesScreen.tsx',
  },
  '/github/:owner/ignored': {
    landing: '/github/:owner',
    module: 'src/ui/screens/github-owner/EntriesScreen.tsx',
  },
  // every row of its table "Ignored per repository" (ADR-3234)
  '/github/:owner/ignored/repositories': {
    landing: '/github/:owner',
    module: 'src/ui/screens/github-owner/IgnoredReposScreen.tsx',
  },
  // every approval key of the person below the approval page of a production deploy request (ADR-849 section 7)
  '/deploy/:target/:request/keys': {
    landing: '/deploy/:target/:request',
    module: 'src/ui/screens/deploy/DeployApprovalScreen.tsx',
  },
  // ADR-1035 section 7 as ADR-1137 section 9 keeps it: every core repository, one repository's first pull requests
  // and all of them
  '/o/:org/repos/all': { landing: '/o/:org/repos', module: 'src/ui/screens/repos/ReposScreen.tsx' },
  // every measuring run of the organization (ADR-2852)
  '/o/:org/repos/measuring/runs/all': {
    landing: '/o/:org/repos/measuring',
    module: 'src/ui/screens/repos/AllMeasuringScreen.tsx',
  },
  // every night of the organization without a measuring run (ADR-2852)
  '/o/:org/repos/measuring/nights/all': {
    landing: '/o/:org/repos/measuring',
    module: 'src/ui/screens/repos/AllNightsScreen.tsx',
  },
  // every row of develop that needs a person before it is too old (ADR-2852)
  '/o/:org/repos/measuring/given/all': {
    landing: '/o/:org/repos/measuring',
    module: 'src/ui/screens/repos/AllGivenUpScreen.tsx',
  },
  '/o/:org/repos/:owner/:name': {
    landing: '/o/:org/repos',
    module: 'src/ui/screens/repos/RepoScreen.tsx',
    own: 'the page of one repository: its facts and its first five pull requests',
  },
  '/o/:org/repos/:owner/:name/pulls': {
    landing: '/o/:org/repos/:owner/:name',
    module: 'src/ui/screens/repos/RepoListScreen.tsx',
  },
  // everything behind the red branches of one repository (ADR-4679)
  '/o/:org/repos/:owner/:name/branches': {
    landing: '/o/:org/repos/:owner/:name',
    module: 'src/ui/screens/repos/BranchListScreen.tsx',
  },
  // ADR-1516 as a calm page (owner decision of 2026-12-18), below the one entry "Pull Requests" (owner decision of
  // 2026-12-19): every repository of the open pull request overview, and one repository's open pull requests
  '/o/:org/pulls/repos': { landing: '/o/:org/pulls', module: 'src/ui/screens/open-pulls/OpenPullsScreen.tsx' },
  // every open pull request of these repositories, the list the figures of the overview lead to (ADR-1516 section 15)
  '/o/:org/pulls/open': { landing: '/o/:org/pulls', module: 'src/ui/screens/open-pulls/EveryOpenScreen.tsx' },
  '/o/:org/pulls/repos/:owner/:name': {
    landing: '/o/:org/pulls',
    module: 'src/ui/screens/open-pulls/RepoPullsScreen.tsx',
  },
};

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = join(dir, name);
    return statSync(full).isDirectory() ? sources(full) : /\.tsx?$/.test(name) ? [full] : [];
  });
}

/** The code of a module without its comments (they name routes and components in prose). */
const code = (text: string): string =>
  text
    .replace(/\{?\/\*[\s\S]*?\*\/\}?/g, '')
    .split('\n')
    .filter((line) => !/^\s*\/\//.test(line))
    .join('\n');

/** Helpers outside `src/ui` that return a link path: a module that calls one links to every path its body names, and
 *  to every path of a helper its body calls in turn. */
const LINK_HELPERS: Readonly<Record<string, string>> = {
  accessPage: 'src/core/tasks/combination.ts',
  loginPath: 'src/core/subscriptions/subscriptions.ts',
  startLoginPath: 'src/core/subscriptions/subscriptions.ts',
  notificationTarget: 'src/core/notifications/text.ts',
  conversationPath: 'src/ui/screens/messages/paths.ts',
  approvalPath: 'src/core/deploy/openRequest.ts',
  measuringPath: 'src/ui/screens/repos/parts.tsx',
};

/** The modules that hold the navigation itself (its entries, the settings pages and the redirects of ADR-642 section
 *  5): they name every place, so the link check skips them. */
const NAVIGATION = /(\/screens\/[^/]+\/routes\.tsx|\/nav\.ts|\/settings\/pages\.ts)$/;

/** The body of the exported function `name` in the module at `path` (to the first line that closes it, of an arrow
 *  function to the end of its statement). */
const helperBody = (name: string, path: string): string =>
  new RegExp(`export (?:function ${name}\\([\\s\\S]*?\\n\\}|const ${name} = [\\s\\S]*?;\\n)`).exec(
    code(readFileSync(join(WEB_DIR, path), 'utf8')),
  )![0];

/** The settings page a `pagePath(<page>, …)` call names: a page literal (`'connections'`), or the `page` of the section
 *  module imported under that name (`import { section as telegram } from '../telegram'`, `telegram.page`). A call the
 *  check cannot resolve fails it, so no link to a settings page stays invisible to the link check. */
function pageOf(arg: string, text: string, full: string): string {
  const literal = /^'(\w+)'$/.exec(arg)?.[1];
  if (literal !== undefined) return literal;
  const name = /^(\w+)\.page$/.exec(arg)?.[1];
  const from =
    name === undefined
      ? undefined
      : new RegExp(`import \\{[^}]*\\bsection as ${name}\\b[^}]*\\} from '([^']+)'`).exec(text)?.[1];
  if (from === undefined) throw new Error(`${full}: pagePath(${arg}) names no page the link check resolves`);
  const base = join(dirname(full), from);
  const module = [`${base}.tsx`, `${base}.ts`, join(base, 'index.tsx'), join(base, 'index.ts')].find(existsSync)!;
  return /\bpage: '(\w+)'/.exec(readFileSync(module, 'utf8'))![1]!;
}

/** The paths of the settings pages a module links to through `pagePath` (as literals for the link check). */
const pageLinks = (text: string, full: string): string[] =>
  [...text.matchAll(/\bpagePath\(\s*([^,)]+?)\s*,/g)].map(
    (m) => `'${SETTINGS_PAGES[pageOf(m[1]!, text, full) as keyof typeof SETTINGS_PAGES]}'`,
  );

const FILES = sources(join(WEB_DIR, 'src/ui')).map((full) => {
  const text = code(readFileSync(full, 'utf8'));
  const path = relative(WEB_DIR, full).split('\\').join('/');
  const called = (source: string) =>
    Object.entries(LINK_HELPERS)
      .filter(([name]) => new RegExp(`\\b${name}\\(`).test(source))
      .map(([name, helper]) => helperBody(name, helper));
  const direct = called(text);
  const helpers = [...direct, ...direct.flatMap(called)];
  const pages = NAVIGATION.test(path) ? [] : pageLinks(text, full);
  return { path, text, links: [text, ...helpers, ...pages].join('\n') };
});

/** The modules that render `<name`. */
const renderers = (name: string): string[] =>
  FILES.filter((file) => new RegExp(`<${name}[\\s/>]`).test(file.text))
    .map((file) => file.path)
    .sort();

/** The modules that pass the component `name` to a list as its `Row`. */
const passers = (name: string): string[] =>
  FILES.filter((file) => new RegExp(`\\bRow=\\{${name}\\}`).test(file.text)).map((file) => file.path);

/** The modules that render the exported component `name`: a module with a local component of the same name renders its
 *  own one, a different view (the `RunView` of the tab "CI" is not the one of the chat item `workvm.run`, the `InviteList` of
 *  the platform invitations not the one of the organization's). */
const exportedRenderers = (name: string): string[] =>
  renderers(name).filter(
    (path) => !new RegExp(`^(?:function|const) ${name}\\b`, 'm').test(FILES.find((file) => file.path === path)!.text),
  );

const patterns = (entry: { readonly to: string; readonly also?: readonly string[] }) => [
  entry.to,
  ...(entry.also ?? []),
];

describe('the navigation tree', () => {
  it('gives every route exactly one place: one navigation entry, or a named page outside the main navigation', () => {
    const entries = navEntries();
    const places = screenRoutes().map((route) => {
      const path = route.path!;
      const owners = entries.filter(
        (entry) => patterns(entry).includes(path) || (entry.nested === true && path.startsWith(`${entry.to}/`)),
      );
      return { path, owners: owners.map((entry) => entry.id), outside: Object.hasOwn(OUTSIDE, path) };
    });
    const wrong = places.filter((place) => place.owners.length + (place.outside ? 1 : 0) !== 1);
    expect(wrong).toEqual([]);
    // every page outside the main navigation is a route
    expect(Object.keys(OUTSIDE).filter((path) => !places.some((place) => place.path === path))).toEqual([]);
  });

  it('gives every full list its sub-page below its landing page, in the shared shell (ADR-796)', () => {
    const routes = screenRoutes().map((route) => route.path);
    const shell = /<FullListPage[\s/<>]/;
    for (const [path, page] of Object.entries(SUB_PAGES)) {
      expect(routes, path).toContain(path);
      expect(routes, path).toContain(page.landing);
      expect(path.startsWith(`${page.landing}/`), path).toBe(true);
      const module = FILES.find((file) => file.path === page.module);
      expect(module, page.module).toBeDefined();
      if (page.own === undefined) expect(shell.test(module!.text), page.module).toBe(true);
    }
    for (const [path, module] of Object.entries(LIST_ROUTES)) {
      expect(routes, path).toContain(path);
      expect(FILES.find((file) => file.path === module)?.text, module).toMatch(shell);
    }
    // the shell is rendered by the modules of these pages only: a full list never stands on a page with anything else
    const shells = FILES.filter((file) => shell.test(file.text) && !file.path.startsWith('src/ui/calm/')).map(
      (file) => file.path,
    );
    const modules = Object.values(SUB_PAGES)
      .filter((page) => page.own === undefined)
      .flatMap((page) => [page.module, ...[page.view ?? []].flat()]);
    expect(shells.sort()).toEqual([...new Set([...modules, ...Object.values(LIST_ROUTES)])].sort());
  });

  it('names known categories only, and every category of the menu has pages', () => {
    const ids = CATEGORIES.map((category) => category.id);
    const entries = navEntries();
    expect(entries.filter((entry) => entry.category !== undefined && !ids.includes(entry.category))).toEqual([]);
    for (const category of CATEGORIES)
      expect(
        entries.some((entry) => entry.category === category.id),
        category.id,
      ).toBe(true);
    // a category and an entry never share an id (the main navigation lists both)
    expect(ids.filter((id) => entries.some((entry) => entry.id === id))).toEqual([]);
  });

  it('puts every settings section on one page and gives every page its route and its entry', () => {
    const sections = settingsSections();
    const routes = screenRoutes().map((route) => route.path);
    const entries = navEntries();
    for (const [page, path] of Object.entries(SETTINGS_PAGES)) {
      expect(
        sections.some((section) => section.page === page),
        page,
      ).toBe(true);
      expect(routes, page).toContain(path);
      expect(entries.some((entry) => entry.to === path)).toBe(true);
    }
  });
});

describe('every view in one place', () => {
  it('renders each view in its one module only', () => {
    // a list renders a view also when it gets it as its `Row`
    const places = (name: string): string => [...new Set([...renderers(name), ...passers(name)])].sort().join();
    expect(Object.entries(VIEWS).filter(([name, module]) => places(name) !== module)).toEqual([]);
    expect(Object.entries(ROWS).filter(([name, module]) => passers(name).join() !== module)).toEqual([]);
    // the check finds a module that only passes a row, so a second one with `Row={ListRow}` fails it
    expect(renderers('MonitorRow')).toEqual([]);
    expect(places('MonitorRow')).toBe(ROWS.MonitorRow);
  });

  it('shows each figure without a component of its own in its one module only', () => {
    for (const [name, module] of Object.entries(FIGURES)) {
      const named = [name, `${name}.value`].flatMap((key) => [`'${key}'`, `"${key}"`]);
      const shown = FILES.filter((file) => named.some((literal) => file.text.includes(literal)));
      expect(
        shown.map((file) => file.path),
        name,
      ).toEqual([module]);
    }
  });

  it('keeps the overlapping views of ADR-642 section 6 at their named places', () => {
    for (const [name, kept] of Object.entries(KEPT)) expect(renderers(name), name).toEqual([...kept.modules].sort());
  });

  it('names every view component rendered by several modules, with the reason', () => {
    const exported = new Set(
      FILES.flatMap((file) =>
        [...file.text.matchAll(/export (?:function|const) ([A-Z][A-Za-z0-9]*)/g)].map((m) => m[1]!),
      ),
    );
    const several = [...exported].filter((name) => VIEW_NAME.test(name) && exportedRenderers(name).length > 1).sort();
    // a kept overlap of several modules is named in `KEPT` (checked at its places above)
    const kept = Object.entries(KEPT)
      .filter(([name, entry]) => VIEW_NAME.test(name) && entry.modules.length > 1)
      .map(([name]) => name);
    expect(several).toEqual([...Object.keys(SHARED), ...kept].sort());
    for (const [name, shared] of Object.entries(SHARED))
      if (shared.modules.length > 0) expect(renderers(name), name).toEqual([...shared.modules].sort());
  });

  it('links to the one place of a view only from the listed places', () => {
    const found: Record<string, string[]> = {};
    for (const file of FILES) {
      if (NAVIGATION.test(file.path)) continue;
      for (const match of file.links.matchAll(/(["'`])(\/[^"'`\s]*|[^"'`\s]*\?tab=[a-z]+[^"'`\s]*)\1/g)) {
        const literal = match[2]!.replace(/\$\{[^}]*\}/g, ':p');
        const tab = /\?tab=([a-z]+)/.exec(literal)?.[1];
        // an interpolation glued to the end of a segment is the query of the link (`/subscriptions/usage/people${query}`)
        const path = literal.split(/[?#]/)[0]!.replace(/([^/]):p$/, '$1');
        const shown = /\?show=/.test(literal) && matchPath('/o/:org', path) !== null;
        const target =
          tab !== undefined
            ? `?tab=${tab}`
            : shown
              ? SHOWN
              : Object.keys(LINKS).find(
                  (place) => !place.startsWith('?') && place !== SHOWN && matchPath(place, path) !== null,
                );
        if (target === undefined || !Object.hasOwn(LINKS, target)) continue;
        found[target] = [...new Set([...(found[target] ?? []), file.path])].sort();
      }
    }
    expect(found).toEqual(
      Object.fromEntries(Object.entries(LINKS).map(([target, from]) => [target, [...from].sort()])),
    );
  });

  it('leads from a tile of the start page to the tasks of its organization with the filter of its count', () => {
    const links = (path: string) =>
      [...FILES.find((file) => file.path === path)!.text.matchAll(/`(\/o\/[^`\s]*\/tasks[^`\s]*)`/g)]
        .map((match) => match[1]!.replace(/\$\{[^}]*\}/g, ':p'))
        .sort();
    for (const [path, tiles] of Object.entries(TASK_TILES)) expect(links(path), path).toEqual(tiles);
  });
});
