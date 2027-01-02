# Hub calls under rule E-87: inventory of the known violations

Status: read at `develop` a1345c1 on 2026-12-16; #1370 and #1372 were merged on 2026-12-16 after it, and their figures are named where they change an entry.
The state of a pull request named here (merged, closed without merge) is the state on the date given with it; a repair is named only by the number of a pull request that exists, and as merged only once it is merged.
Rule [E-87](KONZEPT.md#e-87): every API call of the hub answers within the maximum of its endpoint, 500 ms by default, and every statement behind it within the default or a higher maximum of its endpoint ([ADR-4525](adr/4525-every-endpoint-has-its-own-maximum-response-time.md)).
Until 2026-12-30 the bound was 100 ms for every call; the entries keep the figures and the words of that time, such as "Cells over 100 ms", and what is a violation today says the section [Violations](#violations).
This file is the inventory that ADR-1191 section 7 requires: every known violation with its route or statement, its figures and the pull request that repairs it, until it lists none.
It states no duty: what a pull request that touches a call must show is stated in ADR-1191 section 6 alone.
The places of ADR-1191 section 9 (bounds, waits, locks, timeouts, alarms and tests that do not fit the rule) are listed there and in part D, not here.

All figures here are local measurements of the pull requests named with them, on work VMs with copies of a seeded scene.
An entry whose figures come from elsewhere names their source: several rest on runs on GitHub's runners, and [V47](hub-call-inventory/V47.md) on the hub's production log lines the owner gave in a task's instructions.
The hub's own figures of production (`agent_hub.http.timing`, [08-monitoring.md section 3.1](spec/08-monitoring.md#31-durations-of-hub-requests-and-statements), [hub-operation.md section 7](runbooks/hub-operation.md#7-durations-of-requests-and-statements-the-maximum-of-each-endpoint)) are part of this inventory only where an entry names them.
The alarm rules `agent-hub-request-over-budget` and `agent-hub-statement-over-budget` and the dashboard `agent-platform-hub` show such a call in production; a call they show belongs here with its figures.

This file is the index: the entries and the routes are files of the directory [hub-call-inventory/](hub-call-inventory/README.md), one file per entry and one per route and method, so two pull requests that change different calls change different files.

## How it is kept

- Every entry is the file `<ID>.md` of the directory [hub-call-inventory/](hub-call-inventory/README.md), named by its ID: `V` a violation, `M` a held call, `P` a partly measured call, `F` a finding, `A` a statement and `C` a candidate, as the sections below describe them.
- A new entry's ID is its kind and the number of the pull request that adds it (`M-PR2142`, a further one `M-PR2142-b`), so two pull requests never take the same ID; the entries numbered before that rule keep their IDs, and the test refuses a new numbered one ([the directory's README](hub-call-inventory/README.md)).
- What a later pull request adds to an entry is a file of its own beside it (`V7.PR3427.md`), so two that add to one entry do not conflict ([the directory's README](hub-call-inventory/README.md), [ADR-3427](adr/3427-an-addition-to-an-inventory-entry-is-a-file-of-its-own.md)).
- This index holds no entry heading `### <ID>` and no table row: the test refuses both, since entries and routes are files.
- The directory `routes/` lists every route of the hub, one file per route and method, as `scripts/hub_routes.py` prints them from the routes the app is built from (`agent_hub.app.collect_routes`, every feature's routes included); each file is the table header and the route's one row with its state, as the section [Routes](#routes) describes.
- `tests/platform/test_hub_call_inventory.py` (a light consistency test) fails when a route exists that no route file lists, when a route file lists a route that does not exist or with another auth class or kind, when a state is not one of the forms below, when a state names an entry that has no file and when an entry of a call is named by no state.
- It also fails on a file out of its form: an entry file whose name is no ID or whose first line is not `# <ID>`, an entry without the lines its kind requires (`tests/platform/hub_call_inventory.py`, `REQUIRED`), and a route file that is not the header and one row or not named by its route; and on a link into the inventory that does not resolve.
- A state is `not measured`, `violation Vn`, `holds Mn` or `partly measured Pn`, the last three linking to the entry's file (`[V23](../V23.md)`).
- A pull request that repairs a violation, or measures a call, changes the call's route file and entry in the same pull request, with its figures and their source.
- The volume test (`tests/platform/hub/volume/test_hub_calls_at_volume.py`, marker `volume`) names each of its calls and each of its known violations (`KNOWN_OVER`) by an entry of this inventory; `tests/platform/test_volume_known_over.py` fails when one names an entry this inventory does not have.
  Its `KNOWN_OVER` is empty since 2026-12-30.
- The timing test of the access decision at 1,000 candidates (`tests/platform/hub/models/test_access_candidates_timing.py`, marker `timing`) has such a list per call and state (`KNOWN_OVER`), empty since 2026-12-30: the rows it had were over the former bound of 100 ms, the slowest with 162.9 ms.
  Its two calls stay violations by other figures of their entries, [V7](hub-call-inventory/V7.md) and [V33](hub-call-inventory/V33.md).
  `tests/platform/test_access_candidates_known_over.py` fails when a row names an entry this inventory does not have, evidence that entry does not hold word for word, or a slowest figure within the maximum of the call.
- Every reader of the inventory reads its files through `tests/platform/hub_call_inventory.py`, and no other code parses them.

## Coverage

- The counts of the routes by state and of the entries by kind are computed from the files, never written by hand: `python3 -m tests.platform.hub_call_inventory` prints them, and `tests/platform/test_hub_call_inventory.py` checks that the rows by state add up to all rows.
- The counts and the notes on how they came about that this section held by hand until #2135 are kept, frozen, in [coverage-history.md](hub-call-inventory/coverage-history.md).

## Violations

A violation is a call with at least one request over the maximum of its endpoint or one statement over its own maximum, measured on CI, on a work VM or in production, in any cell, or a call behind a test's bounded figure that went over it when no call can be excluded from it; it stays a violation until a run of CI measures it within the maximum (owner order of 2026-12-19).
On 2026-12-30 every entry was judged again by the maximum of its endpoint.
An entry whose recorded figures all lie within it, those before a repair included, left this list: its call stands in [M-PR4525](hub-call-inventory/M-PR4525.md) or [P-PR4525](hub-call-inventory/P-PR4525.md) under its former ID, and a link that shows such an ID leads there.
An entry with one figure over it stayed.
A new entry names its cells as "Cells over the maximum".
Cells (as the pull requests name them): warm, a request to a running hub; audit cold, PostgreSQL and the hub restarted and the page cache emptied, then every table and index of schema hub except hub.audit loaded; fully cold, the same without that load.
Figures are median, p95 and the slowest request, with the number of requests over the bound of the time they were measured; "Repair" is the pull request that repairs it, or none yet.

The volume test of #1382 (`tests/platform/hub/volume/test_hub_calls_at_volume.py`, 2026-12-16) measured ten calls on work VMs with 8 CPUs and 15.6 GiB, in two cells: warm, and on fresh connections of the hub's pool (the page cache warm in both).
An entry gives, per run, "warm / fresh": the requests over 100 ms of those sent, the slowest request and the slowest statement; its "Measured" line names no figure of its own, so it cannot disagree with them.
Runs 1 to 7 had 12,035,898 audit rows, 5,385,500 session transitions and 1,625 tasks, as far as a run printed its counts (runs 1, 2, 3, 5 and 6).
Runs 8 and 9 had 12,045,781 audit rows, 5,392,116 session transitions and 1,627 tasks (the copies and the two templates of V6 and V8); runs 10 and 11 had 12,045,776 audit rows (no second workgroup) and the same transitions and tasks.
The runs and what else their scenes had:

- Run 1, head 8286b60: failed; a machine slow overall (V1's 30 reads of context objects 84.3 ms in all, against 7.4 ms in run 2), no baseline yet; a database of 16,578 MiB.
- Run 2, head 8286b60: passed; 16,642 MiB.
- Run 3, head a9246d0: passed; baseline `SELECT 1` median 0.12 ms, an indexed read median 0.14 ms.
- Run 4, head bc562fb: no figures and no verdict on 100 ms (`POST /v1/tasks` answered `429 rate_limited`: the rate limiter refills with the test's clock, which stands still; lifted since 2633a82).
- Run 5, head 2633a82: failed; baseline `SELECT 1` median 0.11 ms, worst 0.29 ms; 16,679 MiB; the measured device offline from V2's pushes on (the test's clock passed the presence window).
- Runs 1 to 5: the writer had 2,617,875 unread notifications, copied from the template (1,611 × 1,625; counted at 50 tasks, not printed by the runs).
- Run 6, head 55c30f5: passed; baseline `SELECT 1` median 0.14 ms, worst 0.24 ms; 15,829 MiB; 0 notifications; every device online before every request.
- Run 7, head 55c30f5: passed; baseline `SELECT 1` median 0.14 ms, worst 0.46 ms; 0 notifications; its database size was not kept.
- Runs 1 to 7: one call's writes landed in objects later calls read, in the test's order (the table in the test's module docstring, since #1382's sixth round): V4 read the session V2 had just moved, V8 used the template task's queue after V6's follow-ups, V12's and V16's pages led with or were the tasks V7 had just created; those figures are no evidence for those calls, and each entry says so.
- Run 8, head 65aabb8: passed; baseline `SELECT 1` median 0.08 ms, worst 0.27 ms, an indexed read median 0.08 ms; 15,847 MiB; 0 notifications; every call on objects of its own, the reading calls' objects asserted as built before each request.
- Run 9, head 65aabb8: failed (V12 over); baseline `SELECT 1` median 0.17 ms, worst 0.43 ms, an indexed read median 0.18 ms, worst 0.61 ms; 15,788 MiB; the same scene as run 8.
- Runs 8 and 9: V7 created its tasks in a second workgroup whose only device had no sessions, a small database for its scheduler and rights reads, so they are no evidence for V7.
- Run 10, head 539a5dc: passed; baseline `SELECT 1` median 0.17 ms, worst 0.36 ms, an indexed read median 0.18 ms, worst 0.54 ms; 15,749 MiB; 0 notifications; 12,045,776 audit rows, 5,392,116 session transitions, 1,627 tasks; V7 in the scene's workgroup and measured last, the order asserted; V12 listed, so measured with 370 warm requests.
- Run 11, head 539a5dc: passed; baseline `SELECT 1` median 0.17 ms, worst 0.42 ms, an indexed read median 0.16 ms, worst 0.44 ms; 15,853 MiB; the same scene as run 10.

The bound of these runs was 100 ms.
Whether a request over it is the code or the machine is not known for any run; a run on a dedicated runner decides.

The violations are the files `V<n>.md` of [hub-call-inventory/](hub-call-inventory/README.md).

## Held

A call held is a call measured per request with no request over the maximum of its endpoint and no statement over its own in any measurement recorded for it, on CI or a work VM, of its current code or an earlier one, on this scene or another (owner order of 2026-12-19); a recorded request or statement over it makes it a violation until a run of CI measures the call within the maximum.
A call without such a request or statement holds only where it was measured at a volume like production's; a figure of the same call on another scene is named in its entry.
The volume test's scene leaves some tables empty; an entry that rests on it names the tables its call reads on no rows and the kind of read, and holds only where those reads are probes by a key, not ranges or whole-table reads.

The held calls are the files `M<n>.md` of [hub-call-inventory/](hub-call-inventory/README.md).

## Partly measured

A call measured per request only on an older version of its code, only on a small scene, or only as a percentile, with no request or statement over the maximum recorded: not held at a volume like production's; a recorded request or statement over it makes it a violation instead (owner order of 2026-12-19).

The partly measured calls are the files `P<n>.md` of [hub-call-inventory/](hub-call-inventory/README.md).

## Findings

These are listed as the owner asked; they are no calls of their own.

The findings are the files `F<n>.md` of [hub-call-inventory/](hub-call-inventory/README.md).

## Statements

Reads of hub.audit that no index of hub.audit fits (the indexes per organization, actor, task, session, workgroup, agent and principal by `seq`, the ones by `at`, and the partial `audit_task_action`, `audit_session_action` and `audit_link_outcome`); each scans every audit row of its task or organization in the worst case.
They are suspected, not measured: verified in the code of `develop` a1345c1, none with a figure - except [A1](hub-call-inventory/A1.md) and [A4](hub-call-inventory/A4.md), which #1851 measured and repaired with the partial index `audit_task_rare` (their entries name the figures); A10 reads hub.notification.
[A3](hub-call-inventory/A3.md) is repaired by #2329 with an index by target, today `audit_org_target_ranges`; its entry names the test that holds it to the bound.
The reads of `capacity/stuck.py` and `scheduler/load.py` named in earlier reviews use `audit_session_action` and `audit_task_action` since migration `20261214164819_routing_indexes` and are no longer listed.

The statements are the files `A<n>.md` of [hub-call-inventory/](hub-call-inventory/README.md).

## Candidates

Calls that look like one of the kinds ADR-1191 section 5 names (a channel that stays open, a held request, a large transfer, a call to another system) and that were listed here for a decision on an exemption.
No decision is open any more: no call is exempt, and each of these has the maximum of its endpoint like every other ([ADR-4525](adr/4525-every-endpoint-has-its-own-maximum-response-time.md)).

The candidates are the files `C<n>.md` of [hub-call-inventory/](hub-call-inventory/README.md).

## Routes

Every route of the hub, one row per route and method (`HEAD` of a `GET` left out), as `python scripts/hub_routes.py` prints them, with the state described in [How it is kept](#how-it-is-kept).
Auth is the route's auth class, kind the kind the hub's request timing gives its requests.
`POST /v1/device/central-checks/route` is changed by #1384 (open on 2026-12-16): its answer names `channel`, the executor's newest archive channel address, read by the statement `channel.NEWEST` on the index (`executor_id`, `id` DESC) of `hub.central_channel`.
Its figures with that change are [V19](hub-call-inventory/P-PR4525.md) (until #1507 the held entry M30).
`PUT /v1/subscriptions/{id}/addresses` is new and `GET /v1/me/subscriptions`, `GET /v1/orgs/{org}/subscriptions?records=sealed`, `GET /v1/sessions/{id}` and `PUT /v1/device/subscriptions/{id}` (a login with `request_id`) are changed by #2312 (ADR-1892 section 6c).
Each answer reads the addresses of all its rows together: the shared rows of `GET /v1/me/subscriptions` and the served entries of `GET /v1/sessions/{id}` with `annotate`, the caller's own records in `GET /v1/me/subscriptions` with `own_addresses`, and `addresses` of `GET /v1/orgs/{org}/subscriptions?records=sealed` with `org_addresses`.
How many statements each of them takes at most, when it takes fewer and which index a statement uses stands in one place: "Reads" in the docstring of `agent_hub.subscriptions.addresses`.
The write is one insert, a login one insert of cleared rows.
`PUT /v1/device/credentials/{owner}/{kind}` (a login with `request_id` of a subscription kind) is changed by #2312 the same way: a login one insert of cleared rows.
`tests/platform/hub/subscriptions/test_subscription_address.py` asserts the default maximum (500 ms) per single request at the hub for both lists and the write, and per single call for the statements the session's answer (1000 served entries, `SERVED_MAX`, of 200 records) and the login add; the time at the client is reported only.
#2312 ran no measurement of its own: `test.run` refuses this public repository, and the person running the task does not allow test runs in a work VM.
So the figures come from the timing job of `platform-runner`, which a person starts, and the new route stays `not measured` until then.
#2355 changes `PUT /v1/subscriptions/{id}/addresses`, `GET /v1/me/subscriptions`, `GET /v1/orgs/{org}/subscriptions?records=sealed` and `PUT /v1/me/credentials/{kind}` (ADR-1892 section 6c, findings 1 and 3 of the second review of #2312).
The write adds the share locks of the named organizations' rows and of the record's row on their primary keys before its one insert, and the record's version is read with the row; the lists read the version with the record rows they already read.
The owner's upload of the primary record with another account adds the clear of a login: one insert of cleared rows.
The owner's upload of every new version of the second program's record (`openai_subscription`) adds the same insert.
After Review 2 of #2355 the write also compares the record's signature, read with its version in the same locked row read, and `DELETE /v1/subscriptions/{id}` and `DELETE /v1/me/credentials/{kind}` end the record's addresses in their transaction: one insert of cleared rows for the ID the deletion returns, after the deletion holds its row.
After the second Review 2 of #2355, `PUT /v1/subscriptions/{id}` and `PUT /v1/me/credentials/{kind}` that create a record of a subscription kind add the same insert in the transaction of the creation, so a record created under a retired ID never inherits its addresses; a write to an existing record adds nothing.
Two of these calls were violations of this inventory at the bound of 100 ms, [V10](hub-call-inventory/M-PR4525.md) (`GET /v1/me/subscriptions`) and [V48](hub-call-inventory/M-PR4525.md) (`PUT /v1/me/credentials/{kind}`); #2355 adds work to both and repairs neither.
#2372 (findings 2 and 4-12 of the same review) changes `PUT /v1/subscriptions/{id}/addresses`, `GET /v1/me/subscriptions`, `GET /v1/orgs/{org}/subscriptions?records=sealed`, `GET /v1/sessions/{id}`, `PUT /v1/device/subscriptions/{id}` and `PUT /v1/device/credentials/{owner}/{kind}`.
With #2372 the current addresses come from `hub.subscription_address_head` on its primary key (`record_id`, `org_id`), one row per pair kept by an insert trigger, never from the history.
The write reads that head of the named organizations under its locks and leaves the unchanged items out of its one insert.
An item is unchanged only with the same sealed text; the comparison runs on the rows the write already read, no further statement.
The clear of a deletion, a creation under a retired ID or a login also takes the heads ended as `absent`: the same one insert from the head on its primary key.
A login clears only when it stored a new version: one insert from the head on its primary key.
These calls are `not measured` with #2355: the timing job is not started (the owner's decision of 2026-12-23), and #2355 ran no measurement or test of its own.
These calls are `not measured` with #2372 as well: the timing job is not started, and #2372 ran no measurement of its own.

The rows are the files of [hub-call-inventory/routes/](hub-call-inventory/README.md#routes), one per route and method, each the header `| Method | Path | Auth | Kind | State |`, the separator and the route's row.
