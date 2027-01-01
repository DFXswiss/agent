# ADR-3861: The start page of an organization is an overview only, with one period for the whole page

Status: Accepted (2026-12-28), a decision of that day.
It amends [ADR-1189](1189-start-page-net-free.md) sections 1 and 11 (the parts of the page and the range switch of its charts), [ADR-1291](1291-device-capacity-on-the-start-page.md) sections 1 and 3 (the range of the device charts there), and [ADR-796](796-calm-pages.md) section 9 (what the start page opens with).
It also amends [ADR-849](849-deploy-approval-by-link-confirmed-with-a-passkey.md) section 7 (where the start page shows the open deploy requests) and [ADR-2911](2911-sessions-ask-nothing-open-steps-for-a-person.md) decision 7 (the list of the open steps stands on its page, the start page counts them).
Amended 2026-12-31 by [ADR-4707](4707-period-of-the-start-page-in-the-header.md) (decisions 2, 4 and 5): the one period stands in the header after the organization switcher, and the page has no filter line under its head any more.

- [KONZEPT](../KONZEPT.md): [E-58](../KONZEPT.md#e-58), [E-61](../KONZEPT.md#e-61), [E-70](../KONZEPT.md#e-70)
- Deviates from DESIGN.md: no
- Summary: The start page `/o/:org` shows counts, tiles and charts and no single task, step or deploy request; every count is the link to the page whose rows are what it counts, for a count of one organization narrowed to it (`?org=`).
  One period filter sets every chart of the page, and the first tile counts the production deploys that wait for the reader's approval.
  There is no feature switch.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The start page listed single entries at five places: the first ten open deploy requests, the first eight open steps, the first ten tasks of a pressed state tile, of "Waiting for you" and of "My tasks".
- Each of these lists has a page of its own with every entry, a search and an order, so the start page repeated their beginning.
- Each chart of the page had a range of its own: one switch for the two charts of the subscriptions, one each for the capacity of the devices and for its use per hour.
  Two charts of the page could therefore show two different periods.
- The open deploy requests stood on the page only while there was one, and their place moved with the length of the lists around them.

## Decision

1. **An overview, no entries.**
   Both forms of the start page (`HomeScreen.tsx`, and `NetFreeScreen.tsx` while `start_net_free` is on) show no row of a single task, step, deploy request or pull request.
   A count is a tile (`SummaryTile.tsx`): a word, the hub's number (rule E-58) and as a whole the link to the page that lists what it counts.
   The rows of that list are the entries the tile counts: where the tile counts one organization, its link names that organization, and the list has the tile's filter.
   Only the rows match the tile.
   The target page's own counters keep the organization, but they can count more than the tile (point 3).
   A number of one organization belongs to the organization and filter it was read for: when the organization changes, the tiles that count one organization (the deploy requests, the five task states, "Waiting for you" and "My open tasks" or "My tasks") show a dash until the hub answered for the new one.
   "Tasks assigned to you" counts every organization, so it keeps its number then, unless the page first has to load the new organization.
   A number that is not known is a dash, never 0, and a failed read says so below its tiles: of the deploy requests, of the organization card, of the open steps and of the reader's own tasks.
2. **The order of the page.**
   Head, the tile of the deploy requests, the composer (with `start_net_free` off, while it is open), the organization card with the five task states, the reader's own numbers, "Model availability", the quiet links, and last the devices' part of ADR-1291.
   The first tile and the five states are the page's summary, six figures (C14).
3. **Where each tile leads.**
   - Deploy requests: `/o/:org/deploys`.
   - A task state: `/o/:org/tasks/all?org=<org>&work_state=<state>`, "Finished today" `/o/:org/tasks/all?org=<org>&done_today=1`; the list page applies the filter the hub counts with.
   - "Tasks assigned to you": `/o/:org/situation?show=steps`; the tile and the list both cover every organization of the reader.
   - "Waiting for you": `/o/:org/tasks?org=<org>&mine=1&overview=waiting`.
   - "My open tasks": `/o/:org/tasks?org=<org>&mine=1&open=1`; while work management is off the hub cannot filter the open ones, and the tile is "My tasks" with `/o/:org/tasks?org=<org>&mine=1`.
   The Tasks page lists and counts every organization of the user unless its address names one, so the links of the seven tiles that count tasks name it.
   What the counters of the Tasks page ("More filters") count beside those rows:
   - "Finished today": the counters take no `done_today` (`countsTarget` in `web/src/core/tasks/counts.ts`), so they count every task of the organization, and the list alone is narrowed.
   - A task state, "Waiting for you" and "My open tasks": the number of tasks is the tile's; for a state and for "Waiting for you" the counters by situation leave that filter out, as a group of counters does with its own kind.
   - The deploy requests and the open steps have no such counters.
   The list pages stay as they are.
4. **One period for the whole page.**
   The period filter stands in the header directly after the organization switcher (ADR-4707), with the ranges 1 h, 5 h, 24 h, 7 d, 30 d and 90 d.
   The choice is in the address as `?range=`; without it, and with a range the page does not know, it is 24 h.
   Every chart and every other figure of the page that depends on a period follows it, and none has a range switch of its own there; `capacity_range` and `hours_range` have no effect on the start page.
5. **The workgroup selector stays in the composer.**
   It is no filter of the page: it chooses where a new task goes and changes no figure, so it would mislead beside a filter that does.
   The composer can be closed, so the period filter cannot stand in its context line.
6. **The other pages keep their switches.**
   "My subscriptions" and the monitoring page use the same chart components, the platform overview charts of its own, each with a range switch of its own.
   "My subscriptions" holds the choice in the page alone; the monitoring page (`capacity_range`, `runners_range`, `hours_range`) and the platform overview (`fleet_range`) hold it in the address.
   A component shows its switch only when the page gives it a way to change the range (`onRange`), or when the page gives it no period (`period`).
7. **The first tile is always there.**
   The web client knows no fact that says whether the reader may approve deploys: the hub decides it per request and workgroup when it answers `GET /v1/orgs/{org}/deploy-attention`.
   A tile that waited for the answer would move the page, so it stands at its place from the start, also with 0; somebody who may approve none reads 0.
8. **Only numbers are read.**
   The page asks for the smallest page of the two lists it counts (`limit=1`) and takes the hub's `total`; the tasks come from the counters `GET /v1/orgs/{org}/tasks/counts`.
   No route is added or changed.
   The bars of the tokens per hour read one of two routes, never both: with `workspace_usage` on and an active organization `GET /v1/orgs/{org}/usage/hours`, otherwise `GET /v1/me/subscriptions/usage/hours`.
   An unchanged handler says nothing about its time, and the page asks its charts' routes for periods up to 90 days, so the routes listed below were measured at the hub on 2026-12-28 ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md)); their rows are in `docs/platform/measurements/response-times/`.
   The list has the reads found on that day by following the client's code from `HomeScreen` and `HomeNetFreeScreen`; it does not claim to be complete.
   It leaves out every write, what the frame around every page reads by itself (the navigation, the event stream), and the other addresses the client tries only with an older hub.
   For the two routes of the hours and for `GET /v1/me/subscriptions/summary` the row holds a single run (1.4, 1.5 and 0.8 ms), because the tool that gave the higher figures here, `measurements/usage-days/measure.py`, enters no rows.
   The slowest request of each chart route over the page's six periods:
   - `GET /v1/orgs/{org}/usage/hours` 17.4 ms and `GET /v1/me/subscriptions/usage/hours` 19.2 ms, with up to ten readers at once (`measurements/usage-days/measure.py`).
   - `GET /v1/me/subscriptions/summary` 19.0 ms, by the same tool.
   - `GET /v1/monitoring/runner-hours` 24.9 ms (`test_test_vm_timing.py`).
   - `GET /v1/platform/github-quota` 85.0 ms (`test_github_quota_read_timing.py`).
   - `GET /v1/monitoring/capacity` **225.2 ms, over the limit**: the first request for 90 days, whose statement waited 214 ms for data the database had not yet read from its disk; the 20 requests for 90 days that `test_capacity_timing.py` timed after it took at most 63.5 ms.
     The overrun lies in the hub's read, which the monitoring page uses as well, and this decision does not repair it.

   The other routes were measured once each with `scripts/measure_response_time.py`:
   - The counts: `GET /v1/orgs/{org}/tasks/counts` 27.5 ms, `GET /v1/orgs/{org}/deploy-attention` 6.0 ms, `GET /v1/me/attention/summary` 2.3 ms and `GET /v1/me/open-steps` 1.9 ms.
   - The names of the organization: `GET /v1/scopes/{scope_id}/events` 2.5 ms.
   - The reader's subscriptions: the list `GET /v1/me/subscriptions` 4.7 ms, and to open its records `GET /v1/subscriptions/{id}` 0.8 ms, `GET /v1/wraps` 1.7 ms, `GET /v1/orgs/{org}/log` 2.6 ms and `GET /v1/platform/log` 2.2 ms.
     Reading that log also starts the client's background jobs for its organization, which run at sign-in and every ten minutes as well (`web/src/core/jobs/`).
     They read only with the person's keys unlocked and the organization's log verified and not blocked; "the first organization" below is the first one by ID among the person's organizations with such a log:
     - `GET /v1/orgs/{org}/catch-up` 40.2 ms: on every run, and again in the same run when it offered missing keys and the verified log of the organization or of the platform changed meanwhile.
     - `GET /v1/me/agents` 2.6 ms: on every run.
     - `GET /v1/me` 2.0 ms: on every run for the first organization, and again in the same run after a version conflict.
     - `GET /v1/orgs/{org}` 5.5 ms: only when the verified platform log names a former support person and the organization has a workgroup released to support, not archived, whose key the reader may rotate.
     - `GET /v1/vault/items` 3.4 ms: in the run that reading the log starts, only right after the person's credential key was replaced; at sign-in and every ten minutes, on every run for the first organization.
   - The line of the milestones, only with `start_net_free` off: `GET /v1/orgs/{org}/milestones` 3.3 ms.
   - The composer, only with `start_net_free` off and while it is open: `GET /v1/orgs/{org}/models` 8.8 ms, `GET /v1/me/github-identities` 5.6 ms and for each identity in it `GET /v1/github-identities/{id}` 2.3 ms, `GET /v1/workgroups/{wg}` 4.4 ms (with `multi_agent` on, and when a task is sent), `GET /v1/modes` 4.1 ms and `GET /v1/orgs/{org}/task-handling` 1.9 ms (only with `task_handling` on).
     Once its text names GitHub or its GitHub suggestion is used it also reads `GET /v1/me/credentials` and `GET /v1/me/credentials/{kind}`, 1.1 ms each, and without a GitHub connection `GET /v1/me/devices` 1.6 ms; connecting there follows its request with `GET /v1/device-requests/{id}` 1.0 ms.
     When an admin sends a task to a workgroup without a device, it can also read `GET /v1/workgroups/{wg}/device-candidates` 14.8 ms.
     This decision leaves the composer and its reads as they were.

   The page no longer calls `GET /v1/orgs/{org}/tasks`, and no title of a task is fetched and opened for it.
9. **What stays although it has rows.**
   The section "GitHub quota" of "Model availability" (platform admins only) keeps its free share per identity: the rows are the legend of its chart and a figure each, no entry of work.

## Alternatives

- **Fewer rows instead of none.**
  Three rows of a list are still single entries, and the page would keep reading and opening titles.
- **The state tiles as switches of an inline list.**
  That list is the beginning of the list page; the link leads to the same rows with a search and an order.
- **A new route that answers all counts at once.**
  It would join counts of different rights and speeds in one answer, although each of the count calls was measured within the limit (point 8, at most 27.5 ms).
- **Hide the first tile while its number is 0.**
  Nobody could tell "nothing waits" from "not read yet", and the tiles below would move.

## Consequences

- A person sees at the first glance what waits and how much, and one click away the entries themselves.
- The page is lower, and its height no longer depends on how many entries wait.
- A chart that comes to the start page takes the period of the page and brings no range switch.
- An address with `capacity_range` or `hours_range` still sets the monitoring page; on the start page it changes nothing.
- The organization-wide task list `GET /v1/orgs/{org}/tasks` has no caller in the web client any more; the route stays for other clients.
