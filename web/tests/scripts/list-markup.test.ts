// U-WEB-list-markup (ADR-086 section 1): every list of the web client goes through the shared `WindowedList` or the
// searchable `Picker` (`src/ui/lists`). This source test finds markup made by `.map(` – any keyed JSX element produced
// in a map callback (`<option key>`, `<label key>`, `<div key>`, `<Row key>` …), `<li>`/`<tr>` produced in one, or a
// map inside `<ul>`/`<ol>`/`<tbody>` – anywhere else under `src/ui`. Fixed small lists are allowed by name with their
// number of places and the reason they stay small; a new unbounded list or dialog choice fails here. The options of a
// field that come from data go through `PickerSelect` of the same place: a native `<select>` elsewhere is a closed set
// of at most ten. Every one of them is found, also with its options written out, and named with its bound
// (`NATIVE_SELECTS`).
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
  'src/ui/shell/FollowUps.tsx': { count: 1, reason: 'at most 10 failed follow-up writes of the person (ADR-4749)' },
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
  'src/ui/subscriptions/AddSeveral.tsx': {
    count: 2,
    reason: 'the rows and the progress of one batch of subscriptions (a form, `MAX_BATCH`)',
  },
  'src/ui/subscriptions/fields.tsx': {
    count: 2,
    reason: 'the two agent programs and the three consents of a new account (closed lists)',
  },
  'src/ui/settings/SettingsScreen.tsx': {
    count: 2,
    reason: 'settings sections of the registry (a handful), and the sections that share one card (two)',
  },
  'src/ui/settings/sections/org-skills/index.tsx': {
    count: 2,
    reason:
      'the workgroups of the organization with their skill source (a handful) and the three fields of a source (ADR-433)',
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
  'src/ui/screens/workgroups/vmholds.tsx': {
    count: 3,
    reason:
      'the first ten outdated VMs of one workgroup, the first ten holds of each and the first ten sessions a switch ' +
      'continues without the state of the old VM, each with the link to the list page of all of them',
  },
  'src/ui/screens/whiteboard/WhiteboardScreen.tsx': { count: 1, reason: 'the fixed whiteboard levels (org, group…)' },
  'src/ui/composer/Composer.tsx': { count: 1, reason: 'chips of the composer (fixed suggestions)' },
  'src/ui/composer/ModeChoice.tsx': {
    count: 2,
    reason: 'the working modes of the catalogue (a closed list of the code, contracts/modes) and the modes one needs',
  },
  'src/ui/modes/ModeChips.tsx': {
    count: 1,
    reason: 'the working modes that are on for a task (of the closed catalogue of the code, contracts/modes)',
  },
  'src/ui/screens/task/TaskModes.tsx': {
    count: 1,
    reason: 'the working modes that are on for a task (the closed catalogue of the code, contracts/modes)',
  },
  'src/ui/composer/Attachments.tsx': { count: 1, reason: 'files attached to one prompt (at most 10, ADR-109)' },
  'src/ui/composer/OrderTodos.tsx': {
    count: 1,
    reason: 'the to-dos of origin order a new task takes (at most MAX_ORDER_TODOS = 20, core/tasks/orderTodos.ts)',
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
    count: 1,
    reason: 'the three read reaches of the profile form (closed list); its operation types are a CheckPicker',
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
  'src/ui/settings/sections/mailboxes/MailboxForm.tsx': { count: 1, reason: 'the fixed fields of the mailbox form' },
  // the agent vault (ADR-904 S1e); its items are the WindowedList `settings.vault`
  'src/ui/settings/sections/vault/VaultPolicy.tsx': {
    count: 1,
    reason: 'the nine tools (closed list, TOOLS)',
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
    reason: 'the first ten workgroups of one release, with a link to the page of all of them (ADR-099 section 3)',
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
    count: 1,
    reason: "the three model fields of the organization's setting; the models of each are a PickerSelect",
  },
  // captured tasks (E-41, ADR-107)
  'src/ui/screens/tasks/TicketForm.tsx': {
    count: 3,
    reason:
      "the GitHub suggestions (the user's GitHub accounts and the workgroup's repository list, at most 500 by its " +
      'schema) and the four urgencies; the person and the topic are PickerSelects',
  },
  // Jira-like tickets (ADR-455)
  'src/ui/screens/tasks/fieldkit.tsx': {
    count: 1,
    reason: 'the labels of one task (at most 20); the options of a choice field are a PickerSelect or a Picker',
  },
  'src/ui/screens/tasks/FieldsDialog.tsx': {
    count: 3,
    reason:
      'the six field types (closed list, twice) and the two bounds of a number; the fields of a topic and the options ' +
      'of a field are searchable Pickers',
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
    count: 10,
    reason:
      'the table view of the Tasks page, whose rows are the window of the shared WindowedList (TABLE_ROWS): the ' +
      'narrower/wider pair, the <col>s, header cells, filter cells and cells of the shown columns, the two bounds of a ' +
      'range, the hints of one value (at most three), the rows of the window, and grouped (ADR-455 section 5a) the ' +
      'groups of those rows (one <tbody> each) with their rows; the columns to choose, the options of a column filter ' +
      'and of a cell editor are the shared pickers (ten at a time)',
  },
  'src/ui/screens/task/TaskCustomFields.tsx': {
    count: 3,
    reason:
      'the first ten custom fields of a task (OVERVIEW_LIMIT, in two groups: of its topic and of an earlier one; every ' +
      'one is on the list page task.custom-fields) and the hints of one value (at most three)',
  },
  'src/ui/screens/task/TaskLinks.tsx': {
    count: 2,
    reason:
      'the five link kinds (closed list) and at most CANDIDATES (8) tasks to pick; the links themselves are an ' +
      'OverviewList of the newest ten and the list page of the task (task.links)',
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
    reason: 'the first ten choices of a field (OVERVIEW_LIMIT, useMenuSearch), a search finds the others',
  },
  'src/ui/screens/task/work/DetailColumn.tsx': {
    count: 1,
    reason: 'the sections of the detail column (a registry of a handful, each package adds one)',
  },
  'src/ui/screens/task/work/ParentField.tsx': {
    count: 1,
    reason: 'the candidates of the parent picker: at most eight of the bounded pages the hub answers',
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
  'src/ui/screens/devices/DeviceDetail.tsx': {
    count: 2,
    reason:
      'the card of one device and at most ten entries of each opened level (`Cut`), with a link to every one, and ' +
      'the reads of its opened VMs, which render nothing',
  },
  'src/ui/screens/devices/DeviceVmsScreen.tsx': {
    count: 1,
    reason: 'the reads of the opened VMs, which render nothing; the rows are the WindowedList of the page',
  },
  'src/ui/screens/devices/StorageWarning.tsx': {
    count: 1,
    reason:
      'the causes that hold stopped VMs on one device: the closed set of eight reasons of the contract (STORAGE-NOTICE, ' +
      '`vm_upgrade_hold`), each named once with its number of VMs',
  },
  'src/ui/browser/BrowserTab.tsx': {
    count: 1,
    reason: 'the three bandwidth choices (closed list)',
  },
  'src/ui/settings/sections/language/index.tsx': { count: 1, reason: 'the supported locales (closed list)' },
  'src/ui/chat-items/operation/Card.tsx': {
    count: 2,
    reason:
      'the facts of one operation (a handful) and the first ten labels of one entry (OVERVIEW_LIMIT); ' +
      'its labels, issues, pull requests and comments are whole on their list page operation.result',
  },
  'src/ui/claude-items/file-group.tsx': {
    count: 1,
    reason: 'the newest ten files of one run of file changes (OVERVIEW_LIMIT), the rest on their list page',
  },
  'src/ui/claude-items/parts/Operation.tsx': {
    count: 3,
    reason:
      'the Claude Code form of the operation card (ADR-105 addendum): the first ten labels of one entry, the first ' +
      'ten issues or pull requests of a result (OVERVIEW_LIMIT, whole on their list page operation.result) and the ' +
      'facts of one operation (a handful)',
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
    reason: 'the last observed limit of the own subscription of each provider (one line per provider, a closed list)',
  },
  'src/ui/settings/sections/model/index.tsx': {
    count: 2,
    reason: 'the fixed access kinds and the two fallback settings (ADR-081 section 1); the models are PickerSelects',
  },
  'src/ui/charts/DataTable.tsx': {
    count: 5,
    reason:
      'at most TABLE_ROWS buckets of a chart range (the newest of the hourly bars of 30 and 90 days, with a note), a ' +
      'real table (header cells, rows, cells), and the columns a chart adds without a line of its own (a handful of ' +
      'its caller, `ChartProps.columns`: the two device counts of the platform load) in its header and its rows',
  },
  'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx': {
    count: 8,
    reason:
      "the orgs whose names are read, on the overview and on the pages of a device's VMs and organizations (GET " +
      "/v1/me, a handful, they render nothing), the hub's three " +
      'hardware sums in the information of the device list (cores, RAM, disk; closed list), the four state tiles ' +
      'and the four states of the filter "State" (offline, paused, restricted, online; closed list), the seven ' +
      'fixed VM ' +
      'groups of one device and the first ten orgs one platform device serves (all are a WindowedList); the devices are ' +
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
    count: 5,
    reason:
      'the series of one chart (a closed list: the metrics of a chart or the providers of the platform), as lines or ' +
      'as one path of bars each (SUB-HOURS), the dots of its preview (at most one per series, ADR-091 section 3d), ' +
      'the dots of a point alone in the measured or the foreseen part of a preview (SVG marks of its points, no list ' +
      'of the page, ADR-3670) and the names of the series with the drawing across the card (ADR-3670)',
  },
  'src/ui/task-tabs/terminal/ClaudeInput.tsx': {
    count: 1,
    reason: 'the notices above the Claude Code input: at most a failure and "offline" (KONZEPT E-43)',
  },
  'src/ui/task-tabs/terminal/TerminalStart.tsx': {
    count: 1,
    reason: 'the fixed start steps of a session (core/tasks/countdown STEPS, seven)',
  },
  'src/ui/whiteboard/Board.tsx': { count: 1, reason: 'the ten newest notes of a board beside other content' },
  'src/ui/whiteboard/LineDiff.tsx': {
    count: 1,
    reason: 'lines of a clipped diff (useClipped: at most 20 000 characters at a time)',
  },
  // the shared parts of work management (ADR-906 section 10, WM-06)
  'src/ui/work/DragDrop.tsx': {
    count: 2,
    reason:
      'the six dots of the drag handle and the first ten targets of "Move to …" (OVERVIEW_LIMIT, useMenuSearch), a ' +
      'search finds the others',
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
      '/o/:org/topics/:topic/timeline/all); the three figures of the summary. No entries: the marks of the axis (one per ' +
      'Monday or month of the period), the links between the ten rows as marks and as their arrows, and the days of the ' +
      'period as unseen drop targets while a handle is lifted',
  },
  // the backlog and the sprints of a topic (ADR-906 sections 4 and 10, WM-21)
  'src/ui/screens/backlog/BacklogScreen.tsx': {
    count: 1,
    reason:
      'the first tasks of a part of the backlog (three of a sprint, ten of the backlog proper; every other one is on ' +
      'the full list /o/:org/topics/:topic/backlog/sprints/:sprint or /backlog/tasks); its further sprints and those ' +
      'a completed sprint hands its tasks to are PickerSelects',
  },
  'src/ui/screens/backlog/parts.tsx': {
    count: 1,
    reason: "the three figures of a sprint's health (to do, in progress, completed)",
  },
  'src/ui/work/icons.tsx': { count: 1, reason: 'the paths of one icon (at most eight)' },
  // the organization's configuration of work management (ADR-906 sections 2 and 10, WM-19a)
  'src/ui/screens/work-config/IssueTypesScreen.tsx': {
    count: 3,
    reason:
      'the closed lists of a type in its dialog: native <option>s of the three levels and of the eight colours, and ' +
      'the sixteen icon codes as radio buttons',
  },
  'src/ui/screens/topic-settings/BoardsSection.tsx': {
    count: 4,
    reason:
      'the closed lists of the dialogs of a board: native <option>s of its two modes, four swimlanes and three ' +
      'units, its live columns (at most 10, LIVE_COLUMNS of the hub) as rows, ' +
      'the live statuses of its topic (at most 30, LIVE_STATUSES of a workflow) and its quick filters (at ' +
      'most 10, body_board_profile)',
  },
  'src/ui/screens/automation/RuleScreen.tsx': {
    count: 2,
    reason: "the numbered list of a rule's actions in their order (at most ten) and the lines of a rule's conditions",
  },
  'src/ui/screens/automation/parts.tsx': {
    count: 1,
    reason: 'the ready rules of the catalog as radio buttons of the dialog of a new rule (at most 20)',
  },

  'src/ui/screens/merge-rules/MergeRulesScreen.tsx': {
    count: 2,
    reason:
      'native <option>s of the form of one rule: the two times of the merge and the two choices of whose pull ' +
      'requests; the rules themselves are a ResponsiveTable of ten and the windowed list `merge-rules`',
  },
  'src/ui/analysis/AnalysisButton.tsx': {
    count: 1,
    reason: 'native <option>s of the four period presets (ADR-097 section 6)',
  },
  'src/ui/analysis/Adopt.tsx': { count: 1, reason: 'the two whiteboard levels of "Adopt" (workgroup, organization)' },
  'src/ui/screens/members/InviteSection.tsx': {
    count: 1,
    reason: 'the fixed expiry choices (EXPIRY_HOURS)',
  },
  'src/ui/screens/devices/parts.tsx': { count: 1, reason: 'the fixed expiry choices (EXPIRY_HOURS)' },
  'src/ui/screens/home/Overview.tsx': {
    count: 1,
    reason:
      'the situations behind "More situations" (closed list; the six of the summary are figures of the calm ' +
      'overview); the two groupings are a ToggleGroup',
  },
  'src/ui/screens/home/OrgCard.tsx': {
    count: 2,
    reason:
      'the seven task states of the organization card (closed list): five as its tiles, and the two of ADR-4759 as ' +
      'one line of links below them',
  },
  'src/ui/screens/home/people/PeopleView.tsx': {
    count: 1,
    reason:
      'the five counters of one person row (closed list); the rows themselves are the shared WindowedList of the ' +
      'sub-page `/o/:org/people`',
  },
  'src/ui/task-tabs/sessions/SessionsTab.tsx': {
    count: 2,
    reason:
      'below one session: at most its one own GitHub identity and the one operation that requested it (nodeFacts)',
  },
  'src/ui/screens/tasks/OverviewScreen.tsx': {
    count: 2,
    reason:
      'native <option>s behind "More filters and counts": the orders (closed list) ' +
      '- the organizations and the situations are PickerSelects, the workgroups and the task states are the filter ' +
      'card (TasksFilterCard), the labels a Picker (LabelFilter), the three modes of the view switch a ToggleGroup; ' +
      'and the filters of columns the list does not show, each named in words with what clears it (a handful)',
  },
  'src/ui/screens/milestones/MilestonesScreen.tsx': {
    count: 1,
    reason: 'the three tiles of the open states (a closed list)',
  },
  'src/ui/screens/tasks/TasksFilterCard.tsx': {
    count: 1,
    reason: 'native <option>s of the five task states (closed list)',
  },
  'src/ui/screens/tasks/TaskCounters.tsx': {
    count: 1,
    reason: 'the counter buttons: the ten situations, three statuses and four urgencies (fixed sets)',
  },
  'src/ui/screens/tasks/TaskTable.tsx': {
    count: 5,
    reason:
      'the task states (closed list), the grouped list of the dashboard (ADR-455 section 5a) - the groups and their ' +
      'rows of the shared WindowedList window (MAX_ROWS), a collapsed group none -, the five fixed board columns and ' +
      'the board cards from the shared WindowedList window (LIST_MAX_ROWS)',
  },
  'src/ui/task-tabs/operations/OperationsTab.tsx': {
    count: 1,
    reason:
      'the steps of one operation: received, decided, executing and ended, at most 4, as no step leads back ' +
      '(hub outbox/handlers_operation.py, `ALLOWED_FROM`)',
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
    count: 2,
    reason:
      'the assumptions of one answer as sentences (a closed list of 18 codes, at most eleven of the method), and one ' +
      'table of tiers per provider (the closed list of the agent programs, two)',
  },
  'src/ui/screens/costs/value/prices.tsx': {
    count: 2,
    reason:
      'one group of price fields per provider (the closed list of the agent programs, two), and in it a field per ' +
      'plan of it (closed lists of six and eight)',
  },
  'src/ui/screens/costs/value/ValueSubscriptionsScreen.tsx': {
    count: 1,
    reason: "the tiers a subscription can be given (its provider's plans, closed lists of six and eight)",
  },
  'src/ui/task-tabs/consumption/ConsumptionTab.tsx': {
    count: 1,
    reason: 'the models of one task (one row per model the task used, a handful; ADR-477)',
  },
  'src/ui/settings/sections/confirmations/rows.tsx': {
    count: 1,
    reason: "the decisive fields of one request (a definition list of the fields its step's body has; ADR-1750 gap G1)",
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
  'src/ui/task-tabs/chat/PromptQueue.tsx': {
    count: 1,
    reason: 'the first ten waiting instructions of a task (calm pages C3); every one is on the list page task.queue',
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
  'src/ui/pulls/LinkForm.tsx': {
    count: 1,
    reason:
      'the tasks one pasted pull request is linked to (at most one per workgroup epoch the browser holds); the task ' +
      'to choose is a PickerSelect',
  },
  'src/ui/screens/home/PullLine.tsx': {
    count: 1,
    reason:
      "at most LINE_MAX links of one task in a situation-view entry, with more of them one link to the task's tab",
  },
  'src/ui/merges/parts.tsx': {
    count: 1,
    reason: "the columns of one row of a list page as its cells (the closed set of the card's table)",
  },
  'src/ui/merges/MergeAfter.tsx': {
    count: 1,
    reason:
      'the card "Merge after Review 1" per organisation the user belongs to that keeps the pull request (a handful, ' +
      'ADR-1153)',
  },
  'src/ui/merges/ConditionTree.tsx': {
    count: 2,
    reason:
      'the points of the merge as the segments of one bar and the entries of one level of the tree (each at most ten, ' +
      'the bound of workgroup-merge-conditions.response.json)',
  },
  'src/ui/task-tabs/ci/Waits.tsx': {
    count: 1,
    reason:
      'the devices of one waiting check as one line per reason (the closed list WAIT_REASONS of core/ci/waits.ts); the ' +
      'waiting checks themselves are an OverviewList',
  },
  // milestones (ADR-1049 section 9)
  'src/ui/records/PullRecords.tsx': {
    count: 3,
    reason:
      'the section of the records per organisation that links the pull request (a handful), the to-do list of ' +
      'each task that links it there (at most OVERVIEW_LIMIT = 10; pull-request-records.md "The page") and the ' +
      'first OVERVIEW_LIMIT = 10 blockers of its stored decision, all of them on their list page',
  },
  // the acts of a person on GitHub (ADR-3726)
  'src/ui/personacts/ActDialog.tsx': { count: 1, reason: 'the three merge methods of GitHub' },
  'src/ui/personacts/AskedActView.tsx': { count: 1, reason: 'the fields of one act on GitHub (six at most)' },
  'src/ui/personacts/PersonActs.tsx': {
    count: 5,
    reason:
      'the workflows the hub knows of one repository, as suggestions of one text field; the acts GitHub would take and ' +
      'those it would refuse (five acts in all); the newest acts (at most ten, a WindowedList); and the organisations ' +
      'of the user (a handful)',
  },
  'src/ui/personacts/words.tsx': {
    count: 1,
    reason:
      'what one act passes over: the first OVERVIEW_LIMIT = 10, all of them on their list page, or before the act one ' +
      'page of ten after the other in the same place, whose button waits for the last page (`usePlacePages`)',
  },
  'src/ui/records/PullNotes.tsx': {
    count: 2,
    reason:
      'the notes card per organisation that links or names the pull request (a handful) and its notes, the newest ' +
      'NOTES_SHOWN = 5, the others on its list page, the WindowedList pulls.notes (ADR-2925)',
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
  'src/ui/screens/milestones/MilestoneScreen.tsx': {
    count: 2,
    reason:
      'the link rows one pasted pull request matches (at most one per readable workgroup and epoch, like LinkForm) ' +
      'and "What is missing" (at most OVERVIEW_LIMIT = 10, the rest on the full lists)',
  },
  'src/ui/screens/open-pulls/EveryOpenPull.tsx': {
    count: 1,
    reason: 'the blockers of one row, at most the twelve of the closed enum BLOCKERS (ADR-1516 section 10)',
  },
  'src/ui/screens/open-pulls/FormerLists.tsx': {
    count: 1,
    reason: 'the links to the other lists an older address named (at most the two of the closed set TITLES)',
  },
  'src/ui/screens/open-pulls/PersonBars.tsx': {
    count: 1,
    reason:
      'the bars of one chart, one per responsible person with an open pull request (the members of one organization): a ' +
      'cut would make their sum another number than the total above them (ADR-1516 section 16)',
  },
  'src/ui/screens/pulls/parts.tsx': {
    count: 1,
    reason: 'the workgroups the user reads as the level bar (navigation, like the phone menu Workgroups.tsx)',
  },
  'src/ui/screens/starts/StartsScreen.tsx': {
    count: 1,
    reason: 'the number of sessions per model in the header of "Who started whom" (one entry per model, a handful)',
  },
  'src/ui/subscriptions/ProviderList.tsx': {
    count: 3,
    reason:
      'the providers (a closed set) within a category, the two categories (DFX Workspace, View only), and the counted ' +
      'windows of one subscription (5 hours and week, or the week of Fable: at most 3); the subscriptions themselves ' +
      'are one WindowedList on their page',
  },
  'src/ui/subscriptions/Why.tsx': {
    count: 2,
    reason:
      'the counted windows of one subscription (at most 3), and the reasons why one total leaves subscriptions out ' +
      '(a closed list, each with its number)',
  },
  'src/ui/subscriptions/SubscriptionCard.tsx': {
    count: 1,
    reason:
      'the writes of one subscription that failed since the last one was started: at most one per form that waited for ' +
      'an earlier write (a handful, as a rule one), each a sentence below its card',
  },
  'src/ui/subscriptions/OrgSubscriptions.tsx': {
    count: 2,
    reason:
      'the notices of the organisations the user is an admin of (a handful); their subscriptions are the WindowedList ' +
      'of the page (ADR-1892); in a row the mailbox writes that failed since the last one was started, as on its card ' +
      '(`SubscriptionCard.tsx`: a handful, as a rule one)',
  },
  'src/ui/subscriptions/NotComparedNote.tsx': {
    count: 1,
    reason:
      'the first ten subscriptions of one organization and of the second program that do not open in this browser, ' +
      'with their number, in the note after a login or a move until it is closed (ADR-1882)',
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
      'people of a subscription and the sessions of a person are list pages, the first ten sessions an OverviewList',
  },
  'src/ui/subscriptions/UsagePersons.tsx': {
    count: 1,
    reason:
      "the first ten subscriptions one person used, inside the closed detail of that person's row, with the link to " +
      'all of them; the people themselves are an OverviewList and a WindowedList on their sub-page',
  },
  'src/ui/subscriptions/UrgencyHolds.tsx': {
    count: 1,
    reason:
      'the organizations of the user that hold a task by urgency, inline in one line of "My subscriptions" (ADR-1148 ' +
      'section 7.3): the first ten, with the link to their list page',
  },
  // the shared building blocks of calm pages (ADR-796)
  'src/ui/calm/Overview.tsx': {
    count: 2,
    reason:
      'the summary figures of an overview (at most OVERVIEW_FIGURES = 6) and the first rows of a list on a landing ' +
      'page (at most OVERVIEW_LIMIT = 10; the whole list is a WindowedList on its sub-page, FullListPage)',
  },
  'src/ui/calm/ColumnRow.tsx': { count: 3, reason: 'the cells of one row, by the columns of its table (a handful)' },
  'src/ui/calm/ResponsiveTable.tsx': {
    count: 4,
    reason:
      'a real table of the first rows of a list on a landing page (at most OVERVIEW_LIMIT = 10): the header cells, ' +
      'the cells of its columns and the cells of its one footer row (each the closed list of columns of its caller) ' +
      'and the rows',
  },
  'src/ui/calm/FilterBar.tsx': {
    count: 3,
    reason:
      'the filters of one sub-page (a closed list of its caller): the visible fields (at most three) and those of ' +
      'the sheet "More filters", and the chips of the active ones (one component per chip); the ' +
      'options of a filter are a PickerSelect',
  },
  'src/ui/calm/LineChart.tsx': {
    count: 2,
    reason:
      'the lines of one chart and the dot and end label of each (the closed list of series of its caller: the cost ' +
      "types of the hub's course, at most six), no list of records",
  },
  'src/ui/composer/AgentChoice.tsx': {
    count: 1,
    reason:
      'one note per distinct reason a combination is held (a closed list of the hub); the combinations are a ' +
      'PickerSelect',
  },
  'src/ui/vm/VmCpusSelect.tsx': {
    count: 1,
    reason:
      'native <option>s of the VM sizes on offer (VM_CPUS of core/vmsize.ts, the five sizes of the class sold in ' +
      'contracts/vm/packages.json: a closed set, ADR-1085)',
  },
  'src/ui/screens/repos/MeasuringScreen.tsx': {
    count: 3,
    reason:
      'the repositories entered for measuring runs (src/agent_hub/measuring/repositories.json, a handful), what the ' +
      'last start gave for each of them, and the fields of the five numbers of the setting (BOUND_NAMES, ADR-2852)',
  },
  'src/ui/screens/repos/light.tsx': {
    count: 3,
    reason:
      'the three fixed branches of a repository (BRANCHES), the open causes of a red one (the closed set CAUSES, four) ' +
      'and the first ten pull requests of a cause (OVERVIEW_LIMIT), all of them on the list page repos.branches',
  },
  'src/ui/screens/repos/parts.tsx': {
    count: 1,
    reason: 'the three fixed branches of a repository row (develop, staging, main: BRANCHES, ADR-1035)',
  },
  'src/ui/screens/repos/repair.tsx': {
    count: 1,
    reason:
      'the repairs of the open causes of one repository, at most one per kind of cause (the closed set CAUSES, four) ' +
      'and fixed branch (BRANCHES, three), above the full list on the page repos.branches (ADR-4983)',
  },
  'src/ui/screens/repos/verdicts.tsx': {
    count: 3,
    reason:
      'the red ones of the three fixed branches of a repository (BRANCHES), judged and not judged yet, and the open ' +
      'causes of a judged one (the closed set CAUSES, four)',
  },
};

/** Every native `<select>` outside `src/ui/lists`: a closed list of at most ten options, those for "all" and "none"
 *  included. */
const NATIVE_SELECTS: Readonly<Record<string, Allowed>> = {
  'src/ui/analysis/AnalysisButton.tsx': { count: 1, reason: 'the four periods of the process analysis' },
  'src/ui/browser/BrowserTab.tsx': { count: 1, reason: 'the three bandwidths' },
  'src/ui/composer/HandlingChoice.tsx': { count: 1, reason: 'the three ways a task is handled' },
  'src/ui/personacts/ActDialog.tsx': { count: 1, reason: 'the three merge methods of GitHub' },
  'src/ui/pulls/AutoMerge.tsx': { count: 1, reason: 'the three settings of auto-merge' },
  'src/ui/screens/audit/AuditView.tsx': { count: 1, reason: 'the four periods, "all" included' },
  'src/ui/screens/costs/value/ValueSubscriptionsScreen.tsx': {
    count: 1,
    reason: 'the plans of one provider (six or eight) and "none"',
  },
  'src/ui/screens/devices/parts.tsx': { count: 1, reason: 'the seven expiries at most (EXPIRY_HOURS)' },
  'src/ui/screens/members/AccessPicker.tsx': { count: 1, reason: 'the access to one workgroup: none, read, write' },
  'src/ui/screens/members/AdmitSection.tsx': { count: 1, reason: 'the two roles' },
  'src/ui/screens/members/InviteSection.tsx': {
    count: 2,
    reason: 'the two roles and the seven expiries at most (EXPIRY_HOURS)',
  },
  'src/ui/screens/members/member-org.tsx': { count: 1, reason: 'the access of a grant: read, write' },
  'src/ui/screens/merge-rules/MergeRulesScreen.tsx': {
    count: 5,
    reason:
      'the two times of the merge, the two choices of whose pull requests, the two for ignored test runs, the two ' +
      'for the test rows and the two for the database change notice',
  },
  'src/ui/screens/offers/Offers.tsx': { count: 1, reason: 'the seven sizes of the memory' },
  'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx': {
    count: 2,
    reason: 'the filters of the devices on the landing page, "all" included: the state (five) and the kind (three)',
  },
  'src/ui/screens/pulls/PullsScreen.tsx': {
    count: 2,
    reason: 'the five states with "all" and the three orders',
  },
  'src/ui/screens/task-handling/TaskHandlingScreen.tsx': {
    count: 1,
    reason: 'the preselected working modes: none or the coordinator',
  },
  'src/ui/screens/task/TaskFields.tsx': { count: 1, reason: 'the three statuses of a task' },
  'src/ui/screens/task/TaskLinks.tsx': { count: 1, reason: 'the five kinds of a link' },
  'src/ui/screens/tasks/FieldsDialog.tsx': {
    count: 2,
    reason: 'the six types of a custom field, of a field not saved yet and of a new one',
  },
  'src/ui/screens/tasks/HandlingFilter.tsx': { count: 1, reason: 'the three ways a task is handled with "any"' },
  'src/ui/screens/tasks/LabelsDialog.tsx': { count: 1, reason: 'the eight colours of a label and "none"' },
  'src/ui/screens/tasks/OverviewScreen.tsx': {
    count: 1,
    reason: 'the nine orders',
  },
  'src/ui/screens/tasks/TableView.tsx': { count: 1, reason: 'the filter of a yes / no field: any, yes, no, empty' },
  'src/ui/screens/tasks/TaskTable.tsx': { count: 1, reason: 'the six states of a task with "all"' },
  'src/ui/screens/tasks/TasksFilterCard.tsx': { count: 1, reason: 'the five states of the work with "all"' },
  'src/ui/screens/tasks/TicketForm.tsx': { count: 1, reason: 'the four urgencies' },
  'src/ui/screens/topic-settings/BoardsSection.tsx': {
    count: 1,
    reason: 'one select for the closed lists of a board: two modes, four swimlanes, three units',
  },
  'src/ui/screens/wg-settings/ProfilesSection.tsx': { count: 2, reason: 'the three read reaches and the two scopes' },
  'src/ui/screens/work-config/IssueTypesScreen.tsx': {
    count: 2,
    reason: 'the three levels of a task type, and its eight colours with "none"',
  },
  'src/ui/screens/workgroups/WorkgroupsScreen.tsx': {
    count: 1,
    reason: 'the access of one member: none, read, write',
  },
  'src/ui/settings/sections/language/index.tsx': { count: 1, reason: 'the two languages' },
  'src/ui/settings/sections/vault/VaultForm.tsx': { count: 1, reason: 'the seven kinds of an item (KINDS)' },
  'src/ui/settings/sections/vault/VaultReveal.tsx': {
    count: 1,
    reason: 'the fields of one item (at most seven, by its kind)',
  },
  'src/ui/vm/VmCpusSelect.tsx': { count: 1, reason: 'the five sizes of a VM (VM_CPUS)' },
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

/** Lines of the native selects in `text`, whatever makes their options. */
const nativeSelects = (text: string): number[] =>
  [...text.matchAll(/<select[\s>]/g)].map((open) => lineOf(text, open.index));

/** The places `find` names in each file outside the shared lists, counted by file. */
const foundPlaces = (find: (text: string) => number[]): Record<string, number> =>
  Object.fromEntries(
    sources('src/ui')
      .filter((path) => !path.startsWith(SKIP))
      .map((path) => [path, find(readFileSync(join(WEB_DIR, path), 'utf8')).length] as const)
      .filter(([, count]) => count > 0),
  );

const countsOf = (allowed: Readonly<Record<string, Allowed>>): Record<string, number> =>
  Object.fromEntries(Object.entries(allowed).map(([path, entry]) => [path, entry.count]));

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
    expect(foundPlaces(listMarkup)).toEqual(countsOf(ALLOWED));
  });

  it('finds every native select, also with its options written out or made by a component', () => {
    expect(nativeSelects('<p />\n<select>\n  <option value="a">A</option>\n</select>')).toEqual([2]);
    expect(nativeSelects('<select\n  value={x}\n>\n  <Options />\n</select>\n<select id="b" />')).toEqual([1, 6]);
    expect(nativeSelects('<PickerSelect options={options} />\n<Select />\n<selection>')).toEqual([]);
  });

  it('allows a native select only for the named closed lists of at most ten options', () => {
    expect(foundPlaces(nativeSelects)).toEqual(countsOf(NATIVE_SELECTS));
  });

  it('scans the shared component as the place of every other list', () => {
    expect(listMarkup(readFileSync(join(WEB_DIR, 'src/ui/lists/WindowedList.tsx'), 'utf8'))).not.toEqual([]);
  });
});
