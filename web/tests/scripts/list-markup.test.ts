// U-WEB-list-markup (ADR-086 section 1): every list of the web client goes through the shared `WindowedList` or the
// searchable `Picker` (`src/ui/lists`). This source test finds markup made by `.map(` – any keyed JSX element produced
// in a map callback (`<option key>`, `<label key>`, `<div key>`, `<Row key>` …), `<li>`/`<tr>` produced in one, or a
// map inside `<ul>`/`<ol>`/`<tbody>` – anywhere else under `src/ui`. Fixed small lists are allowed by name with their
// number of places and the reason they stay small; a new unbounded list or dialog choice fails here.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { WEB_DIR } from '../helpers';

interface Allowed {
  /** Places in the file (a new list in an allowed file fails as well). */
  readonly count: number;
  readonly reason: string;
}

/** Lists with a fixed small bound. */
const ALLOWED: Readonly<Record<string, Allowed>> = {
  'src/ui/responsive/BottomNav.tsx': { count: 1, reason: 'fixed bottom navigation entries (five)' },
  'src/ui/responsive/Workgroups.tsx': { count: 1, reason: 'workgroups of the org in the phone menu (navigation)' },
  'src/ui/responsive/ToggleGroup.tsx': {
    count: 1,
    reason:
      'the choices of one segmented switch (a handful, closed lists of its callers: groupings, view modes, board ' +
      'columns, the eight colours of an epic)',
  },
  'src/ui/shell/Nav.tsx': { count: 1, reason: 'navigation entries of the registry (a handful)' },
  'src/ui/shell/MoreNav.tsx': { count: 1, reason: 'remaining navigation entries of the registry (a handful)' },
  'src/ui/shell/CategoryNav.tsx': { count: 1, reason: 'the pages of one category of the navigation (a handful)' },
  'src/ui/shell/HeaderSignedIn.tsx': { count: 1, reason: 'header items of the registry (a handful)' },
  'src/ui/shell/header/org-switcher.tsx': { count: 1, reason: 'organisations the user belongs to (a handful)' },
  'src/ui/subscriptions/UseEditor.tsx': { count: 1, reason: 'organisations the user belongs to (a handful)' },
  'src/ui/screens/github-pull/PullDeepLinkScreen.tsx': {
    count: 3,
    reason:
      'the responsible part of each organisation the user belongs to that names the pull request, and its sections ' +
      '"Merge by the hub" and "Heavy checks" per organisation and workgroup that links it (a handful each, ADR-1660)',
  },
  'src/ui/screens/github-owner/OwnerScreen.tsx': {
    count: 8,
    reason:
      'the maintained repositories of one GitHub owner (those of the closed list src/agent_hub/pulls/core_repos.json, a ' +
      'handful) and in each card its pull request states and two lists (closed lists), its branches (at most three in ' +
      'that file) and the release pull requests between them, and the organisations of the user (a handful)',
  },
  'src/ui/screens/github-owner/holds.tsx': {
    count: 2,
    reason:
      'what holds one release pull request: a line per kind of the hub (closed), and in it its counts or the items of the ' +
      'gate (a handful)',
  },
  'src/ui/subscriptions/AddOrgSubscription.tsx': { count: 1, reason: 'the two agent programs (closed list)' },
  'src/ui/subscriptions/AddSeveral.tsx': {
    count: 2,
    reason: 'the rows and the progress of one batch of subscriptions (at most 200, ADR-090, ADR-100)',
  },
  'src/ui/subscriptions/fields.tsx': {
    count: 2,
    reason: 'the three consents of a new account and the organisations the user belongs to (a handful)',
  },
  'src/ui/settings/SettingsScreen.tsx': {
    count: 2,
    reason: 'settings sections of the registry (a handful), and the sections that share one card (two)',
  },
  'src/ui/settings/sections/org-skills/index.tsx': {
    count: 3,
    reason:
      'the workgroups of the organization with their skill source and as choices of the form (a handful) and the three' +
      ' fields of a source (ADR-433)',
  },
  'src/ui/screens/task/Tabs.tsx': { count: 1, reason: 'task tabs of the registry (a handful)' },
  'src/ui/screens/deploy/DeployApprovalScreen.tsx': {
    count: 5,
    reason:
      'the lines of one signed deploy request, shown whole before a signature (the text is at most 1024 bytes, ' +
      'ADR-849 sections 3.3 and 7), its one image artifact (the gate takes at most one), its three time lines, the ' +
      "result lines of the device's newest status about this request (one run), and the reasons signing is refused " +
      '(a closed set of eleven); the approval keys go through the shared list',
  },
  'src/ui/screens/workgroups/WorkgroupsScreen.tsx': {
    count: 3,
    reason:
      'the outdated VMs of one workgroup (a few), their holds and the sessions a switch continues without the state' +
      ' of the old VM (at most 64 holds each, ADR-093 addendum HOT-24)',
  },
  'src/ui/screens/whiteboard/WhiteboardScreen.tsx': { count: 1, reason: 'the fixed whiteboard levels (org, group…)' },
  'src/ui/composer/Composer.tsx': { count: 1, reason: 'chips of the composer (fixed suggestions)' },
  'src/ui/composer/ModeChoice.tsx': {
    count: 2,
    reason: 'the working modes of the catalogue and the modes one needs (at most 64, ADR-098)',
  },
  'src/ui/modes/ModeChips.tsx': { count: 1, reason: 'the working modes that are on for a task (at most 64, ADR-098)' },
  'src/ui/screens/task/TaskModes.tsx': {
    count: 2,
    reason: 'the working modes of a task and those of the catalogue it can switch on (at most 64, ADR-098)',
  },
  'src/ui/composer/Attachments.tsx': { count: 1, reason: 'files attached to one prompt (at most 10, ADR-109)' },
  'src/ui/composer/OrderTodos.tsx': {
    count: 1,
    reason: 'the to-dos of origin order a new task takes (at most MAX_ORDER_TODOS = 20, core/tasks/orderTodos.ts)',
  },
  'src/ui/vm-queue/VmQueue.tsx': {
    count: 2,
    reason: 'the three kinds of VM and the waiting starts one device reports (at most 100, VM-QUEUE)',
  },
  'src/ui/attachments/PromptAttachments.tsx': {
    count: 1,
    reason: 'attachments of one prompt (at most 10, ADR-109)',
  },
  'src/ui/screens/security/SecurityScreen.tsx': { count: 1, reason: 'static points of the security page' },
  'src/ui/screens/session/SessionGraph.tsx': {
    count: 1,
    reason: 'the path from the main session to the page session (its depth: at most five steps)',
  },
  // the public landing page (06-web.md section 2.4a): fixed texts of the catalog, nothing of a user
  'src/ui/screens/landing/LandingScreen.tsx': {
    count: 5,
    reason: 'static anchors, steps, feature cards and points of the landing page',
  },
  // the public page of the offers and prices (06-web.md section 2.4b): fixed texts and the fixed presets, nothing of a
  // user; the sizes of the route stand in the calm `ResponsiveTable`, the figures in the calm `Overview`
  'src/ui/screens/offers/OffersScreen.tsx': { count: 1, reason: 'the three environments an agent gets' },
  'src/ui/screens/offers/Offers.tsx': { count: 1, reason: 'the seven RAM presets of the calculator' },
  'src/ui/screens/landing/art.tsx': { count: 1, reason: 'the three subagents of the hero picture' },
  'src/ui/screens/errors/Unsupported.tsx': { count: 1, reason: 'the list of supported browsers (static)' },
  'src/ui/screens/wg-settings/WgSettingsScreen.tsx': {
    count: 3,
    reason: 'repositories, patterns and errors of one settings document (bounded by its schema)',
  },
  'src/ui/screens/invite/org/OrgInvite.tsx': { count: 1, reason: 'workgroups granted by one invitation' },
  'src/ui/screens/wg-settings/ProfilesSection.tsx': {
    count: 2,
    reason: 'the three read reaches and the operation types of the platform (closed list) of the profile form',
  },
  'src/ui/screens/task/TaskProfile.tsx': {
    count: 1,
    reason: 'native <option>s of the rights profiles usable in the workgroup (administrative set)',
  },
  'src/ui/settings/sections/credentials/CredentialList.tsx': {
    count: 1,
    reason: 'one credential per supported kind (closed list)',
  },
  'src/ui/settings/sections/credentials/Mailbox.tsx': { count: 1, reason: 'the fixed fields of the mailbox form' },
  'src/ui/pulls/AutoMerge.tsx': {
    count: 1,
    reason: 'native <option>s of the three auto-merge settings of a link (on, off, as the task; ADR-695)',
  },
  'src/ui/pulls/Involved.tsx': {
    count: 1,
    reason: 'the tasks of one pull request, one row each (at most 100, the bound of the hub, ADR-650), only on request',
  },
  'src/ui/pulls/Responsible.tsx': {
    count: 1,
    reason:
      'the first tasks of other workgroups that worked on one pull request (at most OTHERS_SHOWN, 10; the rest is one ' +
      'counted line), only on request',
  },
  'src/ui/pulls/Person.tsx': {
    count: 1,
    reason:
      'native <option>s of the responsible person of one pull-request link: the members of the org (its membership, ' +
      'complete by design like the person of a task in TicketForm; PR-AGE-RESPONSIBLE)',
  },
  'src/ui/settings/sections/mailboxes/MailboxesView.tsx': {
    count: 1,
    reason: 'mailboxes of the user (at most 200, ADR-099 section 2)',
  },
  'src/ui/settings/sections/mailboxes/MailboxForm.tsx': { count: 1, reason: 'the fixed fields of the mailbox form' },
  // the agent vault (ADR-904 S1e); its items are the WindowedList `settings.vault`
  'src/ui/settings/sections/vault/VaultView.tsx': {
    count: 2,
    reason:
      "native <option>s of the user's collections: the personal one and one group per organization of GET /v1/me (a " +
      'handful) with its own collection and the workgroups the user reads (administrative grants, as the native ' +
      '<option>s of the org workgroups elsewhere)',
  },
  'src/ui/settings/sections/vault/VaultPolicy.tsx': {
    count: 3,
    reason:
      'the workgroups of one policy (at most 50, MAX_POLICY_WGS of the hub), the workgroups the collection allows ' +
      "(its own one; the organization's active workgroups, as the native <option>s of the org workgroups elsewhere; " +
      "or the user's with explicit access, as ReleaseChoice) with the released ones (at most 50 kept) and the eight " +
      'tools (closed list, TOOLS)',
  },
  'src/ui/settings/sections/vault/VaultForm.tsx': { count: 1, reason: 'the seven item kinds (closed list, KINDS)' },
  'src/ui/settings/sections/vault/VaultReveal.tsx': {
    count: 1,
    reason: 'the fields of one item (at most seven: the fields of its kind, FIELDS)',
  },
  'src/ui/settings/sections/telegram/TelegramView.tsx': {
    count: 1,
    reason: 'Telegram accounts linked to the bot of one user (at most 10, MAX_ACCOUNTS of the telegram_bot record)',
  },
  'src/ui/settings/sections/mailboxes/MailboxCard.tsx': {
    count: 1,
    reason: 'workgroups of one release (at most 50, ADR-099 section 3)',
  },
  'src/ui/settings/sections/credentials/DevicePicker.tsx': {
    count: 1,
    reason: 'native <option>s of the devices of the account (one element each, no layout per row)',
  },
  'src/ui/settings/sections/github/ConnectFlow.tsx': {
    count: 1,
    reason: 'native <option>s of the devices of the account (one element each, no layout per row)',
  },
  'src/ui/settings/ReleaseChoice.tsx': {
    count: 1,
    reason:
      "workgroups of the user's organizations with explicit access and the released ones (at most 50; mailbox and GitHub release, ADR-099, ADR-636)",
  },
  'src/ui/settings/sections/github/Accounts.tsx': {
    count: 2,
    reason:
      'GitHub accounts of one account, each connected by an explicit sign-in at GitHub (administrative set), and the' +
      ' workgroups of a release that could not follow the primary mark (at most 50, `MAX_GITHUB_WGS`, ADR-636)',
  },
  'src/ui/composer/IdentityChoice.tsx': {
    count: 1,
    reason:
      'native <option>s of the GitHub accounts the user may use (own ones, each an explicit sign-in at GitHub, and' +
      " company ones, each connected by an admin: the GitHub App of the org, ADR-681, or the operator's account)",
  },
  'src/ui/composer/ModelChoice.tsx': {
    count: 2,
    reason:
      'native <option>s of the models of the catalog and of the withheld ones (the hub lists at most 256 each, ADR-641)',
  },
  // how a task is handled (ADR-1012)
  'src/ui/composer/HandlingChoice.tsx': {
    count: 2,
    reason:
      'the three ways a task is handled (to-do, one session, orchestrator session: a closed list), as options or ' +
      'as the options of the select',
  },
  'src/ui/screens/tasks/HandlingFilter.tsx': {
    count: 1,
    reason: 'native <option>s of the three ways a task is handled',
  },
  'src/ui/screens/task-handling/TaskHandlingScreen.tsx': {
    count: 2,
    reason:
      "the three model fields of the organization's setting and the native <option>s of the models of the catalog " +
      '(the hub lists at most 256, ADR-641)',
  },
  'src/ui/screens/github-accounts/CompanyAccountsScreen.tsx': {
    count: 1,
    reason:
      'the checkboxes of the workgroups a company GitHub account is enabled for (ADR-113; the active workgroups of the' +
      ' org); the accounts themselves are the card table',
  },
  'src/ui/screens/wg-settings/GithubDefault.tsx': {
    count: 1,
    reason: 'native <option>s of the company GitHub accounts of the org (each connected by an admin)',
  },
  'src/ui/screens/wg-settings/AutoMergeSection.tsx': {
    count: 1,
    reason: 'native <option>s of the company GitHub accounts of the org as merge account (ADR-695 D4)',
  },
  // captured tasks (E-41, ADR-107)
  'src/ui/screens/tasks/TicketForm.tsx': {
    count: 5,
    reason:
      "native <option>s of a task's fields: the members of the org (its membership, complete by design like GET " +
      '/v1/orgs/{org}), its topics (the newest TOPIC_PAGES pages of topic.profile), the GitHub suggestions (the ' +
      "user's GitHub accounts and the workgroup's repository list, at most 500 by its schema) and the four urgencies",
  },
  'src/ui/screens/tasks/TicketFilters.tsx': {
    count: 1,
    reason: 'native <option>s of the filters: the three statuses, the four urgencies, the members and topics as above',
  },
  'src/ui/screens/tasks/CaptureForm.tsx': {
    count: 2,
    reason:
      'native <option>s of the workgroups the user may write (administrative grants, as the analysis dialog) and the ' +
      'custom fields of the chosen topic (at most 50 per topic, ADR-455 section 2)',
  },
  // Jira-like tickets (ADR-455)
  'src/ui/screens/tasks/fieldkit.tsx': {
    count: 2,
    reason:
      'the options of one single choice field (at most 50 per field; a multiple choice is a searchable Picker) and ' +
      'the labels of one task (at most 20)',
  },
  'src/ui/screens/tasks/FieldsDialog.tsx': {
    count: 5,
    reason:
      'the fields of one topic (at most 50) with their options (at most 50 per field), the six field types (closed ' +
      'list, twice) and the two bounds of a number',
  },
  'src/ui/screens/tasks/LabelsDialog.tsx': {
    count: 1,
    reason: 'the eight label colors (closed list); the labels themselves are a searchable Picker',
  },
  'src/ui/screens/tasks/QueryBar.tsx': {
    count: 1,
    reason: "the options of the query field's completion, at most OPTIONS_MAX (20) of core/query/complete.ts",
  },
  'src/ui/screens/tasks/TableView.tsx': {
    count: 13,
    reason:
      'a real table of every loaded row, a sliding window of TABLE_ROWS (200) of them rendered at a time ' +
      '(RowWindow.tsx: "Previous 200" and "Next 200" move it, never more than 200 rows): the ' +
      'columns to choose (the twelve built-ins and the fields of one ' +
      'topic, at most 50), the narrower/wider pair, the <col>s, header cells, filter cells and cells of the shown ' +
      'columns, the options of a column filter or cell editor (statuses, urgencies, members, topics, labels, at most 50 ' +
      'options of a field), the two bounds of a range, the hints of one value (at most three), the rows, and grouped ' +
      '(ADR-455 section 5a) the groups of those rows (one <tbody> each) with their rows',
  },
  'src/ui/screens/tasks/Grouping.tsx': {
    count: 1,
    reason:
      'native <option>s of the groupings: five built-ins and the single-choice fields of one topic (at most 50, ADR-455 ' +
      'section 5a)',
  },
  'src/ui/screens/task/TaskCustomFields.tsx': {
    count: 3,
    reason:
      'the fields of the task topic (at most 50), the values of fields of an earlier topic of the task and the hints ' +
      'of one value (at most three)',
  },
  'src/ui/screens/task/TaskLinks.tsx': {
    count: 2,
    reason:
      'the five link kinds (closed list) and at most CANDIDATES (8) tasks to pick; the links themselves are a ' +
      'WindowedList (task.links)',
  },
  'src/ui/screens/task/TaskFields.tsx': { count: 1, reason: 'the three statuses of a task (closed list)' },
  // the task page in two columns (work management, WM-08)
  // WM-15b: the full list of the runs on a task is the WindowedList task.rule-runs
  'src/ui/screens/task/work/AutomationField.tsx': {
    count: 1,
    reason: 'the newest five runs of the rules on a task (calm pages C3); every run is on its sub-page',
  },
  'src/ui/screens/task/work/ChoiceMenu.tsx': {
    count: 1,
    reason: 'the types a topic offers (at most 105, the hub bound of a topic list: five built-in and own types)',
  },
  'src/ui/screens/task/work/DetailColumn.tsx': {
    count: 1,
    reason: 'the sections of the detail column (a registry of a handful, each package adds one)',
  },
  'src/ui/screens/task/work/ParentField.tsx': {
    count: 1,
    reason: 'the candidates of the parent picker: at most eight of the bounded pages the hub answers',
  },
  'src/ui/screens/task/work/StatusButton.tsx': {
    count: 1,
    reason: 'the live resolutions of the organization (at most 20, the hub bound)',
  },
  'src/ui/screens/task/work/TaskChildren.tsx': {
    count: 1,
    reason: 'the first ten children of a task (calm pages C3); the full list is a windowed list on its sub-page',
  },
  // WM-17: the full lists of the watchers and of the work logs are the WindowedLists task.watchers and task.worklogs
  'src/ui/screens/task/work/TimeField.tsx': {
    count: 3,
    reason: 'the three figures of the time, the newest five work logs (calm pages C3) and the three ways of a log',
  },
  'src/ui/screens/task/work/WatchersField.tsx': {
    count: 1,
    reason: 'the first five watchers (calm pages C3); the person to add is chosen in the shared Picker',
  },
  'src/ui/settings/sections/work-notifications/index.tsx': {
    count: 1,
    reason: 'one switch per preference key of the registry of notification kinds (a handful)',
  },
  'src/ui/screens/task/glance/GlancePulls.tsx': {
    count: 1,
    reason:
      'the stages of one pull request: the branches of its release flow after its base (closed list of ' +
      'src/agent_hub/pulls/core_repos.json, at most three); its pull requests are an OverviewList and the ' +
      'WindowedList task.glance.pulls',
  },
  'src/ui/screens/devices/DeviceCard.tsx': {
    count: 2,
    reason:
      'the capacity details of one device (closed list of fields) and its measured facts (network, uptime, prepared ' +
      'VMs: at most three)',
  },
  'src/ui/browser/BrowserTab.tsx': {
    count: 2,
    reason:
      'its own window of the action record (RECORD_ROWS = 20 rows, older pages on request) and the three ' +
      'bandwidth choices (closed list)',
  },
  'src/ui/task-tabs/people.tsx': {
    count: 1,
    reason:
      'consumption per person (KOR-46): one row per member who caused charges in the 30 days or the task, at most ' +
      "the contract's 10 000 (the org's membership, complete by design like GET /v1/orgs/{org})",
  },
  'src/ui/settings/sections/language/index.tsx': { count: 1, reason: 'the supported locales (closed list)' },
  'src/ui/chat-items/operation/Card.tsx': {
    count: 4,
    reason:
      'facts of one operation; one GitHub page of issues or pull requests and one page of comments (per_page at most ' +
      '100) and the labels of one entry (at most 100, runner github/issues.py)',
  },
  'src/ui/claude-items/parts/Operation.tsx': {
    count: 3,
    reason:
      'the Claude Code form of the operation card (ADR-105 addendum): the labels of one entry (at most 100), one ' +
      'GitHub page of issues or pull requests (per_page at most 100) and the facts of one operation',
  },
  'src/ui/claude-items/parts/File.tsx': {
    count: 2,
    reason:
      'the two parts of a change summary (added, removed) and the rows of one diff of an event stored with its patch ' +
      'before 2026-12-12: DIFF_ROWS (50) or WRITE_ROWS (10) until opened, a patch of at most 64 KiB as stored then',
  },
  'src/ui/claude-items/parts/Hook.tsx': {
    count: 1,
    reason: 'the denials of one run of tool calls (at most RUN_MAX = 50 items, core/chat/claude.ts groupTools)',
  },
  'src/ui/claude-items/tool-group.tsx': {
    count: 3,
    reason:
      'the parts of one summary line (read, searched, ran and one per MCP server) and the calls and hook decisions ' +
      'of one run (at most RUN_MAX = 50, core/chat/claude.ts groupTools)',
  },
  'src/ui/claude-items/mac.state.tsx': { count: 1, reason: 'the at most four fixed lines of one Mac state' },
  'src/ui/browser/ClaudeState.tsx': { count: 1, reason: 'the at most four fixed lines of one browser state' },
  'src/ui/countdown/CountdownPanel.tsx': { count: 1, reason: 'the fixed steps of the countdown' },
  'src/ui/shell/bell/Bell.tsx': { count: 1, reason: 'at most 3 toasts (core/store/slices/notifications.ts)' },
  'src/ui/shell/header/credentials.tsx': { count: 1, reason: 'at most 3 toasts (core/store/slices/credentials.ts)' },
  'src/ui/settings/sections/model-quotas/index.tsx': {
    count: 1,
    reason: 'the operator subscriptions configured for the platform',
  },
  'src/ui/settings/sections/model/index.tsx': {
    count: 3,
    reason:
      'the fixed access kinds, the models of the catalog for one access kind (one ModelOptions for both model rows, ' +
      'main agent and subagents, ADR-1032) and the two fallback settings (ADR-081 section 1)',
  },
  'src/ui/charts/DataTable.tsx': {
    count: 5,
    reason:
      'at most TABLE_ROWS buckets of a chart range (the newest of the hourly bars of 30 and 90 days, with a note), a ' +
      'real table (header cells, rows, cells), and the columns a chart adds without a line of its own (a handful of ' +
      'its caller, `ChartProps.columns`: the two device counts of the platform load) in its header and its rows',
  },
  'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx': {
    count: 7,
    reason:
      "the admin's own orgs whose names are read (GET /v1/me, a handful, they render nothing), the hub's three " +
      'hardware sums in the information of the device list (cores, RAM, disk; closed list), the four state tiles ' +
      'and the four states of the filter "State" (offline, paused, restricted, online; closed list), the five fixed ' +
      'columns of the sort select (name, state, load, active, VMs; closed list), the seven fixed VM ' +
      'groups of one device and the orgs one platform device serves (administrative assignments); the devices are ' +
      'a ResponsiveTable of at most 10 rows and a WindowedList on their sub-page, the VMs of a group a WindowedList',
  },
  'src/ui/screens/platform-fleet/FleetState.tsx': {
    count: 1,
    reason:
      'the reasons of the one state of a device as the hub names them (a closed set of reason codes, each at most ' +
      'once per device)',
  },
  'src/ui/screens/platform-fleet/WorkStarts.tsx': {
    count: 1,
    reason:
      'the reasons of the central work starts of one device: the closed set of six reasons of the fleet contract ' +
      '(WORK-DISK), each named once; the devices with waits are a ResponsiveTable of at most 10 rows and a ' +
      'WindowedList on their sub-page',
  },
  'src/ui/screens/monitoring/EntityCharts.tsx': {
    count: 1,
    reason: 'the charts of one entity kind (closed list)',
  },
  'src/ui/charts/RangeSwitch.tsx': {
    count: 1,
    reason: 'the fixed ranges of a time-series chart (a closed list of at most seven)',
  },
  'src/ui/subscriptions/WorkspaceHoursChart.tsx': {
    count: 1,
    reason: 'the first people of a workspace above its bars (at most PEOPLE_SHOWN, five; ADR-896 section 8)',
  },
  'src/ui/charts/Sparkline.tsx': {
    count: 4,
    reason:
      'the series of one chart (a closed list: the metrics of a chart or the providers of the platform), as lines or ' +
      'as one path of bars each (SUB-HOURS), the dots of its preview (at most one per series, ADR-091 section 3d) and ' +
      'the names of the series below the drawing over the full width (ADR-1189 section 11)',
  },
  'src/ui/task-tabs/terminal/ClaudeInput.tsx': {
    count: 1,
    reason: 'the notices above the Claude Code input: at most a failure and "offline" (KONZEPT E-43)',
  },
  'src/ui/task-tabs/terminal/TerminalStart.tsx': {
    count: 1,
    reason: 'the fixed start steps of a session (core/tasks/countdown STEPS, seven)',
  },
  'src/ui/whiteboard/LineDiff.tsx': {
    count: 1,
    reason: 'lines of a clipped diff (useClipped: at most 20 000 characters at a time)',
  },
  // the shared parts of work management (ADR-906 section 10, WM-06)
  'src/ui/work/DragDrop.tsx': {
    count: 2,
    reason:
      'the six dots of the drag handle and the targets of "Move to …" (the targets of one place: the three ' +
      'categories of a status, the columns of a board, at most ten; the moves of the status button, the ' +
      'transitions of a workflow, at most 200 live ones, a few from one status)',
  },
  'src/ui/work/KeyText.tsx': {
    count: 1,
    reason: 'the pieces of one sealed text around its keys (bounded by the text, at most the size of one event)',
  },
  'src/ui/work/TypeIcon.tsx': { count: 1, reason: 'the four bars of the priority signal' },
  // the navigation of work management (ADR-906 section 10, WM-18)
  'src/ui/work/SidebarTopics.tsx': {
    count: 2,
    reason:
      'the first eight topics of the sidebar and the open one (navigation; the list is the page /o/:org/topics), and ' +
      'the views of the open topic (a registry of a handful, each package adds one)',
  },
  'src/ui/work/HeaderWork.tsx': {
    count: 1,
    reason: 'the options of the header search: at most two (the task found, the title search of the overview)',
  },
  'src/ui/screens/topics/TopicShell.tsx': {
    count: 1,
    reason: 'the views of a topic as its page bar (a registry of a handful, each package adds one)',
  },
  'src/ui/screens/board/parts.tsx': {
    count: 1,
    reason: 'native <option>s of the boards of a topic (a handful), shared by the board and the backlog',
  },
  'src/ui/screens/board/BoardScreen.tsx': {
    count: 6,
    reason:
      'the status board of a topic, each list bounded: the figures of ' +
      'the summary (at most five), its columns (a handful) and their heads beside the lanes (from md and on a phone), ' +
      'the first ten cards of each column (the hub page of CARDS_SHOWN; every other one is on ' +
      'the full list /o/:org/topics/:topic/board/columns/:column) and the first ten lanes (every other one is on ' +
      '/o/:org/topics/:topic/board/lanes)',
  },
  'src/ui/screens/timeline/TimelineScreen.tsx': {
    count: 6,
    reason:
      'the timeline of a topic, each list bounded: the first ten epics, and the first ten children of an epic opened ' +
      'on request (the hub page of TIMELINE_SHOWN; every other one is on the full list ' +
      '/o/:org/topics/:topic/timeline/all); the three figures of the summary; the marks of the axis (at most 53, the ' +
      'Mondays of 364 days); the links of a page of ten rows, as marks and as their arrows; and the days of the period ' +
      'as drop targets while a handle is lifted (at most 364, never shown as a list)',
  },
  'src/ui/screens/tasks/CaptureWork.tsx': {
    count: 2,
    reason:
      'native <option>s of the types a topic offers (at most 105, the hub bound of a topic list) and of the open ' +
      'sprints of its Scrum boards (at most 20 per board, the hub bound)',
  },
  // the backlog and the sprints of a topic (ADR-906 sections 4 and 10, WM-21)
  'src/ui/screens/backlog/BacklogScreen.tsx': {
    count: 3,
    reason:
      'the backlog of a topic, each list bounded: native <option>s of its further open sprints (at most 19 of the hub ' +
      'bound of 20; the page shows two sprints), the first tasks of a part (three of a sprint, ten of the backlog ' +
      'proper; every other one is on the full list /o/:org/topics/:topic/backlog/sprints/:sprint or /backlog/tasks), ' +
      'and native <option>s of the planned sprints a completed sprint hands its tasks to (at most 19)',
  },
  'src/ui/screens/backlog/parts.tsx': {
    count: 2,
    reason:
      "the three figures of a sprint's health (to do, in progress, completed) and native <option>s of a board's open " +
      'sprints (at most 20, the hub bound)',
  },
  'src/ui/screens/task/work/SprintField.tsx': {
    count: 1,
    reason: "native <option>s of the open sprints of the Scrum boards of a task's topic (at most 20 per board)",
  },
  'src/ui/work/icons.tsx': { count: 1, reason: 'the paths of one icon (at most eight)' },
  // the organization's configuration of work management (ADR-906 sections 2 and 10, WM-19a)
  'src/ui/screens/work-config/IssueTypesScreen.tsx': {
    count: 3,
    reason:
      'the closed lists of a type in its dialog: native <option>s of the three levels and of the eight colours, and ' +
      'the sixteen icon codes as radio buttons',
  },
  'src/ui/screens/topic-settings/TopicSettingsScreen.tsx': {
    count: 1,
    reason:
      'the closed list of the dialog that adds a type to a topic: native <option>s of the types its list does not ' +
      'name yet (at most the five built-in types and the 50 live own types)',
  },
  'src/ui/screens/topic-settings/BoardsSection.tsx': {
    count: 5,
    reason:
      'the closed lists of the dialogs of a board: native <option>s of its two modes, four swimlanes and three units, ' +
      'its live columns (at most 10, LIVE_COLUMNS of the hub) as rows and as native <option>s of the column of a ' +
      'status, the live statuses of its topic (at most 30, LIVE_STATUSES of a workflow) and its quick filters (at ' +
      'most 10, body_board_profile)',
  },
  'src/ui/screens/automation/RuleScreen.tsx': {
    count: 3,
    reason:
      'the closed list of the workgroups whose runs of a rule are shown (native <option>s of the workgroups of the ' +
      "organization the reader reads) and the numbered list of a rule's actions in their order (at most ten)",
  },
  'src/ui/screens/automation/parts.tsx': {
    count: 1,
    reason: 'the ready rules of the catalog as radio buttons of the dialog of a new rule (at most 20)',
  },

  'src/ui/screens/merge-rules/MergeRulesScreen.tsx': {
    count: 3,
    reason:
      'native <option>s of the form of one rule: the coordinated core repositories (a handful, at most 100), the two ' +
      'times of the merge and the two choices of whose pull requests; the rules themselves are a ' +
      'ResponsiveTable of ten and the windowed list `merge-rules`',
  },
  'src/ui/screens/members/MembersScreen.tsx': { count: 1, reason: 'native <option>s of the org workgroups' },
  'src/ui/screens/messages/MessagesScreen.tsx': {
    count: 1,
    reason: 'native <option>s of the other members of the org, to open a conversation (ADR-1050)',
  },
  'src/ui/analysis/AnalysisButton.tsx': {
    count: 2,
    reason: 'native <option>s of the writable workgroups and of the four period presets (ADR-097 section 6)',
  },
  'src/ui/analysis/Adopt.tsx': { count: 1, reason: 'the two whiteboard levels of "Adopt" (workgroup, organization)' },
  'src/ui/settings/ActiveOrg.tsx': { count: 1, reason: 'native <option>s of the orgs of the account (GET /v1/me)' },
  'src/ui/screens/members/InviteSection.tsx': {
    count: 2,
    reason: 'the org workgroups with their access and the fixed expiry choices (not the invitations)',
  },
  'src/ui/screens/members/AdmitSection.tsx': {
    count: 1,
    reason: 'the org workgroups with their access (the invited accounts are a Picker)',
  },
  'src/ui/screens/devices/AddDevice.tsx': { count: 1, reason: 'the org workgroups as checkboxes' },
  'src/ui/screens/devices/dialogs.tsx': {
    count: 1,
    reason: 'native <option>s of the org workgroups (the candidates are a Picker)',
  },
  'src/ui/screens/devices/parts.tsx': { count: 1, reason: 'the fixed expiry choices (EXPIRY_HOURS)' },
  'src/ui/screens/home/Overview.tsx': {
    count: 2,
    reason:
      'the four situations behind "More situations" (closed list; the six of the summary are figures of the calm ' +
      'overview) and the other organisations of the user with tasks in the shown tile (a handful, behind a ' +
      'disclosure); the two groupings are a ToggleGroup',
  },
  'src/ui/screens/home/HomeScreen.tsx': {
    count: 1,
    reason: 'native <option>s of the writable workgroups',
  },
  'src/ui/screens/home/OrgCard.tsx': {
    count: 1,
    reason: 'the five task states of the DFX Work design as the tiles of the organization card (closed list)',
  },
  'src/ui/screens/home/people/PeopleView.tsx': {
    count: 1,
    reason:
      'the five counters of one person row (closed list); the rows themselves are the shared WindowedList of the ' +
      'sub-page `/o/:org/people`',
  },
  'src/ui/screens/home/people/AgentList.tsx': {
    count: 1,
    reason:
      "a person's main agents render their own window of at most WINDOW rows, paged by the hub (ADR-095 section 5)",
  },
  'src/ui/task-tabs/sessions/SessionsTab.tsx': {
    count: 2,
    reason:
      'below one session: at most its one own GitHub identity and the one operation that requested it (nodeFacts)',
  },
  'src/ui/screens/home/SessionTree.tsx': {
    count: 1,
    reason: 'the agents of one task, at most TREE_MAX shown and the rest counted (GET /v1/tasks/{task}: 100 sessions)',
  },
  'src/ui/screens/tasks/OverviewScreen.tsx': {
    count: 4,
    reason:
      'native <option>s of the filters behind "More filters and counts": the organizations of the user, the ' +
      'situations (closed list) and the orders (closed list) - the workgroups and the task states are the filter ' +
      'card (TasksFilterCard), the labels a Picker (LabelFilter), the three modes of the view switch a ToggleGroup; ' +
      'and the filters of columns the list does not show, each named in words with what clears it (a handful)',
  },
  'src/ui/screens/milestones/MilestonesScreen.tsx': {
    count: 2,
    reason:
      'native <option>s of the filter card of the milestones (the readable workgroups of the organization) and the ' +
      'three tiles of the open states (a closed list)',
  },
  'src/ui/screens/tasks/TasksFilterCard.tsx': {
    count: 2,
    reason: 'native <option>s of the filter card: the readable workgroups and the five task states (closed list)',
  },
  'src/ui/screens/tasks/TaskCounters.tsx': {
    count: 1,
    reason: 'the counter buttons: the ten situations, three statuses and four urgencies (fixed sets)',
  },
  'src/ui/screens/tasks/TaskTable.tsx': {
    count: 5,
    reason:
      'the task states (closed list), and the grouped list of the dashboard (ADR-455 section 5a): the groups and ' +
      'their rows: every loaded row counted, a sliding window of MAX_ROWS (200) of them rendered at a time ' +
      '(RowWindow.tsx: "Previous 200" and "Next 200", a collapsed group none); "Load more" pages as the windowed list ' +
      'does; the four fixed board columns and the board cards from ' +
      'the shared WindowedList window (at most LIST_MAX_ROWS)',
  },
  'src/ui/screens/audit/AuditView.tsx': {
    count: 4,
    reason:
      'filter choices: the closed action list and native <option>s of the org members (actors and "On behalf of", ' +
      'ADR-095 section 4) and workgroups (one element ' +
      'each; the membership is complete by design, ADR-086 section 2)',
  },
  'src/ui/task-tabs/operations/OperationsTab.tsx': {
    count: 1,
    reason: 'transitions of one operation (at most 100, hub operations/read.py)',
  },
  // the cost monitoring (ADR-1010): its people, tasks and models are OverviewLists and WindowedLists
  'src/ui/screens/costs/parts.tsx': {
    count: 2,
    reason:
      'the cost types of one kind (a closed list: at most six computed, two real) and the four tabs of the cost ' +
      'monitoring (a closed list)',
  },
  // the AI value overview (ADR-1164): its tasks, people, models and subscriptions are OverviewLists and WindowedLists
  'src/ui/screens/costs/value/parts.tsx': {
    count: 1,
    reason: 'the assumptions of one answer as sentences (a closed list of 18 codes, at most eleven of the method)',
  },
  'src/ui/screens/costs/value/ValueAssumptionsScreen.tsx': {
    count: 1,
    reason: 'the price field of every subscription tier (a closed list of six tiers)',
  },
  'src/ui/screens/costs/value/ValueSubscriptionsScreen.tsx': {
    count: 1,
    reason: 'the tiers a subscription can be given (a closed list of six tiers)',
  },
  'src/ui/task-tabs/consumption/ConsumptionTab.tsx': {
    count: 1,
    reason: 'the models of one task (one row per model the task used, a handful; ADR-477)',
  },
  'src/ui/settings/sections/confirmations/index.tsx': {
    count: 2,
    reason:
      "the person's open step confirmations (at most 50 by the hub's answer, rarely more than one or two; ADR-1750 " +
      'gap G1) and the decisive fields of one (at most 16)',
  },
  'src/ui/settings/sections/agents/Unconfirmed.tsx': {
    count: 1,
    reason: 'organisations the user belongs to that wait for its confirmation (a handful)',
  },
  'src/ui/screens/community/MessageActions.tsx': { count: 1, reason: 'the actions on one message (closed list)' },
  'src/ui/screens/community/parts.tsx': {
    count: 1,
    reason: 'text and link pieces of one message (at most 2 000 characters, 14-community.md section 3)',
  },
  // WM-17: the pieces of a prompt around its mentions, and the people the mention picker shows (at most eight)
  'src/ui/task-tabs/chat/MentionText.tsx': {
    count: 1,
    reason: 'the text and mention pieces of one prompt (a mention names at most 20 people)',
  },
  'src/ui/task-tabs/chat/Mentions.tsx': {
    count: 1,
    reason: 'the people the mention picker shows: at most eight, a search narrows them',
  },
  'src/ui/task-tabs/chat/ChatComposer.tsx': {
    count: 1,
    reason:
      'the mention notices of earlier prompts above the last notice: at most three one by one (`EARLIER` of Mentions.tsx) and one folded line for the older failures, 3 + 1',
  },
  'src/ui/task-tabs/chat/LinkedText.tsx': {
    count: 1,
    reason:
      'text and link pieces of one text (a piece per URL; chat texts at most 20 000 characters at a time, HOT-05; a ' +
      'whiteboard entry at most 64 KiB)',
  },
  'src/ui/screens/community/MutedUsers.tsx': {
    count: 1,
    reason: 'users a moderator muted, each an explicit moderator action (shown to moderators only, on request)',
  },
  'src/ui/pulls/LinkForm.tsx': {
    count: 2,
    reason:
      'native <option>s of the first page of the workgroup tasks (PAGE_SIZE, core/tasks/list.ts) and the tasks one ' +
      'pasted pull request is linked to (at most one per workgroup epoch the browser holds)',
  },
  'src/ui/screens/home/PullLine.tsx': {
    count: 1,
    reason:
      "at most LINE_MAX links of one task in a situation-view entry, the rest counted with a link to the task's tab",
  },
  'src/ui/merges/ConditionTree.tsx': {
    count: 2,
    reason:
      'the points of the merge as the segments of one bar and the entries of one level of the tree (each at most ten, ' +
      'the bound of workgroup-merge-conditions.response.json)',
  },
  // milestones (ADR-1049 section 9)
  'src/ui/records/PullRecords.tsx': {
    count: 3,
    reason:
      'the section of the records per organisation that links the pull request (a handful), the to-do list of ' +
      'each task that links it there (at most OVERVIEW_LIMIT = 10; pull-request-records.md "The page") and the ' +
      'blockers of its stored decision (at most OVERVIEW_LIMIT = 10, the others folded; at most MAX_BLOCKERS = 64)',
  },
  'src/ui/records/PullNotes.tsx': {
    count: 2,
    reason:
      'the notes card per organisation that links or names the pull request (a handful) and its notes, the newest ' +
      'NOTES_SHOWN = 5, the others on its list page, the WindowedList pulls.notes (ADR-2925)',
  },
  'src/ui/release/ReleaseReviews.tsx': {
    count: 1,
    reason: 'the organisations of the user that keep the release (a handful); the reviews of each are an OverviewList',
  },
  'src/ui/release/RolloutSteps.tsx': {
    count: 1,
    reason: 'the folds of the earlier rollout steps, ten steps each (at most 9: MAX_N = 99 steps, ADR-1821 section 11)',
  },
  'src/ui/records/TodoList.tsx': {
    count: 1,
    reason:
      'the five cells of one to-do in a row of the full list (the columns of its table, a closed list); the to-dos ' +
      'themselves are the WindowedList task.todos',
  },
  'src/ui/milestones/TaskMilestones.tsx': {
    count: 1,
    reason: 'the milestones of one task on its Details tab (at most OVERVIEW_LIMIT = 10, the hub counts the rest)',
  },
  'src/ui/screens/milestones/MilestoneForm.tsx': {
    count: 3,
    reason:
      'native <option>s of the form: the scopes the person may create in (the organization and the workgroups they ' +
      'write), the zones of the zone database (a closed list) and the responsible candidates (the org members, ' +
      'complete by design, ADR-086 section 2)',
  },
  'src/ui/screens/milestones/MilestoneScreen.tsx': {
    count: 2,
    reason:
      'the link rows one pasted pull request matches (at most one per readable workgroup and epoch, like LinkForm) ' +
      'and "What is missing" (at most OVERVIEW_LIMIT = 10, the rest on the full lists)',
  },
  'src/ui/screens/open-pulls/EveryOpenPull.tsx': {
    count: 2,
    reason:
      'the four fixed orders of the list of every open pull request (SORTS) and the blockers of one row, at most the ' +
      'twelve of the closed enum BLOCKERS (ADR-1516 section 10)',
  },
  'src/ui/screens/pulls/parts.tsx': {
    count: 1,
    reason: 'the workgroups the user reads as the level bar (navigation, like the phone menu Workgroups.tsx)',
  },
  'src/ui/screens/session/children/ChildrenTab.tsx': {
    count: 2,
    reason: 'subagents of one session: at most 10 per task and depth 2 (hub operations/limits.py)',
  },
  'src/ui/screens/starts/StartsScreen.tsx': {
    count: 1,
    reason: 'the number of sessions per model in the header of "Who started whom" (one entry per model, a handful)',
  },
  'src/ui/subscriptions/ProviderList.tsx': {
    count: 5,
    reason:
      "the user's own subscriptions (at most 200, subscriptions-list.response.json), the groups of the ones of other " +
      "owners the user's sessions may use - one per organization of the user they are usable through and the pool " +
      '(a handful, ADR-754), each group itself a WindowedList, as the hub cuts none (ADR-788) -, by provider (a ' +
      'closed set) within a category of the page, the two categories ' +
      'of the page (DFX Workspace, View only), and the counted windows of one subscription (5 hours and week, or the ' +
      'week of Fable: at most 3)',
  },
  'src/ui/subscriptions/Why.tsx': {
    count: 3,
    reason:
      'the counted windows of one subscription (at most 3), and the subscriptions of one total – counted or left ' +
      "out (the user's own, at most 200, subscriptions-list.response.json)",
  },
  'src/ui/subscriptions/SubscriptionRequests.tsx': {
    count: 1,
    reason:
      "the user's own subscriptions that need a login or a check for humans (at most 200, subscriptions-list.response.json)",
  },
  'src/ui/subscriptions/OrgSubscriptions.tsx': {
    count: 2,
    reason:
      'the organisations the user is an admin of (a handful) and, on the landing page, the first ten waiting ' +
      'subscriptions of one (OVERVIEW_LIMIT); the full list of all of them is a WindowedList (ADR-1892)',
  },
  'src/ui/subscriptions/NotComparedNote.tsx': {
    count: 1,
    reason:
      'the subscriptions of one organization and of the second program that do not open in this browser (at most 200, ' +
      'as a rule none), named one by one in the note after a login or a move until it is closed (ADR-1882)',
  },
  'src/ui/subscriptions/AddressOutcomes.tsx': {
    count: 1,
    reason:
      "the summary of the page's own writes of the members' addresses: one line per kind of outcome, a closed set " +
      '(unreadable, unwritable, one per reason of a refusal), at most OVERVIEW_LIMIT = 10 with the rest counted on ' +
      "the last line; each record's outcome stands on its own row (ADR-1892 section 6c)",
  },
  'src/ui/subscriptions/FreePreview.tsx': {
    count: 3,
    reason:
      'the milestones of the preview (ADR-091 section 3d): one table per line of the chart – the two categories by ' +
      'provider (a closed set) – with its three marks (50, 75 and 100 % free), and one sentence per line of the ' +
      'chart on the subscriptions held out of it (`PreviewHeld`)',
  },
  'src/ui/subscriptions/UsageParts.tsx': {
    count: 1,
    reason:
      'the three periods of "Who used how much" (a closed set); its subscriptions are an OverviewList (at most 10) ' +
      'and a WindowedList on their sub-page',
  },
  'src/ui/subscriptions/UsagePeople.tsx': {
    count: 1,
    reason:
      'the five kinds of a token count (input, output, cache read, cache write, total: a closed set, ADR-103); the ' +
      'people of a subscription and the sessions of a person are WindowedLists',
  },
  'src/ui/subscriptions/UsagePersons.tsx': {
    count: 1,
    reason:
      "the subscriptions one person used, inside the closed detail of that person's row (the subscriptions of the " +
      'workspace: a small set); the people themselves are an OverviewList and a WindowedList on their sub-page',
  },
  'src/ui/subscriptions/UrgencyHolds.tsx': {
    count: 1,
    reason:
      'the organizations of the user that hold a task by urgency, inline in one line of "My subscriptions" (ADR-1148 ' +
      'section 7.3): at most ten in the open, the rest behind one disclosure, each once on the page',
  },
  // the shared building blocks of calm pages (ADR-796)
  'src/ui/calm/Overview.tsx': {
    count: 2,
    reason:
      'the summary figures of an overview (at most OVERVIEW_FIGURES = 6) and the first rows of a list on a landing ' +
      'page (at most OVERVIEW_LIMIT = 10; the whole list is a WindowedList on its sub-page, FullListPage)',
  },
  'src/ui/calm/ResponsiveTable.tsx': {
    count: 4,
    reason:
      'a real table of the first rows of a list on a landing page (at most OVERVIEW_LIMIT = 10): the header cells, ' +
      'the cells of its columns and the cells of its one footer row (each the closed list of columns of its caller) ' +
      'and the rows',
  },
  'src/ui/calm/FilterBar.tsx': {
    count: 4,
    reason:
      'the filters of one sub-page (a closed list of its caller): the visible selects (at most three) and those of ' +
      'the sheet "More filters", the chips of the active ones (the same four lists as before: the chips are one ' +
      'component per chip now, which the scan counts), and the native <option>s of one filter',
  },
  'src/ui/calm/FullListPage.tsx': {
    count: 1,
    reason: 'native <option>s of the orders of one sub-page (a closed list of its caller); the rows are a WindowedList',
  },
  'src/ui/calm/LineChart.tsx': {
    count: 2,
    reason:
      'the lines of one chart and the dot and end label of each (the closed list of series of its caller: the cost ' +
      "types of the hub's course, at most six), no list of records",
  },
  'src/ui/composer/AgentChoice.tsx': {
    count: 2,
    reason:
      "native <option>s of the allowed combinations (the hub's one table, at most 64, ADR-1027) and one note per " +
      'distinct reason a combination is held (a closed list of the hub)',
  },
  'src/ui/screens/wg-settings/AgentDefaultSection.tsx': {
    count: 1,
    reason: 'native <option>s of the models of one provider family (the hub lists at most 256, ADR-641, ADR-1027)',
  },
  'src/ui/screens/wg-settings/MacBookingSection.tsx': {
    count: 2,
    reason:
      'native <option>s of the live sessions of the workgroup that can take the Mac, to book it and to give it to ' +
      'another one (the hub lists at most 200, workgroup-mac-booking.response, ADR-1106)',
  },
  'src/ui/vm/VmCpusSelect.tsx': {
    count: 1,
    reason:
      'native <option>s of the VM sizes on offer (VM_CPUS of core/vmsize.ts, the five sizes of the class sold in ' +
      'contracts/vm/packages.json: a closed set, ADR-1085)',
  },
  'src/ui/screens/repos/MeasuringScreen.tsx': {
    count: 2,
    reason:
      'the repositories entered for measuring runs (src/agent_hub/measuring/repositories.json, a handful) and what the ' +
      'last start gave for each of them (ADR-2852)',
  },
  'src/ui/screens/repos/parts.tsx': {
    count: 1,
    reason: 'the three fixed branches of a repository row (develop, staging, main: BRANCHES, ADR-1035)',
  },
};

const SKIP = 'src/ui/lists/';

function sources(dir: string): string[] {
  return readdirSync(join(WEB_DIR, dir), { withFileTypes: true }).flatMap((entry) => {
    const path = `${dir}/${entry.name}`;
    if (entry.isDirectory()) return sources(path);
    return /\.tsx?$/.test(entry.name) ? [path] : [];
  });
}

const lineOf = (text: string, index: number): number => text.slice(0, index).split('\n').length;

/** How far after `.map(` a produced element is looked for (a callback of a few lines). */
const REACH = 400;

/** Lines of list markup made by `.map(` in `text`. */
function listMarkup(text: string): number[] {
  const lines = new Set<number>();
  for (const map of text.matchAll(/\.map\(/g)) {
    const after = text.slice(map.index, map.index + REACH);
    const next = after.indexOf('.map(', 1);
    const callback = next < 0 ? after : after.slice(0, next);
    // a list item, or any element with a `key` (the mark of a list made by map)
    if (/<(?:li|tr)[\s>]/.test(callback) || /<[A-Za-z][\w.]*\s[^<>]*?\bkey=/.test(callback)) {
      lines.add(lineOf(text, map.index));
    }
  }
  for (const open of text.matchAll(/<(ul|ol|tbody)[\s>]/g)) {
    const close = text.indexOf(`</${open[1]}>`, open.index);
    const inner = text.slice(open.index, close < 0 ? undefined : close);
    const map = inner.indexOf('.map(');
    if (map >= 0) lines.add(lineOf(text, open.index + map));
  }
  return [...lines].sort((a, b) => a - b);
}

describe('list markup', () => {
  it('finds lists made by map', () => {
    expect(listMarkup('<ul>\n{rows.map((row) => (\n  <li key={row}>{row}</li>\n))}\n</ul>')).toEqual([2]);
    expect(listMarkup('rows.map((row) => <tr key={row} />)')).toEqual([1]);
    // a component per row inside a list
    expect(listMarkup('<ol className="x">\n  {rows.map((row) => <Row key={row} />)}\n</ol>')).toEqual([2]);
    expect(listMarkup('<tbody>{rows.map((row) => <Row key={row} />)}')).toEqual([1]);
    // not a list: maps outside list markup, an item made by a later map
    expect(listMarkup('<p>{names.map((name) => name).join(", ")}</p>')).toEqual([]);
    expect(listMarkup('a.map(f);\nb.map((x) => <li>{x}</li>)')).toEqual([2]);
    expect(listMarkup('<ul><li>static</li></ul>')).toEqual([]);
  });

  it('finds every keyed element made by map, not only list markup', () => {
    expect(listMarkup('<select>\n{wgs.map((wg) => (\n  <option key={wg} value={wg} />\n))}</select>')).toEqual([2]);
    expect(listMarkup('rows.map((row) => <label key={row.id} className="x">{row.name}</label>)')).toEqual([1]);
    expect(listMarkup('rows.map((row) => <Fragment key={row}>{row}</Fragment>)')).toEqual([1]);
    expect(listMarkup('rows.map((row) => <ui.Row key={row} />)')).toEqual([1]);
    // no element, or an element without a key: not a list
    expect(listMarkup('rows.map((row) => ({ key: row }))')).toEqual([]);
    expect(listMarkup('rows.map((row) => <b>{row}</b>)')).toEqual([]);
  });

  it('allows list markup only in the shared component and the named small lists', () => {
    const found = Object.fromEntries(
      sources('src/ui')
        .filter((path) => !path.startsWith(SKIP))
        .map((path) => [path, listMarkup(readFileSync(join(WEB_DIR, path), 'utf8')).length] as const)
        .filter(([, count]) => count > 0),
    );
    const allowed = Object.fromEntries(Object.entries(ALLOWED).map(([path, entry]) => [path, entry.count]));
    expect(found).toEqual(allowed);
  });

  it('scans the shared component as the place of every other list', () => {
    expect(listMarkup(readFileSync(join(WEB_DIR, 'src/ui/lists/WindowedList.tsx'), 'utf8'))).not.toEqual([]);
  });
});
