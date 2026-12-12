# Calm pages: the routes still to convert and their work packages

Rule [E-70](KONZEPT.md#e-70), [ADR-796](adr/796-calm-pages.md), criteria C1–C14 in
[spec/06-web.md §12.3c](spec/06-web.md#123c-calm-pages).
ADR-796 converts four pages (`/subscriptions`,
`/subscriptions/usage`, `/subscriptions/manage`, `/platform/fleet`, with their sub-pages).
This document lists every
other route of the web client: what is wrong with it today, what it should look like, and the work package that
converts it.
The route list is the one of `web/src/ui/screens/*/routes.tsx`; the tabs of a task and of a session are
listed as sub-views of their route.

## 1. How to read this document

- **Measured** figures come from the review of every page on 2026-12-07 and its check in a browser on 2026-12-08:
  signed in as an administrator of a large real organization, window 1470 × 923 CSS px, German, real data.
  A height
  is given in screen heights of 923 px; C2 allows 1.5 on this size.
  Where a page changed after that day (for example
  `/orchestrator`), the package measures again first.
- **Not measured:** the phone size (390 × 844) for any route, the three support pages (read from the source only),
  and the single tabs of a task.
  The guard of ADR-796 §4 measures all of them at both sizes with the large data set
  of the volume suite; a package starts by running it for its routes and adds what it finds to its inventory.
- **Target** is the layout in a few lines: what the page opens with, what goes to a sub-page, what goes behind a
  disclosure.
  Every piece of information and every control stays (rule part 3); the target never removes one.
- A package changes presentation only.
  Where the review recommended a change of function or content (fewer tabs, one
  grouping of the open tasks, a control for what is a command today), the section says so and names the open decision
  of ADR-796; the package does not make that change.

## 2. Rules for every package

1. **Start:** after the pull request of ADR-796 (#796) is merged.
   From then on WP-1 … WP-7 can run in parallel (#704,
   which WP-1 builds on, is merged); WP-7 and WP-8 wait for the decisions D-796-1 and D-796-2 (section 11).
2. **Files:** a package changes only the files named in its section.
   The packages share no file except the four
   append-or-remove files of section 10.
3. **Building blocks:** pages are built from `web/src/ui/calm/`.
   A package that needs a building block to do more
   changes the building block in a small pull request of its own first, so that no two packages change it at once.
4. **Inventory:** the pull request lists every piece of information and every control each of its pages had and the
   place each has afterwards (REVIEW.md "Calm pages").
5. **Acceptance of every package:** each of its routes meets C1–C14 at both sizes; its routes are removed from
   `web/e2e/volume/calm-allow.ts` and the guard passes without them; every sub-page it adds is a route in
   [spec/06-web.md §2.4](spec/06-web.md#24-routing), is served by the hub like every route of the web client and is
   in `web/tests/ui/one-place.test.tsx`; deep links that worked before still open their target; the unit, end-to-end
   and volume specs of its screens are updated in the same change.
6. **Sub-page routes** follow `<landing>/<name>`; the package names them.

## 3. WP-1 – The task pages (on top of #704)

Routes: `/o/:org`, `/o/:org/tasks`, `/o/:org/w/:wg`.

Pull request #704 (merged on 2026-12-08, after the measurements below) rebuilt the task board, the task list and the
phone bar in the "DFX Work" design.
WP-1 does not start from the screens that were measured: it applies the criteria
to what #704 left, and measures again first.

### `/o/:org` – home of an organization

- **Defects (measured):** 5.8 screens (5 349 px) in a content column of 768 px; ten tiles (nine situations and
  "finished today") whose differences only a hint text explains; the tiles count across all organizations while the
  list below counts this one, explained by a sentence; every row shows its title twice, once in full and once cut;
  an absolute time with milliseconds beside a relative one for the same task; the heading says "Alle Tasks" while the
  navigation entry says "Start"; English "Organizations" in the German text; the composer for a new task stands below
  the list.
- **Target:** the summary first: at most six figures of the situations that need the person (C14), each a link that
  keeps `?show=`.
  Then the chosen situation's first ten entries, title once, relative time; "Show all {n}" opens the
  sub-page of that situation with search and sort.
  The composer is reachable without scrolling.
  `?by=person` stays a
  view of the same page.
  The remaining situations stay reachable from the summary (a quiet "more" control), none is
  removed.
  The heading follows the navigation entry (WP-8 for the wording).
- **Not in this package:** reducing ten situations to four groups and aligning what tiles and list count (D-796-6;
  counts are the hub's, [E-58](KONZEPT.md#e-58)).

### `/o/:org/tasks` – all tasks

- **Defects (measured):** 7 screens; the first row begins at 1 036 px, below the first screen, under 16 counters (nine
  situations, three ticket states, four urgencies), five situation buttons, a title search and 11 select fields; three
  of the filters (state, open tasks, ticket state) filter by nearly the same thing without explanation; one counter
  says 907 tasks while 50 are shown and 742 of them are done; every row carries six figures (equivalent in USD,
  tokens, comparison value, CPU, memory peak, runtime) of which two are unexplained; all filters but the situation are
  lost on reload, and the page does not say so; "Aufgaben" and "Tasks", "Arbeitsgruppe" and "Workgroup" in one
  catalog.
- **Target:** this route is the landing page of the tasks: a summary of at most six counters, then the ten newest of
  the chosen situation and "Show all {n}".
  The table with its columns, sorts, saved views and the capture form is the
  sub-page.
  There: three visible filter controls (search, situation, one more), every other filter behind "More
  filters" with its count, chips, "Reset" (C5); one figure per row, the other five in the row's detail (C6).
  Filters
  with closed values stand in the query, the search text in the fragment (C4, D-796-4).
  `?situation=` and `?view=`
  keep working.

### `/o/:org/w/:wg` – tasks of a workgroup

- **Defects (measured):** the list begins at 822 px under the composer, the capture form and eight select fields;
  every row shows its title twice; time with milliseconds; the heading is only the workgroup's name, and the line
  under it (the process analysis) has no label; the table shares a narrow column with six fields; the page links the
  workgroup's settings but neither its pull requests nor its whiteboard.
- **Target:** heading that says these are the tasks of the workgroup; the ten newest first, with "Show all {n}" to the
  sub-page with the filter bar; "New task" as one control that opens composer and capture form; the process analysis
  under a labelled disclosure; links to the workgroup's settings, pull requests and whiteboard.

### Files, acceptance, dependencies

- **Files:** `web/src/ui/screens/home/`, `web/src/ui/screens/tasks/`, `web/src/ui/analysis/`, `web/src/ui/agents/`;
  catalogs `catalog/attention`, `catalog/home`, `lazy/tickets`, `catalog/workgroupnav`, `lazy/tasks`,
  `lazy/ticketing`, `lazy/analysis`, `lazy/mainagent` (both languages each); specs `web/e2e/volume/home.spec.ts`,
  `overview.spec.ts`, `tasks.spec.ts` and the unit tests of these screens under `web/tests/`.
- **Acceptance:** section 2 point 5; in addition the first task row of each of the three routes is visible without
  scrolling at the desktop size, and no row shows its title twice.
- **Depends on:** #796 merged (#704 is merged).
  WP-2 uses `lazy/tasks` and `lazy/ticketing` but does not change them.

## 4. WP-2 – A task and a session

Routes: `/o/:org/t/:task` with every tab, `/o/:org/s/:session` with every tab, `/o/:org/starts`.

### `/o/:org/t/:task` – the task page

- **Defects (measured):** twelve tabs; on a phone the tab bar scrolls sideways and hides the last ones; up to eight
  blocks stand between the title and the first tab (notices on context, device failure, move and model switch, the
  GitHub account, the rights profile, the working modes, the ticket fields), so what the agent does or asks comes
  late; the title appears three times (heading, a line about its renaming, a field); two elements reach beyond the
  right edge at 1470 px; "Details" shows a cost of zero directly above an equivalent in USD, a comparison value,
  tokens, CPU time, memory peak and runtime without saying how they differ; "Session" and "Sitzung", "Task" and
  "Aufgabe" in one catalog; an error text consists of a step and an internal code; a button assumes the person knows
  the name of a terminal tool.
- **Target:** the header is title, state and the one thing that needs the person now; the other header blocks are one
  collapsed "About this task" disclosure that opens by itself only for a notice that needs action.
  The tab bar never
  scrolls sideways: the tabs that do not fit are behind one "More" control, and `?tab=` keeps opening each.
  Each tab
  is a landing page of its own for C2 and C3.

- Sub-view: Details (default, `?tab=details`)
  - Target: the figures that answer "where does this task stand" (at most six), each money or usage figure with one line of what it is; ticket fields and links below; everything else collapsed
- Sub-view: Claude Code (`?tab=terminal`)
  - Target: the conversation in the terminal look is a log: it may be long, its box may scroll (C12 exception), times `HH:MM:SS`; the start panel says in a sentence what starting does
- Sub-view: Chat (`?tab=chat`)
  - Target: a log as well: the window of the shared list at the newest end, times `HH:MM:SS`, heavy content collapsed as today
- Sub-view: Sessions (`?tab=sessions`)
  - Target: ten sessions with handle, state in words and one figure; "Show all {n}" where a task has more; IDs behind the copy control
- Sub-view: Pull requests (`?tab=pulls`)
  - Target: one row per pull request with its state in words; findings and "who worked on it" behind a disclosure
- Sub-view: CI (`?tab=ci`, `&run=`)
  - Target: the newest head with its checks summarised (passed, failed, running); older heads and logs on request
- Sub-view: Operations (`?tab=operations`)
  - Target: the register is a log: type as a label with the code on demand, state in words, time `HH:MM:SS`, parameters and milliseconds only in the opened drawer
- Sub-view: Consumption (`?tab=consumption`)
  - Target: the totals first, the breakdown per session behind a disclosure or on a sub-page beyond ten sessions
- Sub-view: Costs (`?tab=charges`)
  - Target: the total and the last ten charges; the full list on request
- Sub-view: Whiteboard (`?tab=whiteboard`)
  - Target: the entries, newest first, at most ten; history and changes of an entry on request
- Sub-view: History (`?tab=history`)
  - Target: a log: one line per change in words, time `HH:MM:SS`
- Sub-view: Audit (`?tab=audit`)
  - Target: as the audit of the organization (WP-4), whose view it reuses: action as a label, parameters collapsed

- **Not in this package:** merging tabs (the review recommends at most five; D-796-6, and the two looks of the
  conversation are [E-43](KONZEPT.md#e-43)).

### `/o/:org/s/:session` – a session

- **Defects (measured):** 8.5 screens for a finished session, 51 collapsed blocks without a way to jump; the heading
  is "Session" or the subagent's path, the task is named only by the back link; the subscriptions that served the
  session are one sentence with five subscriptions of seven figures each, ending in a time with milliseconds; a
  message that the work VM was deleted with an error stands at a session that ended well, without saying whether
  anything is to do; the tab "Subagents" is English while other pages say "Helfer"; the button that makes the session
  an orchestrator has no verb.
- **Target:** the task's title above the session's name; the facts (device, VM, model) as a short summary; the
  subscriptions that served it as a table of at most ten rows behind a disclosure, numbers by locale; a message says
  in words whether something is to do.
  Tabs: Chat (default) is a log as on the task; Subagents (`?tab=children`)
  lists ten with "Show all {n}"; Browser (`?tab=browser`) keeps its live view, its record is a log.

### `/o/:org/starts` – who started whom

The route came with `develop` after the review ([ADR-715](adr/715-who-started-whom.md),
[spec/06-web.md §5.3a](spec/06-web.md#53a-who-started-whom-oorgstarts-adr-715)): the start tree of the sessions of an
organization, from the creator of each task over its main session down to every subagent.
It belongs to this package
because it is the same view as the tab "Sessions" of a task at the scope of the organization.

- **Defects (measured by the guard with the large data set, before any conversion):** 5 739 px high at the desktop
  size (limit 1 385) and 7 017 px at the phone size (limit 2 532); the tree `starts.tree` opens with 100 rows (limit
  10); the start time of every row and the time of the data in the header carry milliseconds.
  **From its
  specification, not measured:** every session row shows a shortened session ID as its label (C9); the page has no
  search and no filter, the order is fixed (pinned tasks first, then the latest activity).
- **Target:** the summary first: the time of the data as a relative time and the number of sessions, in total and per
  model, in at most six figures (the models beyond five behind "more").
  Then the first ten top nodes in the hub's
  order, the pinned ones first, each collapsed to one row: creator or title, model badge, relative start time, how
  many it started.
  Opening a node shows its branch.
  "Show all {n}" leads to the sub-page with the whole tree in the
  shared list, a search and the filters model and pinned (C4, C5).
  A session is named by its handle and model, its ID
  behind the copy control.
  The pin, the link of a title to its task and the live joining of new sessions stay.

### Files, acceptance, dependencies

- **Files:** `web/src/ui/screens/starts/` (with `StartsScreen.tsx`, which calls `formatEventTime` twice), the catalog
  `lazy/starts`, the specs `web/e2e/volume/starts.spec.ts` and `web/tests/ui/starts.test.tsx`;
  `web/src/ui/screens/task/`, `web/src/ui/screens/session/`, `web/src/ui/task-tabs/` (except the audit
  view it only reuses), `web/src/ui/chat-items/`, `web/src/ui/claude-items/`, `web/src/ui/composer/`,
  `web/src/ui/countdown/`, `web/src/ui/attachments/`, `web/src/ui/browser/`, `web/src/ui/logs/`, `web/src/ui/modes/`,
  `web/src/ui/vm-queue/`; catalogs `catalog/task`, `catalog/session`, `lazy/workvm`, `lazy/chat-list`,
  `lazy/children`, `lazy/claude`, `lazy/operations`, `lazy/consumption`, `lazy/ci`, `lazy/browser`, `lazy/testrun`,
  `lazy/resume`, `lazy/countdown`, `lazy/logs`, `lazy/modes`, `lazy/queue`, `lazy/attach`, `lazy/guest-error`,
  `lazy/vmqueue`, `lazy/channel`; specs `web/e2e/volume/task-tabs.spec.ts`, `task-chat.spec.ts`, `session.spec.ts`, `live.spec.ts`,
  `e2e/platform/specs/e2e-29-smartphone.spec.ts` (its time format, ADR-796 §7) and the unit tests of these screens.
- **Acceptance:** section 2 point 5 for each route and for every `?tab=` of the task and the session page; the tab
  bar does not scroll sideways at 390 px; no element reaches beyond the window at either size; `/o/:org/starts` and
  the tab "Sessions" of a task name a session the same way.
- **Depends on:** #796 merged.
  Uses, without changing them: the audit view (WP-4), the whiteboard components (WP-6),
  `lazy/tasks` and `lazy/ticketing` (WP-1), `lazy/model` and `lazy/identities` (WP-5, WP-3).

## 5. WP-3 – The organization

Routes: `/o/:org/members`, `/o/:org/workgroups`, `/o/:org/devices`, `/o/:org/github`, `/o/:org/skills`,
`/o/:org/billing`, `/o/:org/w/:wg/settings`.

### `/o/:org/members`

- **Defects (measured):** 1.5 screens with five members, so a larger organization exceeds C2 and C3; a line about an
  accepted invitation stands under "no open invitations" without a date and cannot be dismissed; three names for the
  default workgroup across pages; the text asks for an "account code" while the account page shows two identifiers.
- **Target:** a summary (members, admins, open invitations), the first ten members with role, "Show all {n}" to the
  sub-page with search; the access per workgroup of a member behind a disclosure; "Remove" and "Leave" in the
  separated group (C13); open and settled invitations in their own short list with a relative time.

### `/o/:org/workgroups`

- **Defects (measured):** notices about moving a VM to a new version dominate the page: under one workgroup seven
  blocks with 19 lines about saved files of sessions, six of them reporting a failed attempt that was four days old;
  the notices name session IDs and backup details; each has a "switch now" button without saying what happens to
  running sessions; "Sitzung" and "Aufgaben" beside "Session" and "Tasks"; "ß" in two words.
- **Target:** one row per workgroup (name, access, devices, where tasks run, archived), ten with "Show all {n}"; the
  version change as one sentence per workgroup with its control and, next to it, what it does to running sessions;
  the per-session lines and failed attempts behind a disclosure, session IDs behind the copy control; "Archive" in
  the separated group.

### `/o/:org/devices`

- **Defects (measured):** about twelve loose lines of figures per device, with memory in use and total memory given
  against two different totals; a line "load x of y cores, limit z" above everything without explanation; VM
  identifiers in the device list; one kind of device has two names (the button and the list); the address changes
  between formal and informal; an own device is connected by a command to run on it (a download exists for one
  platform); a text names an internal component.
- **Target:** a summary (devices, online, capacity warning in words), one row per device with state in words and one
  capacity figure, ten with "Show all {n}"; the figures and the VMs of a device behind a disclosure, VM identifiers
  behind the copy control; adding a device opens with a sentence and the download, the command collapsed below (C11,
  D-796-5); "Unpair" in the separated group.
- **Changed after the measurement:** [ADR-760](adr/760-one-presentation-of-a-device.md) (#760) made this page the one
  place of a device: its card (`DeviceCard.tsx`) now also carries what only the monitoring page showed (disk, network,
  uptime, prepared VMs, the VMs with their sessions and work VMs, the charts) and states memory against one total.
  The
  package measures again first; the target stays, with that content behind the device's disclosure.

### `/o/:org/github`

- **Defects (measured):** the page has no button at all; registering a company account is a command line with the
  organization's ID written out; a state consists of an internal code in brackets; an introduction of six sentences
  stands before the list; "Arbeitsgruppen" here, "Workgroups" elsewhere; the navigation says "GitHub", the heading
  something longer.
- **Target:** the accounts first (name, connected since, workgroups, default), the explanation behind a disclosure;
  registering opens with a sentence that it is done with the agent tool and a link to the guide, the command
  collapsed, the organization's ID behind the copy control (C11, D-796-5); states as sentences; "Remove" apart.

### `/o/:org/skills` – organization skills

- **Defects:** not part of the review: the page came with [ADR-433](adr/433-organization-skill-sets.md) on
  2026-12-08, after the measurements.
  **Measured by the guard** on 2026-12-09 with the large data set: 946 px at the
  desktop size, 1 114 px at the phone size, no list, no finding of C2, C3, C7, C8, C9 or C12, so the route is not on
  the allow-list and must keep passing.
- **Target:** the package looks at the page in a browser first and checks the criteria the guard does not measure.
  From the source: the page shows the source of the organization and one line per workgroup, then the form of an
  admin (target, repository, ref, manifest, "Save", "Remove") and the link to the audit.
  So: the source of the
  organization as the summary; the lines per workgroup at most ten with "Show all {n}" (C3 with many workgroups, which
  the data set does not have); "Remove" in the separated group (C13).

### `/o/:org/billing`

- **Defects (from the source; the organization of the review had no charges):** the usage per workgroup is labelled
  with the workgroup's ID although the name is known in the browser; every usage row and every market price is one
  sentence of up to nine parts, so rows cannot be compared, and 30 days are 30 lines without a chart; the page title
  and the first section title are identical; prices that are charged and comparison prices that never are stand side
  by side, the difference in small print; the times of the credit history are formatted differently from the rest.
  **Measured:** a market price line with a decimal point, an ISO date and a time with milliseconds in one row; the
  page says "no usage yet" three times while every task shows an equivalent in USD.
- **Target:** the credit and the usage of the last 30 days as the summary; the usage per workgroup as a table with
  names, ten rows and "Show all {n}"; the days as a chart behind a disclosure; the credit history's last ten entries;
  the price list and the market prices as tables behind disclosures, each with one sentence of what it is; numbers
  and dates by locale.

### `/o/:org/w/:wg/settings`

- **Defects (measured):** 3.5 screens with 57 input fields; one "Save" stands after the merge rules while three
  sections follow it; operation types are check boxes labelled with the raw type; the profile of sessions is typed
  as free text and a typo yields an error instead of a choice; the release for support is at the very bottom; "check
  of the head" translated word by word; "Workgroup" in the heading and "Arbeitsgruppe" in a section.
- **Target:** one section per subject, each a disclosure with a one-line summary of its current setting and its own
  "Save": repositories and branches, pull requests and merge rules, the GitHub account, rights profiles, support
  release.
  Operation types as labelled choices with the code on demand (C8); the profile as a choice.

### Files, acceptance, dependencies

- **Files:** `web/src/ui/screens/members/`, `workgroups/`, `devices/`, `github-accounts/`, `billing/`,
  `wg-settings/`, `org-skills/`, `web/src/ui/settings/sections/billing/`, `web/src/ui/settings/sections/org-skills/`;
  catalogs `catalog/members`, `catalog/invite-org`, `catalog/devices`, `lazy/mac`, `catalog/githubnav`,
  `catalog/billing`, `lazy/profiles`, `catalog/orgs`, `lazy/workgroups`, `lazy/capacity`, `lazy/identities`,
  `lazy/wg-settings`, `lazy/device-card`, `lazy/orgskills`; specs `web/e2e/members.spec.ts`,
  `workgroups.spec.ts`, `devices.spec.ts`, `wg-settings.spec.ts`, `admit.spec.ts`, `invite-org.spec.ts`, their
  counterparts in `web/e2e/volume/` and `github-accounts.spec.ts` there, and the unit tests of these screens.
- **Acceptance:** section 2 point 5; in addition no command is the only way on `/o/:org/github` and
  `/o/:org/devices`, and no workgroup ID is visible on `/o/:org/billing`.
- **Copy control:** `web/src/ui/screens/members/InviteSection.tsx` still copies the invitation link with code of its
  own (`clipboardWrite`); the package moves it to the shared `CopyButton` of `web/src/ui/calm/`, and no file of the
  package writes to the clipboard itself afterwards.
- **Depends on:** #796 merged.
  The support section of the workgroup settings uses `lazy/support` (WP-6) without
  changing it.

## 6. WP-4 – Monitoring and audit

Routes: `/o/:org/monitoring`, `/o/:org/monitoring/unassigned`, `/o/:org/audit`.

### `/o/:org/monitoring`

- **Defects (measured):** 1.2 screens with the VMs collapsed, so the page is close to C2 and exceeds it with more
  devices; every device carries the raw state `active` beside "Online" and "Reachable"; plurals as "1 … VMs" and
  "Gerät(en)"; error texts end in an internal code; formal address here, informal on the organization's pages; the
  category is called "Überwachung", the page "Monitoring"; "ß" in a chart legend.
- **Target:** a summary (devices, online, VMs, sessions, capacity warnings), one row per device with its state in
  one word, ten with "Show all {n}"; VMs, sessions and charts of a device stay collapsed, charts with the period
  choice labelled; errors as sentences.
- **Changed after the measurement:** since [ADR-760](adr/760-one-presentation-of-a-device.md) (#760) this page no
  longer lists the devices: it keeps its warnings, the link to the unassigned entries and a link to the page
  "Devices", where the rows per device of the target above now belong (WP-3).
  With the large data set the guard
  measured 923 px at the desktop size and 844 px at the phone size without a finding on 2026-12-09, so the route left
  the allow-list and must keep passing.
  The package measures again first and applies the target, and the criteria the
  guard does not measure, to what the page still shows.

### `/o/:org/monitoring/unassigned`

- **Defects (measured):** 12.9 screens for 58 entries, most of whose values are a dash, each followed by its work VM
  with more dashes; the raw state `stopped`; no search, no sort, no control; a title that needs the hint below it to
  be understood; the page does not say whether an entry is a problem.
- **Target:** this is a sub-page already (the link of the monitoring leads here).
  A heading that says what the
  entries are and one sentence when something is to do; search, sort and the shared list; one line per entry (name,
  state in words, since when), its measures only when it has any, behind a disclosure.

### `/o/:org/audit`

- **Defects (measured):** 10.7 screens without a sub-heading; eight filter fields in a row (action or group, actor,
  on behalf of, workgroup, task ID, session ID, from, to), two of which ask for a UUID; every action is shown as its
  code; every row carries technical parameters with IDs, 20 IDs within the first 7 000 characters of the page; time
  with milliseconds; error texts with a code; "head", "hash" and "checkpoint" without explanation.
- **Target:** the audit is a log, so it is its own full list: three visible filters (search, action group, period),
  the others behind "More filters" with chips and "Reset" (C5); task and session chosen by title or handle, the ID
  accepted as well; the action as a label with the code on demand; the parameters of a row behind a disclosure, IDs
  behind the copy control; time `HH:MM:SS`; rows grouped by day; "Verify chain" with one sentence of what it checks.
  The filters in the address keep working as today.

### Files, acceptance, dependencies

- **Files:** `web/src/ui/screens/monitoring/`, `web/src/ui/screens/audit/` (with `AuditView.tsx`, which the audit
  tab of a task reuses), `web/src/ui/charts/` (the time of the tooltip and the data table); catalogs
  `catalog/monitoring`, `catalog/audit`, `lazy/vm-memory`; specs `web/e2e/audit.spec.ts`,
  `web/e2e/volume/monitoring.spec.ts`, `audit.spec.ts` there, and the unit tests of these screens.
- **Acceptance:** section 2 point 5; in addition no action code and no UUID is visible on the audit before a row is
  opened.
- **Depends on:** #796 merged.
  `/platform/fleet` (converted in #796) uses `lazy/vm-memory`; WP-4 changes its texts
  only together with that page's spec.

## 7. WP-5 – Account, preferences, connections, model access, platform invitations

Routes: `/settings`, `/settings/preferences`, `/settings/connections`, `/subscriptions/access`, `/platform/invites`.

### `/settings` – account and security

- **Defects (measured):** 9 screens (8 397 px); the security activity begins at 2 469 px and fills the rest; "Sign
  out" stands at 8 284 px; "last used" with milliseconds; two identifiers with opposite advice (one "not secret", one
  "give it only to …") whose purposes become clear only after reading both; informal and formal address alternate
  between sections; several technical terms without explanation.
- **Target:** the summary: who is signed in, the passkeys and whether a recovery code exists, the number of connected
  agents; "Sign out" in the separated group, reachable without scrolling.
  The two identifiers in one block, each with
  one sentence what it is for, each behind a copy control.
  The security activity shows its ten newest entries and
  "Show all {n}" to its sub-page; former agents and "confirm organizations" behind disclosures.
  The anchors
  `/settings#…` keep leading where they lead today.

### `/settings/preferences`

- **Defects (measured):** the language, the most basic setting, is the last section, below the large field of the
  personal rules; the rules are explained by reference to a file name and an internal component; formal and informal
  address in adjacent sections.
- **Target:** language and push notifications first, the personal rules below with an example in place of the
  reference; "Remove" of the rules apart from "Save".

### `/settings/connections`

- **Defects (measured):** 1.1 screens; a message "not verifiable" with an internal code stands directly above the
  connected account that reports signed commits, so it is not clear whether the connection works; three buttons of
  equal rank (connect, store a token, disconnect) although an account is connected; a hint names a command of another
  tool and three technical terms; the introduction of the mailboxes is hard to read; "ß" and "ss" alternate.
- **Since the measurement:** the page also holds the section "Telegram" of the hosted orchestrator (ADR-706), whose
  times still show milliseconds; the target below applies to it as to the other connections.
- **Target:** per connection one row: what is connected, since when, whether it works, in one sentence; one primary
  action that fits the state, the others behind "More", "Disconnect" and "Delete" apart; technical hints collapsed.

### `/subscriptions/access` – model access

- **Defects (measured):** the page title, its first section and a third section carry nearly the same heading; the
  model choice shows raw model IDs; the list of credentials shows every kind of the account, also ones that belong to
  other pages; "version n, changed" with milliseconds; "Organization" in German sentences; three words for a device
  across neighbouring pages.
- **Target:** the summary: which access is used, which model, what happens when it is exhausted.
  The choice with
  model names, the ID on demand.
  The register of credentials collapsed, with ten rows and "Show all {n}" beyond, each
  row naming where that credential is managed; the organization's quotas as a short table.
  (Moving credentials to
  other pages is placement, [E-61](KONZEPT.md#e-61), and not part of this package.)

### `/platform/invites`

- **Defects (measured):** every row is a state and three times with milliseconds as loose text, not columns; an
  invitation has neither a name nor a note, so two of one day cannot be told apart; "Revoke" acts without a question,
  unlike the other pages.
- **Target:** the open invitations first (at most ten, relative time, expiry in words), used, revoked and expired
  ones on the sub-page with a filter by state; a table with column priorities; "Revoke" apart.
  (A field "for whom" and
  a confirmation before revoking are changes of function: named for the owner in the package's pull request, not
  built by it.)

### Files, acceptance, dependencies

- **Files:** `web/src/ui/screens/settings/`, `web/src/ui/settings/` except `sections/billing/` and
  `sections/org-skills/` (WP-3) and `sections/subscription-logins/` (#796),
  `web/src/ui/screens/platform-invites/`; catalogs `catalog/settings` (it also holds the title of the page
  "Organization skills" of WP-3), `catalog/passkeys`, `catalog/push`, `catalog/github`, `catalog/mailboxes`,
  `catalog/credentials`, `lazy/platform-invites`, `catalog/platform-invitesnav`, `lazy/account`, `lazy/agents`,
  `lazy/pushview`, `lazy/mailbox`, `lazy/model`, `lazy/login-check`, `lazy/requests`, `lazy/telegram-bot`; specs `web/e2e/settings.spec.ts`, `passkeys.spec.ts`, `recovery-code.spec.ts`,
  `platform-invites.spec.ts`, `invite-platform.spec.ts`, `web/e2e/volume/settings.spec.ts`,
  `platform-invites.spec.ts` there, and the unit tests of these screens.
- **Acceptance:** section 2 point 5; in addition "Sign out" is visible without scrolling on `/settings` at the
  desktop size.
- **Copy control:** two files still copy with code of their own, and the package moves each to the shared
  `CopyButton` of `web/src/ui/calm/`, so that no file of the package writes to the clipboard itself afterwards:
  - `web/src/ui/settings/sections/passkeys/AccountCode.tsx` (the account code);
  - `web/src/ui/settings/sections/github/ConnectFlow.tsx` (the code of the GitHub connection).
- **Depends on:** #796 merged.
  `/subscriptions/access` shares its category bar with the pages converted in #796 and
  changes none of their files.

## 8. WP-6 – Notifications, orchestrator, community, pull requests, whiteboards, support

Routes: `/notifications`, `/orchestrator`, `/community`, `/o/:org/pulls`, `/o/:org/w/:wg/pulls`,
`/o/:org/whiteboard`, `/o/:org/w/:wg/whiteboard`, `/support`, `/support/:org/:wg`, `/support/:org/:wg/:task`.

### `/notifications`

- **Defects (measured):** 4.2 screens without a sub-heading, up to 200 rows of all organizations; times with
  milliseconds and without a date, so older rows look like today's; a placeholder of three dots where a name is not
  yet readable; nearly every row begins with the same words and has its reason at the end, the title cut; three words
  for a device.
- **Target:** the unread count and the ten newest, grouped by day, each row leading with what is asked and the task's
  name, relative time; "Show all {n}" to the sub-page with the filters unread and organization; "Mark all as read"
  stays.
  "Loading" in words instead of dots.

### `/orchestrator`

- **Defects (measured on the state of 2026-12-08, one screen):** "created" with milliseconds; "Open" also continues a
  paused orchestrator and may send a message, which the button does not say; the page explains where an orchestrator
  lives, not what it is for; "Aufgabe" and "Sitzung" here, "Task" and "Session" on the page it opens.
  The page has
  since become the entry of the one hosted orchestrator without a list; the package measures the current page first.
- **Target:** one sentence what the orchestrator does for the person, its state in words with a relative time, and a
  control whose label says what it does in that state.

### `/community`

- **Defects (measured):** 1.4 screens, grouped by day, judged clear; waiting for the chat to unlock shows no reason
  for two minutes; that messages are not confidential is said only where the name is set.
  The chat is a log and may
  be long; C7 and C12 apply.
- **Target:** unchanged in structure: the window at the newest end, times `HH:MM:SS`, the reason for waiting at once,
  the note on confidentiality in the introduction; the moderators' list of muted users behind a disclosure.

### `/o/:org/pulls` and `/o/:org/w/:wg/pulls`

- **Defects (measured, both alike):** 15 screens and 123 buttons; the list begins at 754 px, below the form "link a
  pull request"; a select field lists every task of the workgroup with raw first lines of prompts as titles; each
  pull request stacks state, conflict, several lines of migration findings, verdict, account and buttons; the
  migration findings are instructions to a developer with script names and flags; "Aufgabe" and "Arbeitsgruppe"
  beside "Task" and "Workgroup"; the organization's address shows the default workgroup only; the workgroup's task
  list does not link here.
- **Target:** a summary (open, with a conflict, waiting for a merge), then ten pull requests, each one row with its
  state in words and one next step; "Show all {n}" to the sub-page with search and the filters state and workgroup.
  Findings as one sentence, the instruction with its script behind a disclosure (C11); "who worked on it" on request;
  "Link a pull request" as one control that opens the form, with a search instead of the long select field.
  (Showing
  all workgroups on the organization's address is a change of content; named for the owner, not built here.)

### `/o/:org/whiteboard` and `/o/:org/w/:wg/whiteboard`

- **Defects (measured):** one screen with one entry, judged clear; time with milliseconds; an error text with a code;
  "notify participants" does not say who they are.
  With many entries the page exceeds C2 and C3.
- **Target:** ten entries, newest first, long texts clipped as today; "Show all {n}" beyond; history and changes of an
  entry on request; "Delete" apart from "Edit".

### `/support`, `/support/:org/:wg`, `/support/:org/:wg/:task`

- **Defects (from the source only; not seen in a browser):** all three pages carry the heading "Support"; the list of
  released workgroups has neither search nor sort; the tasks of a released workgroup have no filter; the conversation
  of a task names neither its title nor its state; the field "message as support" does not say who receives it.
- **Target:** `/support`: a count and ten released workgroups, "Show all {n}" with search by organization.
  `/support/:org/:wg`: the workgroup's name as heading, ten tasks with state, the filter bar of the task lists on its
  sub-page.
  `/support/:org/:wg/:task`: the task's title and state as heading; the conversation is a log; one sentence
  under the field says who receives the message.

### Files, acceptance, dependencies

- **Files:** `web/src/ui/screens/notifications/`, `orchestrator/`, `community/`, `pulls/`, `whiteboard/`, `support/`,
  `web/src/ui/whiteboard/` (which the whiteboard tab of a task reuses); catalogs `catalog/notifications`,
  `catalog/orchestratornav`, `catalog/community`, `catalog/pullnav`, `catalog/whiteboard`, `catalog/supportnav`,
  `lazy/hosted`, `lazy/pulls`, `lazy/support`; specs `web/e2e/notifications.spec.ts`, `community.spec.ts`,
  `whiteboard.spec.ts`, `support.spec.ts`, their counterparts in `web/e2e/volume/` with `orchestrator.spec.ts` and
  `pulls.spec.ts` there, and the unit tests of these screens.
- **Acceptance:** section 2 point 5; for the three support pages the package first looks at them in a browser as a
  support person at both sizes and records what it measured (D-796-7).
- **Depends on:** #796 merged.
  `lazy/pulls` is also read by the usage overview converted in #796; WP-6 renames no
  key that file reads.

## 9. WP-7 – The public pages

Routes: `/`, `/app`, `/login`, `/invite`, `/recover`, `/connect`, `/security`, `*` (not found).

These pages were seen without a sign-in at 1280 × 800, rendered in English; the German findings come from the
catalogs.
None of them holds a list of data, so C3, C4 and C5 rarely apply; C2, C10, C11 and C12 do.

- Route: `/`
  - Defects: a long product page, judged clear; that an account needs an invitation is said only in the last section while the main button offers a sign-in; the section navigation of the header is hidden below `md` without a replacement
  - Target: a product page presents, it is not an overview of data: the package proposes the height limit that fits it and records it with the route (D-796-3); "access by invitation" in one line under the main button; a section navigation on a phone
- Route: `/app`
  - Defects: none: the route only redirects
  - Target: stays; the guard checks that it redirects
- Route: `/login`
  - Defects: no hint for a person without an account; the header's "Sign in" leads to the same page
  - Target: one sentence on the invitation; no link to itself
- Route: `/invite`
  - Defects: "private organization" unexplained; two passkey gestures without a step count; without a code the page explains a reload that never happened and offers no way on
  - Target: a step indicator, one sentence on the private organization, a fitting text and a link when there is no code
- Route: `/recover`
  - Defects: four steps without a step count
  - Target: a step indicator
- Route: `/connect`
  - Defects: informal address while the invitation that leads here is formal; only "confirm", no way to decline; "orchestrator" unexplained
  - Target: one form of address across both pages; a second control that declines; one sentence on what the agent becomes
- Route: `/security`
  - Defects: hashes and key fingerprints come first; "what the server sees" begins below the first screen; the comparison of the build is a paragraph of commands; formal address except one informal sentence
  - Target: "what the server sees / does not see" first; the build proof below with its values behind copy controls; the rebuild instructions collapsed (C11)
- Route: `*`
  - Defects: "to the start page" leads to the sign-in for a person who is not signed in; informal address while the other public pages are formal
  - Target: the link leads to `/` without a sign-in and into the app with one

- **Files:** `web/src/ui/screens/landing/`, `login/`, `invite/`, `recover/`, `connect/`, `security/`, `notfound/`,
  `errors/`; catalogs `lazy/landing`, `lazy/connect`, `catalog/login`, `catalog/invite`, `catalog/recover`,
  `lazy/security`, `catalog/securitynav`, `catalog/notfound`, `catalog/error-pages`; specs `web/e2e/landing.spec.ts`, `login.spec.ts`,
  `invite-agent.spec.ts`, `recover.spec.ts`, `connect.spec.ts`, `security.spec.ts`, `notfound.spec.ts`,
  `errors.spec.ts`, `web/e2e/volume/anonymous.spec.ts`, `security.spec.ts` and `unlock.spec.ts` there, and the unit
  tests of these screens.
- **Acceptance:** section 2 point 5 (for `/` with the limit the owner confirms); one form of address across the
  whole flow invitation → pairing.
- **Copy control:** `web/src/ui/screens/invite/RecoveryCodeStep.tsx` still copies the recovery code with code of its
  own (`clipboardWrite`); the package moves it to the shared `CopyButton` of `web/src/ui/calm/`, and no file of the
  package writes to the clipboard itself afterwards.
- **Depends on:** #796 merged; D-796-1 (the form of address) before any text of these pages is changed.
  The control
  that declines a pairing is a small addition of function; the package names it for the owner before building it.

## 10. WP-8 – The language pass, and the shared files

**WP-8** applies C10 to every catalog (`web/src/core/i18n/**/*.de.json` with its English counterpart): one form of
address, one term per thing (Task, Session, Subagent, Workgroup, Organisation, Abo, Gerät, KI-Agent), "ss" instead of
"ß", plural forms instead of "VM(s)", `Intl` for every number, percentage and date that a text formats by hand, the
navigation entry and the heading of a page saying the same, and sentences in place of internal codes and component
names in error texts.
It has no route of its own; its acceptance is a check over the catalogs (no "ß", none of the
second terms, no "Sie/Ihr" or no "du/dein" as decided, no "(s)" plural) that stays in the test suite, and every German
change mirrored in English.

Measured examples it removes: formal and informal address within one page and within one flow; Task and Aufgabe,
Session and Sitzung, Workgroup and Arbeitsgruppe, five words for a device, two for an API key, three for the default
workgroup; "Organization" in German sentences; "23.5%" beside "23,2 Mio."; six pairs of navigation entry and heading
that differ.

**Order.**
WP-8 edits the catalogs the other packages own, so it never runs beside the owner of a catalog: either it
runs last, after WP-1 … WP-7, or area by area – it takes the catalogs of a package once that package is merged.
The
catalogs no page package owns it can take as soon as D-796-1 and D-796-2 are decided: `catalog/shell`, `catalog/app`,
`errors`, `lazy/lists`, `lazy/names`.
A page package writes the texts it adds or rewrites in the decided form from
the start and leaves the other texts of its catalogs to WP-8.

**Catalog owners.**
A catalog area has one owner (sections 3–9).
An area that the screens of several packages read
keeps the owner named there: `lazy/tasks` and `lazy/ticketing` WP-1; `lazy/model` WP-5; `lazy/identities` WP-3;
`lazy/support` WP-6; `lazy/vm-memory` WP-4; `lazy/device-card` WP-3 (the monitoring screens of WP-4 read it since
ADR-760); `lazy/mainagent` and `lazy/analysis` WP-1; `lazy/names` and `lazy/lists`
WP-8.
Another package that needs a new text there puts it into a catalog of its own.
The catalogs of the pages
converted in #796 (`lazy/subscriptions`, `lazy/subscription-login`, `lazy/subusage`, `lazy/platform-fleet`,
`catalog/platform-fleetnav`) and the texts of the building blocks belong to no page package; WP-8 takes them.
The
assignment follows the imports of `web/src/ui` at the base of #796; a package checks it for its areas when it starts.

**The four files several packages touch.**
They cannot have one owner, so the rule is how they are touched:

| File | Who | How |
|---|---|---|
| `web/e2e/volume/calm-allow.ts` | every page package | removes its own entries, nothing else; an entry is never added or edited |
| `web/tests/ui/one-place.test.tsx` | a package that adds a sub-page | adds the lines of its sub-pages |
| `docs/platform/spec/06-web.md` | a package that adds a sub-page or changes what a section describes | §2.4 gets the row of its sub-pages; it changes only the sections of its own screens |
| the hub's list of web routes (`SPA_ROUTES`, `src/agent_hub/static_routes.py`) with its test | a package that adds a sub-page | adds its routes |

Two packages that touch one of these in different lines merge without a decision; a conflict there is resolved by
keeping both sides.

`web/src/ui/calm/`, `web/src/ui/lists/`, `web/src/ui/shell/` and `web/src/ui/names/` belong to no page package
(section 2 point 3).

**The old time format in the code (C7, ADR-796 §7).**
Until its package is merged, a screen still shows times with
milliseconds through `formatEventTime` of `web/src/core/i18n/format.ts`.
The conversion is split so that no two
packages change one file:

- **`web/src/core/i18n/format.ts` – WP-2 changes it, once.**
  WP-2 has the most log times (chat, terminal, operations),
  so it adds the function for the log form `HH:MM:SS` (date in front when not today) beside `formatEventTime`, with
  its unit tests, in a small pull request before its pages (section 2 point 3) – unless the time label of
  `web/src/ui/calm/` already brought that function, then nobody adds it.
  The addition changes no existing output, so
  no other screen and no other test moves.
  Every other package reuses the function or the time label and does not
  edit `format.ts`.
- **Each package converts the call sites of its own screens** and the tests that assert the old form there.
  The call
  sites at the base of #796 (a package searches for `formatEventTime` in its files again when it starts):

- Package: WP-1
  - Files that show or state the old form: `web/src/ui/screens/home/AttentionItem.tsx`, `web/src/ui/screens/tasks/TaskItem.tsx`, `web/src/ui/screens/tasks/TableView.tsx`, `web/e2e/devices/ticketing.spec.ts`
- Package: WP-2
  - Files that show or state the old form: `web/src/ui/screens/starts/StartsScreen.tsx`, `web/src/ui/task-tabs/sessions/SessionsTab.tsx`, `web/src/ui/task-tabs/chat/EventTime.tsx`, `web/src/ui/task-tabs/terminal/look.tsx`, `web/src/ui/task-tabs/history/HistoryTab.tsx`, `web/src/ui/task-tabs/operations/OperationsTab.tsx`, `web/src/ui/task-tabs/consumption/ConsumptionTab.tsx`,
    `web/src/ui/task-tabs/details/DetailsTab.tsx`, `web/src/ui/screens/task/DeviceFailureNotice.tsx`, `web/src/ui/countdown/parts.tsx`, `web/src/ui/claude-items/mac.state.tsx`, `web/src/ui/claude-items/parts/Hook.tsx`, `web/src/ui/browser/BrowserTab.tsx`, `web/src/ui/browser/ClaudeState.tsx`, `web/tests/ui/claude-look.test.tsx`, `e2e/platform/specs/e2e-29-smartphone.spec.ts`
- Package: WP-3
  - Files that show or state the old form: `web/src/ui/screens/members/OpenInvites.tsx`, `web/src/ui/screens/members/InviteSection.tsx`, `web/src/ui/screens/workgroups/WorkgroupsScreen.tsx`, `web/src/ui/screens/devices/DeviceCard.tsx`, `web/src/ui/screens/devices/AddDevice.tsx`, `web/src/ui/screens/wg-settings/SupportSection.tsx`,
    `web/src/ui/screens/wg-settings/ProductionLogsSection.tsx` (the record of production log queries, which came with ADR-775), `web/src/ui/settings/sections/billing/index.tsx`
- Package: WP-4
  - Files that show or state the old form: `web/src/ui/screens/audit/AuditView.tsx`, `web/e2e/audit.spec.ts`, `web/src/ui/charts/DataTable.tsx`, `web/src/ui/screens/monitoring/units.ts`
- Package: WP-5
  - Files that show or state the old form: `web/src/ui/settings/sections/passkeys/PasskeyList.tsx`, `web/src/ui/settings/sections/passkeys/ThisBrowser.tsx`, `web/src/ui/settings/sections/agents/index.tsx`, `web/src/ui/settings/sections/agents/SecurityActivity.tsx`, `web/src/ui/settings/sections/credentials/CredentialList.tsx`,
    `web/src/ui/settings/sections/telegram/TelegramView.tsx` (the three times of the Telegram section, which came with ADR-706: its state, a link and the confirmed notice), `web/src/ui/screens/platform-invites/PlatformInvitesScreen.tsx`
- Package: WP-6
  - Files that show or state the old form: `web/src/ui/whiteboard/Time.tsx`, `web/src/ui/whiteboard/History.tsx`, `web/src/ui/screens/notifications/NotificationsScreen.tsx`, `web/src/ui/screens/orchestrator/OrchestratorScreen.tsx`, `web/src/ui/screens/support/SupportScreen.tsx`, `web/src/ui/pulls/Involved.tsx` (the directory `web/src/ui/pulls/` belongs to WP-6)
- Package: WP-7
  - Files that show or state the old form: `web/src/ui/screens/invite/InviteScreen.tsx`, `web/src/ui/screens/invite/org/OrgInvite.tsx`
- Package: WP-8
  - Files that show or state the old form: `web/src/ui/shell/RemoteAgentBanner.tsx`; then, when no call site is left, `formatEventTime` itself with `web/tests/core/i18n-time.test.ts` and its part of `web/tests/core/i18n.test.ts`

- **`web/src/ui/subscriptions/served.ts`** belongs to the pages converted in #796.
  If it still calls
  `formatEventTime` after #796, WP-2 converts it together with the session header that shows its text.
- **`e2e/platform/specs/e2e-29-smartphone.spec.ts`** checks the time of a chat item, a terminal position, a
  whiteboard entry and a notification, which belong to WP-2 and WP-6.
  WP-2 owns the file: it makes the check accept
  `HH:MM:SS` with or without milliseconds, so the spec holds whichever of the two packages merges first; WP-8 tightens
  it to no milliseconds when it removes `formatEventTime`.
  Nothing is lost meanwhile: the guard checks C7 on every
  route that has left the allow-list.
- The time formats of the protocols in `web/src/core/encoding/time.ts` and `web/src/core/crypto/fields.ts` are not
  times for people and stay.

## 11. Overview

- Package: WP-1
  - Routes: `/o/:org`, `/o/:org/tasks`, `/o/:org/w/:wg`
  - Waits for: #796 (#704 is merged)
  - Parallel with: WP-2 … WP-7
- Package: WP-2
  - Routes: `/o/:org/t/:task` (12 tabs), `/o/:org/s/:session` (3 tabs), `/o/:org/starts`
  - Waits for: #796
  - Parallel with: WP-1, WP-3 … WP-7
- Package: WP-3
  - Routes: `/o/:org/members`, `/o/:org/workgroups`, `/o/:org/devices`, `/o/:org/github`, `/o/:org/skills`, `/o/:org/billing`, `/o/:org/w/:wg/settings`
  - Waits for: #796
  - Parallel with: the other page packages
- Package: WP-4
  - Routes: `/o/:org/monitoring`, `/o/:org/monitoring/unassigned`, `/o/:org/audit`
  - Waits for: #796
  - Parallel with: the other page packages
- Package: WP-5
  - Routes: `/settings`, `/settings/preferences`, `/settings/connections`, `/subscriptions/access`, `/platform/invites`
  - Waits for: #796
  - Parallel with: the other page packages
- Package: WP-6
  - Routes: `/notifications`, `/orchestrator`, `/community`, `/o/:org/pulls`, `/o/:org/w/:wg/pulls`, `/o/:org/whiteboard`, `/o/:org/w/:wg/whiteboard`, `/support`, `/support/:org/:wg`, `/support/:org/:wg/:task`
  - Waits for: #796
  - Parallel with: the other page packages
- Package: WP-7
  - Routes: `/`, `/app`, `/login`, `/invite`, `/recover`, `/connect`, `/security`, `*`
  - Waits for: #796, D-796-1
  - Parallel with: the other page packages
- Package: WP-8
  - Routes: every catalog
  - Waits for: #796, D-796-1, D-796-2
  - Parallel with: last, or area by area behind each page package
- Package: converted in #796
  - Routes: `/subscriptions`, `/subscriptions/usage`, `/subscriptions/manage`, `/platform/fleet` and their sub-pages
  - Waits for: –
  - Parallel with: –

Every route of `web/src/ui/screens/*/routes.tsx` is in exactly one row.
When the last entry leaves
`web/e2e/volume/calm-allow.ts`, the open deviation of [E-70](KONZEPT.md#e-70) in
[KONZEPT part D](KONZEPT.md#d-offen) is removed and the rule is set to "gebaut".
