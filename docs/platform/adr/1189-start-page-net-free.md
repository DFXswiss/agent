# ADR-1189: The start page shows net free of DFX Workspace and its course

Status: Accepted (2026-12-14; order of the owner).
Behind the feature switch `start_net_free` (ADR-906 §11; its switches are in `src/agent_hub/features.json`).
While the switch is on it amends [ADR-796](796-calm-pages.md) (the start page of WP-1), [ADR-076](076-situation-view-and-attention-categories.md) (the situation view as the start page) and [ADR-095](095-main-agents-with-names.md) §5 ("By person" on the start page).
It also amends [ADR-097](097-process-analysis.md) §6 ("Optimize processes" on the start page) and [ADR-642](642-every-view-in-one-place.md) §6 (a second place of the figure and the chart).
Amended 2026-12-15 by [ADR-1291](1291-device-capacity-on-the-start-page.md) (§1 and §7): while the feature `start_device_capacity` is on, the page also shows the device capacity between the chart and the overview of the tasks, and the parts stand under headings.
Amended 2026-12-26 (section 11; §1, §2, §3, §7 and §10): the start page also shows the chart "Token use per hour", directly below the chart "Net free over time" in the full width.
Amended 2026-12-26 by [ADR-796](796-calm-pages.md) §13 (§2, §3, §5 and §11): the single subscriptions stand on `/subscriptions/all`, so "My subscriptions" (`/subscriptions`) reads no list and shares only the charts with the start page.
Amended 2026-12-28 by [ADR-3861](3861-start-page-overview-only.md) (§1 and §11): the start page is an overview only, its first tile counts the deploys that wait for the reader, and one period under the head holds for every chart in place of a range switch of the charts.
The numbers of the situations (the summary, §5, §7 and §9) no longer stand on the start page either: their one place is the sub-page `/o/:org/situation`, which its link "Situations" opens ([06-web.md](../spec/06-web.md) §4.0).
Amended 2026-12-31 by [ADR-4707](4707-period-of-the-start-page-in-the-header.md) (§1 and §11): that one period stands in the header after the organization switcher, no longer under the head.

- [KONZEPT](../KONZEPT.md): [E-30](../KONZEPT.md#e-30), [E-58](../KONZEPT.md#e-58), [E-61](../KONZEPT.md#e-61), [E-70](../KONZEPT.md#e-70)
- Deviates from DESIGN.md: no
- Summary: While the switch `start_net_free` is on, the start page `/o/:org` shows the figure "Net free (DFX Workspace)" beside the controls of the chart "Net free over time" and that chart, from the hub's same figures and with the same chart components as "My subscriptions".
  It also shows the overview of the tasks as the hub's numbers per situation, without a single task.
  Everything else the situation view offered on the start page stays reachable from its natural place: the lists by situation through the numbers of the start page, the badge of the decisions and the list by person on "Tasks", "New task" on the workgroup page, the subscription requests on "My subscriptions", the milestones on their navigation entry.
  While the switch is off the start page is the situation view as before.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner ordered on 2026-12-14, looking at the page "My subscriptions" (`/subscriptions`): „Netto frei (DFX Workspace) 8,1 % diese zahl gehört auf die startseite.“
And: „Netto frei im Verlauf als diagramm ebenfalls“ and „das was heute auf der startseite ist kann weg“.

Until this change the start page `/o/:org` was the situation view of [06-web.md](../spec/06-web.md) §4.0: the summary of the open tasks by situation, "New task" with the composer, the first ten tasks of the chosen situation or the first ten people, the subscriptions that wait for a login under "Needs a decision" and the milestone line.
The figure "Net free (DFX Workspace)" and the course "Net free over time" stood only on "My subscriptions" ([ADR-091](091-subscriptions-at-a-glance.md) §3c, [ADR-796](796-calm-pages.md) section 8).

What exists and is built on:

- Existing: the hub's figures of the subscriptions and their course
  - Where: `GET /v1/me/subscriptions`, `GET /v1/me/subscriptions/summary` (ADR-091 §3e)
  - What the start page takes from it: the headline of the category "DFX Workspace" and the course of net free, unchanged
- Existing: the page "My subscriptions"
  - Where: `web/src/ui/screens/subscriptions/SubscriptionsScreen.tsx`
  - What the start page takes from it: its reads, its figure and its chart, moved into the shared module `web/src/ui/subscriptions/NetFree.tsx`
- Existing: the feature switches of the hub
  - Where: `agent_hub.features`, `src/agent_hub/features.json`, published in `features` of `GET /v1/config`
  - What the start page takes from it: the switch `start_net_free`
- Added: the start page of net free, the places of the situation view's parts on "Tasks" and on the workgroup page, the badge on "Tasks"
  - Where: `web/src/ui/screens/home/NetFreeScreen.tsx`, `home/routes.tsx`, `home/Badge.tsx`, `home/hooks.ts`, `tasks/TasksLandingScreen.tsx`, `tasks/TaskListScreen.tsx`, `tasks/nav.ts`
  - Why nothing existing does the job: no page outside "My subscriptions" showed the figure, and no page but the start page held the situation view's parts
- Added: the overview of the tasks on the start page of net free (section 9)
  - Where: `web/src/ui/screens/home/NetFreeTasks.tsx`
  - Why nothing existing does the job: the overview of the situation view makes each number the switch of a list on its own page, and the start page of net free shows no list

## Decision

### 1. The page

While the switch is on, the route `/o/:org` (right `org:member`) shows the page `home.netfree`, in this order:

1. the heading "Home" for screen readers only (`sr-only`), the one heading of level 1 of the page; nothing of it is seen;
2. the figure "Net free (DFX Workspace)" as the one figure of a summary (`home.netfree.overview`, the figure `home.netfree.overview.figure.free`): the hub's headline of the category "DFX Workspace" in the percentage of the locale ("8,1 %" in German), "–" while the hub names none;
3. the chart "Net free over time" (`home.netfree.chart`) with its controls (the range, the switch "Preview", the legend and the sentences behind the (i); ADR-091 §3c and §3d, ADR-796 section 8 point 6) in its compact form (section 10);
4. the overview of the tasks (`home.netfree.tasks`, section 9).

Nothing else stands on the page.
No link to "My subscriptions" stands on it.
The chart is the general variant: the switch "Fable" (ADR-091 §3a) stays on "My subscriptions" only; the chart "Token use per hour" stood only there as well until section 11.
The page is a calm page (rule E-70): the figure of net free and the summary of the tasks, no list, the chart open (the exception of ADR-796 section 8 point 1 to C6 holds for this chart here as well).

While the switch is off, `/o/:org` is the situation view of 06-web.md §4.0 as before, and nothing of this ADR applies.

### 2. One source of the figure

The figure and the course are the hub's (rule E-58, CONTRIBUTING.md "The frontend shows what the database holds"): for them the page reads `GET /v1/me/subscriptions` and `GET /v1/me/subscriptions/summary`, the latter with the window of the chosen range, and computes nothing.
The list `/subscriptions/all` makes the same two reads through the same `useSubscriptionsRead` of `web/src/ui/subscriptions/NetFree.tsx` (the reads, the load state, the sign-in of a locked session), without a course.
The overview `/subscriptions` reads the summary with the course and no list (`useOverviewRead`; ADR-796 §13 point 5, with its exception for the role `operator`).
The numbers of the situations come from the counters of the situation view (section 9).
The start page and the overview share the chart components of that module: `NetFreeChart` (the two charts below their controls, section 11) and `TokenUseSection` (the token use per hour alone).
So the two places show the same number from the same answer of the hub, and a change of the figure or the chart changes both.

### 3. Rights and states

The page discloses nothing new: it shows to a user what "My subscriptions" shows to the same user, with the same rights: the figure and the course over the user's own subscriptions and the shared ones the hub counts for them, and the user's token use per hour (section 11).
It shows nothing about the organization of the route; the figure is the user's, the same in every organization.
The numbers of the situations are those the situation view shows to the same user, counted by the hub over every organization of the user (section 9).
Only for the address `?new=1` it uses the organization's state the app already holds (its verified log, no further request) to choose the workgroup of "New task" (section 5).
The states are those of "My subscriptions":

- until the list and its figures are there: "Loading the subscriptions…";
- a failed read: its reason and "Reload";
- a user without any subscription (a member without subscriptions): the empty text of "My subscriptions" (`home.netfree.empty`), no figure and no course; of the charts only the token use per hour, with a range switch of its own (section 11);
- a locked session: the sign-in, back to the page afterwards.

The overview of the tasks stands in each of these states except the sign-in; it says "–" for each number while the hub's counters are not there (section 9).

### 4. The switch

The switch is `start_net_free` in `src/agent_hub/features.json` (one line per environment, ADR-906 §11), published in `features` of `GET /v1/config` (contracts/changes/START-NET-FREE.md).
No route, request field or answer field of the hub is behind it: the page reads the routes of the subscriptions (section 2), which answer whatever the switch.
The page also reads the counters of the situation view (`GET /v1/me/attention/summary`), which answer whatever the switch as well.
A hub that sends no `start_net_free` is read as off.
The web client loads only the code of the page the switch names.

### 5. Every part of the former start page and its place

Nothing is removed (ADR-796 section 1): while the switch is on, every part of the situation view is reached from its natural place.

- Part: the summary of the open tasks by situation (the six figures, "More situations", "n open", "Finished today")
  - Place: the start page itself, as the overview of the tasks (section 9), its one place (rule E-61): each number a link to the sub-page of its situation instead of a switch of a list below it; "Result ready" stands first behind "More situations" (C14, section 9)
  - Numbers: each number names the hub's number of its tile, counted over every organization of the user as the tiles were; the control "Situation" of "Tasks" shows the whole list of each of four of them
- Part: what each situation means (`attention.overview.hint.<situation>`), below the heading of the shown list and beside each situation behind "More situations"
  - Place: the start page, beside each situation behind "More situations" (`MoreTiles` of `web/src/ui/screens/home/Overview.tsx`), and the sub-page `/o/:org/situation?show=<situation>` below its heading (`home.situation.hint`)
  - Source: the same texts through the same component as on the situation view (`TileHint` and `tileHint` of `web/src/ui/screens/home/Overview.tsx`)
  - Amended 2026-12-26: the meanings are not visible; they stand behind the i symbol beside "More situations" of the sub-page (`overview.more.info`) and beside its heading (`home.situation.info`), and `TileHint` and `home.situation.hint` are gone.
- Part: the link to the task dashboard in the head of the summary (`home.dashboard`, to `/o/:org/tasks`)
  - Place: the navigation entry "Tasks" (`shell.nav.work`, in the phone's bottom bar `shell.bottom.tasks`), which opens the same page
- Part: the link to the open tasks by responsible person in the head of the summary (`home.dashboard.people`, to `/o/:org/tasks/all?group=person`, while work management is on)
  - Place: the full list `/o/:org/tasks/all`, reached from "Tasks" through the figure of all tasks (`tasks.summary.link.total`), with the grouping by responsible person of its control "Group by" (`tasks.group.by`, offered while work management is on)
  - Old address: `/o/:org/tasks?group=person` opens the full list with that grouping
- Part: the name of the organization in the composer's context line (`home.org`)
  - Place: the organization switcher of the header (`org-switcher.current`): the name from `sm`, on narrower screens its accessible name
- Part: the first ten tasks of the chosen situation with "Show all {n}"
  - Place: the sub-page `/o/:org/situation?show=<situation>`, unchanged, with every task of the situation
- Part: "In other organizations"
  - Place: the sub-page `/o/:org/situation?show=<situation>`, above its list: the other organizations with tasks of that situation and the hub's number of each, each a link to the same sub-page there
  - Amended 2026-12-27: above the list stands one link with their number, "In other organizations ({n})"; the organizations stand on its page `/o/:org/situation/organizations?show=<situation>` (06-web.md §12.3c C3: beside a whole list no second one).
- Part: the split line below the heading of the shown list ("{here} here, {other} in other organizations – {total} together, as in the tile"), where other organizations have tasks of the situation
  - Place: the sub-page `/o/:org/situation?show=<situation>`, below what the situation means (`home.situation.scope`), with the same hub counters and the same cases through the same helper (`tileScope` of `web/src/ui/screens/home/Overview.tsx`)
  - Wording: without the tile, which the sub-page has not: "{here} here, {other} in other organizations – {total} together" (`attention.overview.list.split`); one code path (`tileScope`)
- Part: the subscriptions that need their owner, counted in the number of "Needs a decision" and listed at the head of its list ("Show all {n} subscriptions that need you", `attention.subscriptions.all`, to `/subscriptions/all?waiting=1`)
  - Place: the sub-page `/o/:org/situation?show=decision`, below its numbers (`home.situation.subscriptions`, `data-total`), with the hub's `count` of `owner_requests` of `GET /v1/me/subscriptions/summary`, the user's own ones, while there is one
  - While that number is not known and the tile counts a subscription: "Go to the list of subscriptions" to `/subscriptions/all`, without a number
  - For an active admin beside it: the link to the organizations' ones, `/subscriptions/orgs` (`home.situation.subscriptions.orgs`), while the hub's `org_subscription_requests` names one, and without a word that one waits while that number is not known and the tile counts a subscription
  - The number "Needs a decision" of the start page is its tasks and all these subscriptions (the hub's `subscription_requests`)
  - Amended 2026-12-27: they no longer stand at the head of the list, which holds tasks only; the link leads to all of them.
- Part: the hub's number of the situation's tasks in this organization, named in "Show all {n}"
  - Place: the sub-page of the situation: in the split line where other organizations have tasks of it, else as "{n} in this organization" (`mainagent.situation.here`, `home.situation.scope`, `data-count`); nothing while the hub's counters are unknown
- Part: "In other organizations" of the view "By person" (the hub's `open_total` of each other organization)
  - Place: the sub-page `/o/:org/people`, above its list (`overview.elsewhere`), each organization a link to its sub-page `/o/<other>/people`
  - Amended 2026-12-27: above the list stands one link with their number; the organizations stand on its page `/o/:org/situation/organizations?by=person`.
- Part: the view "By person" (`?by=person`)
  - Place: the link "By person" (`tasks.people`) on "Tasks" to the sub-page `/o/:org/people`, unchanged
- Part: "New task" (`home.new`, `?new=1`) with the composer, the workgroup selector and the suggestions
  - Place: "New task" (`tasks.new`) of each workgroup page `/o/:org/w/:wg`, its composer with the suggestions while the switch is on
  - Empty state of "Tasks": "Create a task in <workgroup>" (`tasks.overview.create`) leads to `/o/:org/w/<wg>?new=1` of the workgroup the former composer preselected (`newTaskTarget` of `web/src/core/tasks/send.ts`: the default workgroup if the user may write it, else the first one the user may write); for a user who may write none, neither the link nor its explaining sentence is rendered
  - Old address: `/o/:org?new=1` leads to "New task" of the workgroup the former composer preselected (the default workgroup, else the first one the user may write); a user who may write none stays on the start page
  - Empty state of the full list `/o/:org/tasks/all`: the same as on "Tasks", through the same component (`FirstTask` of `web/src/ui/screens/tasks/FirstTask.tsx`)
  - Name of the workgroup in "Create a task in <workgroup>": as the former composer named it (`workgroupLabel`): its name, else "Default workgroup" (`home.wg.default`) for the default workgroup and "Workgroup" (`home.wg.unnamed`) for any other; the German sentence says "Arbeitsgruppe" as the button does
- Part: "Optimize processes" of the organization (scope `org`)
  - Place: the closed control "Process analysis" (`tasks.org-analysis`) on "Tasks", for a user who may write a workgroup
- Part: the note for a user who may write no workgroup (`home.read-only`)
  - Place: "Tasks", in the place of "Process analysis" (`home.read-only`)
- Part: the link to "My subscriptions"
  - Place: the navigation entry "My subscriptions" of the category "AI subscriptions" (`shell.page.subscriptions`)
- Part: the subscriptions that wait for their owner's login or check under "Needs a decision" ("Log in now")
  - Place: "My subscriptions", whose red link "Action needed: {n}" below the heading leads to exactly them on the list (`/subscriptions/all?waiting=1`, ADR-796 section 13 point 2); the notification of each stays
- Part: the link to the tasks of the default workgroup under "Finished today"
  - Place: no link replaces it; the task list of every workgroup the user may read and that is not archived is a link in the sidebar's list of workgroups (`shell.sidebar.workgroup`, from `lg`), and on the page "Workgroups" (`/o/:org/workgroups`, on every width) the name of every workgroup the user has an access to is a link to its task list (`workgroups.item.name`)
- Part: the milestone line
  - Place: the navigation entry "Milestones"

The sub-pages `/o/:org/situation` and `/o/:org/people` stay, each with the way back to the page that links it: the sub-page of a situation to the start page `/o/:org` ("Home"), the one of every person to `/o/:org/tasks` ("All tasks").
An address of the situation view (`/o/:org?show=<situation>`, `/o/:org?by=person`) leads to the sub-page of that list, so links and bookmarks keep opening their target (C6).
An address with both (`/o/:org?show=<situation>&by=person`, which the switch "By situation | By person" of the situation view kept) opens the people view `/o/:org/people`, as "By person" won on the situation view.

### 6. The badge

The badge of the tasks that wait for a decision of the user (`needs_decision_mine` of the hub's counters) stands, while the switch is on, on the navigation entry "Tasks" instead of "Home": in the sidebar, on the icon rail and in the phone's bottom bar.
It is never on both.
Reason: the start page lists no task, and the landing page of "Tasks" lists these tasks under the situation "Waiting for me" (`?situation=mine`, the same counter).

*Addendum 2026-12-18 (DFX Work design, owner instruction of 2026-12-17):* Home shows its card "Waiting for you" in both states of `start_net_free`, so the badge of the entry "Home" shows the count of that card (the hub's number of the person's tasks in the states "Waiting" and "Waiting for merge") in both states.
While the switch is on, the entry "Tasks" also shows the badge of the decisions waiting for the person (`needs_decision_mine`).
The decisions badge stays on one entry, "Tasks".

### 7. One place of each view

Rule E-61 allows one presentation of a view.
The owner's order of 2026-12-14 is the owner's written exception for exactly this second place, recorded at [KONZEPT E-61](../KONZEPT.md#e-61) ("Ausnahme (2026-12-14)") and mirrored at [E-30](../KONZEPT.md#e-30).
Its scope: while the switch is on, the figure "Net free (DFX Workspace)" and the chart "Net free over time" stand on the start page as well, from the same hub answer and the same components (section 2), with no second computation.
Everything else of the subscriptions stays at its one place, "My subscriptions".
The milestones "When free again" stay there as well.
`web/tests/ui/one-place.test.tsx` names the two modules that render `NetFreeChart` with this section and section 11 as the reason.
The numbers of the situations have their one place on the start page (section 9), the summary it had before this ADR, back by the owner's order of 2026-12-15; "Tasks" shows no second form of them and links no situation.
`web/tests/ui/one-place.test.tsx` names `NetFreeTasks` as a view of `NetFreeScreen.tsx` only and lists every module that links `/o/:org/situation`, so a second form on "Tasks" fails it.

### 8. The public landing text

The public landing page (06-web.md §2.4a) names the app, not the start page, as the place that shows what needs a decision, what is stuck, what is running and what is finished (`how.3.body` of `web/src/core/i18n/lazy/landing.en.json` and `landing.de.json`: "agent.dfx.swiss shows you …").
So the text is true in both states of the switch, and switching it changes no text.

### 9. The overview of the tasks

The owner ordered on 2026-12-15, looking at the start page with the switch on: „die übersicht über die tasks fehlt, die muss wieder hin, aber ohne einzelne tasks“.
So the start page shows the summary of the situation view again (`home.netfree.tasks`, `web/src/ui/screens/home/NetFreeTasks.tsx`), as numbers only:

- the heading "All tasks" (level 2) and the hub's number of every open task over every organization of the user ("n open – across all your organizations and workgroups", `home.netfree.tasks.total`);
- the first five of the six situations that need a person ("Waiting for an answer", "With a person", "Waiting for the merge", "Needs a decision", "Stuck") as the figures of the building block `Overview` of `web/src/ui/calm/` (`home.netfree.tasks.overview`, `START_TILES`);
- "Result ready" first, then the other situations ("Pull request open", "Paused", "No agent started", "Running") and "Finished today", behind the closed control "More situations" (`home.netfree.tasks.more`, `START_MORE`), each with what it means (`MoreTiles`, `TileHint`).
  Amended 2026-12-26: what they mean stands behind the one i symbol beside "More situations" of the sub-page (`overview.more.info`), not beside each situation.

So the page opens with six figures (C14): "Net free (DFX Workspace)" and the five situations.
C14 counts the figures of a summary, the entries of the building block `Overview` (`OVERVIEW_FIGURES`); the open total is the sentence in the line of the heading "All tasks", as on the situation view, which opens with its six figures beside the same sentence, and no figure.
Every situation keeps its number on the page; with the switch off the situation view keeps its six figures.

Every number is a link (`home.netfree.tasks.link`) to the sub-page of its situation, `/o/:org/situation?show=<situation>`, where its tasks are listed; its accessible name is the situation with its number ("Stuck: 5").
No task, no list of tasks, no "By person", no "New task" and no other organization stands on the start page.
The numbers are the hub's, from the route the situation view read for its tiles, `GET /v1/me/attention/summary` (HOME-TOTALS, `useAcross`), kept current as there; "Needs a decision" counts the hub's `subscription_requests` as its tile did (`tileCount`), and the browser counts nothing.
While the counters are not there, each number is "–" and the line says "Across all your organizations and workgroups".
The start page reads no further route for them: no route of one organization and no list of tasks.

### 10. The compact form of the chart

*Since section 11 the figure stands in the summary row of the card "Model availability" and no longer beside the controls (`lead` is gone); the rest of this section holds for both charts.*

The owner ordered on 2026-12-15 that the block of the figure, the range and the switch "Preview" „soll viel weniger Platz einnehmen“, that the link "Data table" and the section „Wann wieder frei - ohne weiteren Verbrauch“ leave the start page, and that its heading "Home" and its link "Go to your AI subscriptions" go.
The start page sets the compact form of `NetFreeChart` (`compact`, `lead`), which "My subscriptions" does not set, so that page stays as it is:

- the figure stands in one row with the range and the switch "Preview" (`lead`, `home.netfree.chart.head`), which wraps where the width ends, in the inline form of the summary (`Overview` with `inline`), and the rows of the section are closer (`gap-2`); the controls keep their touch target of 44 px (06-web.md §12.1), so the block is compact by its layout, not by smaller controls;
- the milestones "When free again – without further use" (`PreviewMilestones`) are not rendered; the sentence of the subscriptions that do not recover without an action (`PreviewHeld`) and the preview's sentence behind the (i) stay;
- the control "Data table" of the chart (`Chart` with `quietTable`) is out of sight (`sr-only`) until it has the keyboard focus, and stays in sight while the table is open: a screen reader and the Tab key reach it as before and open the same accessible data table (06-web.md §9.1), seen it takes no space.

### 11. Amendment 2026-12-26: the token use per hour below the course

The charts "Net free over time" and "Token use per hour" never stand side by side, and the start page shows both.
Since 2026-12-28 [ADR-3757](3757-every-chart-fills-the-full-width.md) makes this the rule of every chart of the web client: each fills the full width of its content area, and no two charts stand side by side.

- **One below the other, everywhere.**
  On "My subscriptions" and on the start page the charts "Net free over time" and "Token use per hour" stand one below the other at every width, each over the full width of its section (this restores [ADR-796](796-calm-pages.md) section 8 point 6 where the page had set them side by side from `lg`).
- **The card "Model availability" shows both charts**, in both forms of the start page (`NetFreeScreen`, `HomeScreen`), below its head and its summary row.
  They take the place of the small line of the last 24 hours of that card, which had no range and no axis a second chart could share.
  They are `NetFreeChart` in its compact form (section 10) from the reads of section 2 (`useSubscriptionsRead`) and the hours (`useTokenUse`): no second implementation and no second computation.
  `NetFreeChart` renders both charts itself, so no page can order them otherwise.
- **One range switch and one switch "Preview" for both**, first the last 24 hours.
  Amended 2026-12-28: on the start page the range is the one period of the page (ADR-3861), so the charts there have no range switch, also the token use per hour alone.
- **One time axis.**
  Both plots begin and end at the same x: the value axis of each is as wide as the wider one of the two (`web/src/ui/charts/gutter.ts`).
  Both charts share the axis with the switch "Preview" on and off, in the drawings below 861 px too: without the preview it ends where the last step of the course ends, one step after its last point.
- **The full width below 861 px too.**
  On a phone and a tablet the drawing of each of the two charts spans the content width of its card, 128 px high, with the names and values of its lines below it, and the bars stand on the axis of the course with its line "now" at the same x.
  Since [ADR-3670](3670-every-chart-spans-its-card.md) this is the one form of every chart of the app below 861 px, with its value range and its time range, and the switch `fullSpark` that set it for these charts alone is gone.
- **States as on "My subscriptions".**
  Without use in the range the chart says "No data"; a person without a subscription sees the token use per hour alone with a range switch of its own (`TokenUseSection`); a failed read of the hours is one line with "Reload" in place of that chart.
- **Nothing waits for it.**
  The hours are asked for beside the figures, the code of the charts beside both; a slow or failed read of the hours leaves every other part of the page standing.
- **Exceptions.**
  This section is the written exception from rule E-61 for the second chart ([KONZEPT E-61](../KONZEPT.md#e-61), "Exception of 2026-12-26") and from C6 (both charts open).
  It is also the exception from C2, as [ADR-796](796-calm-pages.md) section 8 point 6 is for `/subscriptions`: two charts one below the other in the full width do not fit into the limit of 1 385 px at 1470 × 923.
  `C2_ACCEPTED` of `web/e2e/volume/calm.ts` therefore names `route:/o/:org` next to `route:/o/:org (start_net_free)`; every other criterion applies.
  Measured on 2026-12-26 at 1470 × 923 with both task cards filled (12 open tasks) and without the card of the devices: 1 774 px before and 2 493 px after the change, with `start_net_free` on and off alike.
- **A third chart, "GitHub quota"** (the owner's order of 2026-12-27).
  Below the two charts a platform admin also sees the share of the hourly GitHub quota left (`GitHubQuotaChart.tsx`), open, in the full width, on the same range switch and time axis and drawn across its card below 861 px like them; nobody else sees it or asks for it.
  The product of the free shares of all GitHub identities ([ADR-1914](1914-every-github-quota-wait-is-a-defect.md) section 2) stands above it as a large figure, and between the two one row per identity, at most ten, with the way to the full list.
  Everything this section says about both charts of the card holds for it, the exceptions from C2 and C6 included, and the figure and the rows are part of what the page may be higher for.
  It stands on the start page alone, so it needs no exception from E-61.

## Consequences

- The start page answers two questions: how much of DFX Workspace is free and how that went over time, and how many tasks are in which situation.
- A person who looks for the tasks opens "Tasks", where the badge now stands.
- A number of the overview of the tasks leads to the tasks of its situation.
- The situation view's code stays and serves the start page while the switch is off; its sub-pages serve both states.
- The volume suite also measures `/o/:org` with the switch on (`web/e2e/volume/home.spec.ts`).
- The browser specs of `web/e2e` and the system end-to-end suite `e2e/platform` run with the switch off unless a spec sets it (`startNetFree` of `web/e2e/fixtures/test.ts`), in every browser context they open (`web/e2e/fixtures/switch.ts`).

## Open decisions of the owner

- **D-1189-1 – The badge.**
  Applied: while the switch is on the badge of `needs_decision_mine` stands on "Tasks".
  Alternative: it returns to "Home", which then shows a number the page does not list.
- **D-1189-2 – Notifications without a place of their own.**
  A notification whose target names only the organization opens `/o/:org` (`notificationTarget`, default case), which is now the net free page.
  Alternative: such notifications open "Tasks".
- **D-1189-3 – The code of the situation view.**
  Whether the start page of the situation view (`HomeScreen`) is removed once the switch is on in every environment, keeping its sub-pages, or stays as the page of the switch off.
- **D-1189-4 – The current navigation entry of the sub-page of every person.**
  On the sub-page `/o/:org/people` the navigation entry "Home" is the current one in both states of the switch (its fixed list `also` in `web/src/ui/screens/home/nav.ts`), although its way back leads to "Tasks" while the switch is on.
  Making "Tasks" current there needs a change of the shell's fixed `also` lists, which `isCurrent` of `web/src/ui/nav.ts` reads without the hub's switches, and of the rule that each route belongs to exactly one navigation entry (ADR-642 §2, `web/tests/ui/one-place.test.tsx`).
