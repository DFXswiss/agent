# ADR-642: Every view of the web app in one place, pages in categories and subcategories

Status: Accepted (2026-12-04); extended by [ADR-906](906-work-management.md) (planned): the tree of §2 gains the
pages of work management – a topic with its views, dashboards and the configuration of the organization –, each
entered by the package that builds it, and the third mode of the view switch "List | Table | Board" of §6 gets a
label of its own; the package that changes a statement of this ADR names it in its own pull request; amended on
2026-12-12 (pull request #1005): from `md` to `lg` the main navigation of §2 is an icon rail at the left instead of a
row under the header, which wrapped into two lines (06-web.md §12.1)
Amended 2026-12-14 by the owner's order in [ADR-1189](1189-start-page-net-free.md) (§6 below): while the feature `start_net_free` is on, Home shows the figure "Net free (DFX Workspace)" and the chart "Net free over time" of "My subscriptions" as well.
Extended by [ADR-1164](1164-ai-value-overview.md) (pull request #1164): §6 keeps the API value of the AI value overview beside the token costs of the cost monitoring.
Amended 2026-12-26 by [ADR-1516](1516-open-pull-request-overview-from-an-organization-setting.md) section 12: the register of operations reads its further pages while scrolling, without "Load more".

- [KONZEPT](../KONZEPT.md): [E-61](../KONZEPT.md#e-61)
- Deviates from DESIGN.md: no
- Summary: The web client gets a navigation tree: the main navigation shows the top level once (Home, Tasks, Orchestrator, AI subscriptions, Community, Organization, Monitoring and audit, Support), and the pages of a category are its sub-navigation on each of its pages.
  Every view of a thing exists in one place; nine second renderings are removed and replaced by a link where a person would look for them.
  The settings are split into the pages they belong to.
  Old addresses lead to the new place.
  Only placement changes: no function, data, API, design or colour.
  `web/tests/ui/one-place.test.tsx` keeps the rule.

The owner, 2026-12-04 (quoted in full in [E-61](../KONZEPT.md#e-61)): "grundsätzlich soll eine Sache immer nur einmal
dargestellt werden … alles wird immer nur an einem Ort einmal dargestellt und nicht keine doppelten Sachen … keine
Funktion verändern, nur die Darstellung verändern, auch nicht das Design verändern".
(Numbered after its pull request,
`adr/README.md`.)

## Context

The main navigation listed thirteen entries side by side, and the page `/settings` held fifteen sections of five
different kinds: the account itself, its preferences, connections to other services, the AI subscriptions with the
model access, and the credit of the organization.
Several things were shown in more than one place: the overview of the
subscriptions on the page "My subscriptions", as a card on Home and again as a card in the settings section "Model
access and quotas"; the windows of the own subscription in two settings sections; the usage per person through DFX
access on "Credit and usage" and on "Who used how much"; the charges of a task on its tabs "Consumption" and "Costs";
the form "Add subscription" on two pages; the pull requests of a task on its tabs "Details" and "Pull requests".
[06-web.md §12.3b](../spec/06-web.md#123b-one-presentation-per-piece-of-information) forbade a second rendering on one
page only and expressly allowed one on another page.

## Decision

### 1. The rule

Every view of a thing – an overview, a list, a figure, a form – exists in exactly one place of the web app.
Elsewhere
the app shows at most a link to that place ("Go to your AI subscriptions"); a link may carry the one figure of the
place it leads to as its label (the credit in the header, the total of a task's charges on its tab "Details").
A page
holds only what belongs together; everything else is a category with subcategories, and a subcategory may have
subcategories of its own.
`REVIEW.md` ("Every view in one place") makes a break of the rule a review
defect.

Not a second rendering: the heading of a page that names its object (the title and state of a task above its tabs);
the same view of another scope at the place of that scope (the audit of the organization and the audit rows of one
task on the task page; the pull requests of a workgroup and of one task; the board of a task); a building block that
shows only what it is given (`WindowedList`, `Chart`).

### 2. The navigation tree

The main navigation (sidebar from `lg`, icon rail from `md`, the bottom bar and "More" on a phone) lists the top level.
A
category is one item that leads to its first visible page and is the current item on each of its pages; on each page of
a category its pages are a bar above the screen (`shell/CategoryNav.tsx`, in the look of the light tab bar of the task
page).
Each page names its category in its navigation entry (`NavEntry.category`, `also` for the pages of the same
place at a smaller scope); the categories are `ui/categories.ts`.

```
Start                                   /o/:org                     situation of the open tasks, composer
Tasks                                   (category `work`)
  ├─ All tasks                          /o/:org/tasks
  │    └─ the tasks of one workgroup     /o/:org/w/:wg
  │         └─ a task with its tabs      /o/:org/t/:task  ─ a session  /o/:org/s/:session
  ├─ Pull requests                      /o/:org/pulls, /o/:org/w/:wg/pulls
  ├─ Who started whom                   /o/:org/starts              the start tree of the sessions (ADR-715)
  └─ Whiteboards                        /o/:org/whiteboard, /o/:org/w/:wg/whiteboard
Orchestrator                            /orchestrator
AI subscriptions ("KI-Abos")            (category `ai`)
  ├─ My subscriptions                   /subscriptions              (the entry said "Overview" until ADR-796)
  │    ├─ every subscription             /subscriptions/all          the one list (ADR-796 §13)
  │    └─ the organizations' that wait   /subscriptions/orgs         for an admin (ADR-1892)
  ├─ Who used how much                  /subscriptions/usage        one row per person (ADR-103 §7)
  │    ├─ every person                   /subscriptions/usage/people
  │    ├─ every subscription             /subscriptions/usage/all
  │    └─ one subscription               /subscriptions/usage/:subscription
  ├─ Manage subscriptions               /subscriptions/manage       Claude subscriptions: add, log in, use, remove
  │    └─ every subscription             /subscriptions/manage/all
  └─ Model access                       /subscriptions/access       model access, credentials, model access and quotas
Community                               /community
Organization                            (category `org`)
  ├─ Members                            /o/:org/members
  ├─ Workgroups                         /o/:org/workgroups
  │    └─ the settings of a workgroup    /o/:org/w/:wg/settings
  ├─ Devices                            /o/:org/devices
  ├─ GitHub accounts                    /o/:org/github
  └─ Credit and usage                   /o/:org/billing
Monitoring and audit                    (category `watch`)
  ├─ Monitoring                         /o/:org/monitoring
  │    └─ entries not assigned           /o/:org/monitoring/unassigned
  └─ Audit                              /o/:org/audit
Support (support persons)               /support ─ /support/:org/:wg ─ /support/:org/:wg/:task
Header: Notifications                   /notifications
Header: Account                         (category `account`, reached from the header and "More")
  ├─ Account and security               /settings                   account ID, passkeys and recovery, connected agents, sign out
  ├─ Preferences                        /settings/preferences       personal rules, push notifications, language
  └─ Connections                        /settings/connections       GitHub, mailboxes
Header: Platform (platform roles)       /platform/invites, /platform/fleet
Public                                  /, /login, /recover, /invite, /connect, /security
```

(Amended by [ADR-765](765-header-without-navigation.md), 2026-12-07: "Platform" is a category of the main navigation
with the pages "Devices and VMs" `/platform/fleet` and "Invitations" `/platform/invites`, shown to the platform roles
only; the category "Account" is reached from one account entry of the header on every width, no longer from "More".
Amended by [ADR-796](796-calm-pages.md), 2026-12-08: a full list is a sub-page of its landing page, as the tree
shows for the subscriptions; "Devices and VMs" has `/platform/fleet/all` (every device) and
`/platform/fleet/:device` (one device with its VMs).)

(Amended by [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md): "Connections" `/settings/connections` also
holds the section "Telegram", the one place of the user's Telegram bot of the hosted orchestrator: GitHub, mailboxes,
Telegram.)

(Amended by [ADR-101](101-agent-vault.md) section S1e (ADR-904): "Connections" also holds the section "Agent vault",
the one place of the agent vault in the web client, with the full list of one collection on its sub-page
`/settings/connections/vault`; the entry "Connections" is current on it.)

(Amended 2026-12-27 by the owner order that the subscriptions of both providers are treated the same: "Manage subscriptions" lists the own Claude and ChatGPT subscriptions, each named by its provider.
Every subscription of either provider is changed on its row, one of the own sessions included; the ChatGPT login a form without an ID means is logged in on "Model access", where its row links.)

On a phone the bar keeps Home, Orchestrator, Tasks (the category "Tasks"), Notifications and More; More lists the
other items of the top level, the settings and the security page.

### 3. Second renderings removed (9)

- #: 1
  - View: The subscriptions with what is left (card "My subscriptions")
  - Was shown in: Home (`/o/:org`)
  - Now shown in: `/subscriptions`
  - In its former place: the link "Go to your AI subscriptions"
- #: 2
  - View: The same card
  - Was shown in: settings section "Model access and quotas" (`/settings#model-quotas`)
  - Now shown in: `/subscriptions`
  - In its former place: the link "Go to your AI subscriptions"
- #: 3
  - View: The windows of the own subscription
  - Was shown in: "Model access and quotas" and the settings section "My own subscription" (`/settings#quotas`)
  - Now shown in: `/subscriptions` (the own subscription is a row there, its windows on the third level)
  - In its former place: removed; `/settings#quotas` leads to `/subscriptions`; the last observed limit of the own subscription, which only "Model access and quotas" showed, stays there
- #: 4
  - View: The usage through DFX access per person
  - Was shown in: "Who used how much" (`/subscriptions/usage`)
  - Now shown in: "Credit and usage" (`/o/:org/billing`)
  - In its former place: its heading, sentence and the link (amended 2026-12-26: the sentence stands behind the i symbol of the heading, `subusage.dfx.info`)
- #: 5
  - View: The charges of a task (total and per session)
  - Was shown in: task tab "Consumption"
  - Now shown in: task tab "Costs"
  - In its former place: removed from the summary and the rows
- #: 6
  - View: The forms "Add a subscription" and "Add several"
  - Was shown in: `/subscriptions` and the settings section "Claude subscriptions"
  - Now shown in: "Manage subscriptions" (`/subscriptions/manage`)
  - In its former place: the link "Add subscription"
- #: 7
  - View: The linked pull requests of a task
  - Was shown in: task tabs "Details" and "Pull requests"
  - Now shown in: task tab "Pull requests" (with "Paste a pull-request address")
  - In its former place: the link "Pull requests"
- #: 8
  - View: The runs and test runs of a session (each with state, exit code, duration, output and log)
  - Was shown in: the session's chat and the panel "Work VM" of the session page
  - Now shown in: the session's chat (`workvm.run`, `test.run` items)
    Since [ADR-3022](3022-what-the-hub-stops-keeping.md) only test runs and the work VM commands stored before; a new command in a work VM leaves no record of its own, only the session's tool call with its program name.
  - In its former place: removed; the panel keeps the state, size and runtime of the VM
- #: 9
  - View: The summary of a test run with "Open log"
  - Was shown in: the run's own card in the conversation and the operation card of its `test.run` request, in both looks of the conversation
  - Now shown in: the run's own card (`test.run`)
  - In its former place: removed from the operation card in the conversation; the tab "Operations" keeps it in its register

The settings section "My subscriptions", a link only, is gone with the settings it stood in; `/settings#subscriptions`
leads to `/subscriptions`.

The code that only these renderings used is removed with them: the card `SubscriptionsCard` and the card's branches of
`ProviderList`, the section `quotas` with the store slice `quotas` and `loadQuotas` (`GET /v1/me/quotas`, which no view
reads any more; the hub keeps the route for the agent tool), the read of the organization's billing on "Who used how
much", the panel's run lists with the selectors `selectWorkvmRuns` and `selectTestRuns`, the windowed list
`session.workvm.runs` and its volume check, and the texts only they used.

### 4. Views moved

| View | Was | Is |
|---|---|---|
| Credit and usage | `/settings#billing` | `/o/:org/billing` (Organization) |
| Claude subscriptions (manage) | `/settings#subscription-logins` | `/subscriptions/manage` (AI subscriptions) |
| Model access, Credentials, Model access and quotas | `/settings#model`, `#credentials`, `#model-quotas` | `/subscriptions/access` (AI subscriptions) |
| Personal rules, Push notifications, Language | `/settings` | `/settings/preferences` (Account) |
| GitHub, Mailboxes | `/settings` | `/settings/connections` (Account) |
| Account, Passkeys and recovery, Connected agents, Sign out | `/settings` | `/settings` (Account and security) |
| Members, Workgroups, Devices, GitHub accounts | each its own item of the main navigation | pages of "Organization" |
| Monitoring, Audit | each its own item | pages of "Monitoring and audit" |
| All tasks, Pull requests, Whiteboards | each its own item | pages of "Tasks" (and "Who started whom", added by ADR-715) |
| My subscriptions, Who used how much | the item "Subscriptions" | pages of "AI subscriptions" |

Each settings section names its page (`SettingsSection.page`, `ui/settings/pages.ts`); `SettingsScreen` shows the
sections of one page as before, each under its heading.
The links of the app lead to the new places: the credit of the
header and "Who used how much" to `/o/:org/billing`, "Connect" of Home to `/settings/connections`, the model access of
Home and of the chat to `/subscriptions/access`, the own subscription's login to `/subscriptions/access#settings-credentials`,
the third level of a further subscription to `/subscriptions/manage`.

### 5. Old addresses

Every route that existed keeps working, and the hub serves each new page directly like every route of the web client
(`SPA_ROUTES` of `src/agent_hub/static_routes.py`: a reload or a bookmark of `/settings/preferences`,
`/settings/connections`, `/subscriptions/manage`, `/subscriptions/access` and `/o/:org/billing` loads with status 200,
KOR-35).
The former anchors of the settings lead to the page of their section: the
anchor of a section is the ID of its heading, `settings-<id>`, and links also used the bare `<id>`; both forms of
`/settings#…` redirect to the section's page with the anchor of its heading (`/settings#billing` and
`/settings#settings-billing` to `/o/<active org>/billing#settings-billing`, `/settings#credentials` to
`/subscriptions/access#settings-credentials`, …), the removed sections to the one place of what they showed
(`#quotas`, `#subscriptions` to `/subscriptions`), and a section of `/settings` itself or an unknown anchor stays
(`/settings#settings-passkeys` of the agent tool).
On `/o/:org/billing` the choice of the organization in place
also opens that page of the chosen one.

### 6. Kept, with the reason

- (Withdrawn by [ADR-760](760-one-presentation-of-a-device.md), 2026-12-07: a device is shown once, as its card on the
  page "Devices", which also holds its measured values, its VMs and its charts; the monitoring page keeps its warnings
  and links there.)
  Formerly: Devices and Monitoring: the page Devices manages the devices (assignment, labels, kind,
  unpairing) and shows the capacity check by which a device starts new VMs, with its rule; Monitoring shows the
  measured time series of devices, VMs and sessions with their charts.
  Different things of the same devices.
- The platform overview of devices and VMs (`/platform/fleet`): every device of the platform for platform admins – a
  different scope than an organization's monitoring.
- Home and "All tasks": Home lists the open tasks by situation (HOT-53, the user's next step); "All tasks" is the one
  view of every task, with one List | Table | Board switch (ADR-455 section 5), its situation filter, and its board of
  the hub's `attention.overview` columns (ADR-108) – each classification once.
  A task's facts remain on its one
  Details tab; the board has no preview.
- "Needs a decision" on Home lists the subscriptions that wait for their owner (2026-12-01) as requests, each linking to
  its login on the overview.
- The tabs "Chat" and "Claude Code" draw the conversation of a task in the two looks the owner chose
  ([E-43](../KONZEPT.md#e-43), ADR-105); removing either would remove a function.
- The tab "Details" shows the total of the charges and what the task consumed at one glance, each as the link to its
  tab.
- "Manage subscriptions" and the overview: the manage page is the form of each subscription record – it shows each
  value next to the control that changes it (name and note with "Edit", the use with its choice, the login state with
  "Log in now" or "Log out", the own mailbox); the overview shows the readings (what is left, usable or not, when) and,
  on its third level, the facts of the record without any control, with the link to the form.
  "Log in now" of the
  overview opens the same login dialog for a subscription that needs it (a request from "Needs a decision" or a
  notification leads there).
- The usage strip above the chat of a task (tokens, cost with its basis and the context share of the main session,
  live from the session frames) and the tab "Consumption": the strip is the live status line of the running
  conversation, the tab the measured account of the task read from the hub with its breakdown.
- The tab "Sessions" names the tokens and the cost of each session as facts of its row, by which a session is chosen;
  the breakdown of the tab "Consumption" is the account per session.
- "Connect GitHub" (`GithubConnect`) stands where a step needs the connection – the composer, a pull request's row,
  the waiting card of the conversation in both looks – and on the page "Connections" (KOR-25, ADR-066): an action at
  the place of need; the state of the connection and its controls are on "Connections" (the register of stored
  credentials below lists its record among the account's sealed records).
- The register of stored credentials (`CredentialList`) and the form of the mailbox of the automatic login (`Mailbox`)
  on the page "Model access", and the sections where a record is used (GitHub and "Mailboxes" on "Connections", the
  personal rules on "Preferences", the own subscription on the overview): the register lists the account's credential
  records one per kind – kind, version, change time, "not verifiable", delete – beside the credentials of model access
  it was built for (06-web.md §8.2); the further mailboxes and the several Claude subscriptions are not in this
  register: their records are on "Mailboxes" and "Manage subscriptions" (the overview shows the subscriptions'
  readings).
  The form `Mailbox` and the section "Mailboxes" (the mailboxes the platform
  reads for sessions, KOR-74) both set, change and check the same record, the mailbox of the automatic login (ADR-099
  §2): the form is the action at the place of need – where the automatic login of the Claude subscription
  (`LoginFlow`) is set up, which reads that record – like "Connect GitHub" above; "Mailboxes" is the place of every
  mailbox of the account, with the login's mailbox marked.
  Removing either would take the register or that step of
  the login's setup away.
  (Amended by [ADR-706](706-telegram-channel-of-the-hosted-orchestrator.md): the sections
  where a record is used include "Telegram" on "Connections"; the register's row of the kind `telegram_bot` names the
  record with a link to its one place, the section "Telegram", instead of "delete", as that section connects,
  links and disconnects the bot.)
- The subscriptions that served a session (`servedText`, ADR-103 §5) in the header of the session page
  (`SessionServed`) and in the session's row on the tab "Consumption": the session page is the detail of one session
  (its chat, its work VM, what served it); the tab is the task's account of all its sessions.
  The same facts at
  another scope, each at the place of its scope.
- The line of an entry's pull requests on Home (`PullLine`) and the tab "Pull requests" of the task: the situation
  view (HOT-53) names per entry the state of its linked pull requests and offers "Fix conflicts" where the next step
  is decided (at most three lines, "N more" leads to the tab); the tab is the task's list of its pull requests with
  "Paste a pull-request address".
  Removing the line would take the action from the place of need.
- The session tree of an opened entry on Home and of an agent on "People" (`SessionTree`) and the tab "Sessions": the
  situation view shows who works on the entry now (handle, state, who triggered it, purpose) for the decision at
  hand; the tab "Sessions" is the task's list where a session is chosen and opened, with its tokens and cost.
- An operation in the conversation and on the tab "Operations" (`CardBody`): the conversation shows each operation at
  its time as an event of the session, the tab is the task's register of operations with its pages ("Load more") and
  its detail drawer (transitions, parameters, result).
  Removing either would take a function from the conversation or the register.
  (The run line of a `test.run`
  operation is in the register only, row 9 of section 3.)
- The operator's subscriptions (token files, KOR-50) in "Model access and quotas" and on the overview: the section
  shows every member of the active organization the pool it may draw on (state, what is left, release, last observed
  limit); the overview lists the token files only for a holder of the platform role `operator`, once per label across
  their organizations, as subscriptions they keep, with the readings and the course of "net free".
  A different scope
  and audience; removing either would hide the pool from the members or the files from the operator.
  (Amended by
  [ADR-703](703-subscriptions-my-tasks-may-use.md), 2026-12-07: the members now also see the pool's further
  subscription records on the overview, under "Used by your tasks, owned by others"; the token files, which have no
  record ID, stay on the overview for the operator only, so the section remains the members' one view of them.)
  Amended 2026-12-26: "on the overview" is the list `/subscriptions/all` here and in the entries above on "Needs a decision", "Manage subscriptions" and the readings; the overview `/subscriptions` keeps the totals and the course ([ADR-796](796-calm-pages.md) section 13).
- The audit of the organization and the audit tab of a task, the pull requests of a workgroup and the tab "Pull
  requests" of a task, the boards of the organization and its workgroups and the board of a task: the same view at
  another scope, each at the place of its scope.
- (Added by [ADR-1164](1164-ai-value-overview.md), pull request #1164.)
  The AI value overview and the cost monitoring ([ADR-1010](1010-cost-monitoring.md)): the API value headline of `/o/:org/costs/value` (`ValueHeadline`) shows the computed token costs of `/o/:org/costs` once more, and the API value per model of `/o/:org/costs/value/models` (`ValueModelsScreen`) shows the per-model token value of `/o/:org/costs/models` once more.
  The order is the owner's order of 2026-12-14 for the AI value overview, which asks for exactly this content:
  "A switch between two views: subscription value ("Abo-Gegenwert") and API value ("API-Gegenwert").
  Every figure, the chart and the ranking follow the switch."
  – "the view switch subscription value / API value, applied to every figure, the chart and the ranking"
  – "headline figures, comparison sentence, chart of the value over time, ranking of tasks; breakdown by person and by model if the data is there"
  – "API value = the token value at list prices the platform already records per task (`value_micro_usd`), without work-VM compute."
  The API value is by definition the token value the cost monitoring computes, and the order asks for it under one view switch with the subscription value, applied to every figure, the chart, the ranking and the breakdown by model.
  The AI value pages must also work while the feature `cost_monitoring` is off, when the cost pages do not exist, so a link alone cannot replace the figures.
  While `cost_monitoring` is on, the overview links below its headline to `/o/:org/costs` and the models page to `/o/:org/costs/models`, each with the period kept.
- The figure "Net free (DFX Workspace)" and the chart "Net free over time" (`NetFreeChart`) on "My subscriptions" and, while the feature `start_net_free` is on, on Home ([ADR-1189](1189-start-page-net-free.md), the owner's order of 2026-12-14): one component with the same reads and figures; Home shows nothing else of the subscriptions, whose one place its navigation entry opens.
  The exception is recorded at [KONZEPT E-61](../KONZEPT.md#e-61) ("Ausnahme (2026-12-14)").

### 7. The check

`web/tests/ui/one-place.test.tsx` checks that every route has exactly one place in the tree (a navigation entry, or one
of the named pages outside the main navigation), that every category has pages and every settings section a page with
its route, that every listed view is rendered by its one module, that every view component rendered by several modules
is named with its reason, and that a link to the one place of a view comes only from the listed places.
Every check
reads every `.ts` and `.tsx` module of `web/src/ui`; the link check skips the navigation's own (the `routes.tsx` and
`nav.ts` modules and `settings/pages.ts` with the redirects of section 5), which name every place.
A link counts also
when a module takes it from a helper that returns the path (`LINK_HELPERS`: `loginPath`, `notificationTarget`): the
check reads the paths the helper's body names.
A new view, link or link helper is added to the check in the same
change.

## Consequences

- The main navigation has eight items instead of fourteen (Support, shown to support persons only, included); the
  settings are three pages of their own.
- A change that adds a second rendering of a view fails the check and is a review defect.
- [06-web.md](../spec/06-web.md) §2.4, §12.1 and §12.3b state the tree and the rule; the exception of §12.3b ("another
  page may show the same information in its own context") is withdrawn.
