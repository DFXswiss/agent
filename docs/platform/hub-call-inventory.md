# Hub calls under rule E-87: inventory of the known violations

Status: read at `develop` a1345c1 on 2026-12-16; #1370 and #1372 were merged on 2026-12-16 after it, and their figures are named where they change an entry.
#1379 was merged on 2026-12-16 as well (`develop` 76766ba, merged into this branch): it adds the alarm rules and the dashboard for calls over 100 ms and the list of the open calls `agent_hub.http.open_calls.OPEN_CALLS`, and adds or removes no route.
The state of a pull request named here (merged, closed without merge) is the state on the date given with it; a repair is named only by the number of a pull request that exists, and as merged only once it is merged.
Rule [E-87](KONZEPT.md#e-87): every API call of the hub answers within 100 ms, every statement behind it too ([ADR-1191](adr/1191-every-hub-api-call-answers-within-100-ms.md)).
This file is the inventory that ADR-1191 section 7 requires: every known violation with its route or statement, its figures and the pull request that repairs it, until it lists none.
It states no duty: which calls are open and what a pull request that touches a call must show is stated in ADR-1191 section 6 alone, and the calls whose nature does not fit a 100 ms answer are named in ADR-1191 section 5 and stay open in [KONZEPT part D](KONZEPT.md#d-offen) until the owner decides.
The places of ADR-1191 section 9 (bounds, waits, locks, timeouts, alarms and tests that do not fit the rule) are listed there and in part D, not here.

All figures here are local measurements of the pull requests named with them, on work VMs with copies of a seeded scene.
An entry whose figures come from elsewhere names their source: several rest on runs on GitHub's runners, and [V47](#v47) on the hub's production log lines the owner gave in a task's instructions.
The hub's own figures of production (`agent_hub.http.timing`, [08-monitoring.md section 3.1](spec/08-monitoring.md#31-durations-of-hub-requests-and-statements), [hub-operation.md section 7](runbooks/hub-operation.md#7-durations-of-requests-and-statements-the-100-ms-rule)) are part of this inventory only where an entry names them.
Since #1379 (merged 2026-12-16) the alarm rules `agent-hub-request-over-budget`, `agent-hub-open-call-over-budget` and `agent-hub-statement-over-budget` and the dashboard `agent-platform-hub` show such a call in production; a call they show belongs here with its figures.

## How it is kept

- The section [Routes](#routes) lists every route of the hub, one row per route and method, as `scripts/hub_routes.py` prints them from the routes the app is built from (`agent_hub.app.collect_routes`, every feature's routes included).
- `tests/platform/test_hub_call_inventory.py` (a light consistency test) fails when a route exists that the section does not list, when the section lists a route that does not exist or with another auth class or kind, when a state is not one of the forms below and when a state names an entry this file does not have.
- A state is `not measured`, `open, section 5`, `violation Vn`, `holds Mn` or `partly measured Pn`, the last three linking to an entry below; an open call that was measured as well carries both, separated by `;`.
- `open, section 5` marks exactly the open calls of ADR-1191 section 5 at its snapshot fc514f6 that still exist: the test holds them as a frozen list derived from that commit (every route section 5 names, its five WebSockets and every route of the web build of fc514f6), so a route that entered `develop` later can never be marked open here (section 6: only the owner adds one).
  The test also checks that its list equals `agent_hub.http.open_calls.OPEN_CALLS` (#1379), so the two copies cannot drift.
- A pull request that repairs a violation, or measures a call, changes the call's state and entry here in the same pull request, with its figures and their source.
- The volume test (`tests/platform/hub/volume/test_hub_calls_at_volume.py`, marker `volume`) names each of its calls and each of its known violations (`KNOWN_OVER`) by an entry of this file; `tests/platform/test_volume_known_over.py` fails when one names an entry this file does not have.
- The timing test of the access decision at 1,000 candidates (`tests/platform/hub/models/test_access_candidates_timing.py`, marker `timing`) lists its known violations per call and state in `KNOWN_OVER` as well (V7 and V33); `tests/platform/test_access_candidates_known_over.py` fails when a row names an entry this file does not have or evidence that entry does not hold word for word.

## Coverage

- Routes: 581 rows (route and method, the five WebSockets included, recounted by #1863 from the route table of this file after its merge of `develop` c4647440, whose eleven new rows of [P9](#p9) and [M61](#m61) the counts did not hold yet, the three rows added by #1828 and the row of #1831), of them 122 open calls of ADR-1191 section 5 (124 at the snapshot, 2 of its routes gone since).
- Measured per request: 132 rows - 93 with a violation (four of them, `GET /v1/device/pull`, `POST /v1/device/outbox`, `POST /v1/device/pr-watch` and `PUT /v1/subscriptions/{id}`, also open calls) and 39 held (three of them, `PUT /v1/github-identities/{id}`, `POST /v1/me/credentials/rotate` and `GET /{rest:path}`, also open calls; section [Held](#held)).
- Since #1828: `GET /v1/orgs/{org}/pulls/open-list` holds as [M63](#m63), and the pages `GET /o/{org}/pulls/repos` and `GET /o/{org}/pulls/repos/{owner}/{name}` hold as [M62](#m62); the counts above include the three rows.
- Since #1914: the new route `GET /v1/platform/github-capacity` holds as [M70](#m70), the new route `GET /v1/platform/github-capacity/breakdown` is the violation [V63](#v63) (its earlier code went over 100 ms), and the changed `POST /v1/device/github-budgets`, until then not measured, is with its job `github_budgets.fold` the violation [V65](#v65); the counts above leave the three rows out.
- #1914 named its entry M65 until it took `develop` (#1948 had taken M65 first), then M66 until it took `develop` 0427410 (#1811 had taken M66 first), then M67 until it took `develop` 6019ed7 (#1840 had taken M67 first), then M68 until it took `develop` 68a2256 (#2021 had taken M68 first); then M69 until it took `develop` 791c104 (#1957 had taken M69 first); the ID is M70.
- #1914 named its violation of the report route and the fold V60 until it took `develop` 68a2256 (#1851 had taken V60 first), then V62 until it took `develop` 7a2c4ba (#2025 had taken V60 to V62 first); then V64 until it took `develop` 517ef08 (#2052 had given V64 to `GET /v1/monitoring/runner-hours`); the ID is V65, and its violation of the breakdown, V61 until then, is V63.
- Since #1831: `GET /v1/orgs/{org}/pulls/open-history` holds as [M64](#m64); #1828 counted its row when it took `develop` 874d6cd5, and the counts above include it.
- Since #1957: the new route `GET /v1/tasks/{task}/follow` holds as [M69](#m69) (one row more than the counts above, held); `PUT /v1/tasks/{task}/fields` is repaired for its sub-tasks with #1957's figures in [V39](#v39); its state stays `violation V39` only for the CI cells of a status change of a supervised task, which #1957 does not change, until a run of CI measures them within the bound.
- Since #2021: the new route `GET /v1/orgs/{org}/pulls/open-all` (behind its switch) holds as [M68](#m68); the counts above leave it out.
- Since #2109: the three new routes of the minimal VM launcher (behind the switch `vm_launcher`) hold as [M72](#m72), also with another transaction holding the global audit lock; the counts above leave them out.
- #1828 named its entry of `open-list` M61 until it took `develop` 2ae70ad8 (#1830 had taken M61 first); the ID is M63.
- Since #2058: the statements of the hub job `capacity.rebalance` (no route) are the finding [F3](#f3), the wait for the audit lock that production showed on 2026-12-22; the counts above leave it out.
- Since #1890: the new route `PUT /v1/github-identities/{id}/head-read-installation` (behind its switch) is the violation [V59](#v59), measured with a held audit lock; the counts above leave it out.
- Since #1762: `POST /v1/orgs/{org}/merge-managers` and `POST /v1/orgs/{org}/merge-managers/{manager}/end` are the violation [V53](#v53), until then held in [M52](#m52); the counts above hold it.
- Since #1891: `GET /v1/monitoring/overview` is the violation [V57](#v57), until then held in M17; the counts above hold it.
- Since #1900: `GET /v1/monitoring/series` is the violation [V58](#v58), until then held in M16; the counts above hold it.
- Since #2025: `GET /v1/monitoring/runner-hours` is the violation [V64](#v64) (V60 until #2052), until then held in M18; `POST /v1/device-requests`, until then not measured, is the violation [V61](#v61);
  `PUT /v1/tasks/{task}/modes/{mode}`, until then partly measured in [P8](#p8), is the violation [V62](#v62); all three measured on CI in release suites run 51039713383, and the counts above leave them out.
- Since #1851: `GET /v1/tasks/{task}` is the violation [V60](#v60), until then held in M26 (its figures now in V60), because its newest model switch (statement 283a68a9c3df) went over 100 ms on a work VM and in production; #1851 repairs it; the counts above hold it.
- Partly measured: 25 rows (the nine rows of [P8](#p8), two of them, `POST /v1/me/host/poll` and `POST /v1/orgs/{org}/log`, also open calls; the rest of [P2](#p2), [P5](#p5) and [P9](#p9) without a request over 100 ms).
- Not measured: 321 rows (recounted by #2052 from the route table at its head, five of them its pages of [C4](#c4)) besides the 113 open calls without a figure here, among them the 21 pages of [C4](#c4).
- #1863 named its entries V50 to V52 until it took `develop` 9a84415c (#1844 and #1807 had taken those IDs first), then V53 to V55 until it took `develop` c4647440 (#1762 had taken V53).
- Since #1863: six device reads that were not measured are the violation [V54](#v54), and the held entries M21 and M33 are the violations [V55](#v55) and [V56](#v56), all measured under one mixed device load on a work VM.
- These counts are the rows of the section [Routes](#routes) by their state, one block counted by #1745 after the merges of #1496, #1608, #1632, #1697, #1738 and #1741 on 2026-12-19 had left stale blocks of counts beside the one of #1734 and given the IDs V22 to V24 and M53 to more than one entry each.
- Since #1734 every route with a request over 100 ms measured on CI or a work VM is a violation, also where a later repair was measured within the bound on a work VM only, and every route of a test whose bounded call went over 100 ms on CI where the log does not name the call: [V24](#v24) to [V43](#v43) (39 rows that were held or partly measured until then).
- Since #1673: `GET /v1/me` and `POST /v1/tasks/{task}/model-consent` hold as [M58](#m58), measured in the tests of [V25](#v25) (two rows more held and two fewer not measured than the counts above say); #1673 repairs V25 on a work VM, and V25 stays a violation until a run of CI measures it within the bound.
- Since #1733: `GET /v1/platform/ui-health` holds, since #1734 as [M53](#m53) (#1733 had put it into M50 with `POST /v1/telemetry/ui`, the violation [V35](#v35) since #1734, whose reports at once had requests over 100 ms on GitHub's runners on develop e326b1f2).
- Since #1663: `PUT /v1/me/settings`, `PUT /v1/tasks/{task}/model` and `PUT /v1/subscriptions/{id}` (also an open call) held as M51 from #1663 until #1734, since then the violation [V25](#v25) (#1663 named it M49, which #1660 had taken first; #1678 renumbered it).
- Since #1734: `PUT /v1/me/settings` and `PUT /v1/subscriptions/{id}` are the violation [V25](#v25) and `POST /v1/device/notices/{id}` and `GET /v1/device/notices` (until then partly measured as P4) the violation [V24](#v24), because GitHub's runners measured requests over 100 ms on develop 82805c81.
- Since #1734 `PUT /v1/tasks/{task}/model` is part of [V25](#v25) too (101.4 ms on a work VM before #1663).
- A call with a request or statement over 100 ms measured on CI or a work VM is a violation with its figures, never held, until a run of CI measures it within the bound, also when a repair is merged.
- Earlier counts: #1495 recounted them after its merge of `develop` 6eb2d9b (#1507, #1524, #1527, #1535, #1393, #1516 and #1536 had counted them before, #1393 with 534 rows); #1568 recounted them with its nine rows; #1595 removed a stale block of counts and recounted them on `develop` ad2afe5.
- How these counts came about: since #1382 P3 became M8 (since #1734 the violation [V27](#v27)) and M6 became the violation V12 on run 9 of its volume test, since #1437 the violation V15 of #1415 became M32 (since #1734 the violation [V34](#v34) again).
- Further: since #1433 three merge-order routes held (since #1738 and #1741 two of them the violation [V22](#v22)), since #1447 M7 became the violation [V16](#v16), since #1499 six routes are the violation [V17](#v17), since #1508 two routes held (since #1734 the violation [V43](#v43)).
- Since #1395: `GET /v1/me/github-identities` held as M25; since #1734 it is the violation [V29](#v29).
- Since #1433: the three merge-order routes `/v1/workgroups/{wg}/merge-orders` held as M34 to M36; since #1738 and #1741 two of them are the violation [V22](#v22), and `GET /v1/workgroups/{wg}/merge-orders` holds as [M34](#m34).
- Since #1660: the eight routes of merge grants, merge requests and the merge freeze hold as [M49](#m49).
- Since #1729: the cancel of a merge request and the revoke of a merge grant are the violation [V22](#v22) (requests over 100 ms on GitHub's runners on develop 82805c81), so six of the eight hold.
- Since #1738: `POST /v1/workgroups/{wg}/merge-orders` and its `.../{order}/end` are the violation [V22](#v22) as well, until then held in M35 and M36.
- The reasons: a new order took 123.6 and 110.0 ms on GitHub's runners on develop 23f7b0cd, the end of an order up to 270.4 ms on a work VM with a delayed disk; `GET /v1/workgroups/{wg}/merge-orders` holds as [M34](#m34).
- Since #1776: its two new routes `POST /v1/device/run-placements/report` and `POST /v1/device/run-placements/cancel` are the violation [V66](#v66) (V63 until it took `develop` 5dce3f9, #1914 had taken V63 first; a cancel of 111.2 ms on a work VM, and a call over 100 ms in an end-to-end test that bounds both, its call not kept).
  The counts above leave both out; the kind `run` of `POST /v1/device/work-start` is measured in V66 next to [V23](#v23).
- Since #1844: `POST /v1/github/webhooks`, until then not measured, is the violation [V50](#v50) (counted above): requests over 100 ms in bursts on a work VM.
- Since #1811: the new route `GET /v1/orgs/{org}/access` (ADR-1811) holds as [M66](#m66); the counts above leave it out.
- Since #1754: the new route `GET /v1/orgs/{org}/pr-intents` (ADR-1661, behind `hub_pr_orchestration`) holds as [M57](#m57); the counts above leave it out.
- Since #1751: the two routes of the merge constraints the hub keeps (`GET` and `PUT /v1/workgroups/{wg}/merge-constraints`; no device route, KONZEPT E-88), the statements of the executor's check and auto-merge's read of the workgroups it hands over hold as [M60](#m60).
- Since #1741: the repetition of `POST /v1/workgroups/{wg}/merge-orders/{order}/end` (the end of an ended order), which took up to 274.1 ms on a work VM with a delayed disk before, is answered from a read; the end of an open order keeps a durable commit whose flush is over the bound there, so the route stays in [V22](#v22).
- Since #1687: the three merge-manager routes `/v1/orgs/{org}/merge-managers` hold as [M52](#m52); `GET /v1/orgs/{org}/audit` with the filter `target` is measured there too and is since #1745 the violation [V49](#v49) (statements over 100 ms before #1709, which repairs it); the route without the filter is not measured.
- Since #1755: #1755 repairs the cold first call of [V49](#v49) (422 ms in Review 2 of #1709); the routes of the merge managers and their figures over 100 ms are the entry of #1762, [V53](#v53).
- Since #1830: the two routes of the release approvals of DFXswiss/agent (`GET` and `POST /v1/workgroups/{wg}/release-approvals`, ADR-1821) and the executor's release check hold as [M61](#m61); the facts of GitHub come from the job `release.facts`, never from a request.
- Since #1447: `GET /v1/workgroups/{wg}/tasks` is the violation [V16](#v16), until then the held entry M7, because its read of a task's children had requests over 100 ms.
- Since #1499: six routes of auto-fix and pr-watch are the violation [V17](#v17), measured on GitHub's runners (one of them, `POST /v1/device/pr-watch`, also an open call).
- Since #1505: six routes of the approval passkeys and the passkey registration are partly measured as [P5](#p5).
- Since #1680: `POST /v1/passkeys/register/begin` and `POST /v1/recovery/finish` are partly measured as [P5](#p5) as well.
- Since #1508: `GET /v1/me/devices` and `GET /v1/orgs/{org}/devices` held as M38 and M39 until #1734, since then the violation [V43](#v43), measured at the hub by the runner version timing test.
- Since #1507: M11 became the violation [V18](#v18) and M30 the violation [V19](#v19) (requests over 100 ms on GitHub's runners), four routes of [C2](#c2) the violation [V20](#v20), and `POST /v1/device/central-transfers/take` holds as [M37](#m37).
- Since #1527: the two pages of the deep link of a pull request and the catch-all `GET /{rest:path}` hold as [M40](#m40).
- #1393 (WM-07) adds 10 routes and measured them and the routes it changes on the served hub at a topic of 100,000 tasks, the reads also at 500,000: the held entries M27 and M28 (since #1734 [V31](#v31) and [V32](#v32)), the partly measured P6 and P7 (since #1734 [V39](#v39) and [V40](#v40)).
- #1393 found the violation [V21](#v21): the view of a Kanban board at 500,000 tasks in one topic, over the bound on develop alike (the read of #1423).
- Since #1516: the three new routes of the open pull request overview hold as M41 (since #1697 the violation [V47](#v47)), [M42](#m42) and M43 (since #1807 the violation [V51](#v51)), and its two new pages are not measured.
- Since #1732: `POST /v1/device/work-start` is the violation [V23](#v23) (requests over 100 ms on the release runners, runs 50292134000 and 50208265573), from #1536 until then the held entry M44.
- Since #1587: the page `/o/{org}/open-pulls/all`, the sub-page of the full table of the open pull request overview, is not measured (counted above); the answer of M41 (now [V47](#v47)) gained two figures from the same rows, with no further statement, and #1587 measured it again (p95 5.6 ms, slowest 9.2 ms).
- Since #1495: its new route `POST /v1/me/telegram/test` held as M45 from #1495 until #1734, since then the violation [V42](#v42) (counted above; #1507, #1527, #1516 and #1536 had taken the IDs M37, M40, M41 to M43 and M44 first), and [V24](#v24) carries its figures with the dead-man messages and the restart prompts.
- Since #1575: the new route `GET /v1/health/subscriptions` holds as [M46](#m46) (counted above; #1495 had taken M45 first).
- Since #1605: the page `/platform/fleet/work-starts`, the sub-page of the central work starts of the platform overview, holds as [M47](#m47) (counted above).
- Since #1604: the page `/o/{org}/t/{task}/children`, the full list of a task's children (WM-08), is served on a direct load and holds as [M48](#m48) (counted above; #1605 had taken M47 first).
- Since #1668: `POST /v1/telemetry/ui` held as M50, since #1734 the violation [V35](#v35) (counted above; #1660 had taken M49 first); #1668 recounted the rows of the route table after its merge of `develop` c67a7c3, which counts the eight routes of #1660 and the three of #1663 as well (559 rows, 93 measured, 66 held, 328 not measured): a report no longer waits for an advisory lock of its day.
- Since #1568: the routes ADR-1528 opened to the hosted orchestrator and the four writes of the laptop bridge are partly measured as [P8](#p8), at the volume scene before and after.
- Since #1496: `PUT /v1/device/credentials/{owner}/{kind}` holds as [M54](#m54) and the open call `POST /v1/me/credentials/rotate` also holds as [M55](#m55); `PUT /v1/me/credentials/{kind}`, which #1496 held as M53, is since #1745 the violation [V48](#v48) (a request over 100 ms on a cold cache on a work VM).
- Since #1608: `GET /v1/orgs/{org}/tasks/counts` and `GET /v1/me/tasks/counts` hold as [M56](#m56) (#1608 named it M53, which #1734 had taken first), and [V16](#v16) carries the figures of the list's new filters `work_state` and `done_today`.
- Since #1632: `POST /v1/device/central-builds/reports`, until then the held entry M12, is the violation [V44](#v44) (a request over 100 ms on a disk whose flush takes 10 ms while other writers of the builds ran).
- Since #1632: `POST /v1/platform/build-rules`, until then the held entry M24, is the violation [V45](#v45), and `POST /v1/platform/central-secrets`, until then M22, the violation [V46](#v46) (each one request over 100 ms on that disk without overlapping load, its commit's flush).
- Since #1807: `PUT /v1/github-identities/{id}/installation` is the violation [V52](#v52), until then held in [M59](#m59), because two of its calls in production on 2026-12-19 went over 100 ms in the audit lock statement `42389f250fe9`.
- Since #1807: `PUT /v1/orgs/{org}/pull-overview` is the violation [V51](#v51) (#1807 named it V50, which #1844 took on develop first), until then the held entry M43, because it went over 100 ms on a work VM beside the read log's sweep (the sweep held the audit lock for its repeat rows) and, after #1807's repair, under a saturated disk; #1807 repairs the first.
- Since #1889: [V51](#v51) also holds the production figure of a wait for the audit lock or the lock of the reader's list, and #1889 repairs both waits; the call stays a violation until CI measures it.
- Since #1697: `GET /v1/orgs/{org}/pulls/open-counts` is the violation [V47](#v47), until then the held entry M41, because it went over 100 ms in production behind device work and the audit lock; #1697 and #1653 repair it.
- #1632 had named its three entries V22 to V24 and #1697 its entry V24, IDs #1729, #1732 and #1734 had taken first; #1745 gave them V44 to V47.
- Statements: 10 known reads without a fitting index ([Statements](#statements)): 9 of hub.audit, 7 of them suspected, not measured, and [A1](#a1) and [A4](#a4) measured and repaired by #1851; 1 of hub.notification ([A10](#a10)), measured on a small scene.
- The newest entries: #1417 and #1419 [M10](#m10), M11 (now [V18](#v18)) and M12 (now [V44](#v44)), #1415 M16 (now [V58](#v58)) to M21 (now [V55](#v55)), #1437 [V34](#v34) (the violation V15 of #1415; its repair is not measured on CI).
- Further new entries: #1397 M22 (now [V46](#v46)), [M23](#m23) and M24 (now [V45](#v45); their IDs since #1438), #1384 M30 (now V19) and [V33](#v33) (renumbered by #1446 and before by #1440), #1394 M26 (now [V60](#v60)), #1478 the light check of [V33](#v33).
- Of #1415's entries M19 and M20 are since #1734 the violations [V28](#v28) and [V43](#v43).
- Renamed since: #1536 M44 (now [V23](#v23), by #1732); #1516 M41 (now [V47](#v47), by #1697 and #1745); #1496 M53 of the credential upload (now [V48](#v48)) and #1608 M53 of the task counters (now [M56](#m56)), both by #1745.

## Violations

A violation is a call with at least one request or statement over 100 ms measured on CI or a work VM, in any cell, or a call behind a test's bounded figure that went over 100 ms when no call can be excluded from it; it stays a violation until a run of CI measures it within the bound (owner order of 2026-12-19).
Cells (as the pull requests name them): warm, a request to a running hub; audit cold, PostgreSQL and the hub restarted and the page cache emptied, then every table and index of schema hub except hub.audit loaded; fully cold, the same without that load.
Figures are median, p95 and the slowest request, with the number of requests over 100 ms; "Repair" is the pull request that repairs it, or none yet.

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

Whether a request over 100 ms is the code or the machine is not known for any run; a run on a dedicated runner decides.

### V1

- Call: `GET /v1/device/state` of a device with a large batch (30 tasks, 420 main sessions, 48,750 prompts).
- Cells over 100 ms: audit cold 123 ms, p95 138 ms, slowest 144 ms, 19 of 20; fully cold 218 ms, p95 267 ms, slowest 289 ms, 20 of 20.
- Warm at the volume below it held: 54 ms, p95 68 ms, slowest 75 ms, 0 of 50.
- Volume: 4,072,203 audit rows, 2,060,960 transitions, 1,007,500 prompt events, 8,680 sessions in 620 tasks.
- Measured: 2026-12-16, by #1341 at its final code (head 517dbfd); KONZEPT part D, row "Die Routen des Routings der Prompts nach Pull Request #1190".
- Warm at 12.0 million audit rows, 5.4 million transitions and 1,625 tasks, single requests over 100 ms: 105 to 155 ms, 0 of 370 in one run and 6 of 370 in the next (slowest 154.7 ms); the request runs about 106 statements, their sum and single stalls of one of them (a read of context objects 88.7 ms) make the violation.
- Measured: 2026-12-16 by #1382 (head ae7052b), with the volume test `tests/platform/hub/volume/test_hub_calls_at_volume.py`, two runs on one work VM.
- Volume test run 1 on 8286b60: 32 of 370, 252.2 ms, 67.1 ms / 5 of 5, 154.0 ms, 14.1 ms.
- Volume test run 2 on 8286b60: 5 of 370, 148.7 ms, 42.4 ms / 0 of 5, 94.3 ms, 9.6 ms.
- Volume test run 3 on a9246d0: 2 of 370, 110.2 ms, 52.8 ms / 1 of 5, 105.6 ms, 10.9 ms.
- Volume test run 5 on 2633a82: 9 of 370, 159.4 ms, 60.6 ms / 1 of 5, 115.2 ms, 10.6 ms.
- Volume test run 6 on 55c30f5: 4 of 370, 165.3 ms, 126.2 ms (a `COMMIT`) / 0 of 5, 79.0 ms, 9.2 ms.
- Volume test run 7 on 55c30f5: 3 of 370, 115.8 ms, 37.1 ms / 0 of 5, 75.2 ms, 8.4 ms.
- Volume test run 8 on 65aabb8: 1 of 370, 105.7 ms, 46.2 ms / 2 of 5, 109.8 ms, 12.0 ms.
- Volume test run 9 on 65aabb8: 4 of 370, 126.6 ms, 40.0 ms / 1 of 5, 148.5 ms, 9.5 ms.
- Volume test run 10 on 539a5dc: 3 of 370, 132.4 ms, 44.6 ms / 0 of 5, 91.6 ms, 8.9 ms.
- Volume test run 11 on 539a5dc: 2 of 370, 114.1 ms, 46.2 ms / 1 of 5, 104.9 ms, 8.6 ms.
- Read on no rows in the volume test's scene: 29 tables (production has rows, how many is not known here; the list in `tests/platform/hub/volume/scene.py`).
- Their reads are per-task, per-session and per-device index probes, per-workgroup ranges (`monitor_wake`, `monitor`) and whole-table reads (`central_certificate`, `subscription_use` with `subscription_account` and `credential`, `hosted_orchestrator`, `dfx_issuer`, `price_list`), whose cost on production's rows the test does not show.
- Measured: 2026-12-16 by #1382, the volume test runs above (heads and scenes in this section's introduction); V1 runs first, and the only call that writes its batch (V7 with sessions it places on the measured device) runs last, so every run measured its declared scene.
- At the volume of [V43](#v43), for a device below the minimum runner version, 20 warm requests per run, two runs: the slowest (the first) 53.4 and 51.9 ms at the hub, measured 2026-12-17 by #1508; the test client took 71.5 and 70.2 ms.
- Changed by #1824 (ADR-1824): the section of the sessions area adds the boolean `warm_pool`, the switch `warm_vm_pool` of the hub's configuration; it runs no statement.
- Its figures with #1824, base 6be6841 and head 47ab307 one after the other on one work VM with 4 cores, one run each:
  - `tests/platform/hub/operations/test_central_transfers_timing.py` at one million operations (the volume of this entry), 200 requests: base median 14.4 ms, p99 34.9 ms, slowest 40.1 ms; head median 15.4 ms, p99 37.0 ms, slowest 53.9 ms; 0 over 100 ms on both.
  - `tests/platform/hub/scheduler/test_runner_version_timing.py` at the volume of [V43](#v43), 20 requests: base slowest 51.3 ms (the first), head slowest 50.9 ms (the first); 0 over 100 ms on both.
  - Both runs of the first test reported a `COMMIT` over 100 ms of the scene's setup right after its seeding of the million operations, which this change does not touch: base `POST /v1/device/enroll` 121.6 ms, head `POST /v1/platform/log` 131.5 ms; an earlier base run failed before the requests on its plan check of `routed` (112.2 ms).
- Under the mixed device load of [V54](#v54) (the volume device of KOR-35 with its open sessions, eight device threads): median 753 / 753 / 893 ms, slowest 1,376.9 / 1,440.1 / 1,651.8 ms, 100 % over 100 ms in runs 12 / 13 / 14 of #1863 (2026-12-19); its statements up to 489.1 ms; the cold first calls after the restore of the data set took up to 9,124.3 ms.
- At the volume of #2139's figures in [V7](#v7) (2026-12-22, one-core work VM): one call of 20 at 129.6 ms while another writer held the audit lock (the route takes none) and a clone ran on the same core; three clean runs since stayed at or below 54.1 ms.
- Repair: #1877 (open on 2026-12-20) repairs the two causes of a device with hundreds of sessions (below); #1341 (merged 2026-12-16) repaired the warm cell (296 ms before); the entry stays a violation until a run of CI measures it within the bound.
- Changed by #1384 (open on 2026-12-16): the section `central` of `central.api` 3 adds the lists `checks` and `redeliveries` for a central executor and `transfers` for a device that announced `central.handover` (`agent_hub.central.device_state`), three statements on partial indexes of `hub.central_transfer` and one of `hub.central_channel`, each at most 500 rows.
- #1384 also bounds the field `routed` of every platform device (`device_state.ROUTED`, two new partial indexes of migration `20261216141431_operation_routed_window_indexes`): it read every routed operation of the device, 165 ms at one million.
- Its figures with #1384 (head after 9a05af7), from the timing test `tests/platform/hub/operations/test_central_transfers_timing.py` at one million operations of one device, spread over 8,680 sessions in 620 tasks (the volume of this entry): 200 requests of the executor and the device per run, three runs, median 26.0 to 35.8 ms, p99 48.9 to 65.2 ms, slowest 72.9 ms, 0 over 100 ms.
- The statements behind them (`EXPLAIN ANALYZE`): `checks` 4.1 ms, `redeliveries` 0.01 ms, `transfers` 1.4 ms in its window and 2.4 ms (generic plan 1.9 ms) with all two million values in it, `routed` 2.0 ms (generic plan 1.5 ms), `channel.NEWEST` 0.02 ms.
- Measured: 2026-12-16 by #1384 on a work VM with 4 cores and a stock PostgreSQL 16, through the hub's application in a test process (ADR-1191 section 2, per request); the figures of the build host follow when it runs the test.
- Earlier runs on that VM, with every operation in one task, had single requests of the test's routes (also of routes #1384 does not change) at 102 to 777 ms, each in its `COMMIT`; the three runs above passed: the build host's run decides.
- #1419 (ADR-538 section 4c) adds `central.builds` and `central_builds` without a read of its own: the device's kind and features come from the one read the section ran before, and the builds are read only for a device that announced their feature while a rule exists.
- Measured by #1419 warm, 50 requests per device at 1,000,000 audit rows, `develop` 5f615421 against the branch, alternately: median executor 42.2 and 34.8 ms against 41.6 and 39.9 ms, runner 34.9 and 28.8 against 34.7 and 33.4 ms, a device without either feature 35.7 and 30.2 against 35.8 and 32.7 ms, 0 of 50 over 100 ms; the same SQL statements per request (runner and plain device 89 each).
- #1461 names the fixed task's organization, workgroup and newest main session in every order of `central_builds` (`agent_hub.centralbuilds.store.owners`, statement `TASK_OWNERS`: the tasks by primary key, each newest main session through the index `session_task`).
  That is one statement more for a runner device that announced `ci.central_build`; an executor and a device without the feature run the same statements as before.
  With #1449 merged, counted by the timing test on the merged head and on `develop` 73e7110 on one VM: runner 90 -> 91 with the seams replaced and 93 -> 94 with the rules stored, executor 106 and 108, plain device 89, unchanged.
- Measured by #1461 before #1449 was merged, with `tests/platform/hub/centralbuilds/test_device_state_timing.py` (tables quieted with `tests/platform/hub/quiet.py` before the first timed request), work VM with 4 cores, PostgreSQL 16.
  `develop` f8f1757 (base) against head ab91d82 with the fixes of Review 2, alternately in three rounds, 50 warm requests per device at 1,000,000 audit rows, 20 rules with 6,000 build rows and a fixed task with 2,000 main sessions.
- Median runner device 7.6, 7.3 and 7.6 ms (base) against 7.9, 8.3 and 7.9 ms, slowest 8.9, 9.0 and 8.3 against 11.3, 9.9 and 10.4 ms; executor 10.4, 9.2 and 9.4 against 8.8, 9.1 and 11.8 ms; plain device 7.2, 7.0 and 7.2 against 7.6, 7.1 and 7.4 ms.
- One request over 100 ms in 900: 125.5 ms of the plain device on the head in round 1, whose path this change does not touch (89 statements on both sides); none of the runner device.
- #1449 wires the seams of #1419 to the stored records: an executor's and a runner device's state read the newest version of every rule (`build_rules.NEWEST`, `hub.build_rule`) once, the replaced versions of their builds in one read by primary key (`seams.VERSIONS`), and a runner device each executor's channel once (`channel.NEWEST`); a device without either feature reads none of them.
- Measured by #1449 warm with `tests/platform/hub/centralbuilds/test_device_state_timing.py` (`E87_SEAMS=stored`) on a work VM with 4 cores and PostgreSQL 16: 50 requests per device at 1,000,000 audit rows and 20 rules with 6,000 build rows, alternately in five rounds, each after `tests/platform/hub/quiet.py` vacuumed and analyzed the seeded tables.
- The seams replaced by the same items (as before #1449) against the rules stored in 10 versions each and 1,000 channel reports: median executor 9.1, 13.4, 16.8, 8.8 and 9.4 ms against 10.9, 16.8, 10.8, 12.4 and 9.6 ms, runner 7.3, 9.1, 11.9, 7.4 and 7.3 against 8.8, 12.8, 9.0, 9.4 and 7.7 ms, plain device 7.2, 8.1, 12.4, 8.2 and 7.1 against 7.9, 13.7, 8.6, 9.1 and 7.7 ms.
- Statements per request: executor 106 against 108, runner 90 against 93, plain device 89 both; slowest request 38.2 ms with the seams replaced and 35.5 ms with the rules stored, 0 of 1,500 over 100 ms.
- The figures #1449 first gave here (medians 13 to 30 ms, one request of 160.6 ms) were taken while autovacuum worked off the seed: the test's `ANALYZE` on the writer pool, which owns none of the tables, was skipped by PostgreSQL (also the two of #1419).
- Measured on the merge of #1461 with #1449 (both seam variants, the fixed task with its 2,000 main sessions seeded in both), alternately with `develop` 73e7110 in three rounds on one shared work VM with 4 cores and PostgreSQL 16, 50 warm requests per device after `quiet`, 1,800 requests in all.
- Median runner device with the seams replaced 20.7, 18.1 and 13.1 ms (`develop`) against 36.6, 18.4 and 12.5 ms, with the rules stored 20.7, 24.1 and 16.2 against 30.9, 20.0 and 15.6 ms; plain device, whose path neither change touches, 17.9, 13.5 and 16.2 against 33.1, 20.4 and 12.1 ms and 20.5, 17.9 and 20.4 against 26.9, 18.4 and 19.0 ms.
- The slower first round of the merge holds for the untouched plain device too, so it is the VM's load, not the change; slowest request 90.1 ms (executor, rules stored), 0 of 1,800 over 100 ms.
- With 20 rules and a running build of each (four times production's rules): executor 39.8 ms and runner 34.5 ms, one statement more each; `tests/platform/hub/centralbuilds/test_device_state_timing.py`.
- Warm at the volume of `tests/platform/hub/monitorops/test_notices_timing.py` (200,000 ended main sessions, 100 monitor tasks), 100 requests on a shared 4-core work VM, slowest, p99 and median: base 5f61542 180.5, 136.9 and 97.0 ms.
- The same with #1417 (head 30c5a39): 188.7, 137.2 and 107.1 ms, no measurable change by #1417; measured 2026-12-16 by its Review 1.
- At the volume of [V66](#v66) (the caller with 121 sessions of its own, 20 calls per run), measured 2026-12-19 by #1776: single calls over 100 ms in 6 of 65 runs, 152.9, 119.3, 116.0, 100.0, 104.3 and 138.5 ms, at #1776's code and at its earlier code bfc7414 alike; the slowest call of the 59 other runs was 48.1 to 98.9 ms; their runs and order are in V66, their cause is not known.
  Again in the same test of #1776 on a 1-core work VM: 143.3 ms on the first call of the run on 12172df (2026-12-22), and 104.7 ms in one of eight runs of the same day (V66).
  In the end-to-end scene of #1776 (`tests/platform/hub/stream/test_run_placed_end_to_end.py`, every device a process of its own, a 1-core work VM) at its merge abb0dbd with develop 0b5b14a: 128.5 ms in one combined run with the other hub suites and 103.4 ms in one of five runs of the module alone.
  These are the runs since f2d87cc, whose new attempt hints its target to read its state at once; the slowest of the other runs 61.7 to 69.9 ms. Their cause is not known.
- A device with hundreds of sessions, #1877: `tests/platform/hub/sessions/test_device_state_timing.py` (marker `timing`), the fixture of `tests/platform/hub/placement/test_density_timing.py` of #1872 copied unchanged.
  The estate of `test_runner_version_timing.py` (300 devices, 100,000 tasks, 500,000 ended and 20,000 resting main sessions), 40 running 4-core VMs with 15 occupying sessions each on the measured device, 600 VMs on the other devices and an hour of 15 s samples of every VM and occupying session with `hub.metric_latest` filled.
  Scene `original`: every resting session on the measured device (664 listed on `develop`, 665 on the head; the estate's random spread); scene `device_600`: the resting sessions on the other device (600 listed).
  On top of that fixture the test seeds a complete checkpoint of every one of the 100,000 tasks and spreads the listed main sessions over every branch of the checkpoint offer, so every statement of the offer runs for hundreds of sessions; it asserts each of them ran.
  The branches: a pin complete, gone or of a session that overflowed, a crossed family, two failed starts, a failed previous start, a failed earlier start, the newest as it is.
  Measured 2026-12-20 on a work VM with 4 cores and 8 GiB, stock PostgreSQL 16, at the hub (`HubTime`, ADR-1191 section 2), one cold and 20 warm requests per scene, each scene in a process of its own, `develop` 18ef23f (with the test copied in) against the head of #1877.
- With the checkpoints, before (`develop` 18ef23f), `original` (664 listed; offered 331, refused for failed starts 166, for an overflow 83, for a crossed family 83, none 1): cold 287.4 ms, slowest 287.4 ms, 21 of 21 over 100 ms.
  Every request 287.4, 244.6, 268.7, 267.3, 269.1, 244.2, 246.1, 242.6, 242.7, 243.1, 244.0, 245.2, 241.4, 246.0, 245.1, 241.9, 245.7, 246.3, 242.4, 242.3, 242.3 ms; 62,291 statements of the route in 21 requests.
- With the checkpoints, before, `device_600` (600 listed): cold 260.4 ms, slowest 260.4 ms, 21 of 21 over; every request 260.4, 228.0, 253.4, 252.6, 253.2, 237.8, 232.1, 230.6, 229.5, 241.0, 232.1, 230.2, 233.5, 229.5, 229.3, 228.2, 229.2, 228.4, 229.0, 231.6, 227.5 ms; 56,411 statements.
- With the checkpoints, before, the statements of the offer, per session and request (`original` / `device_600`): the newest checkpoint 96db9085a7dd 12,201 / 11,025 runs, the session's overflow 7f76ab48990e 15,666 / 14,154, its conversation 6126600478f6 13,923 / 12,579.
  Further: the failures 7e2206808570 10,437 / 9,429, the pinned one d494cb6cf387 5,208 / 4,704, the previous start 3d01c0d6b5cf 3,486 / 3,150; each at most 2.3 ms; the chain of the profiles 955d34d20b32 97.3 / 91.2 ms.
- With the checkpoints, after (head of #1877), `original` (665 listed; offered 332, refused 166, 83, 83, none 1): cold 64.9 ms, slowest 64.9 ms, 0 of 21 over; every request 64.9, 55.0, 57.6, 57.0, 58.1, 56.3, 54.9, 54.3, 54.7, 54.4, 57.3, 54.0, 53.9, 54.0, 54.2, 53.5, 56.6, 55.7, 54.0, 53.5, 53.8 ms; 1,475 statements, none over 100 ms.
- With the checkpoints, after, `device_600` (600 listed; offered 299, refused 150, 75, 75, none 1): cold 62.8 ms, slowest 62.8 ms, 0 of 21 over; every request 62.8, 53.9, 50.9, 50.2, 50.5, 49.8, 54.7, 49.8, 49.6, 49.4, 50.6, 58.8, 43.8, 40.9, 40.6, 41.1, 40.7, 40.7, 40.5, 43.2, 41.7 ms; 1,475 statements, none over.
- With the checkpoints, after, the five statements of `offered_many`, 21 runs each (`original` / `device_600`): the newest ada090fec2c1 1.8 / 1.5 ms, the checkpoints' sessions 7e60c710bdf2 1.1 / 1.0 ms, the failures bff788cef2b2 1.0 / 0.9 ms, the pinned 548ced216be4 0.8 / 0.7 ms, the previous starts 32c6ed25563a 0.7 / 0.7 ms.
  Besides: the profile read 83e2fe652656 1.7 / 1.4 ms; the slowest of the route a2fd7694f7c8 6.7 / 15.9 ms (untouched by #1877).
- Without the checkpoints (the fixture of #1872 alone, measured by the first version of the test on the same VM): before 176.5 ms (`original`) and 169.1 ms (`device_600`), 9 of 21 over each; after 56.4 and 52.3 ms, 0 over; the figures below.
- Without the checkpoints, before (`develop` 18ef23f), `original`: cold 176.5 ms, slowest 176.5 ms, 9 of 21 over 100 ms; every request 176.5, 169.4, 145.6, 145.1, 147.7, 146.1, 150.8, 144.0, 144.4, 73.1, 73.4, 82.5, 67.9, 65.7, 65.9, 64.8, 64.7, 64.7, 66.9, 64.8, 64.8 ms; 15,314 statements of the route in 21 requests.
- Without the checkpoints, before, `device_600`: cold 169.1 ms, slowest 169.1 ms, 9 of 21 over; every request 169.1, 163.0, 142.2, 140.0, 139.6, 141.2, 142.0, 141.4, 138.6, 67.7, 67.9, 76.7, 58.2, 62.4, 59.7, 59.7, 59.7, 59.9, 59.7, 59.9, 62.8 ms; 13,970 statements.
- Without the checkpoints, before, the slowest statements (`agent_hub.http.timing`): the recursive chain of the profiles (`agent_hub.profiles.store.effective_many`, 955d34d20b32) 91.3 and 90.3 ms.
  Then the newest checkpoint of a task (96db9085a7dd) 13,944 and 12,600 runs, one per main session and request, at most 0.3 and 2.2 ms each, and a2fd7694f7c8 (`SELECT e.owner_id FROM (SELECT DISTINCT a.user_id ...`) 15.5 ms.
- Cause 1, `EXPLAIN (ANALYZE, BUFFERS)` on that fixture: the chain's statement did under 1 ms of work (index scans of `session_pkey` and `task_pkey`), but the planner estimated its recursive union at 67,064 rows (cost about 568,000, above `jit_optimize_above_cost`), and JIT compilation took 69.5 ms of its 70.5 ms (inlining 3.2, optimization 38.5, emission 27.6 ms).
  The warm requests 10 to 21 were faster because psycopg's prepared statement switched to a generic plan with a small estimate and no JIT.
  Repair: the sessions and their tasks in one statement, then one statement per level of the deepest chain of parents, each estimated at its number of IDs; no JIT setting changed.
- Cause 2: `agent_hub.contexts.start_failures.offered` ran per main session (the newest checkpoint, and with a checkpoint also the pinned one, its session, the overflow, the failures and the previous start).
  Repair: `start_failures.offered_many` reads them for all main sessions in at most five statements, each answer exactly `offered`'s (`tests/platform/hub/sessions/test_offered_many.py` compares both over every branch in one batch).
- Without the checkpoints, after (head of #1877), `original`: cold 56.3 ms, slowest 56.4 ms, 0 of 21 over; every request 56.3, 51.0, 48.2, 47.5, 47.8, 46.8, 51.4, 47.2, 46.8, 49.2, 47.8, 56.4, 41.9, 39.2, 38.9, 39.1, 39.5, 38.9, 41.9, 39.6, 39.1 ms; 1,391 statements in 21 requests, none over 100 ms.
- Without the checkpoints, after, `device_600`: cold 52.3 ms, slowest 52.3 ms, 0 of 21 over; every request 52.3, 48.0, 44.0, 44.3, 44.6, 44.1, 47.1, 48.5, 43.3, 43.8, 44.2, 52.3, 35.6, 35.4, 37.2, 35.4, 35.2, 34.8, 35.3, 35.3, 38.0 ms; 1,391 statements, none over.
- Without the checkpoints, after, the slowest statements: a2fd7694f7c8 15.1 ms in both scenes (untouched by #1877), 1d270f91b997 (`SELECT s.task_id, s.id, s.created_at, ARRAY(...`) 5.2 and 4.7 ms, the route's session list 9a175a1fa4dd 3.3 and 2.7 ms; the new profile read 83e2fe652656 1.7 and 1.3 ms.
- On one core (the owner's size of an ordinary work VM), the final verification of #1877 acb9b6a merged with #1872 5032aba and #1878 on `develop` 18ef23f, 2026-12-20, scene `original` (665 listed): two requests over 100 ms.
  The timing test of #1872 had request 4 of 21 at 141.4 ms (cold 95.5 ms, the other 20 at most 98.9 ms), and this entry's timing test the cold request at 105.2 ms (the rest at most 88.3 ms; 1,496 statements in 21 requests).
  No statement was over 100 ms; the slowest were a2fd7694f7c8 (the subscription owners) 21.5 to 22.8 ms, 9a175a1fa4dd (the sessions) up to 14.3 ms, 1d270f91b997 (the routing) up to 11.1 ms and b9e45553efb8 (`resume_from`) up to 10.3 ms; the scene `device_600` held (worst 76.2 and 93.8 ms).
  The cost was the sum of the route on one core, so #1877 profiled it there and cut it.
- The profile, a work VM with 1 core and 2 GiB, PostgreSQL 16, scene `original` with the checkpoints, the head acb9b6a: 43 to 54 ms warm, 65 ms cold, of it 33.1 ms per request in statements and the rest in Python.
  The largest statements: the routing's main sessions with their steps (1d270f91b997) 6.2 ms warm and 27.6 ms cold, the election of the subscription owners (a2fd7694f7c8) 4.7 ms warm and 15.1 ms cold (3.4 ms of it planning a join of nine tables each time).
  In Python, the routing's `Main` and `route` for about 4,000 main sessions and the dumping of about fifteen lists of 664 IDs (0.33 ms each, about 11,000 quoting checks per request).
  Besides: a full collection of the garbage collector took 22 ms in about one request in five; it walks the whole heap of the test process, which the served hub freezes at its start (ADR-1300, `agent_hub.app.freeze_start_heap`); with that heap frozen, no full collection fell into the 21 requests (30.5 to 47.2 ms).
- The repair of #1877 on top of acb9b6a, every answer unchanged:
  - The routing of the device state (`prompts.routing_of`) reads the prompts first and the steps and first transition of a main session only for a task with a prompt since its start; `route` gives a task without a prompt nothing at once, and the routing statement names its IDs as text (`tests/platform/hub/sessions/test_routing_unprompted.py` compares it with the full routing).
  - `quota_poll_owners` (`usage.polling.poll_owners`) reads first the owners the device can poll for (its own workgroups' access and a subscription login) and runs the election only for them, none without one (`tests/platform/hub/usage/test_poll_candidates.py` compares it with the former statement).
  - The lists of IDs the device state passes are one array literal each (`agent_hub.db.arrays.uuid_array`, the hub's own IDs only).
- After, the committed timing test on that work VM with 1 core, each scene in a process of its own, cold and 20 warm requests:
  - Before (acb9b6a), `original`: cold 68.6 ms, slowest warm 60.8 ms, 0 over 100 ms; slowest statement a2fd7694f7c8 15.0 ms.
  - Before, `device_600`: cold 65.3 ms, slowest warm 59.6 ms, 0 over; slowest statement a2fd7694f7c8 17.5 ms.
  - After, `original`: cold 56.4 ms, slowest warm 43.5 ms, 0 over; slowest statement the routing 20563e9eb639 4.0 ms; every request 56.4, 37.8, 40.9, 43.5, 40.3, 39.5, 37.0, 37.3, 36.8, 36.5, 37.5, 39.4, 36.9, 36.6, 37.2, 36.4, 36.8, 40.1, 36.7, 36.9, 36.4 ms.
  - After, `device_600`: cold 45.5 ms, slowest warm 37.8 ms, 0 over; slowest statement 20563e9eb639 3.5 ms; every request 45.5, 37.8, 34.4, 33.8, 33.8, 33.3, 36.5, 32.8, 32.6, 36.0, 32.5, 32.2, 28.1, 30.0, 27.8, 27.3, 27.9, 27.9, 27.8, 27.6, 30.1 ms.
  - In the profiling runs of the after code the full collection of the test process still fell into about one request in five: the slowest such request 60.3 ms, 21.9 to 23.1 ms of it the collection.
- The route row stays `violation [V1](#v1)`: by this file's rule a run of CI decides.

### V2

- Call: `POST /v1/device/outbox` with one transition or answer (also an open call of ADR-1191 section 5 for its body of up to 4 MiB).
- Cells over 100 ms: `idle` fully cold 99 ms, p95 145 ms, slowest 157 ms, 9 of 20; the answer to a release fully cold 96 ms, p95 129 ms, slowest 140 ms, 7 of 20; `stopped` audit cold 1 of 20 (slowest 114 ms) and fully cold 191 ms, p95 241 ms, 5 of 5.
- `idle` of a session whose task carries `move_after_turn`: fully cold 386 ms, p95 552 ms, slowest 769 ms, 20 of 20.
- Volume: as V1; the `move_after_turn` cell at 4,010,980 audit rows and 7,824 sessions in 902 tasks.
- Measured: 2026-12-16 by #1341 (head 517dbfd); the `move_after_turn` cell 2026-12-15 by #1190 (head 422a84d, merged 2026-12-15); KONZEPT part D, same row as V1.
- Volume test run 1 on 8286b60 (one transition of a live session of the measured device): 1 of 20, 121.0 ms, 23.1 ms / 3 of 5, 126.8 ms, 27.3 ms.
- Volume test run 2 on 8286b60: 0 of 20, 74.6 ms, 46.2 ms / 0 of 5, 41.0 ms, 3.7 ms.
- Volume test run 3 on a9246d0: 0 of 20, 66.5 ms, 20.4 ms / 0 of 5, 45.7 ms, 3.5 ms.
- Volume test run 5 on 2633a82: 0 of 370, 93.1 ms, 57.2 ms / 0 of 5, 53.6 ms, 4.0 ms.
- Volume test run 6 on 55c30f5: 0 of 370, 64.8 ms, 10.1 ms / 0 of 5, 31.1 ms, 2.8 ms.
- Volume test run 7 on 55c30f5: 0 of 370, 75.7 ms, 52.0 ms / 0 of 5, 44.1 ms, 3.3 ms.
- Volume test run 8 on 65aabb8 (one transition of a session of its own on another device): 0 of 20, 85.1 ms, 48.7 ms / 0 of 5, 50.2 ms, 4.0 ms.
- Volume test run 9 on 65aabb8: 0 of 20, 55.1 ms, 7.2 ms / 0 of 5, 49.5 ms, 3.8 ms.
- Volume test run 10 on 539a5dc: 0 of 20, 60.9 ms, 8.0 ms / 0 of 5, 51.9 ms, 3.3 ms.
- Volume test run 11 on 539a5dc: 0 of 20, 59.3 ms, 8.6 ms / 0 of 5, 48.7 ms, 3.1 ms.
- Read on no rows in the volume test's scene: `operation`, `pr_link`, `task_key`, `task_mode`, `monitor`, `work_log`, `urgency_hold`, `org_device` and `vm` (production has rows, how many is not known here).
- Their reads are per-task and per-session index probes, `org_device` per organization and a range over the device's VMs, so what runs 8 to 11 show for this call rests on that limit and does not cover the VM range at production's rows.
- Measured: 2026-12-16 by #1382, the volume test runs above; runs 1 to 7 measured a session of the measured device, since #1382's sixth round the test measures a session of its own on another device.
- Not known: whether the requests over 100 ms of run 1, on a machine slow overall, are the code or the machine; a run on a dedicated runner decides.
- Since #1496 an `access_observation` `429` of an owner's own subscription also reads the time of the record's write, and a `quota` item of the own subscription that the usage endpoint refused decides again for a session waiting on it.
- Their figures in `tests/platform/hub/models/test_program_limits_timing.py` (its volume of 300,000 sessions, 2,000,000 decisions, 500,000 limits, 2,000,000 observations; 20 pushes each, the slowest), base 250e7d1 and #1496 at ed23203 on the same 4-core work VM: the `429` 29.4 and 30.7 ms (medians about 9.6 and 10.0 ms); the refused reading 24.2 and 26.7 ms (medians about 20 and 23 ms).
- On a second, slower work VM, base and a head of #1496 before 251fc4c (without the row locks): the `429` 35.3 and 42.9 ms (medians about 13.5 and 14.5 ms); the refused reading 31.0 and 36.5 ms (medians about 28 and 31 ms).
- #1496 at 7e3a246, with the share lock of the owner's principal in the grace read and the streak counted after a mark's end by a version: the `429` 36.0 ms, the refused reading 17.7 ms (2026-12-18, one 4-core work VM).
- Since #1496 the naming of a `quota` item with an `account_ref` (`accounts.NAME`) leaves an upload's naming of the same account as it is.
- That statement alone at the volume of `tests/platform/hub/credentials/test_own_login_store_timing.py` (a naming of every record, quieted), 20 runs each, slowest, base bdabf44 / #1496 at 9916bb9: the account the upload named 0.3 / 0.3 ms, another account 0.2 / 0.2 ms (2026-12-19, one 1-core work VM).
- Measured: 2026-12-17 by #1496; 0 of 160 pushes over 100 ms.
- Repair: none yet.
- #1403 measured a `quota` item with `family` (the second agent program's own login) warm at the volume named in [V11](#v11), the slowest of 20 single requests per run, three runs per source, work VM with 4 cores and 8 GiB on an Apple silicon host.
- On the base of #1403 (f0949e4): with windows 82.3, 61.0 and 64.7 ms, with `unavailable` 46.4, 45.0 and 37.9 ms.
- With #1403 (3668aa3, which also keeps a sample of the reading): with windows 107.9, 93.3 and 70.1 ms, with `unavailable` 47.9, 34.8 and 47.9 ms; at ab94353 one push with `unavailable` took 124.9 ms.
- A breakdown of 60 pushes per form on each source: with windows 1 of 60 over 100 ms on the base (105.3 ms) and 2 of 60 with #1403 (151.0 and 100.2 ms), medians 63.0 and 67.5 ms; with `unavailable` none of 60 on either side, medians 36.2 and 41.3 ms.
- In the slowest pushes the decision after the reading (`agent_hub.models.outbox._read`) took 31 to 39 ms and the election of the polling device (`polls_for`) 14 to 29 ms on both sources; the sample of #1403 (`history.record_family_reading`) took 1.7 to 4.5 ms; the rest of a slow push lies outside these parts and is not examined.
- The `quota` item with `family` (`tests/platform/hub/models/test_program_quota_timing.py`) went over 100 ms on staging run 50105205581; two of its reads scanned whole tables: the election of the polling device every stored credential, and `agent_hub.models.limits._UNSERVED` every session order.
- #1504 gives both an index (hub migration `20261217172331_quota_push_indexes`) and the election of one owner a statement of its own; 20 pushes each on one 4-core work VM with PostgreSQL 16, base 250e7d1: slowest 35.3 → 18.1 ms, median about 25 → 11 ms; a push that shows the subscription used up slowest 43.0 → 24.8 ms.
- Changed by #1384 (open on 2026-12-16): the new item `central_channel {url, at}` of a central executor, appended to `hub.central_channel` after the role check `agent_hub.central.store.is_executor`; no other item changes.
- Its figures with #1384, from the timing test named in V1 (200 pushes of the item `central_channel` per run, 10,000 addresses seeded, three runs): median 7.5 to 10.7 ms, p99 15.8 to 19.4 ms, slowest 40.8 ms, 0 over 100 ms; measured as in V1.
- Release suites run 51039713383 (staging 5067207e, job `platform timing 14/27`, 2026-12-22), recorded by #2025: in `tests/platform/hub/urgency/test_timing_held.py::test_change_decision_call` the push with a reading of the subscription 15 sessions run on, 30 calls, median 36.4 ms, slowest 114.8 ms.
- That test measures each call from the client (`measured` of `tests/platform/hub/urgency/test_timing.py`), with the test's own statements of `desk.online` before the push.
- In the same job `test_steady_decision_calls_with_every_session_held` failed on seven `COMMIT`s of the notification worker's decisions after the pushes (`agent_hub/models/pending.py:292`, owner `signal notifications`) of 100.1 to 180.7 ms; `tests/platform/hub/coordinator/test_coordinator_timing.py` in that job logged nine `COMMIT`s of 105.4 to 229.4 ms, two of them in a route ([V62](#v62)).
- Cause of the 114.8 ms: not determined; the route's own statements were not split by that run.
- A `metrics` item of 1,000 work VM samples of one session, measured 2026-12-21 by #1912 (`tests/platform/hub/outbox/test_metrics_push_timing.py`, 12,000 work VMs with 20 stored samples each, 1-core work VM, PostgreSQL 16; per case a first push and 10 pushes, VMs with a stored sample and new VMs, every request and statement at the hub).
  - Before, develop 6d9ffc6, four runs: first push 115.1-140.5 ms, median 119.4-131.4 ms, slowest 123.8-152.7 ms, 10 of 10 over in every case; the entity checks 2,000 statements (32-37 ms per push), the sample insert one statement per sample (52-69 ms), `metric_latest` one per entity (10-14 ms).
  - Entity checks set-based only (36817083), three runs: first push 82.1-102.9 ms, median 83.9-96.7 ms, slowest 92.7-119.1 ms, 0 or 1 of 10 over.
  - With the set-based writes as well (03749af), two runs: first push 38.8-52.9 ms, median 39.4-45.6 ms, slowest 42.3-50.8 ms, 0 of 10 over in every case; the checks 2 statements (slowest 4.4 ms), the sample insert one statement (slowest 14.2 ms), `metric_latest` one (slowest 8.8 ms).
  - With the claim of fresh work VMs as well (49ef647), two runs: first push 40.8-65.5 ms, median 41.4-46.0 ms, slowest 45.0-77.8 ms, 0 of 10 over.
  - Work VMs with only another device's day-old newest row (12,000 seeded; every sample a claim compared against that row): the compare of 49ef647, correlated to each conflicting row, made the upsert 38.3-39.5 ms and one request 106.6 ms (scratch, one run).
    Hashed once per statement (this head), six runs: first push 44.7-51.4 ms, median 47.0-50.7 ms, slowest 50.2-95.4 ms, 0 of 10 over, the upsert at most 23.4 ms; the other two cases in the same runs: median 40.7-48.2 ms, slowest 43.8-87.8 ms, 0 over.
  - Two devices in parallel, 20 rounds of 100 samples each (50 new, 50 known work VMs; scratch, 1 core): develop 6d9ffc6 median 32.6-33.2 ms, slowest 46.1-63.2 ms; 49ef647 median 15.5-18.5 ms, slowest 45.1-52.7 ms; 0 over in both, every statement below 40 ms.
  - Violation measured before 5ee7db2 (repaired below): two pushes with two metrics items each that both hold a collision of the same two new work VM IDs in opposite item order deadlock on their `metric_latest` rows (the upsert `handlers_metrics.LATEST`, which #1912 changes).
    PostgreSQL ends one after its `deadlock_timeout`, so one upsert takes about 1,000 ms and the request runs its push a second time (`agent_hub.outbox.routes`), far over 100 ms.
    Reproduced by #1912 on develop 6d9ffc6 and on 49ef647 (scratch, 1 core), and independently on develop 501f08c and #1912 (DFX #2465).
    With one colliding new work VM the second push waits for the rest of the first one's transaction; since the repair below no push waits for another at a work VM.
  - Violation measured on 1a75494 (repaired below) at production's row counts (scratch, 1 core, PostgreSQL 16; 2,760,000 rows of `metric_sample`, 312,000 of `metric_latest`, the three cases of the timing test above), two runs.
    The read `handlers_metrics.NEWEST_WORKVM` took up to 120.6 ms and the first two pushes of a case 182.9 and 110.2 ms (one run) and 99.4 and 100.0 ms (the other); the ten pushes after them of each case median 44.3-60.6 ms, slowest 46.0-100.0 ms.
  - Both repaired by #1912 with WORKVM-CAP (contracts/changes/WORKVM-CAP.md, owner decision of 2026-12-22).
    A push locks the work VMs it may claim (those without a recent newest row) without waiting before any other step and ends before an item that names one another push holds.
    So no push waits for another at a work VM, the opposite-order collision neither waits nor deadlocks, and no device can hold another device's pushes back (`test_metrics_claims.py`); it names at most 256 work VMs, so the owner read stays small.
    At production's row counts (2,580,000 rows of `metric_sample`, 303,000 of `metric_latest`; scratch, 1 core) the timing test's three cases with 4 rounds of 250 work VMs per push, on f6ee3c9 (the final lock), two runs: first push 33.7-70.9 ms, median 36.6-41.0 ms, slowest 39.4-43.5 ms, 0 over.
    The owner read took at most 6.3 ms, the read of known work VMs 1.3 ms, the lock 0.5 ms, the sample insert 15.9 ms, the newest upsert 3.8 ms.
    Earlier steps: the waiting lock (5ee7db2) first push up to 87.2 ms; 512 work VMs a push: slowest 93.8 ms, owner read 48.7 ms (one run).
- #2078 (P1 of 2026-12-22) leaves the `access_observation` push as it was: a `429` of a subscription of the organization still decides nobody again in the push; the refused session leaves the subscription at the periodic review (`limits.rate_limited`, `occasions.review`).
- Its figures in `tests/platform/hub/models/test_rate_limited_timing.py` (500,000 observations of 20,000 sessions, 1,000 candidate keys; 20 pushes of a `429` per run, the hub's own measure; three runs per source on one 1-core work VM with PostgreSQL 16, 2026-12-22).
  - Base develop 24887cfa: slowest 24.3, 20.0 and 17.1 ms, medians 3.7, 3.2 and 3.4 ms.
  - #2078: slowest 19.0, 21.8 and 19.6 ms, medians 3.5, 3.5 and 3.7 ms; 0 of 120 pushes over 100 ms.
- An earlier head of #2078 that decided again for the refused session right after the push measured medians of about 10 ms and one run with a request of 97.3 ms at the hub (115.7 ms at the client), so #2078 moves that decision to the periodic review.
- The cell of the metrics item holds on 1 core at the test's volume and at production's; the other cells of this entry are unchanged and not measured on 4 cores or in CI, so the call stays a violation until a run of CI decides.
- #1865 (DISK-SERIES) writes 14 more columns of every sample (`handlers_metrics.COLUMNS`); `tests/platform/hub/outbox/test_metrics_push_timing.py` (3,000 work VMs with 20 samples each), 1-core work VM, PostgreSQL 16, 2026-12-22:
  without disk reads in the pushed samples, develop bbd0895 and #1865 in turn twice: develop first push 41.5 and 44.4 ms, 10 pushes slowest 40.2 and 42.7 ms; #1865 first push 52.2 and 53.6 ms, slowest 47.4 and 48.6 ms.
  Since #1865 every pushed sample carries the disk reads a runner sends (both statuses and the guest's root and task volume), two runs: first pushes 48.4 to 63.6 ms, every push at most 68.6 ms; 0 over 100 ms.

### V3

- Call: `GET /v1/tasks/{task}/queue` of a task of the large batch.
- Cells over 100 ms: fully cold 78 ms, p95 110 ms, slowest 113 ms, 2 of 20.
- Warm 19 ms and audit cold 41 ms (slowest 58 ms) hold.
- Volume and measurement: as V1 (#1341, 2026-12-16).
- Volume test run 1 on 8286b60: 1 of 20, 100.3 ms, 21.3 ms / 0 of 5, 33.1 ms, 5.0 ms.
- Volume test run 2 on 8286b60: 0 of 20, 31.2 ms, 6.2 ms / 0 of 5, 20.0 ms, 4.0 ms.
- Volume test run 3 on a9246d0: 0 of 20, 63.4 ms, 4.1 ms / 0 of 5, 23.0 ms, 4.0 ms.
- Volume test run 5 on 2633a82 (the measured device offline, from V2's pushes on): 1 of 370, 108.1 ms, 9.8 ms / 0 of 5, 24.7 ms, 4.4 ms.
- Volume test run 6 on 55c30f5: 0 of 370, 59.4 ms, 3.6 ms / 0 of 5, 27.6 ms, 3.6 ms.
- Volume test run 7 on 55c30f5: 0 of 370, 85.0 ms, 3.8 ms / 0 of 5, 27.4 ms, 5.1 ms.
- Volume test run 8 on 65aabb8: 0 of 370, 62.7 ms, 4.9 ms / 0 of 5, 24.7 ms, 4.2 ms.
- Volume test run 9 on 65aabb8: 0 of 370, 71.7 ms, 4.1 ms / 0 of 5, 33.5 ms, 4.2 ms.
- Volume test run 10 on 539a5dc: 0 of 370, 77.2 ms, 4.7 ms / 0 of 5, 34.2 ms, 4.6 ms.
- Volume test run 11 on 539a5dc: 0 of 370, 74.3 ms, 3.9 ms / 0 of 5, 30.2 ms, 4.9 ms.
- Read on no rows in the volume test's scene: none; every table its statements name has rows.
- Measured: 2026-12-16 by #1382, the volume test runs above; no call before V3 wrote the template task's queue, so every run measured its declared scene.
- Not known: whether a single request over 100 ms (run 1 on a slow machine, run 5 on a quiet one, no statement over 100 ms) is the code or the machine; a run on a dedicated runner decides.
- Repair: none yet.
- #1859 changes the hold rule of a suspended session that this route, the attention refresh and the watchdog read: one `EXISTS` over `hub.session_access` by its primary key (`watchdog.HOLDS_SQL`, the column `main_order_waits` of `_INPUTS`), and the organization's credit for a session suspended for model quota without another hold.
- Measured 2026-12-19 with `tests/platform/hub/monitorops/test_held_prompts_timing.py` on one 4-core work VM with PostgreSQL 16, interleaved base, head, base, head, 200 calls per route and statement after 20 warm ones (slowest, p99 and median in ms), base 6be6841, head the code of #1859.
- Volume: that of `tests/platform/hub/monitorops/test_notices_timing.py` and 2,000 main sessions suspended for model quota on the measured device, every second one with a waiting access order; the measured task's session holds a prompt past `UNDELIVERED_AFTER` with its wait lifted, so each call reads the credit.
- `GET /v1/tasks/{task}/queue` of that task: base 4.3, 4.3, 2.8 and 13.2, 10.3, 4.5; head 5.8, 5.5, 3.3 and 7.1, 6.6, 4.8.
- `PUT /v1/tasks/{task}/fields` (status, the attention refresh): base 23.3, 20.6, 7.4 and 11.3, 11.2, 8.2; head 12.2, 11.2, 8.4 and 14.9, 14.7, 10.9.
- The watchdog's statements, timed around each call on one connection (no route runs them): `_WATCHED` base 0.8, 0.8, 0.6 and 1.1, 1.1, 0.8, head 1.8, 1.7, 1.3 and 1.8, 1.7, 1.5; `_locked` with `_due` of the held session base 0.6, 0.5, 0.3 and 1.0, 1.0, 0.4, head 1.7, 1.6, 1.0 and 2.1, 2.1, 1.3.
- No request or statement of #1859's measurement went over 100 ms.

### V4

- Call: `GET /v1/sessions/{session}` of a main session of the large batch.
- Cells over 100 ms: fully cold 102 ms, p95 117 ms, slowest 117 ms, 11 of 20 (before #1341 8 of 20).
- Warm 9 ms and audit cold 41 ms hold.
- Volume and measurement: as V1 (#1341, 2026-12-16).
- Volume test runs 1 to 7 measured a session V2 had just moved (25 transitions in runs 1 to 3, 375 in runs 5 to 7), not the declared scene, so they are no evidence for this entry, either way.
- Their figures: run 1 0 of 20, 37.8 ms / 0 of 5, 29.8 ms; run 2 0 of 20, 22.8 ms / 0 of 5, 20.4 ms; run 3 0 of 20, 24.5 ms / 0 of 5, 21.9 ms; run 5 0 of 20, 30.7 ms / 0 of 5, 27.3 ms; run 6 0 of 20, 18.1 ms / 0 of 5, 22.0 ms; run 7 0 of 20, 24.8 ms / 0 of 5, 36.2 ms.
- Volume test run 8 on 65aabb8 (the declared session, asserted): 0 of 20, 23.0 ms, 1.8 ms / 0 of 5, 21.1 ms, 2.6 ms.
- Volume test run 9 on 65aabb8: 0 of 20, 26.4 ms, 2.6 ms / 0 of 5, 28.3 ms, 2.0 ms.
- Volume test run 10 on 539a5dc: 0 of 20, 32.7 ms, 2.7 ms / 0 of 5, 29.8 ms, 1.6 ms.
- Volume test run 11 on 539a5dc: 0 of 20, 30.6 ms, 2.1 ms / 0 of 5, 27.2 ms, 1.8 ms.
- Read on no rows in the volume test's scene: `usage_counter`, `subscription_usage` with `credential`, and `platform_entry` (production has rows, how many is not known here); the reads are per-session index probes and the newest entry by its key, so what runs 8 to 11 show for this call rests on the measurement at this volume with that limit.
- Measured: 2026-12-16 by #1382, the volume test runs above; the entry rests on #1341's cells, and runs 8 to 11 held warm and on fresh connections.
- Repair: none yet.

### V5

- Call: `GET /v1/me/orchestrator` of a user whose hosted orchestrator has 14 main sessions.
- Cells over 100 ms: fully cold 83 ms, p95 121 ms, slowest 133 ms, 4 of 20.
- Warm 11 ms and audit cold 40 ms hold.
- Volume and measurement: as V1 (#1341, 2026-12-16).
- Repair: none yet.

### V6

- Call: `POST /v1/tasks/{task}/prompts` (a follow-up).
- Cells over 100 ms, to a live main session: audit cold 89 ms, p95 111 ms, slowest 115 ms, 5 of 20; fully cold 277 ms, p95 394 ms, 10 of 10.
- Cells over 100 ms, when it creates a main session: warm 1 of 50 (slowest 148 ms); audit cold 109 ms, p95 119 ms, 15 of 20; fully cold 380 ms, p95 424 ms, 10 of 10.
- Volume and measurement: as V1 (#1341, 2026-12-16), with 150 tasks of other devices whose newest main session ended.
- Volume test run 1 on 8286b60 (a follow-up to the template task's live session, the device online): 0 of 20, 69.9 ms, 10.8 ms / 0 of 5, 66.9 ms, 4.0 ms.
- Volume test run 2 on 8286b60: 0 of 20, 49.2 ms, 4.4 ms / 0 of 5, 45.5 ms, 2.8 ms.
- Volume test run 3 on a9246d0: 0 of 20, 52.3 ms, 4.4 ms / 0 of 5, 46.6 ms, 3.9 ms.
- Volume test run 6 on 55c30f5: 0 of 20, 27.6 ms, 2.7 ms / 0 of 5, 57.8 ms, 3.1 ms.
- Volume test run 7 on 55c30f5: 0 of 20, 42.2 ms, 3.1 ms / 0 of 5, 45.1 ms, 2.7 ms.
- Volume test run 8 on 65aabb8 (a follow-up to a template of its own on another device): 0 of 20, 39.5 ms, 3.8 ms / 0 of 5, 38.4 ms, 2.7 ms.
- Volume test run 9 on 65aabb8: 0 of 20, 60.0 ms, 4.3 ms / 0 of 5, 51.0 ms, 3.2 ms.
- Volume test run 10 on 539a5dc: 0 of 20, 58.2 ms, 5.5 ms / 0 of 5, 54.7 ms, 3.3 ms.
- Volume test run 11 on 539a5dc: 0 of 20, 61.2 ms, 5.8 ms / 0 of 5, 54.2 ms, 3.0 ms.
- #1992 (2026-12-22, task 01a29cae) asks in the placement of a new main session whether the chosen device opens a subscription the session may run on (`agent_hub.scheduler.load.choose_reaching`: the chosen device alone; all candidates only when it opens none).
  Measured with `tests/platform/hub/scheduler/test_placement_routes_timing.py` (the estate of `test_runner_version_timing.py` with the writer's own subscription and API key, 5,000 refused orders of them and 14,400 refusals of their fetches), at the hub, 20 calls each, on a work VM with 1 core and PostgreSQL 16, three rounds of base (develop d4e343b, the same test file) and head alternating.
  A follow-up that creates a main session, base then head, the slowest of each round in ms: 37.2, 35.4, 36.6 and 48.6, 39.8, 45.6; the warm calls lie at about 26 to 33 ms on the base and 28 to 38 ms on the head.
  `POST /v1/tasks` (a new task and its main session): 58.4, 57.3, 96.8 and 86.8, 70.3, 72.0; warm about 31 to 42 ms on the base and 35 to 48 ms on the head.
  The check adds about 4 to 5 ms to a warm placement (the reads of the chosen device: its owners, its refusals, its token files, the session's preference and subscriptions); the slowest calls scatter on base and head alike, and every call of both stayed within 100 ms after the first.
  A first form that judged every candidate in every placement added about 10 to 30 ms and was replaced before the merge.
- Volume test run 12 on d4e66e7 (the branch point of #1452, 8 CPUs, 15.6 GiB): 0 of 20, 27.2 ms, 2.6 ms / 0 of 5, 39.5 ms, 2.8 ms.
- Volume test run 13 on 0baeddf (#1452, the occupancy count of ADR-1452 in every placement; same machine): 0 of 20, 31.2 ms, 2.7 ms / 0 of 5, 30.6 ms, 2.3 ms; no statement of the placement in the worst request's profile.
- Volume test run 14 on bae95da (#1452 with the count in one read per table; a slower machine, see V7): 0 of 20, 49.3 ms, 4.7 ms / 0 of 5, 50.6 ms, 3.8 ms.
- Volume test run 15 on 14e1f73 (#1452 with the decision counter): 0 of 20, 23.6 ms, 2.6 ms / 0 of 5, 36.3 ms, 2.8 ms.
- Read on no rows in the volume test's scene: 13 tables (production has rows, how many is not known here; the list in `tests/platform/hub/volume/scene.py`).
- Their reads are per-task and per-session index probes (`operation`, `pr_link`, `task_key`, `task_mode`, `monitor`, `work_log`, `urgency_hold`), `org_device` per organization, `device_vm_queue` per device in a time window and the newest `platform_entry`.
- One more is a range over the workgroup's open pull request links (`pr_link` with `pr_link_watch`, `pr_involvement`, `auto_merge_state`), so what runs 8 to 11 show for this call does not cover that range at production's rows.
- Measured: 2026-12-16 by #1382, the volume test runs above; since #1382's sixth round the test follows up a task of its own on another device.
- A follow-up while the device is offline (volume test run 5 on head 2633a82, not a path the test's row measures): warm 20 of 20, slowest 639.2 ms, of which one count of the recipient's unread notifications (statement [A10](#a10)) 578.6 ms; on fresh connections 5 of 5, slowest 133.1 ms.
- That run measured an artifact of its scene as much as the call: the device was offline only because V2's 375 outbox pushes moved the test's clock past the presence window (fixed since #1382's fifth round).
- The recipient's 2,617,875 unread notifications came from copying the template's 1,611 to all 1,625 copies, which keep the one writer as recipient (no longer since that round); production's largest unread count of a user is not known.
- #1393 adds to a prompt that reopens a closed task one read of its sprint and, for a task of a closed sprint, the move to the backlog (`task_reopen_sprint`).
- Measured with the method of [V31](#v31) on 200,000 tasks, 1,000 prompts that each reopen a closed task of their own, the first one counted (first, median, p99, slowest): develop f8f1757 without sprints 54.9, 25.9, 42.0, 59.6 ms, 0 over 100 ms.
- The code of the commit of #1393 that adds this line: tasks in no sprint 68.3, 28.4, 44.1, 68.3 ms, 0 over 100 ms; tasks of a closed sprint 64.9, 27.0, 50.4, 112.8 ms, 1 of 1,000 over 100 ms.
- 1,000 prompts to one and the same task, each reopening it in a closed sprint (runs 4 and 5 of M27, since #1734 [V31](#v31)), grew with the task's sessions: run 4 slowest 86.7 ms, run 5 79 of 1,000 over 100 ms, slowest 131.4 ms; the call is this violation in any case.
- These figures are of the code before the merge of develop 355203d into #1393.
- Run 8 of [V31](#v31) (the served hub, 100,000 tasks in the topic, on 9f34435), 1,000 prompts each to a completed task of its own, the scene's devices online: tasks in no sprint 19.1, 32.4, 39.3 ms (median, p99, slowest); tasks of a closed sprint, which leave it for the backlog, 22.1, 33.9, 39.6 ms; 0 of 2,000 over 100 ms.
- A follow-up to a resting main session on a device below the minimum runner version, at the volume of [V43](#v43), 20 warm requests per run, two runs: the slowest 21.1 and 20.6 ms at the hub, measured 2026-12-17 by #1508; the test client took 22.2 and 22.1 ms.
- Open priority 1 overrun of the session placement, named by #2139 (ML-22) and not solved by it: a follow-up that places a new main session waits for the global audit lock (`agent_hub.scheduler.occupancy.LOCK` is `AUDIT_LOCK`, taken in `load.refreshed`) while another writer holds it, so the request lasts that writer's hold plus its own time - not by design.
- Measured 2026-12-22 with `ML22_LOCK_WAIT=1` of `tests/platform/hub/scheduler/test_free_order_timing.py` (another writer holds the lock 100 ms per call; the estate of #2139's figures in [V7](#v7); one-core work VM; 20 calls each, at the hub): switch off 133.8 to 149.8 ms, on 136.2 to 156.0 ms, every call over 100 ms; the decision `load.decide` alone as in [V7](#v7).
- The suite does not make these calls: their wait is one statement over 100 ms by construction, which the statement budget refuses (`tests/platform/hub/statement_budget.py`); the run with the variable fails there and names each wait.
- Also open on #2139's code: one `load.decide` call at 105.4 ms (switch on, a lint job on the same core), and in one run of the committed test while a clone ran on the same core two calls of this route with the switch on at 119.3 and 111.0 ms; three clean runs of the test since stayed within 100 ms ([V7](#v7)), which closes neither.
- Repair: none yet.

### V7

- Call: `POST /v1/tasks`.
- Cells over 100 ms: warm 1 of 50 (slowest 113 ms); audit cold 94 ms, p95 124 ms, 8 of 20; fully cold 147 ms, p95 190 ms, 19 of 20.
- Cells over 100 ms at 1,000 candidates of the model access decision (#1942, one-core work VMs), worst request and requests at 100 ms or more (hub's measure) in the nine runs of #1942 that kept counts (3f6dc25, c0ff54a, b58f0ab, below): warm 271.0 ms, 258 of 360; after a restart once the job has run 379.5 ms, 360 of 360; before the job `subscriptions.warm_signatures` 482.5 ms, 54 of 54.
- Per run set and the review's run below; an open priority 1 defect, its repair option C, #1963 (owner decisions of 2026-12-21 and 2026-12-22 on #1942, below).
- Volume and measurement: as V1 (#1341, 2026-12-16).
- Warm at 12.0 million audit rows, 5.4 million transitions and 1,625 tasks, single requests over 100 ms: 1 of 370 in one run and 3 of 370 in the next (slowest 200.0 ms), from single stalls of one statement (a read of credentials and their pool 105.8 ms).
- Measured: 2026-12-16 by #1382 (head ae7052b), as V1.
- Volume test run 1 on 8286b60 (tasks in the scene's workgroup, placed on the measured device): 51 of 370, 267.5 ms, 98.4 ms / 5 of 5, 120.6 ms, 4.7 ms.
- Volume test run 2 on 8286b60: 4 of 370, 123.5 ms, 49.9 ms / 0 of 5, 94.6 ms, 3.5 ms.
- Volume test run 3 on a9246d0: 1 of 370, 119.0 ms, 52.3 ms / 0 of 5, 70.5 ms, 2.9 ms.
- Volume test run 5 on 2633a82: 6 of 370, 173.8 ms, 91.4 ms / 0 of 5, 73.3 ms, 3.1 ms.
- Volume test run 6 on 55c30f5: 1 of 370, 112.8 ms, 5.8 ms / 0 of 5, 62.1 ms, 2.9 ms.
- Volume test run 7 on 55c30f5: 1 of 370, 101.5 ms, 63.1 ms / 0 of 5, 91.6 ms, 4.0 ms.
- Runs 8 and 9 on 65aabb8 created its tasks in a second workgroup whose only device had no sessions, so the scheduler's reads (every device of the workgroup with its sessions) and the rights checks saw a small database, no proof (ADR-1191 section 6); they are no evidence for this entry, either way: run 8 0 of 20, 52.5 ms / 0 of 5, 69.5 ms; run 9 0 of 20, 84.5 ms / 0 of 5, 73.7 ms.
- Volume test run 10 on 539a5dc (tasks in the scene's workgroup, V7 measured last): 1 of 370, 220.3 ms, 168.8 ms (a `COMMIT`) / 0 of 5, 78.1 ms, 3.4 ms.
- P1 finding of #1776, over the bound and not explained: `tests/platform/hub/scheduler/test_placement_routes_timing.py` (20 calls per run, its production volume) on #1776's merge 9f9dc4d with develop 5dce3f9, 2026-12-22 on a 1-core work VM.
  - The first call of `POST /v1/tasks` was over 100 ms in 3 of 15 runs of #1776's tree: 106.1 ms, 107.9 ms and one run in a combined run with the other hub suites whose figure was not kept; every other call of those runs 45.8 to 93.8 ms.
  - Develop 5dce3f9 and #1776 in turn, five runs each, slowest call per run (always the first): develop 91.3, 93.9, 93.3, 95.1, 87.6 ms, none over the bound; #1776 79.4, 89.7, 107.9, 86.2, 79.4 ms.
  - Every statement under 10 ms; the disk reservations' read (`diskroom.RESERVED_SQL`, 42 per run, with #1776's subquery of live placed attempts) took in all develop 159.0 to 164.9 ms and #1776 167.5 to 173.8 ms per run, about 0.2 ms more per read, which does not explain a call of over 100 ms.
  - Unknown: the cause, and whether #1776 contributes beyond the spread of the first call; the finding stays open (named in ADR-1776 section 8; its figures are these).
  - Since the switch `placed_test_runs` (off in `dev`, `stg` and `prd`), the disk reservations' subquery of live placed attempts and the occupancy count's branch of accepted or running placed attempts (`occupancy.COUNTS`) still run in this call with the switch off, on no rows; the finding is repaired before the switch goes on in `stg` or `prd`.
- The creation places the task's main session and decides its model access in its transaction (`agent_hub.sessions.lifecycle.place`, `agent_hub.models.access.decide_placed`), as does `POST /v1/device/operations` with `subagent.request` for a child ([V33](#v33)); the decision's cost grows with the subscriptions released for the organization (the candidates).
- #1942 measures this route with `tests/platform/hub/models/test_access_candidates_timing.py`: 1,000 further subscriptions released for one organization, of one owner and of ten owners (the test's two items), each request timed by the hub's own line.
- Each figure of #1942 below is the slowest request of one series in one run (20 requests; 3 before the job), listed per run as one owner / ten owners; they are observed values, not ceilings.
- "After a restart" is the test's `_restart`: since the commit that follows 96b2866 it empties every `functools` cache of the hub's modules, the verified organization logs and platform states, the kept signature checks and the hub's other kept results, and replaces the pool's connections.
- What stays warm in that restart: the imported modules, the hub context with its app, routes, configuration and start bindings, and the database server's buffers and the file cache (the server is not restarted).
- Before #1942, develop b426e32 (with #1930's `released_in`; the test without its `verdict.warm` step, which develop does not have), three runs on one one-core work VM on 2026-12-21, warm: 297.6 / 434.2, 324.8 / 287.3 and 331.5 / 283.9 ms; every request took 261.1 ms or more.
- Before #1942, the same runs right after a restart (the slowest of its 23 requests after a restart per run and item): 805.3 / 665.2, 632.0 / 538.6 and 659.2 / 500.9 ms; every request took 451.0 ms or more.
- Earlier, on develop 70325f5, the decision alone timed inside a test transaction (not the request) took 134 to 167 ms right after a restart and 64 to 99 ms warm (one-core work VM).
- Its cost then: 1,000 signature checks (about 40 ms, kept per process only after the first verdict), about 8,000 time texts read with `strptime` (about 45 ms) and the limits and readings read twice.
- Develop's release statement `shared.RELEASED` took 65 to 130 ms in it after the seed's `VACUUM (ANALYZE)` (JIT compiling), which #1930 repairs.
- Repair by #1942: `parse_time` reads the fields by their places (the same answer for every input); the limits and readings are read once, each window is judged once and the moment of a reset text is kept.
- Also by #1942: the signature check of every written subscription record is made in a worker outside the request, and the job `subscriptions.warm_signatures` makes every check right after the start (no job `at_start`) and every hour; a verdict that meets bytes not checked yet checks them in the request.
- After #1942 (96b2866's code with the restart above, the test of 3f6dc25), three runs on the VM of the runs before, warm: 107.4 / 106.1, 103.8 / 142.2 and 109.6 / 94.8 ms (medians 88 to 100 ms; 18 of 120 requests at 100 ms or more).
- The same runs right after a restart once the job has run: 176.0 / 136.7, 162.5 / 143.9 and 149.5 / 135.6 ms (every request 110.2 ms or more); before the job: 244.9 / 229.6, 225.4 / 238.8 and 225.2 / 223.8 ms; the job 123.2 to 237.7 ms per 1,000 records.
- Earlier after #1942, with a former rewrite of the statement by #1930 (head 1e6a80c), five runs on another one-core work VM, with the earlier restart (kept checks, time texts, reset times and the pool's connections only).
- Those runs: warm 62.2 to 96.8 ms, after a restart once the job has run 73.2 to 117.3 ms, before the job 127.4 to 167.4 ms (the range of the slowest per run; per-run figures not kept); at 10 candidates 24.2 to 44.7 ms.
- On #1942's merge head 50efadb, with develop's `released_in` and the earlier restart, one run on a third one-core work VM: warm 95.5 / 98.0 ms, after a restart once the job has run 120.4 / 129.2 ms, before the job 222.3 / 204.3 ms; the job 117.6 to 189.7 ms per 1,000 records and the release statement 5.7 to 26.9 ms, the figures of [A11](#a11).
- Review 1 of #1942 measured on 96b2866 with the earlier restart: warm 108.9 ms with ten owners, after a restart once the job has run 163.2 ms, before the job 136 to 175 ms.
- Known violation at 1,000 candidates after #1942, an open priority 1 defect, not solved: requests over 100 ms warm (worst 271.0 ms, 258 of 360 in the nine counted runs; every request in the six runs on c0ff54a and b58f0ab on the slower work VM) and every request after a restart once the job has run (worst 379.5 ms, 360 of 360).
- Their cause is not found (no statement over 100 ms in the runs of 1e6a80c).
- Known violation as well: every request in the window after a start before the job `subscriptions.warm_signatures` has judged the records (worst 482.5 ms, 54 of 54 in the nine counted runs): the decision then checks the 1,000 signatures itself.
- The earlier runs (1e6a80c, 50efadb, Review 1 on 96b2866) kept the slowest request only, no counts; none of their figures is above the worst figures above.
- The owner decided on 2026-12-21 (option D on #1942) that #1942 is finished as it is and these overruns stay recorded here; their repair is option C, the organization's candidate list prepared in the background (ADR-1191 section 4), a pull request of its own with its ADR: #1963.
- The owner decided on 2026-12-22 for #1942: "the overruns the owner accepted with option D are listed as measured, recorded known violations and stay an open priority 1 defect with its own follow-up; never call them solved and raise no limit."
- So the timing test lists this call in its three states in `KNOWN_OVER` (`tests/platform/hub/models/test_access_candidates_timing.py`): measured and printed in every run, deciding no verdict of that test; every call and state it does not list still fails at 100 ms or more, and its bound stays 100 ms.
- These rows are an open priority 1 defect, not solved; its follow-up is #1963 (option C), which removes them; `tests/platform/test_access_candidates_known_over.py` fails on a row whose evidence this entry does not hold word for word.
- Evidence of the rows, three runs of that test on #1942's merge head c0ff54a (develop 919f25a merged) on one one-core work VM, the hub's measure, requests at 100 ms or more of both items together:
  - 2026-12-22, c0ff54a, 120 of 120 warm (the hub's measure, three runs of both items; slowest 271.0 ms)
  - 2026-12-22, c0ff54a, 120 of 120 after a restart and the job (the hub's measure, three runs of both items; slowest 379.5 ms)
  - 2026-12-22, c0ff54a, 18 of 18 after a restart before the job (the hub's measure, three runs of both items; slowest 482.5 ms)
- On b58f0ab (the test with `KNOWN_OVER`), three runs on the same VM as c0ff54a's, 2026-12-22, both items together, the hub's measure: warm 120 of 120 at 100 ms or more (slowest 166.6 ms), after a restart once the job has run 120 of 120 (206.1 ms), before the job 18 of 18 (451.1 ms); every item passed, the listed rows deciding no verdict.
- The counts and slowest figures of the runs on c0ff54a and b58f0ab are the hub's measure alone (the hub's line of each request), not the test's `over`, which counts a request when the hub or the client measured 100 ms or more: by hub or client a count below n can only be higher.
- Review 1 of #1942 on 3d54d21, one run on its own work VM, as the review reported it, per item, one owner / ten owners, the hub's measure: warm 4 / 14 of 20 at 100 ms or more (slowest 106.5 / 110.5 ms), after a restart once the job has run 20 / 20 of 20 (124.0 / 130.9 ms), before the job 3 / 3 of 3 (231.3 / 237.6 ms).
- The 3f6dc25 runs above in counts: warm 18 of 120, after a restart once the job has run 120 of 120, before the job 18 of 18.
- Ten owners cost about 1 ms more than one owner (each owner's key read once by `verdict.Writers`).
- Volume test run 11 on 539a5dc: 2 of 370, 113.6 ms, 5.8 ms / 0 of 5, 70.6 ms, 3.0 ms.
- Volume test run 12 on d4e66e7 (the branch point of #1452, 8 CPUs, 15.6 GiB): 0 of 370, 77.9 ms, 7.0 ms / 0 of 5, 42.7 ms, 4.8 ms.
- Volume test run 13 on 0baeddf (#1452, same machine): 1 of 370, 119.5 ms, 13.4 ms / 0 of 5, 55.1 ms, 4.5 ms.
- In run 13 the worst request's statements took 37.5 ms in all, of which the occupancy count of ADR-1452 (`agent_hub.scheduler.occupancy.COUNTS`, then one subquery per device and table over the workgroup's 42 devices) 9.4 ms; its audit lock (`pg_advisory_xact_lock`) did not show in any profile.
- #1452 then rewrote the count as one read per table over partial indexes of only the counted rows (`session_device_occupying`, `central_build_device`); run 14 measures that head.
- Volume test run 14 on bae95da (#1452 with that count, 8 CPUs, 15.6 GiB, another machine that was slower overall: trivial statement median 0.09 ms against 0.04 ms in runs 12 and 13, V12 29 of 370 over): 1 of 370, 137.9 ms, 7.6 ms / 0 of 5, 82.6 ms, 4.1 ms.
- In run 14 the worst request's 111 statements took 31.6 ms in all, so most of its 137.9 ms was spent outside the database; the occupancy count was not among its six largest statement groups (each at least 1.2 ms), against 9.4 ms in run 13.
- Volume test run 15 on 14e1f73 (#1452 with the decision counter `hub.placement_turn`, one `nextval` more per placement; 8 CPUs, 15.6 GiB, trivial statement median 0.06 ms): 0 of 370, 88.0 ms, 3.6 ms / 0 of 5, 48.8 ms, 3.1 ms.
- In run 15 the worst request's 112 statements took 23.3 ms in all (one more than in run 14, the `nextval`); neither the count nor the `nextval` was among its six largest statement groups (each at least 0.7 ms).
- Read on no rows in the volume test's scene: 20 tables (production has rows, how many is not known here; the list in `tests/platform/hub/volume/scene.py`).
- Their reads are per-task probes of its new task, per-user and per-organization lookups, ranges over the workgroup's VMs (`vm`) and over the devices' failed starts (`operation`), and whole-table reads (`subscription_use` with `credential`, `price_list`), whose cost on production's rows the test does not show.
- Measured: 2026-12-16 by #1382, the volume test runs above; runs 1 to 7 and, since #1382's seventh round, every run create the tasks in the scene's workgroup, and since that round V7 is measured last, so its tasks reach no other call's object.
- The scheduler reads the workgroup's devices (`hub.wg_device`) and each device's sessions: in runs 1 to 11 the workgroup had two devices, with the sessions of 31 and 3 tasks (the other copies ran on device IDs no device row had); since #1382's Review 2 at 57c58a1 it has 42 devices, which carry every session of the scene (asserted).
- Runs 6 and 7 are the evidence of its row in `KNOWN_OVER`: the call ran in the scene's workgroup with every device online, and the only new tasks its requests met were its own earlier ones, as in production.
- The session placement by the free figure, #2139 (ADR-2020 D-2020-15, package ML-22, the switch `placement_free_figure`, its environments in `src/agent_hub/features.json`), which this route, [V6](#v6) and every other placement run:
  - while the switch is on, every placement reads the stored free figure of each candidate and, for a new session, counts the work VMs its placed sessions let expect;
  - switch off: the candidates' statement (`agent_hub.scheduler.load.candidates_sql`) is the one before #2139 byte for byte, and `diskroom.reservations` builds no `Reserved.sessions` (`test_free_order.py`, `test_the_switch_off_reads_the_statements_of_before`);
  - switch on: the same statement reads one more column of `hub.device` (`free_milli`) in the row it reads already; `diskroom.RESERVED_SQL` is unchanged, its `wg:cores:sessions` also gives `Reserved.sessions`; no new statement and no new lock;
  - the rest is in memory: `core.order` takes the figure in the place of the score, and `Candidate.fit` adds the expected work VMs' disk and RAM; the decision takes the placement lock after these reads as before (`load.refreshed`).
- Volume of #2139's figures: the estate of `test_runner_version_timing.py` - 302 devices of one organization, all assigned to its workgroup and online, 100,001 tasks and 520,001 sessions (20,001 resting) - with every device of class M6, its disk figures, its container size, a fresh load and a stored free figure.
- The estate's 20,001 resting sessions have no session VM, so each counts one expected work VM on its device (about 66 per device): with 400 GiB of measured room every device was `full` and the decision placed nothing, so the measured devices report 2,000 GiB and 200 GiB of free RAM, and every decision placed the session.
- The test `tests/platform/hub/scheduler/test_free_order_timing.py` makes every call below with the switch off and on, 20 calls each (each decision in a transaction of its own), the routes timed at the hub, and asserts every single call within 100 ms.
- It also makes the candidates, the reservations and `GET /v1/device/state` while another writer holds the audit lock 100 ms per call (they take no such lock), each call held to 100 ms as well.
- Three clean runs of that test on 2026-12-22 on the code of the commit after 2ba7ed5, on a work VM with 1 core, 2 GiB and PostgreSQL 16, nothing else running, all passed; the slowest call per run in ms, off / on:
  - `load.candidates`: 31.5 / 20.0, 13.6 / 23.4, 15.3 / 22.7; `diskroom.reservations`: 15.1 / 4.9, 12.7 / 4.6, 27.4 / 4.4;
  - `load.decide` (the whole session placement): 35.8 / 35.0, 31.2 / 37.7, 48.2 / 36.4;
  - at the hub: `POST /v1/tasks` 75.4 / 77.5, 73.7 / 56.1, 74.8 / 52.8; `POST /v1/tasks/{task}/prompts` (a new main session) 51.3 / 56.4, 70.0 / 54.7, 59.7 / 52.3; `GET /v1/device/state` 42.3 / 22.1, 37.4 / 27.7, 32.4 / 28.6;
  - while another writer holds the audit lock: `load.candidates` 13.0 / 15.6, 20.2 / 15.6, 15.3 / 14.4; `diskroom.reservations` 15.7 / 5.0, 12.8 / 15.1, 13.4 / 14.5; `GET /v1/device/state` 25.2 / 31.8, 28.4 / 24.5, 54.1 / 25.2.
- `POST /v1/device/work-start` ([V23](#v23)) is not measured by it: its admission (`agent_hub.capacity.starts`) reads the same candidates and orders them with `core.judge` without the expected work VM, so it changes only by the one column and the order key measured above.
- Open priority 1 overrun of the session placement, named by #2139 and not solved by it: the placement of the task's main session waits for the global audit lock (`agent_hub.scheduler.occupancy.LOCK` is `AUDIT_LOCK`, taken in `load.refreshed`) while another writer holds it, so the request lasts that writer's hold plus its own time - not by design.
- Measured 2026-12-22 with `ML22_LOCK_WAIT=1` of the same test (another writer holds the lock 100 ms per call; the estate above; one-core work VM; 20 calls each, at the hub): switch off 140.3 to 149.3 ms, on 142.1 to 155.9 ms, every call over 100 ms; the decision `load.decide` alone 112.9 to 129.8 ms off and 112.2 to 128.2 ms on.
- The suite does not make these calls: their wait is one statement over 100 ms by construction, which the statement budget refuses (`tests/platform/hub/statement_budget.py`); the run with the variable fails there and names each wait.
- Also open on #2139's code, never excused by the machine: one `load.decide` call at 105.4 ms (switch on, an earlier script, a lint job on the same core), and in a first run of the test while a clone ran on the same core 18 of 20 calls of this route with the switch on over 100 ms (97.3 to 156.1 ms); the three clean runs above close neither.
- Repair: none yet.

### V8

- Call: `POST /v1/tasks/{task}/prompts/{event}/withdraw` of a waiting prompt of the large batch.
- Cells over 100 ms: fully cold 98 ms, p95 110 ms, slowest 120 ms, 7 of 20.
- Warm 22 ms and audit cold 39 ms hold.
- Volume and measurement: as V1 (#1341, 2026-12-16).
- Volume test runs 1 to 7 withdrew prompts of the template task's queue after V6's follow-ups to that task (25 more waiting prompts), not the declared scene, so they are no evidence for this entry, either way.
- Their figures: run 1 0 of 20, 47.0 ms / 0 of 5, 64.1 ms; run 2 0 of 20, 31.1 ms / 0 of 5, 42.9 ms; run 3 0 of 20, 34.9 ms / 0 of 5, 30.8 ms; run 5 (the device offline) 0 of 20, 39.2 ms / 1 of 5, 126.8 ms; run 6 0 of 20, 23.5 ms / 0 of 5, 41.8 ms; run 7 0 of 20, 43.1 ms / 0 of 5, 46.7 ms.
- Volume test run 8 on 65aabb8 (a waiting prompt of a template of its own on another device): 0 of 20, 24.7 ms, 3.3 ms / 0 of 5, 51.9 ms, 4.3 ms.
- Volume test run 9 on 65aabb8: 0 of 20, 32.1 ms, 3.4 ms / 0 of 5, 50.8 ms, 4.6 ms.
- Volume test run 10 on 539a5dc: 0 of 20, 35.9 ms, 3.6 ms / 0 of 5, 43.6 ms, 4.5 ms.
- Volume test run 11 on 539a5dc: 0 of 20, 33.2 ms, 3.9 ms / 0 of 5, 43.6 ms, 3.9 ms.
- Read on no rows in the volume test's scene: `agent` (production has rows, how many is not known here), by its primary key, so what runs 8 to 11 show for this call rests on the measurement at this volume with that limit.
- Measured: 2026-12-16 by #1382, the volume test runs above; the entry rests on #1341's cells, and runs 8 to 11 held warm and on fresh connections.
- Repair: none yet.

### V9

- Call: `POST /v1/device/pr-outcomes` with a page of 50 merged pull requests whose 50 tasks complete.
- Cells over 100 ms: warm, in the test `tests/platform/hub/contexts/test_merge_obligations_timing.py::test_a_page_whose_tasks_complete_answers_within_100_ms`.
- Measured for #1199 (merged 2026-12-15) on develop 5cd8232, work VM with 4 vCPU: 204 of 208 measured pages over 100 ms, median 121.77 ms, p95 145.17 ms.
- #1332 (merged 2026-12-15): the route of a 50-task page 71 to 95 ms before, 61 to 69 ms after, on its VM; the client measures about 20 ms more.
- #1353 (closed without merge): develop 60392bf9 failed the bound three times in three CI parts of platform-runner run 49664884862, and earlier rounds on its VM gave it 77 to 119 ms; in its last session develop 60392bf9 had 0 of 96 pages over 100 ms (pages of 50 tasks: min 58.2 ms, median 79.5 ms, max 98.4 ms).
- #1353 was closed without merge on 2026-12-16: its gain lay within the measuring noise, the test passed on develop 9893904f on a build host, and a change with real margin belongs in a pull request of its own; its audit append part became #1372 (merged 2026-12-16).
- #1428 (merged 2026-12-16) reads two more columns of the reported links and may write GitHub's time over a merge the hub booked from the conflict watch; its test `test_a_page_that_brings_githubs_time_of_watched_merges_answers_within_100_ms` (production volume of `VOLUME` and `OWN`, 50 such merges per page, every task completing) on a work VM with 4 cores, slowest page by tasks per page.
- Before #1428 (base 622e8601, same pages): 5 tasks 63.3 ms, 25 tasks 74.4 ms, 50 tasks 101.0 ms (1 of 12 pages over 100 ms).
- After #1428 (head b6332e60): 5 tasks 60.2 ms, 25 tasks 65.7 ms, 50 tasks 86.4 ms (0 of 12 pages over 100 ms); Review 1 of its head measured 94.3 ms as the slowest page on another VM.
- #1442 adds two conditions to the fix check `_FIX` (`agent_hub.tasks.obligations`), which runs behind the call; `test_a_page_of_merged_pull_requests_with_their_review_facts_answers_within_100_ms` (a page of 50 merged items with obligations in every state, its volume of `SEED`) on a work VM with 4 cores, 8 first and 30 repeated reports each.
- Before #1442 (develop d8abf3ca): first reports 52.7 to 65.4 ms, repeated 19.3 to 35.4 ms.
- After #1442 (head of its Review 2): first reports 57.8 to 86.7 ms, repeated 22.4 to 37.1 ms; 0 reports over 100 ms; the test of #1428 above in the same run: slowest page of 50 tasks 72.2 ms before, 69.9 ms after.
- #1468 adds one indexed read behind the call, only for a merged item of a core pull request whose review facts are not complete and clean (`agent_hub.tasks.obligations.carried`, ADR-1468); every timing test of `test_merge_obligations_timing.py` passed before and after on a work VM with 4 cores.
- Before #1468 (develop f5d7e83d): first reports 44.1 to 57.8 ms in two runs of `test_a_page_of_merged_pull_requests_with_their_review_facts_answers_within_100_ms`.
- After #1468 (head 4484658e): first reports 38.3 to 50.2 ms in two runs of the same test; no report over 100 ms in any run.
- Release suites run 50292134000 (staging a0be4251, x86_64 runner, the job `timing`): `test_a_page_whose_tasks_complete_answers_within_100_ms` measured the pages of 50 tasks at 98.4, 99.9, 96.9 and 109.9 ms with `reviews` and 101.3, 96.8, 99.3 and 106.2 ms without; run 50267049231 (staging a97edc83) 108.4 and 103.3 ms.
- #1617 sends the statements of a completing page that need no answer in between together (the reads before a close, the attention lock's insert and locking read, the closed tasks' inputs, the audit lock and head, a session frame's rows and transitions) and hashes the checked audit rows without the second check of `canonical`.
- Before and after #1617 (the same test, three interleaved rounds on a work VM with 4 cores, base develop 53ffb360, head 05bdd307): statements per page 91 before, 82 after.
- Pages of 50 tasks in those rounds: mean 68.6, 77.0 and 65.3 ms before, 73.6, 60.7 and 66.7 ms after - a gain inside the spread of the machine, as for #1353.
- #1631 found a share of the page in the client library: psycopg's text format quotes every element of an array parameter with a regular expression in Python.
- A completing page sends about 6,500 such elements (the audit insert of about 150 rows of 19 columns, the frames of the bus, the attention, session and task writes); a profile of four pages of 50 tasks on develop 0ce31d96 put about 42 ms of 266 ms in it.
- #1631 sends those statements' arrays in the binary format (`%b::type[]`, the casts unchanged); process CPU time per page of 50 tasks (client and hub in one process, a work VM pinned to 4 cores, 10 pages per case): 32.7 and 32.8 ms with and without `reviews` before, 29.4 and 30.5 ms after.
- The wall time of the same pages (median 53.3 and 53.4 ms before, 49.8 and 51.1 ms after; slowest page 65.3 and 61.9 ms before, 54.6 and 54.8 ms after) moves inside the spread of that machine.
- Measured as ADR-1191 section 2 says (the timer around the hub app's whole ASGI stack, `tests/platform/hub/autofix/test_autofix_timing.py` `Timer`), four pages per case on the same VM: slowest page of 50 tasks 54.0 and 62.8 ms with and without `reviews` before, 52.3 and 57.5 ms after.
- #1631 deviates from ADR-1191 section 6: it is a partial gain and does not show the bound on the release runners; the API, the page size and the product behaviour stay as they are, and the remaining gain belongs to #1633 or a later change.
- #1633 sends together what a completing page waited for one by one: the lock of its tasks with the reads under it, the reads of the attention derivation after its first one, the main sessions with the core repositories; the close takes the rows the report locked instead of locking them again.
- #1633 also lets the close of a task call its date history (`task_history_dates`) and its claim trigger (`hub.core_pull_claimed`) only for work they have (migration `20261219004512_task_close_triggers`); the rows they write stay the same.
- Before and after #1633 (the same test, three interleaved rounds on a work VM with 4 cores, PostgreSQL 16 with `fsync`, `synchronous_commit` and `full_page_writes` on, base develop e326b1f2): waits for the database per completing page 28 before, 21 after; statements and waits the hub records 82.5 per page before, 74.5 after.
- Slowest page of 50 tasks at the hub (ADR-1191 section 2) in the three rounds: 38.4, 33.7 and 33.2 ms before, 30.2, 31.1 and 32.8 ms after; their means 30.5 to 33.1 ms before, 29.3 to 30.7 ms after; 0 of 72 pages over 100 ms on either side.
- The longest statement or wait of those pages as the hub records it (`agent_hub.http.timing`): at most 3.7 ms before and 3.8 ms after; statements and waits are about 70 % of a page's time there (422 of 591 ms for the 24 pages of a round after).
- Those waits alone were a gain of about 2 ms per page of 50 tasks (6 %), too little for the release runners, where the same pages took 96.8 to 109.9 ms before (run 50292134000).
- #1633 therefore also moves the closes out of the request (ADR-1191 section 4, accept and return): a report closes at most `CLOSE_IN_REQUEST` (5) of the tasks the rule books, the first by task ID, and answers every other one `open` with `waiting` `completing`.
- The job `contexts.pulls_done` (every 60 s) closes those tasks from the stored outcomes with the same close and audit row; the device's next report answers `closed` (contracts/changes/ADR-1191-pr-outcomes-completing.md).
- Before and after the moved closes (the same test, which also runs the job after the measured pages and checks that every task closed; three interleaved rounds on a work VM with 4 cores and the same durability, base develop a6c5975d):
- Slowest page of 50 tasks at the hub: 35.5, 34.3 and 33.4 ms before, 23.2, 24.1 and 22.4 ms after; the slowest page of any size 35.5 ms before, 25.2 ms after; the 24 measured pages of a round 604 to 621 ms before, 470 to 482 ms after.
- Statements and waits the hub records 82.5 per page before, 75.8 after; the longest statement or wait at most 3.8 ms before and 3.4 ms after; 0 of 72 pages over 100 ms on either side.
- A page of 50 tasks now costs about what a page of 5 tasks cost before, since it closes no more tasks than one of 5: mean at the hub 19.8 to 22.4 ms after, against 18.8 to 21.0 ms for a page of 5 tasks before.
- First page of 50 tasks: since #1633 head e58e0aad both completing-page tests hold their first page, the first request of the hub app, to the bound like every other page; on a work VM with 4 cores it took 43.0 ms (completing pages) and 40.3 ms (watched merges), against at most 28.9 ms for every other page of that run, so the first page is the slowest of a run.
- #1958 (ADR-1417 addendum "Every open pull request") changes the read of #1468 behind the call (`agent_hub.coordinator.carry._CARRIED`): it also reads the states kept under the driver state's `others`, each at its own head, through a lateral `jsonb_each`.
  `tests/platform/hub/coordinator/test_coordinator_timing.py::test_the_carried_runs_of_a_kept_pull_request_stay_below_100_ms`: a merged pull request kept under `others` of a task with 20 kept pull requests, each with two carried runs, beside 50,000 links of other tasks, 200 calls each on one 1-core work VM with PostgreSQL 16.
  The statement before #1958 (which finds no kept state) max 0.8 ms, median 0.1 ms; after it max 0.6 ms, median 0.1 ms.
  The four timing tests of `test_merge_obligations_timing.py` pass at the head of #1958 on the same VM.
  Their figures there: reports with review facts first 20.8 to 28.3 ms, repeated 5.7 to 10.3 ms; completing pages at the hub at most 28.7 ms after the first page (51.5 ms); watched merges at most 23.3 ms after the first page (37.6 ms).
- Volume: the two completing-page tests (`test_a_page_whose_tasks_complete_answers_within_100_ms` and the #1428 test above) seed production's volume (`VOLUME` and `OWN`); the other tests of this entry use the test's own seeded workgroup, not a production-like volume.
- State: a violation, because pages over 100 ms were measured on develop 5cd8232 and in CI on 60392bf9 and on the release runners (run 50292134000); the later figures are on single work VMs, so the entry stays until a measurement at production-like volume in CI on the release runners, first pages included, shows that the call holds.
- Repair: #1633 (closes beyond 5 tasks moved to the job, about a third less time per page of 50 tasks on the work VM); whether that holds on the release runners is not shown until their job `timing` measured it.

### V10

- Call: `GET /v1/me/subscriptions`.
- Cells over 100 ms: warm, every request: "180-200 ms on every request at this volume"; the first request after a hub start 180.8 to 182.4 ms, after a new platform log entry 179.9 to 199.6 ms.
- Volume: the volume data set of #1300 (work VM with 4 CPUs).
- Measured: 2026-12-15 by #1300, which names it a separate violation.
- Repair: none yet.

### V11

- Call: `GET /v1/me/subscriptions/summary` of 200 subscriptions over 90 days (72,200 rows).
- Cells over 100 ms: the computation the route runs inside the request (`agent_hub.subscriptions.summary.compute`) alone, three runs each; the route was not measured end to end.
- In a small process: 0.45 to 0.47 s after #1354 (0.99 to 1.31 s before).
- With 50,000 more heap objects: 0.46 to 0.53 s after (0.78 to 1.03 s before); with 200,000 more: 0.49 to 0.52 s after (0.70 to 1.06 s before).
- Measured: by #1354 (merged 2026-12-16), in a test process.
- Repair: none yet; #1354 made it faster and kept the test's bound of 2.5 s, a place of ADR-1191 section 9.
- #1403 measured the route end to end for a caller with two own subscriptions at the volume of `tests/platform/hub/models/test_subscription_summary_program_timing.py`, the slowest of 20 single requests per run, work VM with 4 cores and 8 GiB.
- That volume: 300,000 sessions, 2,000,000 decisions, 500,000 limits, 2,000,000 observations, 100,000 records of other owners with their readings, 2.88 million samples of 1,000 of them, the caller's records with 90 days of samples.
- On the base of #1403 (f0949e4, three runs): 51.3, 22.8 and 23.3 ms without a course, 46.0, 33.8 and 36.0 ms with the page's course of 24 hours; its read of the caller's samples (`history.own_rows`, 24 hours) 4.0, 3.2 and 2.8 ms.
- With #1403 (3668aa3, which adds the row of the second agent program with its verdict and its samples, three runs): 33.5, 47.9 and 26.3 ms, 47.7, 61.1 and 100.5 ms, and `history.own_rows` 4.1, 2.9 and 3.3 ms (with the families' logins 3.2, 3.0 and 7.0 ms).
- The samples before the span come through the partial indexes `credential_owner_subscription` and `credential_owner_primary`, never a read of the whole hub.credential (the plan check of that test); at ab94353 a filter `kind = ANY(...)` fitted neither index and `history.own_rows` took 13.2 to 22.6 ms.
- The one request of 100.5 ms with the course came in the third run of 3668aa3; 60 further requests with the course gave a median of 29.8 ms and a slowest of 63.3 ms (the base 26.5 and 53.4 ms), none over 100 ms: the read in the transaction took 14 to 25 ms of the slowest of them and the computation 3 to 4 ms; the cause of the one request is not examined further.
- These figures do not touch the case of 200 subscriptions over 90 days above.
- On develop e1de2001 (platform-runner job 155277075468) the owner measured the first request with the course at 112.4 ms and the next at 45.4 ms; #1654 examined it at the same volume (work VM with 4 cores and 8 GiB, PostgreSQL 16 in Docker, three runs on 2fd75332).
- Its first request: 23.3 ms in the test, of which the hub's own measure (ADR-1191 section 2, around the hub's ASGI stack) was 13.1 ms, and the test client's check of the answer's JSON schema 9.3 ms; the second request: 12.5 ms in the test, 11.6 ms at the hub, 0 ms of the client's check.
- The cause: the client checks each answer text once (`Contracts.validate_text`), and at the test's fixed clock the later answers repeat the first one's text, so only the first request carried the check; it was inside the test's timer, not inside the hub.
- The hub's own extra of the first request, 1.5 ms, is the read log's first row of the key (`agent_hub.http.readlog`: one append to `hub.audit` and its commit), which stays measured; no statement of the request took more than 2.6 ms in the first and later requests, and PostgreSQL logged none over 15 ms during the timed calls.
- With #1654 the client's checks of every timed call run right after its timer (`contracts_after`, `tests/platform/hub/contract_checks.py`), every call stays timed, and the test also times the hub's first summary request, which it made untimed before.
- After #1654 (same VM, runs on 2fd75332 with the change): the first request with the course 13.2, 15.2 and 15.4 ms, the slowest of its 20 requests 18.7, 15.5 and 16.7 ms; the hub's first summary request 22.5, 20.5 and 29.5 ms, the next 9.3, 14.0 and 16.9 ms.
- The hub's first summary request is slower because the pool connection runs each of its about 25 statements for the first time (each 2 to 5 times slower once, 11.8 ms of reads against 4.9 ms) and the read log writes the key's first row; it stays measured, and on the slower CI runners it has not been measured yet.
- State: the call of this test was not over 100 ms at the hub in any run of #1654; the entry stays a violation for the case of 200 subscriptions over 90 days above.
- #1999 (the hub's verdict of the subscription records an organization owns, ADR-1892) measured the route with `tests/platform/hub/models/test_org_subscription_timing.py`: 120 subscription records an organization owns, each released for its sessions with a reading (`COUNT`), 20 single calls each, the first included, the test client's contract checks after the timer.
- Measured on 2026-12-22 by #1999 at head e852b199 (the test file is unchanged since), on a work VM with one core and 2 GiB and a local PostgreSQL 16, one run.
- The slowest single `GET /v1/me/subscriptions/summary` 30.6 ms (the others about 18 to 21 ms); the slowest single `agent_hub.models.access.decide` of a session start 14.6 ms (the others about 10 to 13 ms); the slowest single statement of 1,188: 6.7 ms, the pool's connection reset, no query of the change.
- The access decision is a function, not a route, and has no entry of its own in this file, so its figure stands here.
- The verdict of the 120 records took about 9.6 ms cold and about 1 ms warm; #1999 adds one statement per read (`org_row`) and no work per record.
- These figures are of a work VM, not of CI, and do not touch the case of 200 subscriptions over 90 days above; the entry stays a violation for that case.

### V14

- Call: `GET /v1/me/attention/summary` at the volume of `tests/platform/hub/models/test_subscription_summary_program_timing.py` named in [V11](#v11).
- Cells over 100 ms: warm, the slowest of 20 single requests: 127.3 ms on develop 1ae552d, in the one run #1403 made there.
- Measured: 2026-12-16 by #1403, through the hub's application in a test process on a work VM with 4 cores.
- On the base of #1403 (f0949e4, three runs): 33.7, 65.8 and 22.7 ms; with #1403 (ab94353, three runs): 36.2, 28.5 and 32.6 ms.
- The cause of the request over 100 ms is not examined; #1403 changes nothing that would repair it, and the later runs without one are no proof that the call holds.
- Repair: none yet.

### V12

- Call: `GET /v1/orgs/{org}/session-starts`, as a member who reads the scene's workgroup (its 200 tasks of the newest activity).
- Cells over 100 ms: warm in runs 9 to 11 of the volume test of #1382 and on fresh connections in run 10 (the runs below); in run 9 (head 65aabb8) the slowest request ran 26 statements in 83.0 ms, one of them the page's read of the listed tasks (`SELECT l.pinned_at, ...`) 62.3 ms, against 6.9 ms in run 8.
- Volume test run 8 on 65aabb8 (the declared page, asserted): 0 of 20, 81.0 ms, 10.1 ms / 0 of 5, 41.9 ms, 8.1 ms.
- Volume test run 9 on 65aabb8: 2 of 20, 170.9 ms, 62.3 ms / 0 of 5, 55.5 ms, 10.7 ms.
- Volume test run 10 on 539a5dc (listed, 370 warm requests): 20 of 370, 127.8 ms, 13.3 ms / 1 of 5, 130.8 ms, 9.3 ms; its slowest warm request ran 20 statements in 29.5 ms, so about 98 ms lay outside them.
- Volume test run 11 on 539a5dc: 7 of 370, 161.5 ms, 56.1 ms / 0 of 5, 49.0 ms, 9.8 ms; its slowest warm request ran 26 statements in 77.1 ms.
- Read on no rows in the volume test's scene: `pr_link` (three reads per listed task), `task_key`, `task_mode`, `monitor`, `work_log`, the reader's `task_pin`, `operation` and `agent` (production has rows, how many is not known here); the reads are per-task index probes for each of its 200 tasks and point lookups.
- Measured: 2026-12-16 by #1382, the volume test runs above, on the declared scene (every call on objects of its own, this page restored and asserted before each request).
- Before: 1,000 requests, median 31.3 ms, p99 47.4 ms, slowest 50.9 ms, measured by #1300 (merged 2026-12-15) on its scene, as the entry M6 (held) until run 9.
- The volume test's runs 1 to 7 read a page that led with the tasks V7 had just created, as the org's founder, not the declared scene, so they are no evidence, either way: run 1 1 of 20, 101.3 ms; run 2 0 of 20, 48.6 ms; run 3 0 of 20, 33.9 ms; run 5 2 of 370, 111.6 ms; run 6 0 of 370, 84.5 ms; run 7 1 of 370, 115.7 ms (warm).
- Not known: whether its requests over 100 ms are the code or the machine (run 9: about 88 ms of the slowest outside its statements, its machine's baseline twice run 8's; run 10: about 98 ms outside them, no statement over 14 ms); a run on a dedicated runner decides.
- Repair: none yet.

### V16

- Call: `GET /v1/workgroups/{wg}/tasks`; with `query` (`parent = <task>`) and `order=rank` it is the children of a task, the read of the task page (`limit=10`) and of its full list (`limit=200`, WM-08).
- Cells over 100 ms: warm, the children of a task, 3 of 12,003 requests in the measurement below (#1395, WM-08): 232.0 ms and 115.9 ms on the page of 200, 126.0 ms on its next page.
- Until #1447 this entry was M7 (held): the page of 50 without `query` had no request over 100 ms in #1300's measurement and in the volume test's runs 8 to 11 below, and it still had none there.
- The volume test reads the route without `query` and `order=rank`, so its runs do not measure the read of a task's children, and they do not decide this entry's state.
- Since WM-11a (#1991) the web client's task overview sends this route and the counters ([M56](#m56)) the hub part of a query a person types, with `tz`.
- Those are the trees of ADR-906 §6 within their bounds, which the agent tool sends since WM-10, under the timeout `STATEMENT_TIMEOUT_MS` that ADR-906 §6 names an open place under E-87.
- WM-11a adds no route and changes no statement; it did not measure these trees through the served hub, so no figure here covers a request with `query` beyond the children of a task.
- The page of 50 (`limit=50`): 1,000 requests, median 15.3 ms, p99 23.4 ms, slowest 27.2 ms.
- Measured by #1300 (merged 2026-12-15).
- The volume test of #1382 listed this call as the violation V13 from 2026-12-16 until its sixth round: its runs 1 to 7 read a page of tasks V7 had just created (25 of 50 in runs 1 to 3, all 50 in runs 5 to 7), without the copies' histories, so they are no evidence for this entry, either way.
- Their figures, warm / fresh: run 1 1 of 20, 144.4 ms (a `COMMIT` of 121.2 ms) / 0 of 5, 33.0 ms; run 2 0 of 20, 26.3 ms / 0 of 5, 24.3 ms; run 3 0 of 20, 25.4 ms / 0 of 5, 17.4 ms; run 5 0 of 370, 30.0 ms / 0 of 5, 30.0 ms; run 6 0 of 370, 17.0 ms / 0 of 5, 24.7 ms; run 7 0 of 370, 88.2 ms / 0 of 5, 27.3 ms.
- Volume test run 8 on 65aabb8 (the declared page, asserted), warm / fresh: 0 of 20, 19.5 ms, 3.4 ms / 0 of 5, 23.9 ms, 3.8 ms.
- Volume test run 9 on 65aabb8: 0 of 20, 27.8 ms, 4.0 ms / 0 of 5, 33.8 ms, 5.9 ms.
- Volume test run 10 on 539a5dc: 0 of 20, 31.9 ms, 3.5 ms / 0 of 5, 30.2 ms, 5.7 ms.
- Volume test run 11 on 539a5dc: 0 of 20, 24.4 ms, 3.3 ms / 0 of 5, 27.6 ms, 4.2 ms.
- Read on no rows in the volume test's scene: `pr_link` (three reads per listed task), `task_key`, `task_mode`, `monitor` and `work_log` (production has rows, how many is not known here); the reads are per-task index probes for each of its 50 tasks and their child tasks.
- Runs 8 to 11 read the declared page at a volume like production's (the newest copied tasks, each with the template's history, asserted) and had no request over 100 ms in either cell.
- Run 1's one request over 100 ms (144.4 ms, a `COMMIT` of 121.2 ms) is no evidence for the page of 50: it read a page of 25 tasks V7 had just created and 25 copies, not the declared page, on a machine slow overall.
- The children of a task, measured by #1395 as #1393 (WM-07) measures, each of its three points checked for this call:
  - The hub is the served one (`agent_hub serve` of `scripts/hub_test_server.py`, `agent_hub.cli.build_server`), so its start ends with `freeze_start_heap` (ADR-1300); in the nine series with a probe of the garbage collector in the hub process, every full collection over 10 ms fell into the start (up to 40 ms, the last the one `freeze_start_heap` runs) and none into the series.
  - The times are the hub's own (`hub.request ... ms=` of `agent_hub.http.timing`, around the app's ASGI stack), not a test client's.
  - The statistics after the restore: the measurement ran `VACUUM (ANALYZE)` and `CHECKPOINT` before its series, the steady state of a production database, which has its statistics from autovacuum and no bulk load just before.
  - It ran them as the superuser of the test cluster, which PostgreSQL does not skip for a table of another owner (the tables belong to the database's owner role, the hub connects as its writer role); in the measured database all 84 tables of schema hub with rows carried a `last_analyze`, and `pg_stats` held the columns of `hub.pr_link`.
- Each series is the first use of the call after a hub start on the restored, settled volume data set of #1395's volume lane (an epic with 500 stories in a workgroup of 5,000 tasks), 1,000 sequential requests from a browser of the volume lane, the first request counted; work VM with 16 CPUs, 2026-12-16.
- The page of 200 (`limit=200`), eight series: 0 over 100 ms in six; one over 100 ms (232.0 ms) in one series and one (115.9 ms) in another; the first requests 34.5 to 42.9 ms; medians 26.4 to 34.0 ms, p99 37.7 to 51.7 ms.
- The next page of 200 by the cursor, three series (each after the first page of the hub's start, 37.6 to 40.6 ms): 0, 0 and 1 over 100 ms (126.0 ms); medians 27.9 to 32.5 ms.
- `limit=10` (the task page), one series: 0 over 100 ms, the first request 28.3 ms, median 18.6 ms, slowest 51.5 ms.
- 232.0 ms and 126.0 ms, in the first series without probes: no statement of the hub over 100 ms (`hub.statement`); the 232.0 ms grew in the database (124.0 ms instead of about 17 ms) and outside it (108 ms instead of about 13 ms), and a request of another route beside it took 75 ms in the database instead of 8 ms.
- 115.9 ms, in a series with probes: no statement over 40 ms (PostgreSQL's `log_min_duration_statement`, which logs a slow `COMMIT` too), no garbage collection of the hub, and a stall of the whole work VM of 26 ms, measured by a separate process 23 ms before the request ended.
- The same VM showed single disk syncs of up to 104 ms during the series; the series with such syncs and no stall stayed under 100 ms.
- Control, the same method on `GET /v1/me/github-identities` (a route #1447 does not change), three series: 0 of 3,000 over 100 ms, the first requests 62.5 to 86.2 ms, medians 7.3 to 9.2 ms; a route of 8 ms absorbs such a stall, a read of 30 ms does not always.
- The page of 200 before #1447: median 47.6 ms, 256 of 1,000 over 50 ms; three reads of `hub.pr_link` per row of `TASK_COLUMNS` scanned the table (inside a subquery the planner estimates a task's links as the average over all tasks).
- That was 25.2 ms of the 200-row statement; #1447 reads the links once for the page (`agent_hub.sessions.rows.pr_links_join`).
- #1608 adds the filters `work_state` and `done_today` (the tasks closed since the start of the reader's day), measured in [M56](#m56) on head 4907dec at 40,000 and at 100,000 tasks in the workgroup, the page of 50, 1,000 warm requests and 20 on fresh connections each.
- At 40,000 tasks with `work_state` (each of five values): medians 4.7 to 5.2 ms, slowest 5.8 to 8.5 ms, fresh at most 17.5 ms; with `done_today=UTC` median 3.9 ms, slowest 5.7 ms, fresh at most 13.5 ms.
- At 100,000 tasks with `work_state`: medians 4.7 to 6.3 ms, slowest 6.4 to 10.0 ms, fresh at most 14.8 ms; with `done_today=UTC` median 4.6 ms, slowest 7.9 ms, fresh at most 14.4 ms; 0 of 12,240 over 100 ms at both volumes.
- The read with `done_today` took at most 0.8 ms at 40,000 and 1.0 ms at 100,000 tasks, also in the generic plan of the prepared statement ([M56](#m56)); these figures do not change this entry's state, which rests on the children of a task.
- Requests of 101.8 to 112.3 ms measured earlier were the measurement's own: a series beside the browser's load of the big task's page, and checkpoints forced by the restore's write-ahead log during the series; the series above ran on the settled database.
- Measured: 2026-12-16 by #1395 (WM-08), the series above, on the statement #1447 carries.
- Not known: whether its requests over 100 ms are the code or the machine (none of its statements over 100 ms, the time grew inside and outside the database at once, a stall of the work VM beside one of them); a run on a dedicated runner decides.
- Repair: none yet; #1447 makes the page of 200 faster (median 47.6 ms before, 26.4 to 34.0 ms after).

### V17

- Call: the routes of auto-fix and the device's pr-watch, `GET /v1/orgs/{org}/pulls/auto-fix`, `PUT /v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix`, `GET /v1/device/fix-orders`, `POST /v1/device/fix-orders/{id}`, `GET /v1/device/pr-watch` and `POST /v1/device/pr-watch`.
- Volume: that of `tests/platform/hub/autofix/test_autofix_timing.py` (50 repositories with 1,000 pull requests each, 500,000 changes, about 303,000 task links, 220,000 rows of `hub.pr_fix`) and of `tests/platform/hub/automerge/test_read_reasons_watch_timing.py`; 200 requests per route after 20 not counted.
- Cells over 100 ms: warm, `GET .../pulls/auto-fix` of 50 pull requests 5 of 200 (105.1 to 190.9 ms), `GET /v1/device/fix-orders` 4 of 200 (120.9 to 191.9 ms), `GET /v1/device/pr-watch` 3 of 200 (108.1 to 132.9 ms).
- `POST /v1/device/fix-orders/{id}`: the repeated hand-over 4 of 200 (119.9 to 375.2 ms), `taken` 5 of 200 (143.3 to 247.1 ms), `lost` 3 of 200 (100.4 to 187.9 ms), `refused` 2 of 200 (110.5 to 184.7 ms), and the first hand-over at least 2 of 200 (the message cut the rest; among them 191.5 ms).
- `PUT .../auto-fix`: at least 9 of 200, the nine the message shows from 118.4 to 214.5 ms (the message cut the rest).
- `POST /v1/device/pr-watch`: the run's message, which pytest cut in its middle, shows no figure of its own, so its count is not known.
- `GET /v1/device/pr-watch` of the second test: 114 to 125 ms.
- Measured: 2026-12-17 in GitHub Actions run 50105205581 of `platform-runner` on staging fa7047f, parts 15/18 and 18/18 of the job `timing` (PostgreSQL 16 in Docker on the runner), the figures from the test's failure message in route order; the read of one pull request held there (slowest 76.5 ms, median 8.0 ms), and the setup of the same part had two single `COMMIT`s of 157 and 215 ms.
- Cause: every signed request waited for one flush of the write-ahead log for its nonce (`agent_hub.http.nonces`), a read for that one alone and a write for a second one, its own; a stall of the runner's disk put a single request over the bound.
- Measured by #1499 on a work VM with 4 cores, PostgreSQL 16 in Docker behind its published port on a device-mapper `delay` device (3 ms per write, 10 ms per flush: a synchronous commit 14 ms, one without the wait 0.15 ms), slowest, p99 and median of 200 requests per route.
- Before #1499 (develop 250e7d1): `GET .../pulls/auto-fix` of one pull request 29.0, 29.0 and 25.6 ms, of 50 30.3, 30.0 and 25.6 ms, `PUT .../auto-fix` 63.0, 59.0 and 44.9 ms, `GET .../fix-orders` 27.2, 27.1 and 24.1 ms, `GET .../pr-watch` 39.7, 38.9 and 25.3 ms, `POST .../pr-watch` 50.6, 46.2 and 42.3 ms, `POST .../fix-orders/{id}` up to 64.1 ms.
- With #1499: the same 12.5, 12.4 and 8.2 ms, 14.1, 13.7 and 9.9 ms, 48.5, 46.0 and 28.4 ms, 15.7, 14.6 and 10.6 ms, 16.4, 15.4 and 11.4 ms, 46.8, 41.5 and 26.5 ms, up to 51.0 ms: a read waits for no flush, a write for exactly one.
- On the work VM's own disk (a flush well under 1 ms) the figures before and with #1499 are the same within the run's spread, slowest of each route 5.8 to 18.2 ms before and 6.6 to 19.7 ms with it.
- With #1510 (on #1499, the same bench and tests): `GET .../pulls/auto-fix` of one pull request 10.8, 10.2 and 5.5 ms, of 50 13.2, 11.2 and 7.1 ms, `PUT .../auto-fix` 34.0, 33.6 and 21.2 ms, `GET .../fix-orders` 11.7, 10.5 and 5.8 ms, `GET .../pr-watch` 14.4, 13.4 and 8.5 ms, `POST .../pr-watch` 36.4, 33.1 and 19.8 ms, `POST .../fix-orders/{id}` up to 43.7 ms.
- Repair: #1499 (merged on 2026-12-17) for the flush of the nonce, #1510 (open on 2026-12-17) for its four round trips and the delete beside every request, #1679 (open on 2026-12-18) for the flush of an outcome or setting that changes nothing.
- A lock wait of `POST /v1/device/pr-watch` (#1656: `SELECT ... FROM hub.pr_link ... FOR KEY SHARE` 2,994.9 ms, behind a test that held the job's transaction 3 s): the job `contexts.pr_watch_untold` held every link past the bound `FOR UPDATE` from its re-read to its one commit, so a report of one link waited for the audits of all the others.
- Measured by #1669 at the hub (the timer of the auto-fix timing test, ADR-1191 section 2) on a work VM with 4 cores, PostgreSQL 16 on 127.0.0.1:55432, a report of the first link right after the pass locked it.
- On `develop` 2c4f35f the request took 13.6 ms beside a pass over 21 links, 34.7 ms over 101 and 118.9 and 127.5 ms over 401 (its `FOR KEY SHARE` 106.9 and 116.8 ms).
- With #1669, where each link is a transaction of its own, 10.4, 11.3, 14.1 and 11.9 ms, and in `tests/platform/hub/contexts/test_untold_pass_timing.py` (401 links, five passes) slowest 8.6 and 11.0 ms in two runs, no `hub.statement` line.
- Repair of that lock wait: #1669 (open on 2026-12-18); the pass itself takes longer (616 to 637 ms over 401 links instead of 124 to 134 ms), outside any request.
- The restart check of `POST /v1/device/pr-watch` (`agent_hub.contexts.watch._may_restart`, statement 6bb084a05aac, [A1](#a1)): in production on 2026-12-19 37 times over 100 ms, slowest 989.6 ms.
- On a work VM with 1 core (#1851, 2026-12-22, per task 400,000 audit rows of other actions) its audit part took up to 70.7 ms on develop and at most 0.2 ms with #1851's index `audit_task_rare` (`_RESTART_FACTS`); repair: #1851.
- A fix-order outcome or a setting that changes nothing (#1679): a repeated `handed`, any outcome of an order that is no longer open and the setting a pull request has already.
- They took the pull request's decision row and the order `FOR UPDATE`, a write of the transaction, so their commit waited for one flush of the write-ahead log although nothing changed; #1679 answers them from a read without a lock.
- Measured by #1679 at the hub (the timer of the auto-fix timing test) at its volume, 200 requests per cell after 20, on a work VM with 4 cores.
- The disks: PostgreSQL 16 on a device-mapper `delay` device (3 ms per write, 10 ms per flush: a synchronous commit 13 ms) and on the VM's own disk.
- The figures: slowest, p99 and median in ms, then transactions with a write per request (the replay nonce's, which waits for no flush, included), statements and the time of the request's COMMITs (median).
- Repeated `handed` on the slow disk: 31.4, 31.1, 19.1 before, 6.1, 6.0, 3.7 after; 2 transactions with a write before, 1 after (the nonce's); 21 statements before, 16 after; COMMITs 13.8 ms before, 0.19 ms after; on the own disk 7.1, 7.0, 4.9 before, 5.2, 5.1, 3.7 after.
- `taken` of an order that is no longer open on the slow disk: 29.7, 29.3, 18.6 before, 4.7, 4.6, 3.4 after; on the own disk 7.6, 6.7, 5.0 before, 5.0, 4.7, 3.0 after; the same transactions and statements as the repeated `handed`.
- `PUT .../auto-fix` with the setting it has on the slow disk: 38.6, 33.3, 19.1 before, 6.9, 5.7, 4.3 after; 2 transactions with a write before, 1 after; 21 statements before, 17 after; on the own disk 8.5, 8.2, 5.8 before, 5.4, 5.2, 3.9 after.
- Unchanged by #1679, one necessary durable commit each: the first `handed` (slow disk 33.1, 32.9, 20.1 before, 30.7, 30.7, 19.0 after).
- Likewise a `PUT .../auto-fix` that changes the setting (95.9, 37.6, 19.1 before, 32.8, 30.0, 19.3 after; the 95.9 ms request's COMMIT took 90.7 ms, a flush of the disk).
- Likewise `POST /v1/device/pr-watch`, which writes the time of every report it receives (`checked_at`, `polled_at`; 32.6, 30.8, 18.9 before, 29.7, 20.5, 18.1 after).
- Since #1689 (auto-merge's hand-over to the hub's merge executor, ADR-1660 section 3) `POST /v1/device/pr-watch` reads `Link.handed` with the link's state row (`hub.auto_merge_state.handed`, migration `20261219082642_auto_merge_handed`), no statement of its own; work VM with 4 cores, PostgreSQL 16, slowest / p99 / median in ms.
- With 50 candidates, three runs each: #1682 without the hand-over 156.7, 154.0, 127.9; 159.7, 155.4, 127.2; 159.4, 156.7, 127.4; with it (#1689 at fbdea05) 151.9, 147.7, 127.4; 157.0, 155.6, 127.1; 154.4, 149.1, 127.0 (a fourth run 271.6, 206.3, 127.1, its outliers not repeated in the three others); the call stays over 100 ms as before (#1707).
- With 50 candidates whose device attempts are all pending (the hand-over off, every link `merging`), runs of #1682 and of #1689 in turn: #1682 134.0, 126.7, 129.2 (medians), #1689 135.1, 125.4, 126.5.
- Without pending attempts in the same rounds: #1682 131.8, 127.5, 127.2 and #1689 144.5, 128.6, 126.8 (the first round's 144.5 in a slow phase of the machine, in which #1682 also rose from 127 to 134); slowest and p99 of all of them between 146.7 and 184.5 on both.
- With 50 candidates, 25 of them finished and of a repository of the executor's mandate, at #1689's head: at most two hand-overs per report (`HAND_OVERS_PER_REPORT`, every try counted), the freeze and the live requests on the report's pull requests read once per report (a held pull request is not tried).
- A link taken back during a freeze is not decided again while its head stays; the repository and base are read with the kept facts, and the executor's requests of all handed attempts in one statement per report.
- A report with a handed link runs one statement more than develop, the executor's requests of its handed attempts (`_EXECUTED_MANY`), also while the hand-over is off (a drain); a report without one (every report while the executor never handed anything) runs develop's statements and no more; a request the report read as marked costs no stop statement.
- Two rounds against develop d4e00c1, medians: develop's own report of 50 waiting candidates 123.6 and 126.6; the hand-over off (the device carries the attempts out) 124.3 and 123.8; on, the 25 handed and waiting for the executor 126.8 and 126.7; on during a freeze 126.5 and 124.8; on with the 25 pull requests held by another live request each 126.9 and 126.9.
- Slowest and p99 of all of them between 150.0 and 218.2.
- At 802c603 (the executor's requests read only while the hand-over is on): develop 123.6 and 123.0, off 124.1 and 129.5, on 126.8 and 126.4, frozen 123.8 and 127.6, held 125.9 and 128.1, slowest and p99 between 147.7 and 255.8.
- Before the one read of the executor's requests and of the live requests (at 111ebb6): develop 126.6 and 127.1, off 124.8 and 125.0, on 130.1 and 130.6, frozen 124.1 and 123.3.
- An earlier round without the freeze rules measured the freeze at about 11 ms above develop's report, because the frozen links were decided again at every report; they now stay as they are while the freeze holds.
- With the hand-over on, 35 reports each after 5 warm ones: a report that hands an attempt over 34.7, 11.7, 8.9; one that stops and marks a running handed request 11.0, 9.4, 7.1; one whose pull request is busy and waits its one lock timeout of 20 ms 38.7, 38.2, 36.6.
- Since #1751 the report decides the hand-over per workgroup (ADR-1316 D-7, `constraints.JUDGED`, one statement per report for every workgroup of its links, [M60](#m60)) and per organization (`merging.policy.hand_over_orgs`, the merge writer's organizations read once per report from memory, no statement).
  It stops a handed attempt whose workgroup is no longer judged or whose organization is no longer writable with the same reads.
- Measured by #1751 on develop a804f71 and at its head (bca54e6 with the ADR text of the next commit, the same code), one 4-core work VM (aarch64), PostgreSQL 16 in Docker, slowest / p99 / median in ms of 200 reports after 20 warm ones.
- The 50-candidate report of `tests/platform/hub/automerge/test_read_reasons_candidates_timing.py` itself (the hand-over off, its repository outside the mandate): develop 216.9 / 193.0 / 141.5, head 213.2 / 186.8 / 141.6.
- The same report with the hand-over on, its pull requests renamed into the mandate and 25 of them with finished kept facts (22 handed, 3 stopped by unclear refusals of the queue on both sides).
- There: develop 166.6 / 161.6 / 135.3 and 211.4 / 175.7 / 134.8; head with the workgroup judged 168.0 / 164.2 / 134.4 and 214.2 / 169.5 / 135.1; head with the workgroup unjudged (passed verdicts, then still the device's way; since WP-29a such a link waits `constraints_unjudged`) 165.4 / 154.7 / 131.7.
- The first report after 22 handed requests lose their ground, each sample from the same restored scene outside the timer: develop's stop by the hand-over ending 205.4 / 204.9 / 127.1; at the head by the hand-over ending 251.7 / 204.9 / 126.5; at the head by a dispute of the workgroup's row (no longer judged) 204.8 / 204.4 / 125.8, and 201.8 / 204.6 / 128.8 over 50 samples.
- No median lies more than 1.7 ms above develop's of the same case (the run-to-run spread of one side is larger), and the stop by a dispute costs what develop's stop costs; the slowest request varies between runs of the same side (166.6 and 211.4 ms on develop), and the call stays over 100 ms as before: V17 stays a violation, not worsened by #1751.
- The measurement is a test outside the repository on the seed of `reasons_timing.py` (`prepare`), not committed.
- #1751 measured the report on the merge hand-over over 100 ms: 213.2 ms with 50 candidates, 214.2 ms with 25 finished links handed to the executor, 251.7 ms stopping 22 handed links.
- Cause, found by #1794: three statements per link that PostgreSQL plans at every execution, prepared or not (`automerge.store._LINKS` about 1 ms to plan and 0.05 ms to run, `contexts.watch._UNTOLD` about 0.3 ms, twice), and about eight more round trips per link.
- #1794 reads the scopes, stores the watch rows, locks the auto-merge states and reads the links of all of a report's items in one statement each (`contexts.watch._batch`, `automerge.store.prefetch`), compares `untold` once per workgroup at the report's start and end, and appends the report's audit rows in one append (`audit.chain.held`).
- A link the report names twice and the links of a task the report may start a main session for still go item by item.
- Measured by #1794 on a work VM with 4 cores and PostgreSQL 16 in Docker behind its published port, as GitHub's runners run it (0.075 ms per round trip), with `tests/platform/hub/automerge/test_read_reasons_candidates_timing.py` and `test_handover_report_timing.py`, 200 reports per case after 20, slowest / p99 / median in ms.
- On develop 7e5ea84: 50 candidates 222.6, 221.0, 164.9; 25 handed 203.9, 181.7, 159.6; 22 stopped 236.1, 236.0, 208.3; all 600 reports over 100 ms.
- With #1794 at ff027bf: 50 candidates 20.5, 20.4, 12.2; 25 handed 15.1, 14.9, 12.9; 22 stopped 36.8, 36.1, 31.8; none of the 600 over 100 ms.
- Since WP-29a (#1938, RG-04) the report orders no device to merge: a finished link the hub cannot hand to its executor waits `executor_unavailable`, `out_of_scope` or `constraints_unjudged` (`automerge.store._not_handed`), with no statement of its own beside the report's one read of the judged workgroups.
- Measured by Review 1 of #1938 on develop 97075b4 against the head d2ce784 (with `_settled`, `_settle`, the stamp of `_write` and `_unhandable` of d3aaeaa), one 1-core work VM, PostgreSQL 16, slowest / p99 / median in ms of 200 reports after 20 warm ones.
- The scene: the 50-candidate report of `reasons_timing.py` (`prepare`) with 25 finished candidates and the hand-over off; on develop they are ordered to the device (`merging`), at the head they wait `executor_unavailable`.
- Steady (each report after the first decides nothing new): develop 100.9 / 20.5 / 12.5, one report over 100 ms; head 62.7 / 27.7 / 12.3, none over 100 ms.
- The facts rebuilt before every report (a new build, so the head decides the waiting links anew): develop 66.0 / 41.0 / 13.0, head 60.2 / 30.3 / 13.7.
- The states reset outside the timer before every report, so every report decides the 25 anew: develop 71.8 / 26.7 / 20.7, head 66.7 / 32.1 / 21.1.
- The head does not make V17 slower: its medians are within 0.7 ms of develop's and its slowest reports are below develop's in every case; its p99 is higher in two cases (27.7 against 20.5 and 32.1 against 26.7 ms) and lower in one (30.3 against 41.0 ms), all far below 100 ms.
- Earlier figures of #1938 at 98d0bca and ab9f92d, before d3aaeaa changed the report path, are superseded by these; among them Review 2 at ab9f92d found the reports over 100 ms on both sides in the report's durable `COMMIT` (develop 1 of 11,400, 107.8 ms with a `COMMIT` of 130.1 ms; head 2 of 10,800, 166.0 and 151.5 ms with `COMMIT`s of 145.9 and 134.1 ms).
- Review 2 of #1938 at d2ce784 measured the steady report alternately, 1,600 reports per side: the head 2 over 100 ms (147.7 and 178.5 ms), develop none; with a new build before every report the head's median about 0.9 ms above develop's.
- Final measurement of #1938: the code of its head ad20f27 (the later commits change only texts) against develop 97075b4, alternately in four rounds per side (head, develop, head, ...).
- Each round is a new seed of the same scene with 25 finished candidates and the hand-over off, 400 reports per mode after 20 warm ones: 1,600 reports per side and mode, one 1-core work VM, PostgreSQL 16, every statement over 20 ms logged with its report.
- Same build (steady), slowest / p99 / median per round: head 20.9 / 16.1 / 8.40, 21.3 / 18.3 / 9.13, 17.2 / 16.6 / 8.71, 16.7 / 16.1 / 8.46; develop 21.2 / 16.2 / 8.43, 16.8 / 16.0 / 8.41, 24.0 / 18.5 / 9.28, 16.8 / 16.5 / 8.47.
- A new build before every report: head 19.3 / 17.2 / 9.34, 20.6 / 19.2 / 10.49, 22.1 / 17.3 / 9.50, 20.8 / 17.3 / 9.38; develop 28.5 / 17.1 / 8.60, 21.4 / 17.6 / 8.49, 21.8 / 17.1 / 8.45, 19.4 / 16.3 / 8.51.
- No report over 100 ms on either side in either mode (0 of 1,600 each), so no statement of a slow report was logged; the two slow head reports of Review 2's run did not occur here, and with their statements unlogged their cause is not established.
- With a new build before every report the head's median is 0.8 to 1.9 ms above develop's: develop leaves its 25 ordered links `merging` and decides none of them again, while the head decides the facts of its 25 waiting links anew on every new build (in memory; a wait whose row stays as it was writes nothing and costs no statement).
- V17 stays an open violation on develop, and #1938 does not repair it; #1959 repairs it after the owner's decision on the durability of the report's commit.
- Cause, found by draft #1959: the report's durable `COMMIT` waits for a flush of the write-ahead log that stalls; the repair is #1959, which awaits a person's decision on the durability of that commit.
- The measurement is a test outside the repository on the seed of `reasons_timing.py` (`prepare`), not committed, like #1751's.
- On develop 82805c81 (platform-runner run 50408601991, job 155529333298, GitHub's runners) one of the five reports of `tests/platform/hub/contexts/test_untold_pass_timing.py` took 121.9 ms beside the pass.
- Cause: every pass after the first still took each of the 401 links past the bound `FOR UPDATE` in a transaction of its own, found its reason audited and committed: 403 durable commits per pass that wrote nothing but row locks, and a report of a link waited for the flush of such a commit beside the flushes of all the others.
- #1725 leaves the links whose reason is audited already out of the scan (`watch.untold_scan`), so such a pass locks no link; a link not found audited is decided under the audit lock and its row's lock as before.
- The scan's check is one grouped read of the newest `untold` audit per link and reason of the scanned links (`watch._LAST_AUDITED`), matched with each candidate's time in the hub.
- For each scanned pair of task and link it looks up both columns in the partial index `audit_untold` of migration `20261219012054_audit_untold` (only `pr.conflict` rows of the event `untold`).
- The lookup is a lateral subquery that `OFFSET 0` keeps from being pulled up, so the plan stays one lookup per pair whatever the planner estimates, in a custom and in a generic plan alike.
- `task_id = ANY(...) AND target_id = ANY(...)` instead left the links to a filter that a generic plan (from the eleventh execution on a connection) compares element by element (Review 2 of #1725 measured 153.5 to 157.4 and 408.6 to 413.4 ms).
- That form took 14.2 to 15.2 ms in executions 1 to 10 and 81.8 to 83.7 ms from the eleventh on over 2,001 links with six untold audits each, 35.9 to 38.2 and 482.6 to 496.6 ms over 5,000 links.
- A join of the pairs with the index scanned the whole index once its estimate was off: 1.9 to 6.0 s with 1,500,000 untold audits of other tasks.
- The lookups per pair, on the same data and connection: 12.9 to 15.5 ms over 2,001 links and 32.4 to 36.9 ms over 5,000 links in all 16 executions, about 1,000,000 other audit rows beside them.
- Without that index the reviews of #1725 measured every shape of the check over the bound: `_AUDITED` for all candidates at once (a nested loop of candidates times audits) 100.1 and 103.8 ms over 2,001 links.
- A read by task, which no index of the action serves, took 164.8 to 176.6 ms with 741,202 audit rows on the scanned task.
- A read by organization and target (`audit_org_target`), which the planner took with the organization alone, took 880 to 1,563 ms with 3,000,000 audit rows of other tasks of the same organization.
- The lookups per pair, 401 links, five passes each, one 4-core work VM, `_audited` with its match: 2.4 to 2.5 ms; with 740,000 other audit rows on the scanned task 2.2 to 2.7 ms; then with 3,000,000 rows of other tasks of the same organization (200,000 targets, half of them untold audits) 2.5 to 5.5 ms; then with 2,000,000 rows of other organizations 2.1 to 6.2 ms.
- Every one of these plans looked up `audit_untold` once per pair, 0.07 to 0.09 ms in the database.
- #1735 holds that generic plan in a test of its own, `tests/platform/hub/contexts/test_untold_scan_plan_timing.py`: 2,001 links on tasks of their own with six untold audits each.
- It runs the statement 16 times on one connection with the hub's defaults (5 custom, 6 generic plans) and 16 times with `force_generic_plan`; every execution stays below 100 ms, and the generic plan looks up `audit_untold` by both columns of the pair.
- On one 4-core work VM with PostgreSQL 16 it measured 13.4 to 16.9 ms in all executions of four runs.
- With the statement of 70c6e629 put back it measured 16.3 to 20.0 ms in executions 1 to 10, 80.8 to 90.7 ms from the eleventh on and 82.3 to 95.4 ms forced generic in two runs, and failed on its generic plan (`Index Cond: (task_id = ANY ($1))`, `Filter: (target_id = ANY ($2))`); its times stayed under the bound there, so the plan check is what holds the shape.
- Before and after #1725 on one 4-core work VM with PostgreSQL 16 (WAL read with `pg_walinspect`), per pass after the first over 401 links: durable commits 403 → 0, WAL about 39,300 B → 0 B (the about 700 B left in the window are the report's own commit), links re-read and locked 401 → 0.
  The first pass is unchanged (it audits each of the 401 links in a commit of its own, 807 commits in its window); the report keeps its one commit (`checked_at`); its slowest, p99 and median 16.3, 22.3, 7.5 → 16.2, 24.9, 5.8 ms (the slowest is the first pass's in both).
- #1968 (ADR-1316 P3, the watch's state from the hub's reader) adds no statement per link: `GET /v1/device/pr-watch` joins each link to its reader's row and checks the tie of its pull request to the watching task (`hub.core_pull_task`, a lateral lookup on `core_pull_task_pull`)
  inside the assignment's one statement (`watch._PULL_STATE`) and reads the core repositories once per read for a device of the core organization (`_CORE_REPOS`);
  `POST /v1/device/pr-watch` keeps a named pull request in its two set-based writes of the watch (`_POLLED_MANY`, `_UPSERT_MANY` with `_CORE_PULL`), item by item with the same two statements for one link (`_POLLED`, `_UPSERT`), and the hub's text mark in the statement that keeps the text (`_text`); the report's durable `COMMIT` stays its one commit.
- Measured again after Review 1 (head after 2dbac02, the tie of the seed's links in `hub.core_pull_task`), same machine class and method: `GET` 13.5 / 12.6 / 5.2, the report of one named item 14.6 / 9.6 / 6.8, of 50 named items 19.5 / 19.3 / 11.2, of one link named twice (item by item) with a judgement under the hub's mark 8.0 / 7.9 / 5.6; none over 100 ms.
- Measured by #1968 on one 1-core work VM, PostgreSQL 16 on its own disk, slowest / p99 / median in ms of 200 requests after 20 warm ones, on the seed of `reasons_timing.py`:
  with `tests/platform/hub/contexts/test_pr_watch_pull_timing.py` (core organization set, every link joined to a pull request of the seed) `GET` 22.0 / 20.5 / 4.9, the report of one item naming its pull request 9.3 / 9.0 / 5.9, of 50 such items 19.8 / 19.1 / 10.9.
- The same machine, develop ae85d97 against the head, without a core organization: `GET` of `test_read_reasons_watch_timing.py` develop 12.1 / 6.2 / 4.5 and 36.9 / 32.1 / 5.1, head 14.3 / 12.8 / 5.6 and 21.8 / 12.1 / 8.4; the 50-candidate report of `test_read_reasons_candidates_timing.py` develop 20.1 / 20.0 / 10.8, head 21.7 / 18.1 / 9.2;
  none of these requests over 100 ms. V17 itself (the stall of the report's `COMMIT` on GitHub's runners, #1959) is not changed by #1968.
- #2084 (the follow-up of #1968, no `unbound`, the hub's reason `untied`) changes the assignment's one statement of `GET /v1/device/pr-watch` (`watch._ASSIGNED` with `PULL_COLUMNS`);
  measured by Review 2 of #2084 at fb126e2 on one 1-core work VM, PostgreSQL 16, with `tests/platform/hub/contexts/test_pr_watch_pull_timing.py`, 50 requests, slowest / p99 / median 12.9 / 10.5 / 5.0 ms; none over 100 ms.
- Review 2 of #1938 measured `POST /v1/device/pr-watch` over 100 ms in 1 of 11,400 reports (107.8 ms) of the 50-candidate report with 24 finished links decided anew at every report, each time with the report's own `COMMIT` as the slow statement (130.1 ms, `agent_hub/contexts/routes.py` `_device_work`).
- #1959 holds that scene in `tests/platform/hub/automerge/test_decided_report_timing.py`: 24 states removed before each call, so every report writes 24 state rows and 24 audit rows, about 84 KB of WAL.
- Measured by #1959 on develop 97075b4, one 1-core work VM, PostgreSQL 16 with its defaults on the VM's device-mapper disk, 10,000 reports per run after 20, slowest / p99 / median in ms: 139.1 / 32.1 / 16.6, 84.1 / 34.3 / 17.4, 75.8 / 32.9 / 17.7 and 137.3 / 32.2 / 16.7; 2 of 40,000 over 100 ms, both by their `COMMIT` (122.4 and 120.6 ms).
- Cause, found by #1959: the wait of the report's durable `COMMIT` for the flush of the write-ahead log, which on this disk now and then waits behind the kernel's writeback of other dirty data.
- The server logged the 120.6 ms commit itself as 120.5 ms (`log_min_duration_statement`), and the VM's iowait rose by 130 ms in that second, outside any checkpoint (the next began 10 s later); the hub's Python process lost no time (no full collection in that report).
- It does not come from the report's size: the slow reports wrote 77 and 82 KB of WAL, the median report 84 KB, and the 68 reports with more than 200 KB (full-page images after a checkpoint) committed in at most 1.4 ms.
- A smaller transaction, an outbox for the audit rows or a bound on the decided links per report keep one durable commit in the request and so the same wait; only a request that does not wait for the flush avoids it, which the hub does today only for the replay nonce (`agent_hub.http.nonces`), where a lost commit is harmless.
- Repair: not yet; whether the report may answer before its flush (and what it must then keep durable) is a decision of the owner, asked by #1959.

### V18

- Call: `POST /v1/device/central-builds/steps` with a report that moves a build from `judge` to `fetch` (a new row and its audit row).
- Cells over 100 ms: warm, on GitHub's runners in staging run 50105205581 (2026-12-17): 3 of 100 requests, 105.3, 130.5 and 165.9 ms.
- Until #1507 this entry was M11 (held): 100 requests, median 11.6 ms, p99 17.7 ms, slowest 18.7 ms, 0 of 100 over 100 ms, measured by #1419.
- Volume: 200 rules with 10,000 builds in 60,000 rows (production builds a handful of rules), 1,000,000 audit rows.
- Measured: 2026-12-16 by #1419 and 2026-12-17 by #1507 at the hub, from the request handed to the application to the last byte, in the test `tests/platform/hub/centralbuilds/test_routes_timing.py` on a work VM with 4 cores; the runner figures by the staging run above.
- Without the wait for the replay nonce's flush (#1507 measured the same change #1499 brought, same base, same work VM): median 4.78 to 4.23 ms, slowest 8.88 to 9.20 ms on the plain disk; median 24.39 to 15.95 ms on a disk whose flush takes 10 ms, where one of the request's two flushes was the replay nonce's.
- The test seeded a million audit rows without `quiet`, so the server's checkpoint and autovacuum of the seed fell into its measured requests (slowest 85.6 ms on that disk before #1509, 27.1 ms with it).
- Repair: in part #1499 (the replay nonce's flush, see [V17](#v17)) and #1509 (the measurement quiets its seed); a run on GitHub's runners decides.
- #1632 adds the report `published` of an external rule with `digest` and `tag` (one more row and its audit row, as before) and measures it at the same volume, 1,000 of the seeded rows with a digest and a tag.
- #1632 figures, 2026-12-18 on a work VM with 8 cores (warm, plain disk): 200 requests of `steps` (100 `judge` to `fetch`, 100 `published` with digest and tag), median 5.82 ms, p99 11.95 ms, slowest 13.44 ms; `reports` median 4.40 ms, slowest 6.10 ms; 0 over 100 ms.
- #1632, the root cause looked for (the owner's order of 2026-12-18, P1):
  - A report is one transaction with one commit: the device's check and the replay nonce come first (the nonce's commit without the wait for its flush, #1499), then the lock of the builds, the build's newest row, the new row and its audit row, and the one commit that waits for a flush.
  - The route read the build's newest row a second time after the report to tell its executor and device; #1632 hands the row back from the report (`seen`), one statement fewer per request (300 reads of `hub.central_build` for 300 requests instead of 600).
  - Every report takes the transaction lock of the builds (`store.LOCK`), which each pass of the job `centralbuilds.loop` (`store.decide`, no API call) holds to its commit, so a report arriving during a pass waits for it.
    At V18's volume (200 rules in 2,000 versions, half of them external rules, 10 rules with a new head per pass) a pass held it 101.3 to 223.9 ms, 33 of 40 passes over 100 ms: two statements per running build and one per rule.
    #1632 reads the valid executors, the present devices and every rule's newest read once per pass (`_losses`, `last_reads`), measured in `tests/platform/hub/centralbuilds/test_loop_timing.py` from a pass's first statement to its commit, the bound asserted for every pass.
    Slowest of 20 passes each: new heads 74.85 ms (median 38.18 ms) on the plain disk and 70.78 ms (median 58.51 ms) on the 10 ms flush disk; the same heads again 7.66 and 8.99 ms; every statement of a pass under 2.1 ms.
    The job reads the rules' heads at GitHub outside any transaction (`jobs.Heads.read`), its only operations outside the hub.
  - Every statement of a report stays under 0.3 ms at this volume (PostgreSQL's `pg_stat_statements`, `max_exec_time`; the wait of a commit for its flush is not counted there, it is in the request's time).
  - Each request also checks out a pooled connection four times (`RESET ALL`, `SET ROLE NONE`, `SET search_path`, `SET TIME ZONE` each 1,200 times for 300 requests, all under 0.04 ms): the hub's pool, not a path #1632 changes.
- #1632 figures after the repair, 2026-12-18 on a work VM with 8 cores, V18's volume, the seed quieted, slowest of every request: plain disk `steps` 9.65 ms (200 requests, median 6.40 ms), `reports` 9.56 ms (100, median 7.01 ms); on a device-mapper `delay` disk (3 ms per write, 10 ms per flush, a commit 13 ms) `steps` 37.04 ms (median 20.20 ms), `reports` 30.01 ms (median 19.86 ms); 0 over 100 ms.
- Gap: no run of this head on GitHub's runners, where the violation was seen (105.3 to 165.9 ms); the work VM cannot reproduce that runner's disk, and its heavy suites start only by a person's hand.
- The entry stays a violation until such a run decides, as above.
- #1632 found the cause of [V44](#v44) in this call too, on a disk whose flush takes 10 ms while other writers of the builds ran: up to 636.8 ms, every report waiting for the one lock of the builds; with its repair (a report takes the lock of its own build alone) up to 160.3 ms, the rest the audit lock and the request's own flush (figures in [V44](#v44)).
- Since 239c301b a pass claims the builds it changes only at its end; the reproduction of [V44](#v44) under the same kind of overlapping load then had `steps` at most 80.2 ms (2,000 requests, 0 over 100 ms).
- #1847 (ADR-1774 section 1.4) adds the report `failed` with `refused` and its `placement` (a build back to `placing`, one row and its audit row; a duplicate changes nothing) and, in every pass of `centralbuilds.loop`, the statement `REFUSALS` (`store.refusing`: the rule's newest 64 rows through `central_build_rule`, one statement for all placing builds).
- #1847 figures, 2026-12-19 on a work VM with 2 cores, V18's volume, the seed quieted, warm, plain disk:
  - `steps` 200 requests, median 5.40 ms, slowest 7.55 ms; `reports` 300 requests (100 `built`, 100 `refused` each sent twice), median 2.68 ms, p99 4.71 ms, slowest 6.50 ms.
  - The pass with 10 builds placing after a refusal, 20 passes, median 10.96 ms, slowest 26.99 ms; new heads slowest 16.14 ms, steady slowest 6.33 ms.
  - No hub statement of a request or a pass over 100 ms; the test's statement budget flagged only its own seed inserts.
- The figures of #1847 are no run on GitHub's runners either, so the entry stays a violation as above.

### V19

- Call: `POST /v1/device/central-checks/route` (#1384: the answer names `channel` by `channel.NEWEST`), at one million operations routed to the executor, 300 certified platform devices, three executors and 10,000 channel addresses.
- Cells over 100 ms: warm, on GitHub's runners in staging run 50105205581 (2026-12-17): 200 requests, median 11.44 ms, p99 160.24 ms, slowest 186.64 ms.
- Until #1507 this entry was M30 (held): 200 requests per run, three runs, median 6.2 to 8.9 ms, p99 11.7 to 15.2 ms, slowest 19.1 ms; `channel.NEWEST` 0.02 ms, the statement of the candidates 0.16 ms.
- Measured: 2026-12-16 by #1384 and 2026-12-17 by #1507 with the timing test named in [V1](#v1), on a work VM with 4 cores; the runner figures by the staging run above.
- Without the wait for the replay nonce's flush (#1507 measured the same change #1499 brought, same base, same work VM): median 6.65 to 6.25 ms, slowest 12.23 to 10.19 ms on the plain disk; median 23.66 to 13.40 ms, p99 28.87 to 23.10 ms, slowest 41.74 to 34.89 ms on a disk whose flush takes 10 ms.
- Repair: in part #1499 (the replay nonce's flush) and #1511 (the executors' certifications in one statement, 33.5 to 25.5 statements per request); a run on GitHub's runners decides.

### V20

- Call: the routes of the operation protocol that carry a value, `POST /v1/device/central-checks`, `POST /v1/device/central-transfers/answer`, `/peek` and `/redeliver`, at the volume of [V19](#v19) (the calls of [C2](#c2)).
- Cells over 100 ms: warm, on GitHub's runners in staging run 50105205581 (2026-12-17), median / p99 / slowest: `central-checks` 7.65 / 94.95 / 163.94 ms, `answer` 7.57 / 114.97 / 345.06 ms, `peek` 6.57 / 67.79 / 304.72 ms, `redeliver` slowest 195.36 ms.
- Measured: 2026-12-17 by #1507 with the timing test named in [V1](#v1), on a work VM with 4 cores, same base before and after; the runner figures by the staging run above.
- Plain disk, before and without the nonce's flush (#1507's measurement of the change of #1499), median / p99 / slowest in ms: `central-checks` 4.71 / 7.44 / 7.56 and 4.23 / 5.12 / 5.94, `answer` 4.56 / 6.23 / 7.06 and 4.17 / 5.17 / 5.79, `peek` 3.78 / 5.63 / 7.12 and 3.33 / 4.46 / 6.08, `redeliver` 4.69 / 6.48 / 7.15 and 4.13 / 5.73 / 5.86.
- On a disk whose flush takes 10 ms, before and without it: `central-checks` 24.61 / 26.00 / 36.19 and 14.46 / 22.24 / 27.93, `answer` 23.92 / 28.24 / 40.81 and 14.33 / 23.77 / 26.16, `peek` 13.83 / 22.07 / 25.47 and 3.58 / 5.01 / 14.95, `redeliver` 24.60 / 33.06 / 35.84 and 14.41 / 22.68 / 25.97.
- Repair: in part #1499 (the replay nonce's flush, the only flush `peek` waits for); a run on GitHub's runners decides.

### V21

- Call: `GET /v1/orgs/{org}/boards/{board}/view` of a board that shows every task of its topic (a Kanban board), at 500,224 tasks in one topic and workgroup (the scene of [V31](#v31), run 7).
- Cells over 100 ms in run 7 (the code of fd8fb1f, through the hub's application in a test process): warm 979 of 1,000 (median 104.7 ms, p99 115.9 ms, slowest 120.0 ms), the first five and 20 on fresh connections all over (slowest 130.1 ms).
- The cause: the view's one grouped read over every task of the topic (`agent_hub.boards.view._view_figures`, the repair of #1423, measured at 40,001 tasks in [V32](#v32)) took 97 to 112 ms; it grows with the topic: at 100,224 tasks (run 6) the view took 29.2 ms median, 55.0 ms at most, its read 28.9 ms at most.
- #1393 adds to that read the sum of the estimate per column.
- Run 9 of [V31](#v31) (the served hub, 500,000 tasks in the topic, on 9f34435): warm 1,000 of 1,000 over 100 ms (median 221.7 ms, p99 239.7 ms, slowest 245.4 ms), the first five and 20 on fresh connections all over (slowest 253.8 ms); almost all of a request's time is in the database (for example 222.3 of 228.1 ms in its line `hub.slow`).
- The base, measured the same way on develop 65dd025 without #1393 (a Kanban board of a topic of 500,000 tasks grown alike, without points): warm 1,000 of 1,000 over 100 ms (median 246.4 ms, p99 267.5 ms, slowest 273.5 ms), first five up to 285.8 ms; so the call is over the bound on develop already, and #1393 does not make it slower.
- At 100,000 tasks (run 8) the view of the Kanban board held: 49.3, 56.2, 67.7 ms, the first five at most 83.6 ms.
- A Scrum board's view reads the tasks of the sprint it shows and had no request over 100 ms at this volume in #1393's runs ([V32](#v32), whose cards and lanes are violations); the cards and lanes of a Kanban board are not measured at this volume.
- Repair: none yet (a pull request of its own, ADR-1191 section 6).
- Measured: 2026-12-17 by #1393, with the method of [V31](#v31).

### V22

- Call: `POST /v1/workgroups/{wg}/merge-requests/{request}/cancel` of a queued request and `POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke` of an open grant, each with its audit row, at the volume of [M49](#m49).
- Call, since #1738: `POST /v1/workgroups/{wg}/merge-orders` with a new order and `POST /v1/workgroups/{wg}/merge-orders/{order}/end` of an open order, each with its audit row, at the volume of [M34](#m34).
- Cells over 100 ms: warm, on GitHub's runners in platform-runner run 50408601991 (develop 82805c81, job 155529333235, 2026-12-18): the cancel 2 of 200 requests, 178.3 and 182.0 ms (median 10.3 ms), its `COMMIT` 171.5 ms in the service's log; the revoke 1 of 200, 110.6 ms.
- Cells over 100 ms of the new merge order: warm, on GitHub's runners in platform-runner run 50440132617 (develop 23f7b0cd, job 155634379132, 2026-12-19), `test_every_route_of_the_merge_orders_stays_below_100_ms`.
- There 2 of 200 requests took 123.6 and 110.0 ms (median 5.7 ms, p99 109.1 ms); the same open order again 5.4 ms at most, the end of an order 12.5 ms at most in the same run.
- The job's log as the platform reads it is cut: it names no statement and no lock wait for the two requests (the service logs every statement of 50 ms or more, `scripts/ci_postgres_observe.sql`), so which part of them took the time is not measured on CI.
- Until #1729 the cancel and the revoke were held in [M49](#m49) (slowest 3.2 ms each, measured by #1660 on a work VM); until #1738 the new merge order was held in M35 and the end of an order in M36 (their records below).
- Cause: each makes exactly one durable commit, and it is necessary - the request's insert or update and its audit row; the replay nonce's commit writes a row but waits for no flush of its own (`agent_hub.http.nonces`).
- A cancel over the bound waited for a stall of the runner disk's flush of that one commit (its `COMMIT` in the service's log); for the new merge order the work VM shows that the flush of its one commit is its only wait, and the CI log does not name it (above).
- Measured by #1729 on one 4-core work VM with PostgreSQL 16 (`pg_walinspect`): the cancel 18 to 19 statements and 2,816 B of WAL (median), the revoke 20 to 21 statements and 2,344 B; slowest, p99 and median 9.4 / 7.1 / 4.5 ms and 6.1 / 6.0 / 4.1 ms.
- #1729 removes the durable commit of their repetitions that change nothing ([M49](#m49)); the commit of a change stays, so these figures stay as they are.
- #1741 changes `POST /v1/workgroups/{wg}/merge-orders/{order}/end` (in this entry since #1738, at the volume of [M34](#m34)) as follows.
- Its repetition, the end of an ended order, took the order `FOR UPDATE` before it found nothing to change, a durable commit of a row lock alone; #1741 answers it from a read, as #1729 does for the cancel and the revoke.
- On a work VM whose disk delays each write by 60 ms (dm-delay under the WAL of PostgreSQL 16, 30 requests each) that repetition took 125.1 to 274.1 ms (median 141.6 ms) on develop 23f7b0cd and 1.6 to 2.9 ms (median 1.7 ms) with #1741, which writes only the replay nonce; on the plain disk 1.9 to 3.8 ms and 1.5 to 3.8 ms.
- The end of an open order keeps its one durable commit (the order's update with its row in `hub.row_history` and the audit row, 2,488 B of WAL) and runs one statement more with #1741, the read before the lock: 21 statements instead of 20, 50 requests slowest 2.4 ms and median 2.2 ms (develop 23f7b0cd: 2.6 and 2.1 ms), on the plain disk of the same VM.
- It is a violation: on the same delayed disk the end of an open order took 131.8 to 270.4 ms (median 144.6 ms, 30 requests, develop 23f7b0cd), the flush of its one commit, which stays durable; CI measured 12.5 ms at most in platform-runner run 50440132617.
- Measured by #1738 on develop 23f7b0cd, one 4-core work VM with PostgreSQL 16 (`pg_walinspect`, the hub's statement figures `agent_hub.http.timing`), 50 requests: slowest 2.5 ms, median 2.2 ms.
- A new merge order runs 23 statements (4 of them the pool's reset of a connection), writes 1,968 B of WAL (median) - the order's row with its 3 index entries and the audit row with its 7 - and makes one commit that waits for the flush.
- The new merge order waits for no lock: the workgroup's advisory lock and the audit chain's lock are free in the test, and a repeat of the same open order writes nothing.
- The end of an order makes the same one durable commit: the order's update with its row in `hub.row_history` and the audit row, 20 statements, 2,488 B of WAL (median); 50 requests slowest 2.3 ms, median 2.1 ms.
- On a disk that delays each write by 60 ms (dm-delay under the WAL, `fdatasync` about 120 ms; 30 requests each): a new order 131.7 to 280.0 ms (median 146.1 ms), the end of an order 131.8 to 270.4 ms (median 144.6 ms), the same open order again 1.6 to 3.3 ms.
- On the plain disk of that VM: a new order 2.3 to 3.0 ms, the end 2.3 to 4.4 ms, the same open order again 1.6 to 1.8 ms. On the delayed disk the time of a request over the bound is the flush of its one commit.
- The end of an order that is already ended (its repetition) takes the order `FOR UPDATE` before it finds nothing to change (develop 23f7b0cd): a durable commit of a row lock alone, which the timing test does not measure (it ends a fresh open order each call); #1741 answers it from a read as #1729 does for the cancel and the revoke (above), which no CI run has measured yet.
- Repair: none yet (a pull request of its own, ADR-1191 section 6); the one commit of a change stays durable (owner rule: no durability change, durable commits and audit rows stay).
- Record of the former M35 (#1433, before #1738): a new order (with its audit row) 200 requests, median 5.7 ms, p99 7.3 ms, slowest 7.5 ms; the same open order again 200 requests, median 3.9 ms, slowest 6.2 ms; 0 over 100 ms; volume and measurement as [M34](#m34).
- Record of the former M36 (#1433, before #1738): the end of an order (with its audit row) 200 requests, median 5.4 ms, p99 9.1 ms, slowest 9.2 ms; 0 of 200 over 100 ms; volume and measurement as [M34](#m34).

### V23

- Call: `POST /v1/device/work-start` (WORK-START), the central admission of a VM start, on fifteen paths: the renewal of a live grant, the poll of a waiting ticket, its due poll, its `close`, and a new ticket judged in full that ends in a grant on the caller's device, asks a move, has its targets booked full, waits for the disk, is impossible, takes the pool's disk or meets the cap.
  Since #2097 also: a main session, a subagent (pinned) and a session in its cooldown that wait for the caller's disk while other devices have it, and a disk wait the backstop ends.
- Cells over 100 ms: warm, on the x86_64 release runners in the job `timing` (the test named below): release suites run 50292134000 (staging a0be4251), the admissions with move 64 to 77 ms and one of them 149.4 ms; run 50208265573 up to about 121 ms.
- Until #1732 this entry was M44 (held) on the figures of work VMs below; the job `timing` runs about 1.5 times slower on the release runners than on those work VMs.
- On the move path the first two tries asked a release; the rest met the bound of releases per source and round and got the grant.
- On the last path every other device holds an open release mark (of a task that is not measured) whose booked need leaves it no room; every admission weighs exactly `starts.WEIGHED` (4) targets with their bookings and grants the start where it is (asserted: 80 reads for 20 requests).
- Volume: 300 devices of the organization, all assigned to the workgroup, online and with a fresh load score; 100,000 tasks, 500,000 ended and 20,000 resting main sessions spread over them; 1,000,000 closed and 200 open waiting tickets in `hub.work_start`; 61 idle main sessions on the caller.
- 20 requests per path, three runs in a row, the slowest at the hub: renewal 5.7, 4.6 and 4.9 ms, waiting poll 3.7, 3.4 and 3.4 ms, admission with grant 41.0, 42.7 and 41.1 ms, with move 53.5, 53.8 and 55.2 ms, with every target booked full 48.7, 48.7 and 48.0 ms; medians 3.1 to 41.6 ms; 0 of 300 over 100 ms.
- Two earlier runs of the same code each had one request of the booked-full path over the bound (154.9 and 161.5 ms, medians 46.7 and 48.8 ms); both ran while the platform copied the 158 MB workspace into the work VM, and no run without that copy (four) had a request over 60 ms.
- History trigger `work_start_history` (#1600, migration `20261218024906_work_start_history`): it fires only when `target` or `closed_at` changes, so the renewal and the waiting poll call no trigger function.
  Since `20261222143700_work_start_history_granted_at` it also watches `granted_at`, which changes only together with `target`: the same updates fire, the renewal and the waiting poll still call none.
- With that trigger, three runs in a row, the slowest at the hub: renewal 6.6, 9.1 and 7.9 ms, waiting poll 5.0, 8.4 and 7.4 ms, admission with grant 44.2, 61.4 and 47.6 ms.
- With that trigger, the slowest admission with move 61.0, 67.2 and 91.6 ms, with every target booked full 50.6, 61.6 and 56.3 ms; medians 4.4 to 51.7 ms; 0 of 300 over 100 ms.
- Measured with that trigger: 2026-12-18 by #1600 in the same test on a work VM with 4 cores.
- The statements of the admission were measured with the first trigger against one that watches `granted_at` as well, the trigger of a draft of #2005 that watched `target`, `granted_at` and `closed_at`; `20261222143700_work_start_history_granted_at` watches the same three columns in the order `target`, `closed_at`, `granted_at`, so they differ only in column order.
- The scene held 1,000,000 closed and 200 open tickets in `hub.work_start`; each statement ran 40 times, twice in turn, as `EXPLAIN (ANALYZE, BUFFERS)` in a transaction rolled back.
- Grant (`SET target=...,granted_at=...`): median 0.083 to 0.084 ms with the first trigger and 0.084 to 0.087 ms with the one that watches `granted_at`, slowest 0.226 and 0.143 ms.
- Re-judgement (`SET target=NULL,granted_at=NULL`): median 0.077 to 0.078 ms against 0.075 to 0.081 ms, slowest 0.167 and 0.243 ms.
- Close of a grant: median 0.078 to 0.080 ms against 0.080 to 0.083 ms, slowest 0.124 and 0.202 ms.
- The trigger itself took 0.045 to 0.050 ms median with both, and the renewal calls no trigger function with either (0.029 to 0.031 ms).
- No measurable difference: the medians lie within 0.006 ms of each other and the slowest runs change places; the whole call was not measured again, since the production-volume test does not fit a work VM with 1 core.
- Measured: 2026-12-22 by #2005 on a work VM with 1 core and 2 GiB, PostgreSQL 16, the migrated schema with both triggers in turn.
- The trigger watches `reason` and `memory_mib` as well since migration `20261222151509_work_start_history_reason` (#1776, E-66): it fires also when a judgement names another reason, never for a renewal or a poll that names the same one.
- Measured before `20261222143700_work_start_history_granted_at` reached #1776: before, the trigger watching `target` and `closed_at`; after, all five columns.
- Before and after in turn, two runs each of the same test on one 1-core work VM, the slowest at the hub: renewal before 4.8 and 5.7 ms, after 4.5 and 5.8 ms; waiting poll before 3.3 and 4.1 ms, after 3.5 and 3.7 ms; admission with grant before 53.9 and 64.8 ms, after 59.1 and 59.8 ms.
- In the same runs, admission with move before 67.0 and 70.2 ms, after 65.5 and 67.0 ms; with every target booked full before 63.5 and 58.5 ms, after 56.5 and 62.9 ms; disk impossible before 24.6 and 25.5 ms, after 22.8 and 57.2 ms; every call within the bound on both sides.
- The calls on which the trigger newly fires, in the same runs: a ticket's first waiting judgement and a change of its reason (`starts.py` `SET retry_at, reason`), measured by the path `admission, disk never here, later elsewhere` before 30.6 and 35.9 ms, after 32.1 and 36.4 ms (medians 21.4 and 25.0, after 20.9 and 23.5 ms); the waiting answers of kind `run` in [V66](#v66).
- Before the repairs of #1536 the admission read the bookings of every candidate of the workgroup (`room.booked_mib`, 301 calls, 76 ms of 133 in a profile): 129.1 ms with grant and 165.9 ms with move, and 187.1 ms with every target booked full, at the same volume.
- Measured: 2026-12-17 by #1559 (the repairs of the Review 2 of #1536; first measured by #1536) at the hub, from the request handed to the application to the last byte (ADR-1191 section 2), in `test_the_central_admission_answers_within_100_ms_at_production_volume` of `tests/platform/hub/capacity/test_work_start_timing.py` on a work VM with 4 cores.
- WORK-DISK (#1602) adds the disk judgement to every admission and three paths with the disk figures on every device: never on the caller but later elsewhere (waits, `_ever_elsewhere`), never anywhere (`impossible`, the ticket closed), and a grant with the ready agent pool's disk (`grant_yield`); 121 idle main sessions on the caller.
- 2026-12-18 on 70264ec (the ticket read and the judgement also carry `yield_pool`; a renewal answers by it), the slowest at the hub: renewal 5.1 ms, waiting poll 3.7 ms, admission with grant 45.9 ms, with move 55.1 ms, booked full 50.9 ms, disk later elsewhere 21.9 ms, disk impossible 19.7 ms, grant with the pool's disk 21.3 ms; 0 of 160 over 100 ms.
- The device monitoring's count (`starts.waiting`, the fleet's `work_starts`) took 0.3 ms for the caller on the same estate.
- #1615 reads the workgroup's candidates once per admission (the plan of a move took them a second time): medians on a work VM with 4 cores 58.8 to 38.2 ms with grant, 62.2 to 40.4 ms with move.
- Over the bound before #1615, as its text names: about 121 ms in run 50208265573, and part 14 failed in both attempts of run 50267049231; the job `timing` runs about 1.5 times slower on the x86_64 release runners than on the work VM below (step 13 of parts 4 and 10: 269 s and 178 s against 196 s and 115 s).
- Cause found by #1615: `starts._admit` read the workgroup's candidates (`load.inputs` -> `load.candidates`), and the plan of a move (`room.plan` -> `load.elsewhere` -> `load.inputs`) read the same rows again in the same transaction; a profile of the 63 admissions of the test showed 125 reads of about 19 ms each, roughly 38 ms of an admission of 56 to 62 ms.
- Figures of #1615, 20 calls per path, max / median at the hub in ms, before (staging a97edc83) and after (head 47da1990): grant 63.8/58.8 and 40.8/38.2, move 79.7/62.2 and 57.1/40.4, targets booked full 67.7/61.9 and 47.3/41.0.
- Disk never here but later elsewhere 32.2/28.0 and 28.9/24.8, disk impossible 30.3/26.8 and 31.5/25.1, grant with the pool's disk 34.8/26.1 and 33.5/23.6.
- Measured: by #1615 (head 47da1990, its Review 1 of 2026-12-18) at the hub in `tests/platform/hub/capacity/test_work_start_timing.py` with the CI command of the job `timing`, before and after on the same work VM with 4 cores (aarch64).
- #1624 adds the partial indexes `session_device_pending` and `session_release_requested` (migration `20261218125813_admission_pending_and_release_marks`): the candidates' read took 10.2 ms (29,079 buffers) and the count of a source's releases 5.0 ms (1,926 sessions read) in a move.
- After #1624, on the same VM (develop 845034a3 before, with #1615): medians 34.1 to 29.2 ms with grant, 39.2 to 33.7 ms with move, 39.6 to 33.9 ms booked full; the slowest move 74.4 to 55.1 ms (the first try, which asks the release); the candidates' read 6.0 ms (9,056 buffers).
- #1650 takes the audit lock before the task and session rows and those rows `SKIP LOCKED` (the deadlocks of 2026-12-18, `starts`, "Lock order"); before, a start that met a writer under the audit lock deadlocked and answered `503` after PostgreSQL's deadlock timeout (1,003.7 ms in the database in `test_work_start_locks.py` on develop e1de2001).
- Same test, work VM with 2 cores, three runs each, before (develop e1de2001) and after (1f7434f), the slowest at the hub: renewal 5.0, 4.8, 5.1 and 5.8, 7.5, 5.2 ms; waiting poll 4.2, 7.0, 4.4 and 4.0, 4.1, 3.4 ms; admission with grant 22.4, 33.9, 21.7 and 23.0, 24.1, 25.1 ms.
- Admission with move 30.5, 28.3, 29.2 and 25.1, 32.8, 34.7 ms; booked full 26.0, 25.1, 24.8 and 25.5, 30.5, 28.7 ms; the three disk paths 12.3 to 16.7 and 14.9 to 18.3 ms; medians 3.0 to 23.1 ms after; 0 of 480 over 100 ms.
- A start whose task or session row another writer holds answers `503` at once (`errors.busy`, `Retry-After: 1`) instead of waiting under the audit lock.
- Over the bound on work VMs as well, measured by #1776 (the kind `run` of this route and its paths, details in [V66](#v66)):
  - 2026-12-19, at the volume of the figures of V66: a `COMMIT` of 294.9 ms of a setup poll of kind `run`, once in 65 runs.
  - 2026-12-19, in the end-to-end scene of `tests/platform/hub/stream/test_run_placed_end_to_end.py`: one first work start of kind `run` of 164.6 ms while other jobs shared the work VM's one core.
  - 2026-12-21, in this test on a 1-core work VM with #1776's code (its disk reservations with the subquery of live placed runs): one call of the path with every target booked full of 178.4 ms with a `COMMIT` of 129.4 ms, and one admission call over the bound whose figures were not kept.
  - The same day, one call of the path `disk never here, later elsewhere` of 104.9 ms with #1776's code; no run of the code before had a call over the bound (five runs).
  - The same day, one call of the admission with grant of 102.0 ms with #1776's code without its filter of placed run tickets (`starts.NOT_PLACED_RUN`, measured before and after in [V66](#v66)).
  - Their cause is not known; none is shown to come from #1776's writes or from outside them.
- #2054 (ADR-2054) adds a ninth path: while the switch `work_vm_one_core_all` is on, a new ticket of the kind `work` above one core ends with `impossible` and the reason `cap` after the session check and the close of the caller's own ticket, with no placement lock and no task or session row lock; the grant paths add only a comparison in memory, no statement.
  #1776 takes the same path for the kind `run` (the test VM of one `test.run`), whose close also ends the run's live attempt (one indexed update of `hub.run_placement`).
- Same test (the new path with the switch on for its 20 requests), work VM with 1 core and 2 GiB, one run each, before (develop 6019ed73) and after (#2054 head with develop 6019ed73 merged), max / median at the hub in ms: renewal 4.2/2.7 and 4.6/3.3, waiting poll 2.7/2.3 and 4.5/3.3, admission with grant 55.0/47.6 and 55.1/47.8.
- Admission with move 65.7/50.8 and 63.8/48.4, booked full 73.2/47.9 and 59.9/51.1, disk later elsewhere 31.7/23.0 and 30.1/22.7, disk impossible 23.0/21.7 and 25.2/22.4, grant with the pool's disk 30.8/22.7 and 30.1/22.8.
- The new path refused by the cap: 3.0/1.9 ms; 0 of 180 requests over 100 ms after, 0 of 160 before.
- State: a violation, because requests over 100 ms were measured on the release runners and on work VMs (above); the figures of #1615, #1624 and #1650 are from work VMs, so the entry stays until a run on the release runners shows that the call holds.
- Repair: in part #1615 (the workgroup's candidates read once per admission) and #1624 (the partial indexes of the pending and release marks); a run on the release runners decides.
- Production 2026-12-19, 17:34-17:38 UTC (live commit 0ebd5e0): 6,090 of 6,093 requests over 100 ms, slowest 9,410.9 ms; the wait for the global audit lock (`occupancy.lock`, statement a7d32fa8d7cc) 2,890 times over 100 ms, slowest 2,911.6 ms: every poll took that lock, also one that judges nothing, and queued behind every audit writer.
- #1850 takes the audit lock only for a judgement that may grant (`starts._unjudged`): a `close`, the renewal of a live grant, a poll before its retry time and a poll of a held task answer without it; a new ticket and one the unlocked read finds due go to the judgement at once.
- #1776 does the same for its kind `run` (`starts._unjudged_run`): the poll of a closed run ticket, of one with a live attempt and of one before its retry time answers without the audit lock; a new run ticket and a due one without a live attempt are judged.
  `test_a_poll_of_a_run_that_places_nothing_never_waits_for_the_placement_lock` in `tests/platform/hub/capacity/test_run_placement.py` asserts it under a held audit lock; the figures are in [V66](#v66).
- With a writer holding the audit lock 300 ms (`tests/platform/hub/capacity/test_work_start_lock_wait_timing.py`, at the hub, work VM with 1 core, 10 requests each): renewal, waiting poll, held poll and `close` at most 5.8, 9.8, 7.4 and 4.2 ms with #1850; develop's renewal and waiting poll waited out the hold (306.9 and 312.7 ms, at the client).
- Not repaired: a judged request still waits for the audit lock behind every writer - a due poll (each waiting ticket about every 3 s), a new ticket and every `refuse`; under the same 300 ms hold a due poll took 305.7 to 317.0 ms and a new ticket 305.7 to 314.1 ms at the hub, measured with that file's `_under_the_lock(..., judged=True)` (the statement budget refuses such a test in the suite).
- Its test adds the path `due poll` (a waiting ticket whose retry time passed, judged in full).
- The volume test on a work VM with 1 core, develop (549ec89's `dispatch`) and #1850 interleaved, two runs each, the slowest at the hub, develop then #1850: renewal 10.4, 4.6 and 5.0, 4.7 ms; waiting poll 2.7, 3.8 and 3.2, 3.6 ms; due poll 24.2, 24.1 and 22.2, 25.1 ms.
- The same runs: admission with grant 51.3, 67.9 and 70.0, 53.6 ms; with move 66.3, 67.5 and 66.9, 71.5 ms; booked full 56.9, 59.9 and 55.9, 62.4 ms; the three disk paths 22.9 to 28.3 and 24.4 to 29.7 ms; medians within 4 ms of each other; 0 of 720 over 100 ms.
- The VM's speed drifted between runs by up to three times (earlier runs of both sides had admissions over 100 ms); only runs back to back are compared.
- Measured: 2026-12-22 by #1850; the call stays a violation until a run of CI measures it within the bound.
- #2097 (ML-18, first part) records `room_elsewhere` at every judgement without a grant (`starts._room_elsewhere`): a grant and every unjudged path (renewal, waiting poll, held poll, `close`, the cap) add no statement; the update of a judged ticket and the close of an ended one set one more column (no index, no trigger watches it).
- A judgement without a grant that already ranked the candidates (the main session's paths) reads at most the bookings the move has not read, within the same `starts.WEIGHED` (4) per judgement.
- A pinned start (a subagent, a CI check) and one in its cooldown or after a `busy` read the workgroup's candidates once more without a turn of the scheduler (`load.refreshed(locked=False)`), and the same at most four bookings.
- Its test adds two paths, both waiting for the caller's disk while every other device is booked full (asserted: 160 reads for 40 requests): a main session without `capacity.move` anywhere, and a subagent.
- Measured by #2097 on 2026-12-22: a plain script (no test runner) on a work VM with 1 core and 2 GiB, PostgreSQL 16, the estate of `test_work_start_timing.py` (300 devices, 100,000 tasks, 520,000 sessions, 1,000,000 closed tickets, 500,000 VMs), the merge base 17d7b1eb and the head c7e357c6 alternating, three runs each, 1 cold and 20 warm requests per path.
- Each request at the hub (from the request handed to the app to its last body byte), its statements from the hub's own recording (`agent_hub.http.timing`, the owner of the route), the unmeasured preparation of a request left out.
- Slowest warm request per run, base then head, in ms: renewal 5.1, 4.7, 4.3 and 4.7, 5.0, 4.0; waiting poll 3.6, 3.5, 3.7 and 3.1, 5.4, 3.7; close 3.6, 4.0, 3.8 and 3.6, 3.7, 4.0; cap 2.6, 5.4, 2.4 and 2.5, 2.7, 2.9; due poll 68.0, 29.3, 19.7 and 20.2, 20.1, 70.3.
- Admission with grant 50.7, 49.9, 47.5 and 45.1, 48.9, 43.2; with move 111.2, 92.6, 89.0 and 89.6, 102.5, 111.3; booked full 105.8, 90.5, 89.2 and 91.8, 86.8, 98.5; disk later 23.6, 23.5, 20.3 and 21.6, 23.3, 33.1; disk impossible 22.0, 22.2, 37.5 and 72.0, 20.8, 41.2; the pool's disk 61.1, 30.8, 30.5 and 21.1, 22.1, 21.3.
- The paths this pull request changes: main session waiting for the disk 60.4, 44.2, 40.4 and 89.5, 92.1, 94.6 (median at most 43.3 and 43.1; statements per request 54 and 78); subagent 4.5, 5.1, 4.8 and 70.6, 33.4, 80.6 (median 4.4 and 31.9; statements 21 and 56); cooldown 5.1, 4.7, 4.7 and 29.6, 79.4, 35.9 (median 4.5 and 33.7; statements 21 and 56).
- Backstop ending a disk wait 106.0, 90.8, 83.1 and 86.7, 44.8, 94.8 (statements 54 and 78); cold requests at most 97.9 ms (base, main session waiting) and 58.1 ms (head).
- Requests over 100 ms: base 3 of 945 (move 111.2, booked full 105.8, backstop 106.0), head 2 of 945 (move 102.5 and 111.3).
- The head's two overruns are on the move path, whose statements this change does not alter (65.1 per request on both); the booked-full path is unaltered as well (79 on both).
- The backstop path is altered (54 statements per request on base, 78 on head); its slowest warm request is 106.0 ms on base and 94.8 ms on head.
- Slowest statement 11.5 ms base and 53.0 ms head (a `COMMIT` of the impossible path), no statement over 100 ms.
- The cost of the record: on a pinned or cooling start about 27 ms more median (the workgroup's candidates read once more, 35 more statements); on a main session's wait 24 more statements (four bookings read in vain, the worst case) and no change of the median; no path over 100 ms because of it on these runs.

### V24

- Call: `POST /v1/device/notices/{id}` (a coordinator job's `delivered` reported again; a supervision wake's `delivered`, first and repeated) and `GET /v1/device/notices`, at the volume below (`tests/platform/hub/coordinator/test_coordinator_timing.py`, `tests/platform/hub/supervision/test_supervision_timing.py`).
- Cells over 100 ms: warm, on GitHub's runners in platform-runner run 50408601991 (develop 82805c81, job 155529333199, 2026-12-18): the coordinator's repeated `delivered` 1 of 200 requests, 114.0 ms, its `COMMIT` 105.2 ms in the service's log.
- On GitHub's runners in release suites run 50334678209 (staging, job timing 3/19, 2026-12-18): the supervision `delivered` 268.1, 365.0 and 200.4 ms, its repetition 278.4, 142.2 and 100.8 ms; on staging run 50105205581 the monitor kind's `delivered` 139.4 and 236.8 ms (below).
- On a shared 4-core work VM (#1417, below): one `GET /v1/device/notices` of the coordinator's kind 105.8 ms and one request of 2,000 at 100.9 ms.
- On GitHub's runners in CI run 50440398002 (job 155635530774, head 5da633d of #1633): the kind `pull`'s `held` 155.8 ms and `delivered` 327.5 ms in single requests (below).
- Until #1734 both routes were partly measured as P4 only, although those requests were over the bound.
- On GitHub's runners in platform-runner run 50459683229 (develop 56996d44, job 155696991810, 2026-12-19): the kind `monitor`'s repeated `delivered` 1 of 200 requests, 101.5 ms (`tests/platform/hub/monitorops/test_notices_timing.py`).
- Cause of the kind `monitor`: a repeated `delivered` took every listed notice and dead-man message `FOR UPDATE` before it found them delivered, and a restart prompt's `held`, `refused` and repeated `delivered` took the prompt `FOR UPDATE`, so a report that changes nothing wrote row locks and waited for the flush of a commit of its own.
- Repair of the kind `monitor`'s repeated `delivered` and of a restart prompt's `held`, `refused` and repeated `delivered`: #1748 reads the items without a lock first and takes the rows only for a first `delivered`.
- On one 4-core work VM whose disk delays each write by 5 ms (dm-delay under PostgreSQL 16's data directory, 200 requests each) develop d5b9c6cc took median 13.5 and slowest 23.5 ms for the repeated `delivered` against 2.4 and 4.2 ms for `held`, and median 12.4 and slowest 22.4 ms for a restart prompt's `held`.
- #1748 is not measured on CI yet, so the call stays a violation.
- #1748 on the same delayed disk and VM, 200 requests each, median and slowest in ms: the repeated `delivered` 3.1 and 4.9 (with the dead-man messages 2.9 and 3.9), a restart prompt's `held` 2.1 and 2.7 and its repeated `delivered` 2.1 and 2.4 (develop 13.1 and 21.4); a first `delivered` keeps its one durable commit, 21.8 and 32.6 (develop 21.2 and 33.6).
- The monitor kind's first `delivered` and the supervision's first `delivered` are not repaired: no pull request names their cause yet.
- Cause of the supervision's repeated `delivered`: the outcome took the task's row `FOR NO KEY UPDATE` (`lock_task`) before `store.delivered` found the wake delivered, so a report that changes nothing got a transaction ID and its commit waited for a flush of the write-ahead log.
- Repair of the supervision's repeated `delivered`: #1676 answers it from a read without the lock (`store.was_delivered`); only the first `delivered` takes the task's row and reads the delivery again under it.
- On one 4-core work VM (develop d5b9c6c, `test_supervision_timing.py`, max, p99 and median in ms): the repetition 4.3, 4.3, 3.5 → 3.0, 3.0, 2.7, and its transaction gets no ID any more (`test_supervision.py`); not measured on CI yet, so the call stays a violation.
- The supervision's first `delivered` still writes and waits for one flush, as it must to store the delivery: its CI cells (268.1, 365.0, 200.4 ms) are not repaired.
- Repair of the kind `pull`'s `held`, `refused` and repeated `delivered`: #1739 reads the order without the row lock, so they wait for no flush of the write-ahead log (figures below); not measured on CI yet, so the call stays a violation.
- Cause: the repetition locked the mode's row `FOR UPDATE` before it found the job delivered, so a report that changes nothing wrote a row lock and waited for the flush of a commit of its own.
- Repair: of the coordinator's repetition only, #1724 (merged 2026-12-19) answers it from the route's read without the lock; on one 4-core work VM durable commits 1 → 0, WAL median 520 → 0 B, statements 13 to 14 → 11 to 12, slowest 27.5 → 5.7 ms (figures below).
- The repair is not measured on CI yet: the call stays a violation until the job `timing` of `platform-runner` measures it within the bound.
- Measured: 2026-12-18 by GitHub's runners in the runs above (the CI figures); the work VM figures by #1417 and the repair's figures by #1724, each on a work VM with 4 cores.
- #1958 (ADR-1417 addendum "Every open pull request") changes the coordinator's statements of both routes: the listing also reads the jobs under the driver state's `others`, the outcome finds a job there.
  On one 1-core work VM with PostgreSQL 16, `tests/platform/hub/coordinator/test_coordinator_timing.py` with each of the 100 tasks keeping an older pull request with an undelivered job under `others`.
  Max, p99 and median in ms, with the listing ordered by each task's oldest undelivered job: `GET /v1/device/notices` 13.2, 9.8, 7.6; `held` 1.9, 1.9, 1.5; `delivered` 3.1, 3.0, 2.3; its repetition 2.1, 2.1, 1.5; `delivered` of an older pull request's job 3.3, 2.9, 2.3.
  Not measured on CI yet, so the call stays a violation.
  The sweep's decision holds the mode's row that `POST /v1/device/notices/{id}` waits on for at most 50 ms, so #1958 also measures its new statements and decisions.
  The scene: a task with 5 pull requests beside 50,000 links of other tasks and a reader that cannot read the repository (each wait reads its own reason), 200 calls each on the same work VM (`test_a_task_with_several_open_pull_requests_stays_below_100_ms`).
  Max and median in ms, one line each:
  - the open pull requests of the task (`_OPEN`): 2.3, 0.5;
  - the reason of one of them (`_WHY` narrowed): 0.2, 0.1;
  - the whole decision, written, with its audit rows last: 3.7, 2.1;
  - a decision in which a kept pull request is closed (`_ONE`, its facts and its `closed`) and another kept one's link is gone (`_ONE` alone): 3.4, 1.4;
  - a decision whose wake starts a main session (every read before the start, only the write and the rows after it): 15.0, 7.2.

  #2055 takes at most one job of a task whose turn may still run per decision (`store._one_job`); for a job delivered within `DELIVERY_BOUND` it reads the session's row by its key and its newest `working` transition through the partial index `session_transition_working` on `(session_id, received_at)` (`store._ENTERED`).
  A decision that drops or replaces a delivered job that holds waits, and a kept pull request that is closed or whose link is gone stays as it was while its delivered job holds.
  The same test on another 1-core work VM, beside 1,000,000 transitions of 20,000 other sessions in `hub.session_transition` (every fifth `working`) and 2,000 earlier ones of the task's session, quieted before the timed calls; max and median in ms:
  - `_OPEN`: 3.3, 0.7;
  - `_WHY` of one pull request: 2.0, 0.2;
  - the whole decision, written: 8.2, 2.1;
  - a kept one closed and one whose link is gone while every kept job holds (the `working` read for each kept one): 5.2, 2.4;
  - the same once the session's `working` came (the read for each, then the closed one's `closed`): 7.4, 3.2;
  - a decision whose wake starts a main session: 39.7, 10.7.
- Until #1734 this entry was P4 (partly measured); its record follows.
- Calls: `GET /v1/device/notices` and `POST /v1/device/notices/{id}` (held, refused, delivered, a repeated delivered) of a device with 100 listed notices, beside 220,000 delivered monitor notices, 202,000 ended main sessions and 2,000 hosted orchestrators of other users.
- Measured 2026-12-16 for #1417 on one 4-core work VM, interleaved base, head, base, head over four rounds, 100 warm requests per route and run (a copy of `_measure` that keeps every request's duration), so 400 per route and side, `tests/platform/hub/monitorops/test_notices_timing.py` (kind `monitor`), base 5f61542 (the merge base of #1417) and head ed2d707.
- GET, p50, p95, p99 and slowest in ms: base 12.9, 15.6, 19.1, 25.5; head 12.1, 14.8, 19.9, 24.7.
- POST held: base 12.7, 15.6, 18.1, 20.3; head 11.2, 13.6, 16.6, 22.9.
- POST refused: base 12.7, 15.6, 17.3, 29.7; head 11.2, 13.0, 14.7, 100.9.
- POST delivered: base 28.4, 34.7, 42.2, 98.4; head 27.2, 32.3, 43.6, 97.2.
- POST delivered again: base 14.3, 21.5, 29.9, 89.3; head 13.9, 15.8, 18.1, 44.9.
- The coordinator's kind (head only, `tests/platform/hub/coordinator/test_coordinator_timing.py`, 400 requests each in the same rounds): GET 15.9, 19.4, 23.3, 105.8; held 11.2, 14.1, 16.6, 31.6; delivered 16.0, 19.0, 23.9, 57.2; delivered again 12.6, 15.1, 20.0, 24.4.
- The kind `pull` of ADR-1517 (#1517) adds one statement to the read: from the device's main sessions whose turn ended to their undelivered orders by the index `core_pull_order_open`, joined with the order's `hub.core_pull` row (open at the ordered head, no `waits-for:` label) and without a task in the mode `coordinator`.
- It adds to the delivered outcome the read of the order with its row lock (`_HANDED`), an update and an audit row.
- Measured 2026-12-17 for #1517 at the statements of head 9650891, on one 4-core work VM, `tests/platform/hub/openpulls/test_openpulls_timing.py` (100 listed `pull` orders and 20,000 undelivered orders of ended sessions beside the volume above), three runs, median, p99 and slowest in ms.
- GET: 4.1, 50.3, 85.7; 6.2, 12.2, 12.5; 5.0, 7.3, 8.2 (the first run, right after other suites on the shared VM, had single slow requests; no request reached 100 ms).
- Held: 3.1, 4.9, 5.1; 3.2, 5.5, 6.7; 3.6, 5.4, 5.4.
- Delivered: 4.1, 5.9, 6.4; 4.3, 5.7, 6.6; 4.7, 7.0, 7.6.
- Delivered again: 3.0, 4.2, 4.4; 3.4, 4.9, 5.0; 3.1, 4.8, 5.0.
- The monitor notices' timing test on the same VM, base develop 65dd025 and head 78eb7d5, median, p99 and slowest in ms: GET base 3.1, 4.0, 4.1, head 3.2, 3.7, 3.9; delivered base 12.7, 23.0, 23.1, head 17.8, 22.5, 24.5; the head is not slower than the base within the noise of the shared VM.
- On CI run 50440398002 (job 155635530774, head 5da633d of #1633, which changes none of these routes) the kind `pull` measured held 155.8 ms and delivered 327.5 ms in single requests; the same job's `quiet` took 0.6 s for its `CHECKPOINT`, against 0.1 s on develop run 50440132617 for the same seed.
- The cause in the code: every outcome of the kind `pull` read its order with the row lock (`FOR UPDATE OF o`), so `held`, `refused` and a repeated `delivered`, which store nothing, got a transaction ID and their commit waited for a flush of the write-ahead log.
- #1739 reads the order without the lock and takes the row only for the first `delivered`, which reads it again locked before it writes; the answers and the stored rows stay the same.
- Before and after #1739 (base 23f7b0c), `tests/platform/hub/openpulls/test_openpulls_timing.py` on one 4-core work VM with PostgreSQL 16 on a disk that delays each write by 5 ms, median, p99 and slowest in ms: held 12.4, 21.9, 22.3 → 2.4, 2.7, 3.8; delivered again 12.4, 21.4, 21.4 → 2.4, 2.8, 4.6; delivered 13.2, 22.1, 22.3 → 13.3, 22.4, 23.2 (its one flush stays, it stores the delivery).
- The head is not slower than the base: its p50 and p95 are equal or lower on every route, its p99 within 1.5 ms; one request of 2,000 at the head (100.9 ms) and one of the coordinator's 1,600 (105.8 ms) went over 100 ms, single requests the base shows just below it (98.4 ms).
- By the decision of 2026-12-16 in task 01a27f02 ("If the head is not slower than the base within noise, the outliers are the VM"), these single requests are the contention of the shared work VM and no violation.
- Until #1734 partly measured with the reason that a request over 100 ms was seen on a shared VM; since #1734 such a request makes the call a violation until CI measures it within the bound.
- Measured again 2026-12-17 for #1495 (the owner's dead-man messages listed with the notices, ADR-1495) on one 1-core work VM with PostgreSQL 16, interleaved base, head, base, head, 200 warm requests per route and run, `tests/platform/hub/monitorops/test_notices_timing.py`, base c3ce65b (`develop`) and head d6fbda1; median, p99 and slowest in ms per run.
- Notices only: GET base 2.4, 3.3, 3.4 / 2.7, 3.5, 3.6; head 2.5, 3.7, 4.0 / 2.1, 2.9, 3.2.
- POST delivered: base 12.3, 27.4, 29.1 / 12.6, 18.8, 23.2; head 12.1, 18.5, 24.0 / 12.4, 22.4, 25.0; held, refused and a repeated delivered stay below 10 ms on both sides.
- Head with 20 open dead-man messages among the 100 listed items, beside 220,000 delivered messages: GET 2.9, 3.9, 5.9 / 3.4, 5.2, 5.2; POST delivered 12.8, 15.6, 16.6 / 13.3, 15.2, 16.1; held, refused and a repeated delivered at most 4.7 ms.
- 0 of the 6,000 head requests over 100 ms; the head is not slower than the base within noise.
- With the restart prompts of ADR-1495 section 1 (channel `session`), measured 2026-12-17 for #1495 on one 4-core work VM with PostgreSQL 16, 2 runs of 200 requests per path after 20 warm ones (`tests/platform/hub/monitorops/test_notices_timing.py`).
  The scene: 20 open restart prompts of monitor sessions live on the device, listed after the orchestrator's prompt of 100 items, beside 20,000 open restart prompts of ended sessions and 200,000 delivered ones; median, p99 and slowest in ms per run.
- GET with the restart prompts: 4.0, 6.0, 6.2 / 3.7, 5.0, 5.2.
- POST with a restart prompt's key: held 2.8, 4.4, 4.6 / 3.1, 4.9, 5.0; delivered (from open each time) 3.5, 5.2, 5.3 / 3.3, 4.6, 4.8; a repeated delivered 3.0, 5.0, 5.5 / 2.7, 4.2, 4.4.
- The same runs, the paths measured before: GET with notices only 3.2, 4.4, 5.2 / 3.3, 4.7, 4.9, with the dead-man messages 3.9, 6.6, 8.0 / 4.2, 5.6, 5.8; POST delivered 12.8, 15.1, 16.2 / 13.1, 16.6, 16.7 and with the messages 15.5, 17.4, 17.9 / 12.6, 15.6, 16.2; held, refused and a repeated delivered at most 19.6 ms; 0 of the 5,600 requests of these paths in both runs over 100 ms.
- On staging run 50105205581 (heavy suite, GitHub's runners) two of 200 requests of `delivered` took 139.4 and 236.8 ms.
- #1503 lets the audit guard of a write request (`agent_hub.http.writelog`) probe only the newest row the request appended instead of reading back all of them (100 for a delivered report).
- Before and after #1503, 200 requests each (`tests/platform/hub/monitorops/test_notices_timing.py`), on one 4-core work VM with PostgreSQL 16, base 250e7d1: `delivered` slowest, p99 and median 16.9, 16.7, 14.3 → 14.1, 13.9, 12.3 ms; the other paths unchanged within 1 ms.
- ADR-1490 adds the kind `supervision` to both routes and one correlated subquery (the task's newest row of `hub.task_supervision`, by the index `task_supervision_task`) to the attention statement `_INPUTS`.
- Measured again 2026-12-17 at the final head of #1490 (code of eaed37c) on one 2-core work VM with PostgreSQL 16, interleaved base, head, base, head over two rounds, 200 requests per route and run after 20 warm ones, with the repository's `_measure` (slowest, p99 and median in ms), base 65dd025 (the merge base with develop, with #1503).
- Kind `monitor` (`tests/platform/hub/monitorops/test_notices_timing.py`), GET: base 4.1, 4.1, 2.9 and 3.2, 2.9, 2.3; head 3.6, 3.6, 2.7 and 3.1, 3.1, 2.7.
- Kind `monitor`, POST delivered: base 16.7, 16.5, 12.5 and 11.7, 11.6, 10.5; head 11.9, 11.8, 10.5 and 14.4, 13.1, 10.5; held, refused and a repeated delivered stay at or below 7.4 on both sides.
- Kind `supervision` (head only, `tests/platform/hub/supervision/test_supervision_timing.py`): 100 wakes of the measured device (99 listed), 20,000 rows of the last day of 2,000 idle main sessions on another device and 200,000 older rows, beside the monitor test's volume.
- The rows of the other device's tasks are wakes, escalations and deliveries reported after the escalation, so the newest row of each of those tasks is such a late `delivered` row; the older rows hold all four events.
- Its GET: 5.4, 5.4, 4.3 and 5.4, 5.4, 4.4; held 2.3, 2.3, 1.8 and 3.9, 3.5, 1.8; refused 2.6, 2.4, 1.8 and 5.2, 3.2, 1.8; delivered 3.1, 3.1, 2.5 and 3.8, 3.6, 2.6; delivered again 2.7, 2.6, 2.0 and 2.6, 2.6, 2.0.
- Before an earlier repair the list of wakes read every wake of the last day of every device (16.8 ms in the database, GET 99.5, 88.7, 18.6 at this volume); it starts from the live sessions of the calling device (`session_device_live`) and the newest row of each of their tasks (0.5 ms in the database).
- `_INPUTS`, through `PUT /v1/tasks/{task}/fields` with a change of the status (it refreshes the attention record), for a task with a person's prompt on the monitor volume: base 8.8, 8.5, 5.7 and 7.3, 7.3, 5.2; head 7.8, 7.6, 5.3 and 8.1, 8.1, 5.3.
- The same for a task with its wake and 2,000 older rows of its own (wakes, escalations and deliveries after them): 8.8, 8.3, 5.8 and 7.0, 6.8, 5.7.
- The sweep's statements on the same volume, timed around each call on one connection (no route runs them): `_CANDIDATES` (`store.candidates`, a pass of 500) 0.7, 0.6, 0.6 and 0.7, 0.7, 0.6; the facts of a woken task (`facts.read`) 2.1, 1.9, 1.6 and 2.1, 2.0, 1.6.
- No request or statement of #1490's measurement went over 100 ms.
- The coordination with ADR-1517 (ADR-1490 §5, commit 685246b) changes no route: it adds to the supervision's `facts.read` one `EXISTS` per pull request over `hub.core_pull_order` (index `core_pull_order_once`).
- It adds to the guard's sweep one statement per decided pull request, rule 5 (`openpulls.store.supervised`): the task's `woken` and `escalated` rows of `hub.task_supervision` by the index `task_supervision_task`, `heads @>` the pull request's row at its head.
- Measured 2026-12-17 with `tests/platform/hub/supervision/test_supervision_timing.py` (the sweep's statements on the volume above, a woken head named), on one 2-core work VM with PostgreSQL 16, three runs, slowest, p99 and median in ms.
- `facts.read` with the guard's orders: 3.7, 3.6, 3.1; 5.1, 4.9, 3.5; 4.4, 3.9, 3.1; without them in the same runs: 4.5, 4.2, 3.1; 4.1, 4.0, 3.2; 5.4, 5.1, 4.0, so the subquery costs nothing measurable.
- Rule 5 of the guard: 1.0, 1.0, 0.7; 1.0, 1.0, 0.7; 1.2, 1.0, 0.7; `_CANDIDATES` in the same runs 1.4, 1.4, 1.0; 1.7, 1.6, 1.2; 1.5, 1.5, 1.2 (this VM was slower than the one of the measurement above for the unchanged statement too).
- The skip per pull request and head, whatever the task (ADR-1490 §5, the fix of Review 1 at 9a261f9), changes no route either.
  Rule 5 now reads the rows of every task with a link that moved the pull request's head (index `core_pull_task_pull`, then `task_supervision_task`); the converse counts an order of any task (index `core_pull_order_once`).
  While both switches are on, each sweep tries one transaction-level advisory lock per pull request (`facts.lock_pulls`: one statement for the task's pull requests, then one lock each).
- Measured 2026-12-18 with the same test on one 2-core work VM with PostgreSQL 16, three runs, slowest, p99 and median in ms.
- Rule 5 of the guard: 1.9, 1.8, 1.2; 1.5, 1.4, 0.9; 5.3, 4.8, 1.1; `facts.read` with the guard's orders 5.7, 5.6, 4.2; 3.8, 3.6, 2.9; 4.3, 4.2, 3.1, without them 5.2, 5.2, 4.0; 3.9, 3.8, 3.1; 4.4, 4.0, 2.5.
- `facts.lock_pulls` of the woken task: 1.3, 1.2, 0.5; 0.7, 0.6, 0.3; 0.6, 0.6, 0.3; `_CANDIDATES` in the same runs 2.2, 2.1, 1.2; 1.5, 1.5, 1.1; 1.5, 1.5, 1.0, so this VM was again somewhat slower for the unchanged statement, and every statement stays far below 100 ms.
- The amendment of ADR-1517 of 2026-12-19 (#1857) changes no route of the notices.
  The guard's sweep reads the newest order of a head by the new index `core_pull_order_head` instead of `core_pull_order_once`, and writes a `waits` or `no_task` order once per head; the supervision's `EXISTS` over the guard's orders uses the same index.
  The access decision asks `openpulls.store.works_on_open_pull` (one `EXISTS` over the task's links by the index of `hub.core_pull_task` on the task) only for a session the urgency rule would hold, after the hosted orchestrator's lookup.
- Measured 2026-12-19 at the code of #1857 on one 2-core work VM with PostgreSQL 16, one run, slowest, p99 and median in ms: the kind `pull` GET 7.8, 7.6, 4.3, held 4.5, 4.3, 2.6, delivered 5.0, 4.7, 2.6, delivered again 4.2, 4.1, 2.6.
- The same run, the kind `supervision`: GET 11.6, 10.5, 7.1, delivered 6.6, 6.6, 4.6; `facts.read` with the guard's orders 3.4, 3.4, 2.0; rule 5 of the guard 1.5, 1.3, 0.9; `tests/platform/hub/urgency/test_timing_held.py` passed within its bound.
- The bulk seed of 20,000 ended orders in `test_openpulls_timing.py` now runs on the owner's connection: with the second index it took 209 ms through the hub's measured pool, a statement of the test, not of the hub.
- On develop 82805c81 (platform-runner run 50408601991, job 155529333199, GitHub's runners) one of 200 requests of the coordinator's repeated `delivered` took 114.0 ms, its `COMMIT` 105.2 ms: the repetition locked the mode's row `FOR UPDATE` before it found the job delivered, so a report that changes nothing wrote a row lock and waited for the flush of a commit of its own.
- #1724 answers a repeated `delivered` from the route's read when the job's `delivered_at` is set (it is set once and never cleared), without the lock; a first report still decides under the lock.
- Before and after #1724 on one 4-core work VM with PostgreSQL 16 (`tests/platform/hub/coordinator/test_coordinator_timing.py`, WAL read with `pg_walinspect`), per repeated `delivered`: durable commits 1 → 0, WAL median 520 B (one `Heap LOCK` record and the commit) → 0 B, statements 13 to 14 → 11 to 12; slowest, p99 and median 27.5, 5.7, 4.0 → 5.7, 4.8, 3.2 ms.
  The other paths are unchanged: a first `delivered` keeps its one commit (row lock, update and audit), `held` and the GET write nothing.

### V25

- Call: `PUT /v1/me/settings` (15 live sessions of the owner), `PUT /v1/subscriptions/{id}` (a credential store, 15 live sessions) and `PUT /v1/tasks/{task}/model` (5 live sessions), with every session held (the volume below, `tests/platform/hub/urgency/test_timing_held.py`).
- Cells over 100 ms: warm, on GitHub's runners in platform-runner run 50408601991 (develop 82805c81, job 155529333235, 2026-12-18), 30 requests each, median and slowest: settings 86.6 and 145.2 ms, credential store 103.5 and 133.5 ms.
- The task model: 51.3 and 58.0 ms in the same run, but slowest 101.4 ms on a work VM before #1663 (below), so it is a violation as well; `POST /v1/device/outbox` measured 109.9 and 122.1 ms there and is the violation [V2](#v2).
- Until #1734 the three calls were held in M51, on the figures of a work VM that runs about 1.3 to 1.6 times faster than GitHub's runners.
- Cause: the request made the per-session model access decisions of the owner's live sessions itself, about 144, 174 and 77 statements per request (below); each request makes one necessary durable commit (the setting or credential with its audit row).
- Repair: #1673 moves those decisions after the answer (`agent_hub.models.pending`); on its head 47aaeb21 the settings request made about 30 statements and one durable commit on a 4-core work VM (measured by #1734 with `pg_walinspect`).
- The repair is measured on work VMs only (below), not on CI: the three calls stay violations until the job `timing` measures them within the bound.
- Measured: 2026-12-18 by GitHub's runners in the run above (the CI figures); the repair's statements and commits by #1734 on a work VM with 4 cores.
- Until #1734 this entry was M51 (held); its record follows.
- Calls: `PUT /v1/me/settings` (15 live sessions), `PUT /v1/subscriptions/{id}` (a credential store, 15 live sessions) and `PUT /v1/tasks/{task}/model` (5 live sessions), which decide the model access of the owner's live sessions again.
- Beside them `POST /v1/device/outbox` with a reading of the subscription 15 sessions run on, which keeps its state [V2](#v2) for its body.
- The volume is that of `tests/platform/hub/urgency/test_timing.py` and `test_timing_held.py`: 200,000 sessions, 100,000 ended holds and 20 further subscriptions with a reading each.
- Before #1663 each decision read every further subscription's newest reading and its owner's eligibility on the device statement by statement (`agent_hub.models.access`).
- It also read the organization's subscriptions, the owner's own record and duplicate account and the limits of the same keys once per session.
- #1663 reads each of them in one statement for all subscriptions (`subscriptions.store.readings_of`, `credentials.eligibility.eligible_owners`) and once per pass of `decide_again` (`Pass.shared`).
- The decisions, the audit rows and the commits stay the same.
- Statements per request, base c048c1e to head: settings 967.5 to 144.5, credential store 996.5 to 173.5, task model 339.5 to 76.5.
- The outbox reading over all its scenarios: 474.8 to 116.2 statements per request.
- The commits per request stay the same: settings 3, credential store 4, outbox reading 3.7, task model 3.
- Median and slowest of 30 requests in ms follow, two rounds of the base, then two of the head, as "nothing held / every session held".
- Settings: base 170.1, 216.4 and 163.9, 205.9 / 170.6, 211.0 and 168.8, 211.3; head 33.0, 48.0 and 33.9, 50.9 / 40.2, 68.7 and 39.6, 51.3.
- Credential store: base 175.3, 196.8 and 165.0, 186.0 / 179.8, 202.9 and 176.9, 183.6; head 39.9, 54.8 and 40.3, 42.1 / 46.2, 48.9 and 46.6, 48.3.
- Task model: base 63.3, 101.4 and 46.5, 63.2 / 62.6, 67.2 and 63.9, 84.3; head 19.9, 22.9 and 20.1, 22.8 / 22.2, 26.0 and 21.5, 25.2.
- Outbox reading with every session held: base 180.6, 212.9 and 182.6, 196.9; head 47.6, 53.1 and 48.4, 52.7.
- Outbox reading that changes every order: base 80.5, 120.9 and 79.5, 119.0; head 46.4, 58.9 and 46.3, 65.3.
- Of five head runs of `test_timing_held.py`, one failed the bound on a single outbox request of the held scenario at 173.5 ms (median 45.0), a P1 overrun whose cause is not traced (the traced requests of that call spend about 25 ms in statements).
- Measured: 2026-12-18 by #1663 with the client as the tests measure (an upper bound of ADR-1191 section 2), on one work VM with 4 cores (aarch64) and PostgreSQL 16; the statements from the hub's own recording (`agent_hub.http.timing`).
- The tests bind every measured call to 100 ms since #1663 (`_bound` of `tests/platform/hub/urgency/test_timing.py`); CI's timing job has not run them on the head yet.
- GitHub's runners ran the base 1.3 to 1.6 times slower than this VM, so the slowest head figures (settings 68.7 and outbox change 65.3 ms on 419fc61, credential store 70.4 ms on fd6ed9b) leave no margin at the upper factor.
- The ID is M51 since #1678: #1663 had written this entry under M49, which #1660 had taken first, and #1668 takes M50.
- #1673 takes the decisions out of these requests (ADR-1191 section 4): each writes its change and one open row of `hub.access_pending` in its transaction (migration `20261218193348_access_pending`), and the notification worker decides right after the answer, one session per transaction (`agent_hub.models.pending`).
- The same holds for `POST /v1/tasks/{task}/model-consent`, the stores and removals of `/v1/me/credentials/{kind}`, `/v1/device/credentials/{owner}/{kind}`, `/v1/subscriptions/{id}` and `/v1/device/subscriptions/{id}`, and the outbox facts of a model access; `GET /v1/me` counts a person's open rows (`access_decisions`, one indexed statement); both hold as [M58](#m58).
- The request's work no longer grows with the live sessions; the worker's grows, one short transaction per session.
- Median and slowest of 30 requests in ms, base e3dc522 then head, two rounds each, "nothing held / every session held", in the same tests (`_writes` binds the real worker and waits for it after each request, outside the measure).
- Settings: base 26.2, 42.1 and 28.5, 40.7 / 29.7, 38.9 and 37.1, 64.2; head 8.9, 15.6 and 8.3, 13.1 / 8.7, 14.4 and 7.9, 13.2.
- Credential store: base 30.3, 32.6 and 36.2, 41.8 / 38.2, 44.5 and 39.5, 47.4; head 11.5, 13.1 and 12.7, 15.2 / 12.8, 17.4 and 12.6, 15.1.
- Task model: base 15.4, 18.0 and 16.6, 20.1 / 17.8, 22.5 and 21.1, 27.7; head 9.6, 14.6 and 9.7, 13.6 / 9.5, 13.9 and 8.4, 11.0.
- Outbox reading: base 13.8, 15.7 and 16.0, 18.8 / 38.5, 73.5 and 41.1, 46.4; head 15.1, 17.6 and 17.0, 21.0 / 14.6, 25.4 and 12.5, 18.5; the reading that changes every order: base 36.4, 48.9 and 34.5, 51.9, head 16.1, 19.2 and 17.0, 20.8.
- The worker after them: about 430 statements per settings change or credential store of 15 sessions, 150 per task model change of 5, 510 per outbox reading of 15 held sessions; 0 of every statement of the worker over 100 ms, the longest 3.5 ms (`agent_hub.http.timing`, owner `signal notifications`).
- A third head run after the review fixes (a failed decision stays open for its retry; every row names the person it concerns): requests at most 20.0 ms, the worker's longest statement 68.4 ms once and 0 over 100 ms.
- The tests bind every measured request and every statement of the worker after it to 100 ms (`_writes` and `_bound` of `tests/platform/hub/urgency/test_timing.py`), the reading that changes every order as well since #1673.
- Measured: 2026-12-18 by #1673 with the client as the tests measure (an upper bound of ADR-1191 section 2), on one work VM with 4 cores (aarch64) and PostgreSQL 16; these are figures of a work VM only, so the three calls stay this violation until a run of CI measures them within the bound.

### V26

- Call: `POST /v1/platform/log` with one entry (until #1734 M3).
- Cells over 100 ms: before #1300, three requests each the first after a hub start, 98.4 to 171.1 ms.
- Repair: #1300 (merged 2026-12-15), three requests at 8.7 to 14.6 ms on a work VM; no series of warm requests and no run on CI, so the call stays a violation until CI measures it within the bound.
- Measured: by #1300; until #1734 held as M3.
- Until #1734 this entry was M3 (held); its record follows.
- Call: `POST /v1/platform/log` with one entry: 8.7 to 14.6 ms (98.4 to 171.1 ms before).
- Measured by #1300 (merged 2026-12-15); three requests, each the first after a hub start; no series of warm requests.

### V27

- Call: `GET /v1/me/host` (until #1734 M8).
- Cells over 100 ms: warm on a work VM with 4 vCPU, before #1199's recording (code of fc514f6), 160.8 ms, and 128.8 ms in the run at 2147f95.
- Repair: #1199 and the volume runs of #1382 measured it below the bound on work VMs only; it stays a violation until CI measures it within the bound.
- Measured: by #1199 and #1382; until #1734 held as M8.
- Until #1734 this entry was M8 (held); its record follows.
- Call: `GET /v1/me/host`.
- Volume test run 1 on 8286b60 (section [Violations](#violations)): 0 of 20, 25.6 ms, 2.2 ms / 0 of 5, 19.0 ms, 2.3 ms.
- Volume test run 2 on 8286b60: 0 of 20, 17.3 ms, 1.4 ms / 0 of 5, 12.7 ms, 2.8 ms.
- Volume test run 3 on a9246d0: 0 of 20, 11.9 ms, 1.0 ms / 0 of 5, 13.6 ms, 1.3 ms.
- Volume test run 5 on 2633a82: 0 of 20, 23.5 ms, 2.1 ms / 0 of 5, 20.3 ms, 4.7 ms.
- Volume test run 6 on 55c30f5: 0 of 20, 8.7 ms, 1.1 ms / 0 of 5, 16.4 ms, 3.3 ms.
- Volume test run 7 on 55c30f5: 0 of 20, 11.9 ms, 1.0 ms / 0 of 5, 19.3 ms, 1.9 ms.
- Volume test run 8 on 65aabb8: 0 of 20, 10.8 ms, 1.0 ms / 0 of 5, 14.9 ms, 1.2 ms.
- Volume test run 9 on 65aabb8: 0 of 20, 16.1 ms, 1.6 ms / 0 of 5, 20.6 ms, 1.6 ms.
- Volume test run 10 on 539a5dc: 0 of 20, 18.2 ms, 1.8 ms / 0 of 5, 24.0 ms, 4.2 ms.
- Volume test run 11 on 539a5dc: 0 of 20, 9.3 ms, 1.0 ms / 0 of 5, 18.7 ms, 1.9 ms.
- Read on no rows in the volume test's scene: `host_bridge` and `host_release` (production has rows, how many is not known here), by the user, so its held state rests on runs 1 to 11 at this volume with that limit.
- Measured: 2026-12-16 by #1382, the volume test runs above; no call writes the writer's host bridge, so every run measured its declared scene: the current code per request at a volume like production's, so the call is no longer only partly measured.
- Before, as the entry P3 until #1382: measured warm by #1199 on the hub suite's scene (small), work VM with 4 vCPU; on the code of fc514f6, before #1199's recording, 160.8 ms in an earlier three-run measurement (300 requests per call and run) and a slowest request of 128.8 ms in the run at 2147f95; after the recording the slowest request of that run 43.1 ms.
- Not measured: a cold page cache; the cause of the slow requests on the code before #1199 is not examined.

### V28

- Call: `GET /v1/monitoring/capacity` (until #1734 M19).
- Cells over 100 ms: warm, one request of 133.2 ms (`1h`) in the eighth run of #1457's measurement of the core-weighted total (50 devices), on a work VM with 4 cores; whether the code or the machine caused it is not known.
- Repair: none yet; seven later runs on the work VM showed no request over 100 ms, which does not lift the observed one.
- Measured: by #1457 (`tests/platform/hub/monitoring/test_capacity_timing.py`) on a work VM with 4 cores; until #1734 held as M19.
- Until #1734 this entry was M19 (held); its record follows.
- Call: `GET /v1/monitoring/capacity` of an organization with 10 devices: 20 warm requests each, before #1415 → with it.
- While the rollup pass has never run: `1h` median 5.8 → 3.8 ms, slowest 7.8 → 4.9 ms; `5h` median 9.4 → 7.5 ms, slowest 11.1 → 8.5 ms.
- With the rollups and back-fills done and the pass 10 minutes back: `1h` median 7.0 → 6.6 ms, slowest 10.4 → 7.7 ms; `5h` median 9.0 → 8.9 ms, slowest 11.6 → 9.5 ms; `24h` median 9.0 → 8.9 ms, slowest 10.7 → 11.3 ms.
- Volume: as M32 (since #1734 [V34](#v34)), and the 10 devices of the organization sampled every 15 s for 7 hours (16,800 more raw samples).
- Measured: 2026-12-16 by #1415, through the hub's application in a test process on a work VM with 2 cores and PostgreSQL 16, the hub's own time from `Server-Timing`.
- The core-weighted total of #1457 with 50 devices (the database's path above the device lines), each request timed around the hub app's whole ASGI stack as ADR-1191 §2 says, the slowest of 20 requests per range, the worst of 6 runs before → of 7 runs with it: `1h` 9.6 → 11.4 ms, `5h` 27.2 → 25.1 ms, `24h` 19.8 → 21.6 ms, `7d` 19.3 → 24.4 ms, `30d` 23.2 → 27.1 ms, `90d` 22.9 → 26.4 ms.
- An eighth run with it, the first after lint and type jobs in the same work VM, had one request of 133.2 ms (`1h`, the first range timed, median 7.9 ms in the other runs) and 38.7 ms for `5h`; the 7 runs after it did not show it again, and whether the code or the machine caused it is not known.
- Volume of that measurement: raw samples of 7 hours and 5-minute rollups of 91 days for every device, the two-hour rollups and device steps back-filled; `tests/platform/hub/monitoring/test_capacity_timing.py` (marker `timing`) on a work VM with 4 cores and PostgreSQL 16.

### V29

- Call: `GET /v1/me/github-identities` (until #1734 M25).
- Cells over 100 ms: on the volume data set before it was settled, 104.7 and 141.8 ms while a checkpoint forced by the restore ran.
- Repair: none yet; the settled runs (0 of 1,000 and 0 of 3,000 over 100 ms) are of work VMs, and CI has not measured the call.
- Measured: by #1395; until #1734 held as M25.
- Until #1734 this entry was M25 (held); its record follows.
- Call: `GET /v1/me/github-identities` on the volume data set: 1,000 sequential requests, median 12.2 ms, p99 35.5 ms, slowest 61.6 ms, 0 over 100 ms, on the settled volume database.
- Before the volume database was settled: single requests of 104.7 and 141.8 ms while a checkpoint forced by the restore ran.
- Inside the task page's visit, beside four other reads at the hub: 27 to 58 ms in #1395's clean run, 71 ms in the volume gate's run at the head of #1395's second review round (06-web.md section 12.2a, the page is not held).
- Three further series by the method of #1395's measurement of a task's children (#1447), each the first use after a hub start: 0 of 3,000 over 100 ms, the first requests 62.5 to 86.2 ms, medians 7.3 to 9.2 ms.
- Measured: 2026-12-16 by #1395; the route is unchanged by #1395.

### V30

- Call: `GET /v1/orgs/{org}/topics/{topic}/timeline` (until #1734 in M26, now [V60](#v60)) and `GET /v1/me/pr-involvement` (until #1734 M1).
- Cells over 100 ms: the timeline before its repair inside #1394, 220 to 590 ms; in a probe of #1394 with grown garbage collections, 1 to 5 of 1,000 requests of the timeline and of `GET /v1/me/pr-involvement` over 100 ms (5 to 29 ms of statements in them).
- Repair: #1394 (the timeline's epic filter and summary); its later run had 0 of 14,000 over 100 ms on a work VM; CI has not measured either call, so both stay violations.
- Measured: by #1394; until #1734 held as M26 and M1 (M26 kept `GET /v1/tasks/{task}` until #1851, since then the violation [V60](#v60), which holds M26's figures).
- Until #1734 this entry was M1 (held); its record follows.
- Call: `GET /v1/me/pr-involvement` (10 places named, 4,000,000 audit rows, 401 pull requests in 8 workgroups).
- On develop 907b1e0: warm 14.9 ms, p95 19.7 ms, slowest 20.6 ms; audit cold 42.7 ms, p95 54.4 ms, slowest 55.1 ms; fully cold 47.3 ms, p95 65.4 ms, slowest 66.2 ms; 0 of 90 over 100 ms.
- With #1370 (merged into develop on 2026-12-16, after this file's base): warm 12.7 ms, p95 16.1 ms, slowest 16.7 ms; audit cold 37.6 ms, p95 45.3 ms, slowest 46.7 ms; fully cold 43.1 ms, p95 51.6 ms, slowest 61.0 ms; 0 of 90.
- Measured: 2026-12-16 by #1370, which reads the rights and the places in one read each (23 to 32 statements per request instead of 49 to 58).

### V31

- Call: every route of the former M27: the backlog `GET /v1/orgs/{org}/boards/{board}/backlog` and its tasks `.../backlog/tasks`, the board's archive `POST .../boards/{board}/archive` and sprints `GET .../boards/{board}/sprints`, and `GET`, `PUT`, `POST .../archive`, `.../complete`, `.../start`, `.../unarchive` and `GET .../health` of `/v1/orgs/{org}/sprints/{sprint}`.
- Cells over 100 ms (work VMs, #1393): the backlog 194.2, 154.5 and 141.0 ms, the backlog proper 220.6 ms, the Kanban backlog's tasks 116.7 ms, the sprint's tasks over 100 ms in an earlier run, the archive of a sprint 114.5 ms, the completion of a sprint of 1,000 tasks 1,755.8 and 687.3 ms before the bound of 50 tasks.
- Repair: #1393 (the bound of 50 tasks, `task_todo`, quieting); runs 6 to 9 had none of these calls over 100 ms on work VMs; CI has not measured them, so they stay violations.
- The other routes of the former M27 (board archive and sprints, sprint `PUT`, start, unarchive and health) are violations as well: an earlier run of #1393 had further requests over 100 ms that its record counts as pauses of the test process without naming their calls, so none of these routes can be excluded.
- Measured: by #1393 on work VMs; until #1734 held as M27.
- Until #1734 this entry was M27 (held); its record follows.
- Calls: the sprint routes of WM-07 (#1393) and the backlog, at the bound `CAPACITY` of 50 tasks per sprint (`agent_hub.workplan.store`); the board's view, cards and lanes with `?sprint=` are measured in [V32](#v32) with their figures of this scene, `PUT /v1/tasks/{task}/fields` is [V39](#v39) and `PUT /v1/orgs/{org}/boards/{board}` [V40](#v40).
- The entry rests on runs 8 and 9, on the merged code of 9f34435 (#1393 with develop 65dd025 merged): the served hub, every request judged alone; runs 1 to 7 below measured earlier code through the hub's application in a test process.
- Method of runs 8 and 9: the scene built through the hub and grown in SQL; then `VACUUM (ANALYZE)` of the whole database as the superuser of the test server, a wait until no autovacuum worker ran, and a `CHECKPOINT`.
- Then the real `python -m agent_hub serve` ran on that database (`agent_hub.cli.build_server`, so its start ends with `freeze_start_heap`, ADR-1300), with every feature on, its jobs running and the request limits raised, as `scripts/hub_test_server.py` launches it.
- The requests went over HTTP from another process, one at a time, signed as in production.
- The measure of runs 8 and 9: the hub's own line `hub.request ... ms=` of `agent_hub.http.timing` for every single request; autovacuum on; PostgreSQL logged every statement of 50 ms or more.
- Cells of runs 8 and 9: of each read the first five requests after the hub's start, 1,000 warm requests and 20 on fresh connections (the client's connection closed and opened anew).
- Of each write 1,000 requests (500 of the acts on 50 tasks), the state for the next one set between them outside the measured request; figures below are warm median, p99 and slowest.
- Run 8 (100,000 tasks in the topic; the scene of run 6), reads: `GET .../boards/{board}/sprints` 2.9, 4.2, 5.1 ms; `GET .../sprints/{sprint}` 3.0, 5.5, 7.5 ms; `GET .../health` 3.4, 6.3, 9.7 ms.
- Run 8: the backlog of the Scrum board 15.0, 21.7, 25.7 ms; its backlog proper (`limit=200`) 21.1, 27.4, 31.4 ms; a sprint's tasks (`limit=200`) 7.5, 19.7, 52.9 ms.
- Run 8: the backlog of the Kanban board 7.9, 11.1, 15.4 ms and its tasks (`limit=200`) 21.3, 27.9, 35.2 ms.
- Run 8, writes: `PUT .../sprints/{sprint}` new 20.8, 39.3, 71.9 ms and its days 5.8, 65.0, 89.8 ms; the archive of an empty sprint 44.4, 68.9, 81.5 ms and its unarchive 6.1, 16.5, 56.0 ms.
- Run 8, the acts on 50 tasks (5 of them in a workgroup the writer does not read): start 5.2, 11.7, 17.8 ms, complete into the next sprint 19.8, 32.2, 40.1 ms, archive 19.0, 32.2, 40.2 ms.
- Run 8: the archive of a board that settles a planned sprint of 50 tasks (`POST .../boards/{board}/archive`) 21.6, 34.0, 39.7 ms.
- Run 8: 0 of 28,350 measured requests over 100 ms - this entry, [V32](#v32), [V39](#v39), [V40](#v40), the prompts of [V6](#v6) and `GET /v1/tasks/{task}` of a story with 49 sub-tasks (5.3, 9.4, 14.8 ms).
- Run 8: the first five requests and those on fresh connections of every read at most 52.5 ms.
- Run 8, statements of 50 ms or more in PostgreSQL's log: 147 that take the audit chain's lock (`agent_hub.audit.chain.append_audits`, up to 76.6 ms) while connections of the hub that read and verified the chain (`hub.audit_verify`) held it, and one other advisory lock of 68.3 ms.
- Besides them 10 statements of a job of the hub, not of a request, up to 105.4 ms at this volume: `SELECT t.id FROM hub.task t WHERE t.state = 'scheduling' OR EXISTS (...)` of `agent_hub.attention.jobs`, which #1393 does not change.
- Run 9 (500,000 tasks in the topic, its reads only): the backlog of the Scrum board 15.3, 21.0, 23.6 ms (first five at most 46.0 ms); its backlog proper 21.6, 27.9, 31.2 ms (first five at most 57.9 ms); a sprint's tasks 7.8, 18.3, 39.8 ms.
- Run 9: the backlog of the Kanban board 8.2, 11.9, 15.3 ms and its tasks 21.9, 26.1, 29.5 ms; the sprints, the sprint and its health at most 12.8 ms.
- Run 9: 0 of 13,325 requests of these calls and of the Scrum board's view, cards and lanes ([V32](#v32)) over 100 ms.
- So the backlog's figures do not grow with the topic: the backlog proper median 21.1 ms at 100,000 and 21.6 ms at 500,000 tasks (one walk of at most 1,001 tasks along the rank, `agent_hub.workplan.view._figures`), against 135 ms at 100,000 tasks before.
- Runs 6 and 7 rest on the code of fd8fb1f (#1393 with develop 355203d merged; the backlog's figures over its first 1,000 tasks by rank, the index `task_todo`, the padded audit rows of an act).
- Scene of run 6: one organization, one topic of 100,224 tasks in the workgroup the reader reads (half completed and ranked first, a fifth in progress, the rest to do; points on 70 %, a remaining estimate on a third), 100 closed sprints of 50 completed tasks.
- Its boards: a Scrum board (points, swimlane epic) with its active sprint of 50 tasks (10 of a workgroup neither the reader nor the acting writer reads) and 19 planned sprints of 40 tasks, and a Kanban board.
- Scene of run 7: the same at 500,224 tasks in the topic, its reads only.
- The scenes were seeded in SQL from tasks the hub built; the acts ran on further Scrum boards of the topic, one cycle per request, the cycle's state set in SQL and through the routes outside the timer.
- Method: `VACUUM (ANALYZE)` as superuser, a `CHECKPOINT`, autovacuum off, the hub's start step `agent_hub.app.freeze_start_heap` (ADR-1300), the request limiter off (the test clock does not move), the test client's contract check off, and every 25 requests, outside the timed request, the test process's objects collected and frozen.
- The measure: the hub's own recording (`agent_hub.http.timing`), a fresh recording per request: the route's request and the longest statement it owned; PostgreSQL logged every statement of 50 ms or more and every checkpoint.
- Cells: the first five requests after the scene, 1,000 warm requests and 20 on fresh connections (every idle connection of the pool closed and replaced) of each read; 1,000 requests of each write; figures below are warm median, p99 and slowest.
- Run 6, reads: `GET .../boards/{board}/sprints` 7.6, 10.7, 98.7 ms (a statement of 90.3 ms that PostgreSQL did not log, so the process's, not the database's); `GET .../sprints/{sprint}` 6.1, 10.7, 15.2 ms; `GET .../health` 6.4, 11.2, 15.1 ms.
- Run 6, the backlog of the Scrum board 18.9, 28.6, 37.9 ms; its backlog proper 14.5, 21.2, 26.9 ms and its next page 13.4, 22.0, 30.6 ms; a sprint's tasks (`limit=200`) 11.9, 19.9, 26.2 ms.
- Run 6, the backlog of the Kanban board 11.3, 16.7, 28.7 ms; its tasks (`limit=200`) 22.0, 37.2, 40.3 ms.
- Run 6, writes: `PUT .../sprints/{sprint}` new 6.3, 11.2, 21.5 ms and its days 7.0, 11.2, 15.7 ms; archive of an empty sprint 9.3, 17.5, 26.2 ms; unarchive 6.6, 11.6, 19.2 ms.
- Run 6, the acts on 50 tasks (5 of them in the workgroup the writer does not read): start 8.6, 16.1, 32.1 ms; complete into the next sprint 26.7, 43.3, 51.0 ms; archive 23.8, 38.1, 50.5 ms; the archive of a board that settles a planned sprint 32.0, 44.7, 67.9 ms.
- Run 6: the first five requests and those on fresh connections of every read none over 62 ms; in all, of 30,600 requests of this entry, [V32](#v32), [V39](#v39) and [V40](#v40), 2 over 100 ms, each its `COMMIT` (157.8 and 163.7 ms, logged by PostgreSQL; the second while a checkpoint the WAL had started was writing), no statement of the code over 100 ms.
- Run 7 (500,224 tasks in the topic): the backlog of the Scrum board 20.5, 41.2, 47.6 ms (first five 53.6 to 62.9 ms, fresh connections at most 71.7 ms, its longest statement 18.6 ms); its backlog proper 16.5, 22.0, 28.1 ms; a sprint's tasks 13.2, 18.9, 25.1 ms.
- Run 7: the backlog of the Kanban board 10.7, 15.5, 22.9 ms; its tasks (`limit=200`) 21.2, 36.5, 42.0 ms (fresh at most 76.9 ms); the sprints, the sprint and its health at most 16.7 ms; 0 of 15,375 requests of these calls and of the Scrum board's view, cards and lanes ([V32](#v32)) over 100 ms.
- The backlog's figures before this round grew with the topic (the count and the estimate over every task in no sprint: 135 ms at 100,000 tasks in Review 2 of #1393).
- Since then they are over its first 1,000 tasks by rank, with `more` (`agent_hub.workplan.view._figures`): one walk along `task_backlog` or `task_todo` that stops after 1,001 tasks.
- In an earlier run on the same scene, on the code before `task_todo`, the Kanban backlog's tasks took 40.8 ms median and 116.7 ms at most (2 of 1,000 and 1 of 20 fresh over 100 ms), its statements 25 ms: without the index the read sorted the topic's tasks to do.
  That run's other requests over 100 ms were pauses of the test process (statements under 10 ms or not logged by PostgreSQL) and are not counted.
- Runs 4 and 5 (2026-12-16, the code before the merge of develop; a topic of 20,051 tasks): the backlog 32.2 ms median, the backlog proper (`limit=200`) 33.6 ms, none of the sprint routes over 100 ms.
- Runs 1 to 3 measured older code (head 15f4d07, before #1393 kept its history trigger to changed columns and before the merge of develop): run 1 (autovacuum on, no pause) had the backlog 194.2 ms, its `COMMIT` 150.9 ms while autovacuum vacuumed the catalog of a template database, and the archive of a sprint 114.5 ms while autovacuum vacuumed `hub.task`.
- Run 2 (autovacuum off, no pause) had the backlog 154.5 ms, its `COMMIT` 121.9 ms 0.6 s after the forced `CHECKPOINT`; run 3 (autovacuum off, the pause) had none over 100 ms in these calls; in none of those requests did another statement reach 100 ms.
- Not known: whether those requests were the code or the machine (the WAL flush of the work VM's disk while a checkpoint or autovacuum wrote); the current code had none in runs 4 and 5, as M28 (since #1734 [V32](#v32)) rests on its quieted run.
- Two more runs that ran beside other work in the same VM are not counted.
- At 100 tasks per sprint (WM-07's first value), in an earlier measurement of this pull request, a parent with 99 sub-tasks planned into a sprint (3 of 1,000) and a board's change to Kanban that settled 100 tasks (1 of 1,000) took more than 100 ms, the reason for 50 (D-906-13 of ADR-906).
- The first requests over 100 ms of an earlier measurement (the backlog 141.0 ms, the backlog proper 220.6 ms, in other runs the sprint's tasks and a column) had two causes.
  The measurement: its timer was around the test client, whose first contract check of a large answer compiles the validator; the writer's `ANALYZE` after the load was skipped (only the owner analyzes); and without the hub's start step a full collection of the garbage collector walked the test process's whole heap inside a request (one of 56.3 ms in a request of 106.1 ms).
  The hub: the backlog read the figures and the first tasks of each sprint with two statements per sprint, 40 of its 66 statements for 20 sprints; it reads them with two statements in all now (`agent_hub.workplan.view._sprint_parts`, #1393), which took the backlog's median from 64.3 to 53.2 ms under the client timer.
- The statements of the sprints' migrations that read `hub.task`, three runs each: in `20261216091619_sprints`, under the table's ACCESS EXCLUSIVE lock, the column `points` with its CHECK 24.6 to 31.5 ms and the column `sprint_id` with its foreign key 0.9 to 3.7 ms.
- In `20261216170512_sprint_task_indexes`, built concurrently and blocking no writer, the index `task_sprint` 15.9 to 18.1 ms and the index `task_backlog` 51.6 to 54.5 ms (each under the SHARE lock when they were in the first file).
- Before the bound of 100 tasks per sprint, the completion of a sprint of 1,000 tasks took 1,755.8 ms (one audit append per task) and 687.3 ms (one append for all); #1393 bounds every act on sprints to 50 tasks for this rule.
- Measured: runs 1 to 5 2026-12-16, runs 6 and 7 2026-12-17, by #1393, through the hub's application in a test process; runs 6 and 7 on a work VM with 4 cores and 8 GiB (aarch64), PostgreSQL 16 as the non-root test user; the measurement script is kept outside the repository.
- Runs 8 and 9: 2026-12-17 by #1393 on the served hub, a work VM with 4 cores and 8 GiB (aarch64), PostgreSQL 16.16 as a non-root user; the measuring test is kept outside the repository.

### V32

- Call: the cards of a column `GET /v1/orgs/{org}/boards/{board}/columns/{column}/cards` and the lanes `GET /v1/orgs/{org}/boards/{board}/lanes` (until #1734 M28).
- Cells over 100 ms (work VM, #1423): before the repair the cards 215 ms median and 453 ms slowest, the lanes 556 and 600 ms; after it, in a run without quieting, the cards 121.6 ms and the lanes 114.3 ms.
- Repair: #1423; the quieted runs had none over 100 ms on work VMs; CI has not measured the calls, so they stay violations.
- Measured: by #1423 and #1393; until #1734 held as M28.
- Until #1734 this entry was M28 (held); its record follows.
- Calls: the board's view, the cards of a column (first page of 50 and the next page) and the lanes (first page of 50 and the next page) of a board with three columns and the swimlane `epic`, read by the board's writer.
- Measure: the hub's own recording (`agent_hub.http.timing`), a fresh recording per request; the route's request and the longest statement it owned.
- Cells: 1,000 warm requests of each call in two rounds, then 20 of each on fresh connections (every idle connection of the hub's pool closed and replaced before the request).
- After the repair (head dd7472f): the view median 25.7 ms, p95 29.7 ms, slowest 49.2 ms; the cards 20.1 ms, slowest 44.5 ms, the next page 21.4 ms, slowest 57.6 ms; the lanes 21.8 ms, slowest 36.5 ms, the next page 22.4 ms, slowest 37.8 ms.
- Fresh connections after the repair: the view median 32.6 ms, the cards 41.3 ms, the next page 43.9 ms, the lanes 28.0 ms, the next page 33.6 ms; the slowest request 48.0 ms.
- 0 of 5,000 warm and 0 of 100 fresh requests over 100 ms; the longest statement 23.2 ms.
- Before the repair (622e860, the base of #1423), on the same scene: the view median 1,612 ms, slowest 1,723 ms; the cards 215 ms, slowest 453 ms; the lanes 556 ms, slowest 600 ms; 100 warm requests and 10 fresh ones of each call, 550 of 550 over 100 ms, the longest statement 319 ms.
- The cause: every statement over the topic called `hub.board_status_key` and, for the swimlane `epic`, `hub.task_level` for every task, and the view ran six such statements.
- Volume: 40,001 tasks in one workgroup and one topic (500 epics with 20 children each, the rest plain tasks), a workflow with two own statuses that half of the tasks stand in, 501 lanes.
- The database was quieted first: autovacuum off, `VACUUM (ANALYZE)` of the seeded database as its superuser, a `CHECKPOINT`, and the test process's objects frozen (`gc.freeze`) before the timed requests.
- An earlier run on the same machine without that quieting, with autovacuum on, had 2 of 5,000 warm requests over 100 ms (the cards 121.6 ms, the lanes 114.3 ms, its statement 83.6 ms); the quieted run above had none over 80 ms.
- Machine: a work VM with 4 cores and 8 GiB, PostgreSQL 16.16; the verdict holds for that machine.
- Measured: 2026-12-16 by #1423, with a measuring test outside the repository on a scene seeded in SQL.
- #1393 (WM-07) adds to the one read of the view the sprint of a Scrum board and the estimate of each column (`view._view_figures`), and to the cards and lanes the sprint (`?sprint=`); measured on the scene and with the method of [V31](#v31), run 6 (a topic of 100,224 tasks), 1,000 warm requests each (median, p99, slowest).
- A Scrum board with its active sprint: the view 10.4, 19.0, 23.4 ms; the cards of a column 12.3, 18.4, 26.9 ms; the lanes (swimlane epic) 6.5, 10.0, 15.4 ms.
- With `?sprint=` of a planned sprint: the view 9.4, 17.5, 173.2 ms (1 of 1,000 over 100 ms: its `COMMIT` 157.8 ms, which PostgreSQL logged as such, no statement of the request over 5 ms); the cards 9.5, 17.7, 31.2 ms; the lanes 7.5, 14.2, 23.0 ms.
- The view of a Kanban board of the same topic, which gains the sums of the estimate: 29.2, 41.1, 55.0 ms, its one grouped read 28.9 ms at most.
- The first five requests and 20 on fresh connections of each: none over 62 ms.
- Run 7 (500,224 tasks in the topic), the Scrum board: the view with its active sprint 8.1, 11.3, 13.8 ms, with `?sprint=` 7.2, 16.0, 22.1 ms; the cards 8.2 to 8.8 ms median, slowest 21.5 ms; the lanes 4.2 to 4.3 ms median, slowest 14.9 ms; none over 100 ms, also not the first five and the fresh ones.
- Run 7, the view of the Kanban board: over the bound, the violation [V21](#v21).
- Run 8 of [V31](#v31) (the served hub, 100,000 tasks in the topic), the Scrum board with its active sprint: the view 6.6, 12.6, 18.1 ms; with `?sprint=` of a planned sprint 5.7, 8.9, 14.5 ms; the cards of a column with `?sprint=` (`limit=200`) 7.3, 11.3, 18.8 ms; the lanes with `?sprint=` 3.7, 6.1, 15.7 ms; the first five and 20 on fresh connections of each at most 45.1 ms; none over 100 ms.
- Run 9 of [V31](#v31) (500,000 tasks in the topic): the view 5.9, 10.2, 13.1 ms, with `?sprint=` 5.9, 7.9, 14.1 ms; the cards 7.8, 10.9, 13.6 ms; the lanes 3.8, 6.5, 7.9 ms; the first five and the fresh ones at most 33.5 ms; none over 100 ms.
- Run 8, the view of the Kanban board at 100,000 tasks: 49.3, 56.2, 67.7 ms, the first five at most 83.6 ms; at 500,000 tasks (run 9) over the bound, [V21](#v21).

### V33

- Call: `POST /v1/device/operations` (until #1734 M31).
- Cells over 100 ms (work VMs): about 118 ms with every operation in one task (#1384); one refused light dispatch 149.3 ms and `github.comment` registrations up to 385 ms (#1478); base 11 and head 6 of 4,200 requests of 100 ms or more, slowest 182.5 and 135.5 ms.
- Cells over 100 ms at 1,000 candidates of the model access decision (#1942, one-core work VMs), worst request and requests at 100 ms or more (hub's measure) in the nine runs of #1942 that kept counts (3f6dc25, c0ff54a, b58f0ab, below): warm 197.7 ms, 172 of 360; after a restart once the job has run 231.0 ms, 360 of 360; before the job `subscriptions.warm_signatures` 308.6 ms, 54 of 54.
- Per run set and the review's run below.
- Repair: none yet; for the access decision at 1,000 candidates, an open priority 1 defect, option C, #1963 (owner decisions of 2026-12-21 and 2026-12-22 on #1942, below).
- Measured: by #1384, #1478, #1842 and #1942; until #1734 held as M31.
- Until #1734 this entry was M31 (held); its record follows.
- Call: `POST /v1/device/operations`, the registration of an operation (#1371: with `handover` it reads the operation's newest route and the executors that may take it, `agent_hub.central.store.route_operation`), at one million operations spread over 8,680 sessions in 620 tasks as in [V1](#v1).
- 100 requests of each kind per run, three runs: with the hand-over median 14.1 to 19.5 ms, p99 31.3 to 31.9 ms, slowest 35.3 ms; a hand-over without a route (`params_lost`) 11.6 to 16.5 ms, p99 20.3 to 27.4 ms, slowest 30.5 ms; without a hand-over 12.1 to 16.1 ms, p99 18.4 to 25.5 ms, slowest 31.0 ms; 0 over 100 ms.
- With every operation in one task the registration took about 118 ms (the attention's read of its task's operations, `agent_hub.attention.store`, which no production task meets at that size).
- Measured: 2026-12-16 by #1384 (with #1371's change) with the timing test named in [V1](#v1), on a work VM with 4 cores; the figures of the build host follow when it runs the test.
- #1511 reads the certifications of the central executors in one statement and the route's session and asking device in one, so the route of [V19](#v19) (until #1507 the held entry M30) runs 25.5 statements instead of 33.5 (median 6.16 to 5.41 and 5.51 ms in two runs, same base, same work VM) and the hand-over registration 56.3 instead of 58.3 (median 12.0 to 11.5 and 11.7 ms).
- #1478 adds to check H4c one lookup of the task's mode row for a light check (ADR-1478, `agent_hub.operations.dispatch.COORDINATED`), measured with `tests/platform/hub/operations/test_dispatch_volume.py` at 1,000,000 links, 200 requests of each kind.
- The light statement: median 0.04 to 0.16 ms, p99 0.09 to 0.34 ms, slowest 0.52 ms, on an index of `hub.task_mode`, in three runs.
- A light dispatch refused for a task without the mode: median 7.5 to 18.7 ms, p99 12.6 to 26.7 ms; accepted with the mode: median 7.5 to 20.5 ms, p99 9.5 to 26.7 ms, slowest 31.0 ms; its repetition (once the mode is on, with one more probe of the links): median 3.6 to 9.5 ms, p99 4.5 to 14.7 ms, slowest 18.5 ms.
- One request of 600 refused light dispatches took 149.3 ms (that run's p99 15.1 ms; the other runs' slowest 95.1 and 13.9 ms), in a run whose `github.comment` without check H4c took up to 202 ms and in the next run up to 385 ms.
- Measured: 2026-12-17 by #1478 on a work VM with 4 cores; the figures of the build host follow when it runs the test.
- Settled on 2026-12-17 by an interleaved measurement as #1417 measured M10: VM noise and the route's own slow mode without H4c, not a cost of the light check; the head is not slower than its base.
- Method: one work VM with 4 cores and PostgreSQL 16, base c08943d (the merge base of #1478, the head of #1467) and head 545d6da in two clones, six rounds base, head, base, head and so on, one test process per side and round on the scene of `test_dispatch_volume.py` (1,000,000 links).
- Each process registered 100 requests of each case in the same order, timed at the hub as `HubTime` takes them, every request's time kept: the unchanged `github.comment` (the control), a dispatch accepted, refused (`not_own`) and repeated, then the light cases refused (no mode), accepted (mode on) and repeated, so 600 requests per case and side.
- The base has no field `light` and no light rule, so its light cases send the same registration without `light` (what a device sent before #1478), in the same place and after the same switch of the mode; it accepts them.
- Criterion: a case counts as slower on the head only when the head's total p50 or p95 exceeds the base's by more than the range of that figure over the base's six rounds and the head is above the base in at least five of the six rounds.
- Verdict: no case meets it; the largest excess of a total p50 or p95 is +0.26 ms (light repetition, p95) against a base range of 0.75 ms, and the control differs by -1.78 ms (p50) against a range of 8.75 ms.
- Requests of 100 ms or more: base 11 of 4,200 (10 of them `github.comment`, one dispatch refused at 182.5 ms), head 6 of 4,200 (all `github.comment`, slowest 135.5 ms); the refused light dispatch's slowest on the head was 13.0 ms of 600.
- In some processes a whole case ran at a median of 71 to 84 ms instead of 10 to 11 ms: `github.comment` in every process of both sides, the plain accepted dispatch on the base in every round and on the head in rounds 2 to 6, and on the base in round 1 the refused dispatch, the light refused and the light accepted case; that mode is the route's own and predates H4c, its cause not examined here.
- With `subagent.request` the registration decides the child's model access in its transaction (`agent_hub.operations.children.create_child`; cause and repair by #1942 in [V7](#v7)).
- At 1,000 candidates #1942 measures it in the runs of [V7](#v7), with the same test, scene, restart and meaning of the figures (the slowest of one series in one run, one owner / ten owners; observed values, not ceilings).
- Before #1942, develop b426e32, three runs, warm: 285.8 / 277.8, 279.7 / 446.6 and 291.1 / 442.6 ms (every request 249.0 ms or more); right after a restart (the slowest of 23 requests): 595.3 / 497.1, 537.0 / 489.7 and 508.2 / 504.3 ms (every request 439.3 ms or more).
- After #1942 (96b2866's code with the restart of [V7](#v7), the test of 3f6dc25), the same VM, three runs, warm: 104.0 / 150.4, 106.7 / 101.9 and 108.4 / 92.7 ms (medians 82 to 94 ms; 12 of 120 requests at 100 ms or more).
- The same runs right after a restart once the job has run: 137.7 / 191.0, 116.0 / 173.1 and 130.9 / 160.7 ms (every request 101.0 ms or more); before the job: 237.4 / 210.8, 208.4 / 214.2 and 221.8 / 211.6 ms.
- Earlier after #1942 (head 1e6a80c, the earlier restart, five runs on another VM): warm 58.8 to 81.4 ms, after a restart once the job has run 68.5 to 101.4 ms, before the job 119.9 to 160.6 ms (the range of the slowest per run).
- On the merge head 50efadb (the earlier restart, one run on a third VM): warm 79.5 / 85.1 ms, after a restart once the job has run 94.0 / 107.7 ms, before the job 194.8 / 239.3 ms.
- Review 1 of #1942 measured on 96b2866 with the earlier restart: after a restart once the job has run 113.4 ms, before the job 136 to 175 ms.
- Known violation at 1,000 candidates after #1942, an open priority 1 defect, not solved: requests over 100 ms warm (worst 197.7 ms, 172 of 360 in the nine counted runs) and every request after a restart once the job has run (worst 231.0 ms, 360 of 360); their cause is not found.
- Known violation as well: every request in the window after a start before the job `subscriptions.warm_signatures` has judged the records (worst 308.6 ms, 54 of 54 in the nine counted runs): the decision then checks the 1,000 signatures itself.
- The earlier runs (1e6a80c, 50efadb, Review 1 on 96b2866) kept the slowest request only, no counts; none of their figures is above the worst figures above.
- The owner decided on 2026-12-21 (option D on #1942) that #1942 is finished as it is and these overruns stay recorded here; their repair is option C, the organization's candidate list prepared in the background (ADR-1191 section 4), a pull request of its own with its ADR: #1963.
- The owner's decision of 2026-12-22 for #1942 (quoted in [V7](#v7)) applies to this call alike: the timing test lists it in its three states in `KNOWN_OVER`, measured and printed in every run and deciding no verdict of that test; an open priority 1 defect, not solved, whose follow-up is #1963 (option C); the bound stays 100 ms.
- Evidence of the rows, the three runs of [V7](#v7) on #1942's merge head c0ff54a, the hub's measure, requests at 100 ms or more of both items together:
  - 2026-12-22, c0ff54a, 104 of 120 warm (the hub's measure, three runs of both items; slowest 197.7 ms)
  - 2026-12-22, c0ff54a, 120 of 120 after a restart and the job (the hub's measure, three runs of both items; slowest 184.5 ms)
  - 2026-12-22, c0ff54a, 18 of 18 after a restart before the job (the hub's measure, three runs of both items; slowest 308.6 ms)
- On b58f0ab, the three runs of [V7](#v7) (the hub's measure alone, as there): warm 56 of 120 at 100 ms or more (slowest 122.7 ms), after a restart once the job has run 120 of 120 (231.0 ms), before the job 18 of 18 (262.2 ms).
- Review 1 of #1942 on 3d54d21, the run of [V7](#v7), per item, one owner / ten owners: warm 0 / 0 of 20 (slowest 90.2 / 93.8 ms, the hub's measure), after a restart once the job has run 16 / 20 of 20 by hub or client and 10 / 16 of 20 by the hub alone (slowest 153.0 / 116.7 ms), before the job 3 / 3 of 3 (205.5 / 207.5 ms, the hub's measure).
- The 3f6dc25 runs above in counts: warm 12 of 120, after a restart once the job has run 120 of 120, before the job 18 of 18.
- Per round p50 / p95 / p99 / slowest in ms:

| Case | Side | Round 1 | Round 2 | Round 3 | Round 4 | Round 5 | Round 6 | Total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `github.comment` (control) | base | 84.0 / 90.7 / 111.6 / 123.3 | 78.3 / 82.9 / 98.6 / 104.5 | 75.9 / 82.3 / 98.3 / 101.6 | 76.2 / 81.8 / 101.5 / 188.1 | 77.8 / 85.2 / 106.2 / 110.8 | 75.2 / 79.1 / 94.9 / 104.5 | 77.4 / 87.5 / 104.5 / 188.1 |
| `github.comment` (control) | head | 77.8 / 84.9 / 93.1 / 101.3 | 75.8 / 79.2 / 98.8 / 99.4 | 76.1 / 81.1 / 106.3 / 135.5 | 76.0 / 82.4 / 96.8 / 106.5 | 72.6 / 77.1 / 96.9 / 99.4 | 75.0 / 78.5 / 96.9 / 105.5 | 75.6 / 82.4 / 99.4 / 135.5 |
| dispatch accepted | base | 79.5 / 82.7 / 84.9 / 89.3 | 76.2 / 80.2 / 81.9 / 82.3 | 74.5 / 80.6 / 82.2 / 82.3 | 76.4 / 80.8 / 83.3 / 84.6 | 71.0 / 76.5 / 79.0 / 82.0 | 74.9 / 78.9 / 81.0 / 81.4 | 75.6 / 81.1 / 83.3 / 89.3 |
| dispatch accepted | head | 10.8 / 12.1 / 12.2 / 12.4 | 75.3 / 79.6 / 82.8 / 83.1 | 75.7 / 82.4 / 83.1 / 84.1 | 76.3 / 79.6 / 81.4 / 84.1 | 72.8 / 77.1 / 79.0 / 81.7 | 73.4 / 79.0 / 81.8 / 82.5 | 74.0 / 79.6 / 82.7 / 84.1 |
| dispatch refused | base | 77.7 / 81.5 / 93.5 / 182.5 | 10.7 / 11.6 / 12.4 / 12.5 | 9.7 / 10.4 / 11.6 / 11.6 | 10.7 / 11.7 / 12.2 / 12.3 | 11.1 / 12.7 / 12.9 / 14.3 | 10.4 / 11.6 / 12.2 / 12.3 | 10.8 / 78.4 / 81.5 / 182.5 |
| dispatch refused | head | 11.1 / 12.0 / 13.1 / 13.2 | 10.2 / 11.3 / 11.6 / 11.7 | 9.8 / 11.5 / 11.8 / 11.9 | 10.5 / 11.8 / 12.0 / 12.7 | 9.8 / 10.6 / 11.0 / 11.5 | 9.6 / 10.5 / 11.2 / 12.0 | 10.1 / 11.7 / 12.0 / 13.2 |
| dispatch repetition | base | 4.6 / 5.5 / 6.7 / 7.8 | 5.2 / 5.9 / 6.4 / 6.7 | 4.7 / 5.4 / 5.7 / 6.2 | 5.0 / 5.6 / 5.7 / 7.4 | 5.3 / 6.0 / 6.5 / 6.9 | 5.6 / 6.5 / 6.9 / 8.0 | 5.1 / 6.0 / 6.7 / 8.0 |
| dispatch repetition | head | 5.1 / 6.4 / 6.7 / 8.0 | 4.9 / 5.9 / 7.0 / 7.2 | 4.6 / 5.8 / 6.1 / 6.8 | 4.8 / 5.5 / 6.1 / 6.7 | 4.8 / 5.3 / 5.7 / 7.3 | 5.3 / 6.1 / 6.6 / 7.2 | 4.9 / 6.0 / 6.7 / 8.0 |
| light refused (base: without `light`) | base | 77.8 / 80.4 / 82.1 / 82.6 | 10.6 / 11.7 / 11.9 / 12.3 | 9.8 / 10.9 / 11.6 / 11.8 | 11.3 / 12.6 / 12.9 / 12.9 | 10.8 / 11.6 / 11.8 / 11.9 | 10.3 / 11.9 / 12.6 / 12.6 | 10.8 / 79.1 / 80.3 / 82.6 |
| light refused | head | 10.8 / 12.0 / 12.3 / 12.5 | 10.3 / 12.0 / 12.6 / 12.6 | 9.9 / 11.1 / 12.0 / 12.1 | 10.3 / 11.2 / 11.7 / 13.0 | 9.8 / 10.4 / 10.5 / 10.5 | 10.6 / 11.7 / 12.2 / 12.7 | 10.2 / 11.8 / 12.4 / 13.0 |
| light accepted (base: without `light`) | base | 76.6 / 78.9 / 80.5 / 80.7 | 10.5 / 11.7 / 13.0 / 13.4 | 9.7 / 10.5 / 11.2 / 11.2 | 10.1 / 11.5 / 11.7 / 11.8 | 10.7 / 11.6 / 12.3 / 12.3 | 10.2 / 11.4 / 11.8 / 12.0 | 10.4 / 77.3 / 78.9 / 80.7 |
| light accepted | head | 10.6 / 11.9 / 12.3 / 12.6 | 11.1 / 12.5 / 12.8 / 13.5 | 9.9 / 10.6 / 11.3 / 11.5 | 10.5 / 11.3 / 12.1 / 12.2 | 10.0 / 10.9 / 11.7 / 12.4 | 10.7 / 11.8 / 12.2 / 12.6 | 10.4 / 12.0 / 12.5 / 13.5 |
| light repetition (base: without `light`) | base | 5.1 / 6.1 / 7.0 / 8.0 | 4.9 / 5.9 / 6.3 / 6.4 | 4.7 / 5.5 / 5.8 / 5.8 | 5.0 / 5.8 / 5.9 / 6.1 | 5.0 / 5.7 / 6.1 / 6.4 | 4.8 / 5.4 / 5.7 / 5.7 | 4.9 / 5.7 / 6.3 / 8.0 |
| light repetition | head | 5.8 / 6.3 / 6.7 / 7.1 | 5.0 / 5.6 / 5.8 / 5.9 | 4.8 / 5.6 / 5.8 / 5.9 | 5.1 / 5.9 / 6.0 / 6.1 | 4.7 / 5.0 / 5.1 / 5.9 | 5.0 / 5.8 / 6.0 / 6.3 | 5.0 / 6.0 / 6.3 / 7.1 |

- #1842 changes check H3b of a review comment (`agent_hub.operations.reviews.claim`): a new advisory lock `CLAIM_LOCK`, a new read of `hub.review_claim` joined to `hub.operation` by its key, and the claim's insert keyed on the new column `model`.
- Measured with [measurements/review-claim.md](measurements/review-claim.md) (the method of `test_hub_calls_at_volume.py`) at 2,000,001 operations, 200,501 claims and 12,000,024 audit rows, 300 registrations of each case after 20 warm-up ones, head 9ae49da against its base 8f40263.
- Accepted Review 2: median 4.47 to 4.54 ms, p95 6.10 to 6.34 ms, slowest 94.72 and 30.10 ms; refused by the claim: median 4.49 to 4.52 ms, slowest 31.61 and 30.15 ms.
- The owed Review 2 next to an unrecorded settled claim (head only): median 4.66 ms, slowest 31.25 ms; two identical registrations at once, the slower: median 7.47 to 7.13 ms, slowest 12.25 and 11.59 ms.
- The claim's statements on the head: the lock 0.04 ms (slowest 0.43 ms), the read 0.05 ms (slowest 12.32 ms in a disk stall), the insert 0.07 ms (slowest 0.27 ms), against the insert's 0.06 ms before; about 0.1 ms more per registration of a review comment.
- 0 of 1,000 requests on the head and 0 of 700 on the base over 100 ms, and no statement; the slowest requests were single disk stalls in statements #1842 does not change (`COMMIT`, `INSERT INTO hub.audit`).
- Measured: 2026-12-19 by #1842 on a work VM with 2 cores and PostgreSQL 16; #1842 repairs nothing of this entry, so its state stays.

### V34

- Call: `GET /v1/monitoring/runner-usage` (until #1734 M32).
- Cells over 100 ms (work VM): before #1437 with the rollup pass never run, `5h` 182.3 ms median and 202.0 ms slowest, `24h` 266.7 and 281.3 ms, 20 of 20 each; the violation V15 of #1415 (`5h` 248.0 ms slowest).
- Repair: #1437 (slowest 54.0 ms on a work VM); CI has not measured it, so the call stays a violation.
- Measured: by #1415 and #1437; until #1734 held as M32.
- Until #1734 this entry was M32 (held); its record follows.
- Call: `GET /v1/monitoring/runner-usage`, which reads the raw samples for at most the newest hour up to the hub's clock and names an older span the rollup pass has not reached as `pending` (`agent_hub.monitoring.capacity.RAW_SPAN`, #1437).
- While the rollup pass has never run, warm, 20 requests each, before #1437 → with it: `1h` median 39.1 → 38.5 ms, slowest 42.2 → 41.3 ms; `5h` median 182.3 → 41.1 ms, slowest 202.0 → 54.0 ms, 20 of 20 → 0 of 20 over 100 ms; `24h` median 266.7 → 40.3 ms, slowest 281.3 → 49.7 ms, 20 of 20 → 0 of 20 over 100 ms.
- With the rollups and back-fills done and the pass 10 minutes back, as production runs: `1h` median 21.5 → 17.6 ms, slowest 24.2 → 19.1 ms; `5h` median 28.9 → 26.8 ms, slowest 31.9 → 27.5 ms; `24h` median 23.0 → 21.6 ms, slowest 24.9 → 23.0 ms; the same totals before and after.
- Volume: 150 sessions and 150 work VMs of one organization, each sampled every 15 s for 7 hours (504,000 raw samples).
- Measured: 2026-12-16 by #1437, through the hub's application in a test process on a work VM with 4 cores and PostgreSQL 16, the hub's own time from `Server-Timing`.
- Before #1437 the call was the violation V15 recorded by #1415 (`5h` while the pass had never run: median 211.6 ms, slowest 248.0 ms), which the owner accepted for #1415 with its repair in a pull request of its own.

### V35

- Call: `POST /v1/telemetry/ui` (until #1734 M50).
- Cells over 100 ms: #1656 measured its `pg_advisory_xact_lock` at 502.8 ms behind a lock held for 0.5 s, and a report beside a lock held for 5 s still waited when the test gave up.
- Cells over 100 ms after #1668: on GitHub's runners in the timing job of develop e326b1f2 (run 50420114762, part 13/20) 16 of the 80 reports at once took 169.3 to 215.4 ms; on a work VM with a delayed disk up to 246.6 ms (17 of 80 over 100 ms) and one upsert 235.9 ms; in a run of #1733 with the pool of 4, single reports of the first test up to 169.1 ms.
- Repair: #1668 (no lock of the day), then #1733 (8 slots per day, version and view; slowest 51.0 ms on a work VM with a delayed disk); CI has not measured #1733 within the bound, so the call stays a violation.
- Measured: by #1656, #1668 and #1733; until #1734 held as M50.
- Until #1734 this entry was M50 (held); its record follows.
- Call: the anonymous UI health report `POST /v1/telemetry/ui` (`agent_hub.telemetry.store.record`).
- Before #1668 (`develop` ae979f4): every report of a day took the advisory lock of that day before its upserts, so it waited for every other holder until its commit.
- #1656 measured `pg_advisory_xact_lock` of the route at 502.8 ms behind a lock held for 0.5 s, and a report beside a lock held for 5 s still waited when the test gave up (`test_a_report_waits_for_no_lock_of_its_day` fails on `develop`, three of three runs).
- Since #1668: one upsert of all views of the report in their sorted order, no lock of the day; a report waits only for the row locks of another report's single statement until its commit.
- Volume: `hub.ui_health_daily` with 1,095 days before the measured day of every view type in both kept versions (the rows the hub keeps after three years, rule E-66), quieted before the timed calls (`tests/platform/hub/telemetry/test_ui_report_timing.py`).
- Beside a held lock of the former key, the day's first report (insert) and the next (update): slowest 3.7, 3.9 and 4.3 ms in three runs; `develop` ae979f4 waits for the whole hold (the test fails, two of two runs).
- 8 clients at once, 10 reports each of the same three views, half in the reverse order: slowest 15.4, 17.2 and 17.9 ms in three runs, median 10.6 to 11.2 ms, 0 of 240 over 100 ms and no `hub.statement` line; `develop` ae979f4 in the same test: slowest 18.5 and 18.7 ms.
- Measured: 2026-12-18 by #1668 at the hub with the timer of the auto-fix timing test around the app's whole ASGI stack (ADR-1191 section 2), PostgreSQL 16 on 127.0.0.1:55432, on a work VM with 4 cores; the ID is M50 since #1660 took M49 first.
- Over the bound on GitHub's runners after #1668: in the timing job of develop e326b1f2 (run 50420114762, part 13/20) 16 of the 80 reports at once took 169.3 to 215.4 ms.
- The cause: each report waited for the row locks of every report before it until that one's commit had flushed, and with the 4 connections of the test hub's pool the others waited for a connection meanwhile.
- A work VM reproduces it on a disk that delays each write by 5 ms (dm-delay under PostgreSQL 16's data directory): with the test hub's pool of 4 slowest 150.9 ms, median 78.4 ms, one upsert 235.9 ms in the statement log (`hub.statement`).
- With a pool of the hub's own size (10, `open_pool`) the same code took up to 246.6 ms, median 59.3 ms, 17 of 80 requests over 100 ms.
- Since #1733: a report adds to one of 8 slots of its day, version and view (`hub.ui_health_slot`, migration `20261219013056_ui_health_slot`), the first whose transaction-scoped advisory lock it gets without waiting; the read [M53](#m53) sums the slots with the rows of `hub.ui_health_daily`.
- So up to 8 reports at once never touch the same row; a report beyond them adds to the slot of its backend's process ID and waits for that slot's holders until their commits.
- Every report still waits for the flush of its own commit, which no change of this entry removes (every durability setting stays).
- Volume of #1733 in the same test: `hub.ui_health_slot` seeded with every slot of every view of the 1,095 days beside `hub.ui_health_daily` (928,560 and 116,070 rows).
- The figures of #1733 are the slowest and the median request in ms; a p99 of these samples would be extrapolated.
- The telemetry tests of #1733 run the hub with a pool of the hub's own size, 10 connections (`tests/platform/hub/telemetry/conftest.py`), so all 8 slots and the slot of the process are reached through the route.
- #1733 on the delayed disk, two runs of the whole file: 8 reporters at once (80 requests) 35.9 and 39.1, median 22.2 and 20.4 (before 246.6, median 59.3).
- #1733 on the delayed disk: 10 reporters at once, as many as the pool has connections (100 requests) 50.7 and 51.0, median 26.6 and 26.5; 8 reporters at once while a session holds every slot's lock, so each report takes the slot of its process (80 requests) 44.0 and 41.0, median 18.1 and 18.2.
- #1733 on the delayed disk, 2 requests each: beside the former lock 24.5 and 24.3, median 18.7 and 17.9; beside another report's open transaction 25.1 and 24.1, median 18.5 and 17.7.
- #1733 on the same VM without the delay: 8 at once 17.2, median 9.2; 10 at once 16.6, median 9.8; every slot taken 16.3, median 8.5; beside the former lock 5.0, median 3.4; beside an open report 4.5, median 3.2.
- In an earlier run with the pool of 4, single requests of the first test of a pytest session (a report beside the former lock) took up to 169.1 ms (median 20.0) while autovacuum worked on the catalog of the fresh template database: the sampled backends waited for the WAL flush (`WALSync`, `WALWrite`), none for a row or an advisory lock.
- Measured by #1733: 2026-12-19 at the hub with the same timer, PostgreSQL 16 in Docker on 127.0.0.1:55432 (and 55433 for the delayed disk, `fdatasync` 10.0 ms in `pg_test_fsync`), on a work VM with 4 cores.

### V36

- Call: `GET /v1/workgroups/{wg}/pr-links` (until #1734 P1).
- Cells over 100 ms: on GitHub's runners before #1311, p95 per round 244.8, 229.5 and 710.8 ms in heavy suite run 49555973701, up to 710.1 ms in #1570 and 420.1 ms in #1571.
- Repair: #1311 (merged 2026-12-15); no run of CI since has been recorded here within the bound, so the call stays a violation.
- Measured: by the runs above; until #1734 partly measured as P1.
- Until #1734 this entry was P1 (partly measured); its record follows.
- Call: `GET /v1/workgroups/{wg}/pr-links` (the first page of the open pull requests).
- With `age` (ADR-1516 section 11, #2045) on the volume of PR-STALE-BY-PERSON with involvement rows, on a work VM of 1 core, `tests/platform/hub/contexts/test_pr_age_filter_timing.py`: first pages slowest 28.6 ms, with `person` 48.8 ms, the figures alone 24.2 ms, pages of 25 24.5 ms, obligations 4.9 ms.
- Its slowest statement there was 36.1 ms; 0 requests over 100 ms; the same machine answered the list with `person` and without `age` within 60.6 ms (`test_pr_person_filter_timing.py`).
- Before #1311 (merged 2026-12-15), in the test `tests/platform/hub/contexts/test_pr_links_timing.py`: p95 per round 244.8, 229.5 and 710.8 ms in heavy suite run 49555973701, 223.0, 669.2 and 710.1 ms in #1570 and 144.9, 420.1 and 135.0 ms in #1571 (as #1311 names those runs), a violation.
- After #1311 no figure per request is published; the test checks the 95th percentile only (a place of ADR-1191 section 9).
- The query `person` of #1933 (feature `pulls_one_page`, contracts/changes/PULLS-ONE-PAGE.md) adds a condition per open link of one workgroup (`agent_hub.contexts.store.person_filter`) to the list and its aggregate, and to the count of `untold` of one person.
- That count is `agent_hub.contexts.store.untold_count_of`, the aggregate of `watch.untold_count` with one more condition; without `person` it calls `watch.untold_count` unchanged, and `watch.py` is not changed.
- #1933 measures it in `tests/platform/hub/contexts/test_pr_person_filter_timing.py`: every request and every statement on its own, no percentile, on the volume of PR-STALE-BY-PERSON (620 open links, 400 older than 24 hours, 1000 tasks, 6000 ended links).
- #1933 on a work VM with 1 core (PostgreSQL 16, 2026-12-21): 140 first open pages of 7 persons, slowest 28.1 ms; 28 pages of 25 rows of those persons, slowest 17.8 ms; 7 first open pages without `person`, slowest 12.8 ms; 2401 statements, the longest 8.5 ms (the aggregate of `conflict` and `waiting`).
- With `open_people` added to the first open page (counted from the rows read anyway, no statement more), the same test on a fresh work VM with 1 core: first pages of one person slowest 29.5 ms, pages of 25 slowest 20.4 ms, first pages without `person` slowest 13.2 ms, 2401 statements, the longest 10.6 ms.
- `person` is taken by `state=open` and `state=obligation` only; with `task` or another list it is refused like an unknown query, so those two are the statement shapes it adds.
- #1933 measures `state=obligation&person` on the volume of `test_merge_obligations_timing.py` (6000 links of 2000 tasks, 200 open obligations, 20,000 obligations of other workgroups), every third task assigned to a second person.
- On a work VM with 1 core (2026-12-21, three runs, the third with the count of `untold` moved out of `watch.py`): 60 pages of 3 persons (the opener, the assignee, a user without a task), slowest 24.5, 28.1 and 20.5 ms; 20 pages without `person`, slowest 25.8, 27.6 and 22.5 ms; 840 statements each run, the longest 9.4, 16.2 and 9.4 ms (the list's read of the links).
- The same runs' `state=open&person`: 140 first pages, slowest 27.2, 28.2 and 27.7 ms; 28 pages of 25, slowest 19.3, 19.6 and 19.6 ms; without `person` slowest 12.8, 15.9 and 13.7 ms; 2401 statements each run, the longest 8.3, 10.2 and 8.3 ms.
- These are no figures of a CI run, so the call stays a violation until a run of CI records it within the bound.
- #1968 (ADR-1316 P3) changed `contexts.watch._UNTOLD`, which this call reads for `untold` (`watch.untold`), the job's scan reads over every link (`watch.untold_scan`) and the attention reads for its tasks (`watch.tasks_untold_sent`, scope `watch.TASKS_SCOPE`).
- It joins each link's kept core pull request to `hub.core_pull_task` and `hub.core_repo` (`_COVERED`, one probe of each per link that names one).
- The post-merge Review 1 of #1968 measured `_UNTOLD` at 167fc934, 16 executions each: a page 1.1 to 5.1 ms, the scan 4.1 to 17.7 ms, the scope of `tasks_untold` 10.1 to 27.1 ms.
- The follow-up #2084 adds the column `UNTIED_COLUMN` (the reason `untied`) and probes `hub.core_repo` also for an untied link; `test_pr_watch_pull_timing.py` measures every scope with about half of the links untied and a third in a conflict nobody was told of (6,000 links, 609 past the bound).
- #2084 on a work VM with 1 core (PostgreSQL 16, 2026-12-22), 16 executions each, with the hub's defaults and under `force_generic_plan`: a page of 200 links 1.0 to 13.7 and 1.5 to 4.4 ms, the scan 3.7 to 7.7 and 3.6 to 6.9 ms, `tasks_untold` over the 41 tasks of the workgroup's links 3.2 to 6.6 and 3.1 to 6.3 ms.
- The same run, slowest / p99 / median per request: `GET .../pr-links` 10.3 / 10.2 / 5.7 ms, `?state=open&limit=200` 31.2 / 28.6 / 20.0 ms, the single read 6.1 / 4.8 / 3.5 ms; these are work VM figures, so the call stays a violation as above.
- #2085 adds an `off` of any link of the pull request to the condition `waiting` of the open counts (`agent_hub.automerge.store.WAITING_SQL`, `PULL_OFF`).
- Per open link: its newest involvement row with a task link among its 50 newest rows (`merging.requests.NEWEST_ROW`), then one probe of the partial index `pr_link_auto_merge_off` for the setting rows `off` that keep that pull request (`merging.requests.off_at`, migration `20261222193551_pr_link_auto_merge_pull`).
- #2085 measures that statement on its own in `tests/platform/hub/automerge/test_opt_out_timing.py`: 6,000 links, 400 open, 120 involvement rows per link, every third link without task links, 20,000 ended links set `off` (2,000 `closed` and so still held), 5,000 open links of other workgroups set `off` without task links.
- On a work VM with 1 core (PostgreSQL 16, 2026-12-22): 200 calls, max 5.6 ms, p99 5.4 ms.
- On that volume of involvement rows the whole first open page takes about 222 ms per read on develop already and about 235 ms with #2085 (median of 200 reads, the same work VM), its slowest statement `watch.watches` (up to 149 ms); no CI figure, so the call stays a violation.

### V37

- Call: `GET /v1/orgs/{org}/pulls` ([P2](#p2)).
- Cells over 100 ms: on GitHub's runners, p95 122.8 ms in heavy suite run 49555973701 (before #1315) and 105.2 ms in staging run 50105205581 (after it).
- Repair: none measured on CI within the bound; the summary (p95 98.3 ms there, its slowest not recorded) and `GET /v1/tasks/{task}/glance` stay partly measured in [P2](#p2).
- Measured: by the runs above; until #1734 partly measured as [P2](#p2).

### V38

- Call: `POST /v1/me/approval-passkeys/register/begin`, `POST /v1/me/approval-passkeys/register/finish` and `POST /v1/passkeys/register/finish` ([P5](#p5)).
- Cells over 100 ms on GitHub's runners: staging run 50103289851, approval finish 296.8 ms, first registration 236.4 ms, recovery registration 120.5 ms; release suites run 50334678209 (staging, job timing 18/19, 2026-12-18), approval begin 149.7 and 210.0 ms, approval finish 130.7 and 240.6 ms, a further passkey's finish 128.6 ms, first registration 239.7 ms.
- Repair: none measured on CI; #1680 removed a flush from the begins (work VM figures in [P5](#p5)), and the seed is quieted since #1505.
- Measured: by the runs above; until #1734 partly measured as [P5](#p5); the routes of P5 without such a request stay partly measured there.
- Cause, shown by #1825 on a work VM: a successful approval begin and finish each waited for two flushes of the write-ahead log (the consumed ceremony's own commit, then the commit of the work).
- Their time is almost all that wait (`db_ms` of the hub's slow-request line within 3 ms of the request's time); on the runners a single commit waited 116 to 366 ms (the comment of the job `timing` in `.github/workflows/platform-runner.yml`).
- Repair of the two approval routes: #1825 commits the consumed ceremony and the work in one transaction (`agent_hub.auth.ceremonies.consumed`; the work in a savepoint, so a failed assertion or registration still consumes its challenge), one flush per successful request; figures before and after in [P5](#p5).
- The approval begin and finish stay a violation until a run of CI measures them within the bound; `POST /v1/passkeys/register/finish` (a further passkey, a first registration, a recovery) is not changed by #1825 and stays a violation.
- What remains after #1825, isolated by #1864 on a 4-core work VM with PostgreSQL 16 on the device of 3 ms per write and 50 ms per flush ([P5](#p5)): every request over 100 ms is over it through its one durable `COMMIT`.
- PostgreSQL alone, without the hub, on the database just created, 300 transactions of one single-row `INSERT` each (`synchronous_commit` on, as the hub commits): slowest 132.4 ms, p99 123.3 ms, median 59.1 ms, 12 of 300 over 100 ms; the same with `synchronous_commit` off: slowest 0.4 ms; `pg_test_fsync` on that device: `fdatasync` 58.9 ms per call.
- Each request of the timing test at develop 8f40263 split into its `COMMIT` and the rest (200 timed requests per route; slowest, p99, median in ms).
- Approval begin: request 129.2, 128.7, 65.2, its `COMMIT` 122.1, 121.2, 58.7, the rest 10.1, 8.6, 6.4; 9 requests over 100 ms, each with a `COMMIT` over 100 ms itself, none over 100 ms without it.
- Approval finish: request 129.0, 124.6, 64.1, its `COMMIT` 123.6, 117.4, 57.4, the rest 13.3, 11.6, 6.4; 18 requests over 100 ms, each with a `COMMIT` over 100 ms itself, none over 100 ms without it.
- No `COMMIT` of the two routes over 100 ms ran beside another durable commit of the hub (a job's or another request's).
- On the same device and a quiet database, a single-row commit stayed at one flush (two runs: 0 of 300 and 0 of 200 over 100 ms, slowest 64.5 and 66.8 ms); while a `CHECKPOINT` of about 100 MB wrote to the device, p99 rose to 88.9 ms and one commit took 114.4 ms.
- A longer interval of the file system's journal (`commit=300` instead of 5 s) changed nothing (1 of 300 over 100 ms), so the journal's periodic flush is not the cause.
- An asynchronous commit just before the durable one makes the durable `COMMIT` wait for two flushes: PostgreSQL alone on a quiet database, a durable single-row commit 5 ms after an asynchronous one on another connection, 124.9, 119.4, 57.5 ms and 15 of 200 over 100 ms, against 94.5, 94.5, 57.3 ms and 0 of 200 without the asynchronous one.
- The log writer flushes the asynchronous commit on its own schedule, and a durable `COMMIT` that arrives while that flush runs waits for it and then for its own flush.
- Every signed request of the hub first stores its replay nonce with such an asynchronous commit (`agent_hub.http.nonces`, #1499), a few milliseconds before the route's durable `COMMIT`; in the timing test, whose requests run one after the other, that nonce is the asynchronous commit before each measured `COMMIT`.
- With the nonce committed durably instead, as a measurement only (the same timing test, 200 requests per route), the route's `COMMIT` went over 100 ms in 1 of 200 begins and 1 of 200 finishes instead of 9 and 18, its p99 65.6 and 66.0 ms instead of 121.2 and 117.4 ms; every request then took a second flush for the nonce and was over 100 ms, so this is no repair.
- Such a `COMMIT` is itself a statement over 100 ms (ADR-1191 section 3): it breaks the bound of the single statement, not only of the request, and every durable commit can meet it while an asynchronous commit of any request is being flushed.
- So the two routes hold the bound while one durable commit of the database stays below about 86 ms (100 ms less the largest rest of these runs, 13.3 ms; an estimate from 200 requests per route): on the device of 25 ms per flush they did (slowest 63.5 and 62.6 ms, [P5](#p5)), on the device of 50 ms per flush they did not.
- No local change of these two routes removes that wait without answering before the ceremony's consumption, the passkey and the audit row are on the disk, which the invariants of these routes (one attempt per challenge, a durable audit row of every change) do not allow without a decision of the owner.
- The retirement of an approval passkey, one durable commit and untouched by #1825, showed the same wait in #1825's run of 50 ms per flush (132.5 ms); other routes were not split by #1864.
- Keeping the replay nonce in the route's own durable commit would remove the own nonce's collision in the timing test, but not every long `COMMIT` (1 of 200 per route remained in the run above) and not the collision with the asynchronous commits of the hub's other requests, which flow all the time in production; it is a change of the signature gate of every route and not part of #1864.
- One remedy is the database's storage: one durable commit below 86 ms at its slowest, also while asynchronous commits and checkpoints are flushed to the same device, measured where the bound is judged.
- Those places are the PostgreSQL of the job `timing` on GitHub's runners and the hub's database in production, whose commit times #1864 could not read.
- Since #1643 that job's data directory and write-ahead log lie on the runner's resource disk `/mnt` (single commits of 116 to 366 ms on the OS disk before, by the comment of the job in `.github/workflows/platform-runner.yml`); #1864 did not establish which disk the V38 cells of run 50334678209 used.
- The other remedy is an answer before the flush (accept and return, ADR-1191 section 4, with an asynchronous commit and a status that reports the passkey only once the write-ahead log is flushed past its commit).
- It would change the API, the web of #1819 and #1829 and the crash semantics of the consumed ceremony and the audit row; it is not built, and only the owner decides it.
- Until one of them is in place, the rebuild duty of ADR-1191 section 4 stays open for these two routes, and V38 stays a violation.

### V39

- Call: `PUT /v1/tasks/{task}/fields` (until #1734 P6).
- Cells over 100 ms: on GitHub's runners in release suites run 50334678209 (staging, job timing 3/19, 2026-12-18), a status change of a supervised task 107.9, 364.4, 246.9, 104.3 and 153.2 ms; on a work VM (#1393, run 6) a `sprint_id` of a story with 49 sub-tasks 194.1 ms, its `COMMIT` 163.7 ms during a checkpoint.
- At 100 tasks per sprint (WM-07's first value, an earlier measurement of #1393 in [V31](#v31)) a parent with 99 sub-tasks planned into a sprint went over 100 ms in 3 of 1,000 requests; #1393 bounds a sprint to 50 tasks since.
- Repair: #1957 (open on 2026-12-22), by the owner's decision of 2026-12-22 ("Every request stays within 100 ms, longer work moves out of the request path and its status is exposed through the Agent API"): repaired for every cell of sub-tasks, with the figures below - none of 21,063 requests and no statement over 100 ms at 0, 50 and 500 sub-tasks.
- A move of a task with sub-tasks answers first, and the sub-tasks follow in the hub's job `workitems.follow` (`agent_hub.workitems.follow`, migration `20261222125420_task_follow`), whose state `GET /v1/tasks/{task}/follow` answers ([M69](#m69)).
- The request writes the task and one row of `hub.task_follow`, whatever the number of sub-tasks; the job gives them the parent's topic in steps of at most 10 (each with its audit row and frame) and sends the frames of a move under another epic in chunks of 50, with a pause of 10 ms after each step and chunk.
- No bound of a parent's children was lowered (`CHILDREN_MAX` stays 500), no bound was raised, and no cell is kept as a recorded violation; the set-based trigger of #1957's earlier step (migration `20261221202327_task_followers_set_based`) is dropped, since nothing moves the sub-tasks in the request any more.
- Measured: by the runs above and #1393; until #1734 partly measured as P6.
- Measured by #1957 on 2026-12-22 on a work VM with 1 core, 2 GiB and PostgreSQL 16.16, with `tests/platform/hub/volume/test_fields_subtasks_at_volume.py` (marker `volume`): 100,000 tasks in the topic, `VACUUM (ANALYZE)` of the database as the superuser, the served hub (`freeze_start_heap`, its jobs off), the hub's own `agent_hub.http.timing`.
- Each cell 3 first requests on a hub started for it and 1,000 warm ones, each request and statement judged; a story with 0, 50 and 500 sub-tasks (500 is `CHILDREN_MAX`); figures are warm median, p99 and slowest in ms, then requests over 100 ms of 1,003; a cell `-job` runs the job without a pause of its own beside the requests on a pool of its own in the same process.
- Before, `develop` ea4135da, topic move: 1 sub-task 5.7, 8.1, 12.5 (0); 49: 63.7, 113.1, 185.3 (17); 99: 99.3, 173.3, 235.0 (478); 500: 555.9, 870.0, 1,709.1 (1,003); parent move (under another epic): 1 sub-task 4.4, 7.9, 15.1 (0); 49: 27.0, 37.6, 66.8 (0); 99: 48.5, 95.4, 177.0 (9); 500: 227.3, 339.3, 521.6 (1,003).
- After, head d26c70a, topic move: 0 sub-tasks 5.5, 7.9, 17.7 (0); 50: 6.4, 11.1, 21.1 (0); 500: 7.0, 12.0, 19.2 (0).
- After, topic move with the job beside it: 0 sub-tasks 11.4, 16.3, 27.1 (0); 50: 8.9, 21.1, 35.4 (0); 500: 12.9, 22.2, 49.2 (0), its longest statement 11.1 ms.
- After, parent move: 0 sub-tasks 5.4, 13.3, 24.4 (0); 50: 6.6, 16.7, 27.4 (0); 500: 8.8, 18.1, 40.6 (0); with the job beside it 9.4, 15.8, 28.2 (0); 7.7, 24.1, 28.9 (0); 13.2, 30.5, 34.8 (0).
- After, status (completed and reopened) at most 28.6 ms slowest and sprint (into the sprint and back, from 50 tasks the refusal `413`) at most 34.6 ms slowest at every count, none over 100 ms; the read of the follow in [M69](#m69).
- After, no statement of any cell over 100 ms; 37 statements per request of the topic move and 35 of the parent move at 50 and 500 sub-tasks.
- After, the job's steps (the story moved 5 times, every step until the follow ended): 50 sub-tasks 30 steps, median 7.1, slowest 17.2 ms; 500 sub-tasks 255 steps, median 7.0, p99 17.1, slowest 18.8 ms; 15 statements per step, the longest 8.3 ms.
- Measured again on head e3ecad62 (with develop 2f74032b and the watchers of WM-17 in the fields route), same scene and method: 0 of 21,063 requests over 100 ms, no statement over 100 ms (the longest 15.0 ms, the trees' advisory lock beside the job).
- On e3ecad62, topic move: 0 sub-tasks 3.5, 6.3, 10.6; 50: 4.2, 7.8, 11.6; 500: 4.1, 11.9, 18.9; with the job beside it 8.5, 16.6, 26.8; 5.6, 18.7, 41.6; 6.6, 14.8, 28.3 (0 over 100 ms in each).
- On e3ecad62, parent move: 0 sub-tasks 4.0, 6.2, 25.6; 50: 3.7, 8.2, 11.1; 500: 5.2, 7.7, 11.7; with the job beside it 6.2, 10.8, 20.7; 4.0, 9.4, 13.3; 8.1, 14.5, 23.5 (0 over 100 ms in each).
- On e3ecad62, status at most 31.9 ms slowest and sprint at most 12.0 ms slowest at every count; the job's steps: 50 sub-tasks 30 steps, median 4.9, slowest 11.8 ms; 500 sub-tasks 255 steps, median 4.4, p99 6.3, slowest 12.2 ms; 15 statements per step, the longest 5.9 ms.
- A topic move of a story planned in a sprint takes its sub-tasks out of the sprint inside the request (`agent_hub.workplan.task_fields._follow`, at most 49 by the sprint's capacity of 50).
- Measured on the code of head 73bf77f5 with the cell `topic-sprint` of the same test (`AGENT_HUB_V39_COUNTS=49`), the story to topic B, leaving the sprint, and back into topic A and the sprint: 18.2, 29.0, 57.0 (0 of 1,003 over 100 ms), 40 statements per request, the longest 15.9 ms.
- In the same run at 49 sub-tasks every other cell held as well (slowest 46.6 ms, the topic move with the job beside it; 0 of 7,021 requests of those seven cells over 100 ms), and the job's 30 steps took at most 13.8 ms.
- Measured again on the code of head 3695da36 (the follow's generation and the end of the frames that locks the follow's row before it checks the sub-tasks), 500 sub-tasks: 0 of 8,024 requests over 100 ms; with the job beside them the topic move 8.4, 16.0, 25.0 and the move under another epic 9.1, 15.0, 27.3; the longest statement 11.6 ms; the job's 255 steps at most 12.8 ms.
- Before these bounds, on the same scene at head b3c266a: a step of 50 sub-tasks held the trees' lock up to 137.3 ms beside the requests (6 of 1,003 topic moves over 100 ms, the longest wait 122.6 ms), and the parent move that read and sent its 500 frames in the request had 3 of 1,003 over 100 ms.
- At head 3dae1b6, with the frames in the job and a step of 10, still 1 of 1,003 parent moves over 100 ms (105.7 ms) while the job read 500 frames at once beside it; hence the chunks and the pause.
- Left of this entry after #1957: only the five CI cells of a status change of a supervised task (run 50334678209, above), which no sub-task causes and #1957 does not change (on the work VM the status cell holds at every count); for them alone the state stays `violation V39` by the owner order of 2026-12-19 ([Held](#held)) until a run of CI measures the call within the bound.
- Until #1734 this entry was P6 (partly measured); its record follows.
- Call: `PUT /v1/tasks/{task}/fields`, only in the cases #1393 (WM-07) adds or changes, on the scene and with the method of [V31](#v31), run 6, 1,000 warm requests each (median, p99, slowest), the first five and 20 on fresh connections besides.
- With `points` 9.9, 17.6, 24.6 ms; with `sprint_id` of one task, into a sprint and back, 13.1, 19.3, 26.7 ms; with `sprint_id` of a story refused because its 99 sub-tasks do not fit (`413`) 11.0, 18.1, 24.4 ms.
- With `sprint_id` of a story whose 49 sub-tasks follow it (one update, one read and one audit append for all of them, `agent_hub.workplan.task_fields._follow`), into a sprint and back: 28.1, 42.1, 194.1 ms, 1 of 1,000 over 100 ms: its `COMMIT` 163.7 ms, which PostgreSQL logged as such while a checkpoint the WAL had started was writing; no other statement of that request over 12 ms.
- Run 5, on the code before the merge of develop, measured besides: with `issue_type` 8.2, 5.8, 8.7, 9.7 ms and with a `status` that reopens a completed task of a closed sprint 15.5, 9.6, 16.6, 31.5 ms (first, median, p99, slowest).
- Run 8 of [V31](#v31) (the served hub, 100,000 tasks in the topic, on 9f34435), 1,000 requests each (median, p99, slowest): `points` 5.0, 6.5, 15.0 ms; `sprint_id` of one task, into a sprint and back, 5.6, 11.4, 19.6 ms.
- Run 8: `sprint_id` of a story whose 49 sub-tasks follow it, into a sprint and back, 20.2, 32.6, 38.4 ms; `sprint_id` of a story with 99 sub-tasks, refused (`413`), 5.5, 16.9, 23.7 ms.
- Run 8: a `status` that reopens a completed task of a closed sprint (a task of its own each time, which leaves the sprint for the backlog) 9.1, 13.6, 22.3 ms; 0 of 5,000 requests of this entry over 100 ms.
- The request with the 49 sub-tasks writes their audit rows in one append (`agent_hub.audit.chain.append_audits` from `agent_hub.workplan.task_fields._follow`), not one per sub-task.
- Until #1734 partly measured because only the cases #1393 adds or changes are measured here: the route's other fields are not (the dates are M26's, now in [V60](#v60), under which the route held before #1393).
- Run 6's single request over 100 ms (a `COMMIT` of 163.7 ms during a checkpoint, on code before the merge of develop) did not recur in run 8.

### V40

- Call: `PUT /v1/orgs/{org}/boards/{board}` changing a Scrum board to Kanban (until #1734 P7).
- Cells over 100 ms: on a work VM (#1393, runs 4 and 5, code before the merge of develop) 1 of 1,000 requests at 136.8 ms.
- At 100 tasks per sprint (WM-07's first value, an earlier measurement of #1393 in [V31](#v31)) a board's change to Kanban that settled 100 tasks went over 100 ms in 1 of 1,000 requests; #1393 bounds a sprint to 50 tasks since.
- Repair: none measured on CI; runs 6 and 8 on work VMs had none over 100 ms.
- Measured: by #1393; until #1734 partly measured as P7.
- Until #1734 this entry was P7 (partly measured); its record follows.
- Call: `PUT /v1/orgs/{org}/boards/{board}`, in the case #1393 (WM-07) adds: a change of a Scrum board to Kanban that settles a planned sprint of 50 tasks (5 of them in a workgroup the members do not read), on the scene and with the method of [V31](#v31), run 6, 1,000 requests (median, p99, slowest).
- Run 6: 34.0, 49.2, 97.2 ms, none over 100 ms; its longest statement 56.1 ms.
- The change back to Scrum, timed beside it, moving no task: 11.7, 17.9, 23.1 ms.
- Runs 4 and 5 on the code before the merge of develop had 0 and 1 of 1,000 over 100 ms (136.8 ms, no statement over 100 ms in PostgreSQL's log).
- Run 8 of [V31](#v31) (the served hub, 100,000 tasks in the topic, on 9f34435), 500 requests each: the change to Kanban that settles a planned sprint of 50 tasks (5 of them unread) 20.8, 33.7, 41.8 ms; the change back to Scrum 4.3, 7.9, 21.9 ms; none over 100 ms.
- The route's other cases (a board's columns, swimlane and unit) are not measured here, so the call is partly measured.

### V41

- Call: `GET /v1/orgs/{org}/audit/verify` (until #1734 M2).
- Cells over 100 ms: before #1312 the route recomputed the chain on every call: 19.4 s at 1 million audit rows, on a work VM with 4 cores.
- Repair: #1312 (merged 2026-12-15): slowest 16.3 ms at 12 million rows and 33.2 ms while the job `audit.verify` catches up, on a work VM; CI has not measured the call, so it stays a violation.
- Until #1734 this entry was M2 (held); its record follows.
- Call: `GET /v1/orgs/{org}/audit/verify`.
- Slowest single call 16.3 ms at 12 million audit rows, 33.2 ms while the job `audit.verify` catches up (1 million rows); before, the route recomputed the chain per call: 19.4 s at 1 million rows.
- Measured by #1312 (merged 2026-12-15), through the hub's application in a test process on a work VM with 4 cores.
- Since #1653 the answer also reads `reads_waiting` (`agent_hub.audit.readwait.status`): one statement that reads at most 10,001 waiting rows of `hub.audit_read_wait` in `id` order by the partial index `audit_read_wait_open` (`readwait.STATUS_LIMIT`), never the chained rows; it answers `waiting` up to 10,000 and `more` when more wait, so its work does not grow with the backlog.
- Measured by #1653 with `tests/platform/hub/audit_api/test_verify_timing.py` (2,000,000 audit rows, and beside them 2,000,000 chained rows of `hub.audit_read_wait` and waiting ones; slowest of 20 single calls), on work VMs with PostgreSQL 16.
- Before, develop e7a9476e (without the statement): the route 4.7 ms behind the head and 3.7 ms caught up, `stored_verification` 0.6 ms.
- After, #1653 at its head 65029a21 on 2026-12-18 (4 cores, 5,000 waiting rows, the statement still unbounded): the route 4.2 ms behind the head and 3.2 ms caught up, `stored_verification` 0.9 ms, the statement of `reads_waiting` 0.3 ms.
- After, #1653 at its head 596e2946 on 2026-12-19 (2 cores, 50,000 waiting rows, five times the bound, the bounded statement): the route 5.0 ms behind the head and 4.1 ms caught up, `stored_verification` 1.4 ms, the statement of `reads_waiting` 0.7 ms; the answer counts 10,000 and says `more`.
- The read's own new statement while the audit lock is held, a waiting row stored in the read's transaction (`readwait.store`), took 0.5 ms (slowest of 20) beside the same 2,000,000 chained rows at 596e2946 (`tests/platform/hub/audit/test_readwait_timing.py`); the call it serves is the entry [V47](#v47) of `GET /v1/orgs/{org}/pulls/open-counts`.

### V42

- Call: `POST /v1/me/telegram/test` (until #1734 M45), the request that places the owner's ended orchestrator session again.
- Cells over 100 ms: on a scene without recorded routing starts the placement's statement `agent_hub.sessions.prompts.STARTS_OF_TASKS_SQL` took about 120 to 200 ms (work VM, #1495) until `hub.prompt_route_start` was analyzed.
- Repair: none in the route; production's job `prompts.route_starts` records the starts and the table carries statistics, which no run of CI has measured with this call, so it stays a violation.
- Until #1734 this entry was M45 (held); its record follows.
- Call: `POST /v1/me/telegram/test` (ADR-1495 section 4) of an owner whose hosted orchestrator's session is live.
- A new test message each request (the order with its audit row): 2 runs of 200 requests, median 3.8 and 4.3 ms, p99 4.9 and 5.6 ms, slowest 7.2 and 6.2 ms.
- A repeat while one is open (nothing written): median 2.4 and 2.9 ms, p99 3.4 and 5.0 ms, slowest 3.4 and 5.4 ms; 0 of 800 over 100 ms.
- Volume: the scene of [V24](#v24) with the dead-man messages of ADR-1495 (200,000 delivered of other owners, 20,000 delivered and 20 open of the owner).
- Measured: 2026-12-17 by #1495 at the hub, from the request handed to the application to the last byte, in `tests/platform/hub/monitorops/test_notices_timing.py` on a work VM with 1 core and PostgreSQL 16.
- The request that also places the owner's ended orchestrator session again (ADR-1495 sections 3 and 4: the scheduler's decision, the new main session with its transition and the start of its prompt routing, the audit rows), on the same scene with the orchestrator's 2,001 ended main sessions and their recorded routing starts.
  2 runs of 200 requests after 20 warm ones, each request placing one: the cap of three an hour is passed by a reset outside the timer (the open test message delivered, the placed session `stopped` with another first transition reason, so the cap does not count it).
  Median 18.1 and 16.7 ms, p99 25.5 and 26.9 ms, slowest 26.3 and 27.2 ms; 0 of 400 over 100 ms.
- Measured 2026-12-17 by #1495 (second Review 1 round) on one 4-core work VM with PostgreSQL 16, same test and timer; the ordered and repeated requests of that run: median 5.7 and 4.4 ms, slowest 8.8 and 7.6 ms (ordered), median 3.6 and 2.8 ms, slowest 4.8 and 4.6 ms (open).
- On a scene without the recorded routing starts the first placement records all 2,000 of them, and until `hub.prompt_route_start` is analyzed the next placements read every one of them (`agent_hub.sessions.prompts.STARTS_OF_TASKS_SQL`, about 120 to 200 ms); in production the job `prompts.route_starts` records them and the table carries statistics, so the scene records and analyzes them first.
- Measured again 2026-12-18 for #1607 (the route locks the orchestrator's task before the audit row of the test message) on one 4-core work VM with PostgreSQL 16, same test and timer, interleaved base, head, base, head, 200 requests per call and run after 20 warm ones, base f3279eb (`develop`) and head 98fe729; median, p99 and slowest in ms per run.
  - Ordered: base 3.1/4.7/4.8 and 3.1/4.2/4.3; head 3.1/4.3/4.4 and 3.2/4.2/4.7.
  - Repeat while one is open: base 2.1/2.9/4.5 and 2.1/3.0/3.0; head 2.7/3.9/3.9 and 2.3/2.8/2.9.
  - Placing the orchestrator: base 13.4/18.8/19.7 and 13.2/17.3/21.1; head 13.3/18.0/19.0 and 13.3/17.1/18.1.
  - 0 of 1,200 head requests and 0 of 1,200 base requests over 100 ms.

### V43

- Call: `GET /v1/me/devices` (until #1734 M38), `GET /v1/orgs/{org}/devices` (until #1734 M39) and `GET /v1/platform/fleet` (until #1734 M20), the calls of `tests/platform/hub/scheduler/test_runner_version_timing.py` (`BOUNDED`) that were held.
- Cells over 100 ms: on GitHub's runners in release suites run 50334678209 (job platform timing 15/19, 155273202739, 2026-12-18) one or more figures of that test's `BOUNDED` set went over 100 ms; the log the hub can read cuts them, so which one is not known.
- `BOUNDED` holds these three routes, `POST /v1/tasks/{task}/prompts` ([V6](#v6)) and seven statement figures that are no route.
- `load.candidates (_rows)`: the scheduler's candidates, read by [V6](#v6) and `POST /v1/device/work-start` ([V23](#v23)).
- `central.candidates` (`agent_hub.central.store.candidates`): the routing of `POST /v1/device/central-checks/route` ([V19](#v19)) and the registration hand-over of [V33](#v33) (`transfers.named`).
- `central.store.current`: through `store.online`, [V19](#v19), [V33](#v33), [V20](#v20) (`peek`) and [V1](#v1) (`relay.serves`).
- `placement.below_minimum`: only the child placement of [V33](#v33) (`agent_hub.operations.register`); the three device-list routes read `runner_version` directly.
- `requests.store device check`: `POST /v1/device-requests`, not measured; `failover.outdated.due` and `failover.outdated.monitor_work`: the failover job, no API call.
- `GET /v1/device/state` ([V1](#v1)) is measured there for the record only, not bounded.
- So the overrun may be one of the three routes or a statement behind them; none of them can be excluded, and every other route behind the set is a violation already or not measured.
- Repair: #1832 cuts `GET /v1/platform/fleet` from over 20 s to at most 101.1 ms at the volume below; it stays a violation, and the three calls stay violations until a run of CI measures each within the bound.
- `GET /v1/platform/fleet` at 302 online devices, 600 agent VMs with two occupying sessions each, 150 pool VMs, 1,200 work and 300 CI VMs sampled every 15 s, 7 h of device and VM samples, 6,000 ended work VMs, 50,000 past CI VMs, 500,000 reservation counters, 100,000 tasks and 520,000 sessions (`tests/platform/hub/monitoring/test_fleet_timing.py`).
- Measured at the hub on a work VM with 4 cores and PostgreSQL 16, 2026-12-19.
- Before #1832 (develop 6be6841): the count of the occupying sessions of each VM read the whole session history, one statement over 20 s (the run was stopped); with that repaired alone, cold 156.7 ms, warm 131.5 to 156.0 ms (20 of 20 over 100 ms), 8 clients at once up to 714.1 ms (40 of 40 over), the work-VM reads 107 to 119 ms per statement.
- With #1832 (head b89c35a): cold 69.0 ms, warm 56.3 to 61.6 ms, 8 clients at once 71.2 to 95.6 ms; 0 of 61 requests over 100 ms; the slowest statement 14.1 ms, 21 statements per request.
- With #1832 (code of head 6e304aa, three runs): cold 69.4, 67.6 and 65.4 ms; warm at most 62.4, 57.6 and 57.9 ms; 8 clients at once at most 101.1, 84.9 and 73.3 ms; 1 of 183 requests over 100 ms (101.1 ms, 8 clients at once in the first run); the slowest statement 14.4 ms.
- So `GET /v1/platform/fleet` stays a violation at this volume, 20 times the platform's devices: under 8 clients at once its answer of 2.7 MB, encoded and received in the test's own process, can still reach the bound.
- #1884 (work in progress, head fb03f5f, 2026-12-21, work VM with 4 cores, PostgreSQL 16): the samples are read with their device or VM and written as JSON by the database, the reads take two pooled connections at once and none for the join; the test adds a mutation phase (the runners' metrics items at 4 times their rate) and the same 8 clients in processes of their own (`fleet_clients.py`).
- Develop d04334b on the same volume: cold 86.2 ms, warm at most 79.0 ms, 8 clients at most 139.0 ms (14 of 40 over).
- fb03f5f, three runs, the clients' processes sharing the 4 cores: cold at most 66.5 ms, warm at most 65.9 ms, 8 clients in the test's process 63.7 / 92.4 / 63.5 ms (0 over); under mutation 1007.8 / 529.5 / 297.0 ms (16, 11, 6 of 40 over); 8 client processes 155.9 / 115.3 / 144.8 ms (2, 4, 7 over), under mutation 147.5 / 141.1 / 150.1 ms (18, 14, 16 over).
- Statements over 100 ms in those runs: the session key lookup of `agent_hub.auth.keys.resolve_session` (at most 225.3 ms), the insert into `hub.request_nonce` (178.2 ms) and COMMIT (123.7 ms); the fleet's own reads at most 66.6 ms.
- One check of the fleet answer against its contract takes a client about 0.9 s of CPU; 8 clients doing that in the test's own process held the hub's interpreter lock up to 410 ms; in processes of their own on the same cores they took the hub's and the database's CPU.
- A separate diagnostic, not equivalent to a run with the clients on cores of their own: the hub, PostgreSQL and the writer on CPUs 0-2 and all 8 client processes on CPU 3 (masks checked).
- In it the client processes measured at most 70.6 ms (0 over) and under mutation 53.4 ms (0 over), and the hub waited for its lock at most 27.0 ms.
- But 8 clients sharing one CPU took up to 7.5 s per request, so few requests were outstanding at once.
- In the same run the phases in the test's own process stayed over the bound (8 clients 103.6 ms, mutation 1017.5 ms).
- The device's work VM budget of 100 GiB admits no work VM of 8 cores (120 GiB), so the run with 4 cores for the hub and its database and 4 for the clients was run apart (below).
- Independent run (task #2430 of the platform, 2026-12-21, an 8-core device with 16 GiB, PostgreSQL 16, head 3dbb734 unchanged; cold 1, warm 20, every other phase 40 requests): three runs with the hub, its threads and PostgreSQL on CPUs 0-3 and all 8 client processes on CPUs 4-7 (masks checked).
- Client processes apart from the hub: 8 clients at once at most 64.1 / 66.1 / 75.3 ms, under mutation 69.6 / 78.4 / 72.5 ms; all 240 answers and every statement within the bound (slowest statement 37.1 ms; session key lookup 13.3, `hub.request_nonce` insert 15.1, COMMIT 11.4 ms); the hub waited for its lock at most 17.9 ms and for a pool connection at most 8.3 ms.
- Client processes not pinned (controls, sharing the hub's CPUs): 1 of 40 over in two phases (100.2 and 118.8 ms).
- Clients in the test's own process (the original phases): 8 clients at once at most 169.7 / 141.7 / 136.0 ms (8, 16, 7 of 40 over), under mutation 1347.4 / 1086.4 / 709.2 ms (22, 16, 16 over); 48, 46 and 33 statements over 100 ms.
- In those phases the hub waited for its interpreter lock 315.6 to 472.3 ms and for a pool connection up to 189.3 ms; 109 to 111 of 130 to 131 connection requests queued.
- One client's contract check of an answer took up to 1117.8 ms of CPU.
- f1a30f0 and 7b3fba2 (2026-12-21, work VM with 4 cores, the clients' processes sharing them): the test client's contract check reuses array elements it already found valid, exactly (`tests/platform/contracts/harness.py`, `ElementMemo`, only for `validate_text`); one check of the fleet answer 943-976 ms plain, 20.4 ms unchanged, 25.5 / 57.8 / 125.0 ms with 10 / 100 / 300 changed elements.
- f1a30f0, three runs: cold 81.4 / 77.2 / 60.5 ms; warm at most 57.5 ms; 8 clients in the test's process 74.3 / 93.8 / 101.6 ms (0, 0, 1 over), under mutation 354.6 / 104.4 / 75.6 ms (1, 1, 0 over); 8 client processes 114.8 / 116.4 / 144.8 ms (5, 1, 2 over), under mutation 181.9 / 164.0 / 172.1 ms (14, 11, 13 over); slowest statement 55.2 / 82.4 / 57.7 ms.
- 7b3fba2, run 1 on a freshly started work VM: cold 135.2 ms (1 over), warm 50.1 ms, 8 clients 77.6 ms (0), under mutation 121.3 ms (1); client processes 156.8 ms (5) and 140.3 ms (11); the read of the work VMs once 112.6 ms (a statement over the bound).
- 7b3fba2, run 2: cold 61.7, warm 58.2, 8 clients 79.8 ms (0), under mutation 144.1 ms (3); client processes 110.0 ms (3) and 162.1 ms (19); slowest statement 68.2 ms.
- 7b3fba2, run 3: missing - it ran, but its result could not be read: ordinary work VMs were switched to one core while it ran, and the VM took no further job; it counts neither way, and a timing on one core is no figure of these 4-core runs.
- Reading: with the clients off the hub's CPUs every request and statement holds the bound; the overruns of the original phases come from the 8 clients checking 2.7 MB answers in the hub's own interpreter.
- The repeated fleet work of concurrent reads is already shared (one computation and one encoded answer for every admin read that arrives while it runs, #1832).
- What each request still does alone is its authentication, nonce, right and read log, which stay per request.
- These results do not close V43: the original phases breach, and the unpinned controls breach once each.
- #1865 (DISK-SERIES) leaves the disk reads out of the fleet (`read.FLEET_COLUMNS`: its `sample_select`, `fragment_sql` and `sample_json` with `disk` false), so the call reads and answers what it did before; an earlier head that wrote them measured on 1 core, develop bbd0895 and it in turn, warm 81.4 to 103.5 against 84.3 to 115.4 ms, over the bound on both.
- #1909 adds `disk_free_bytes` to every device and three disk sums to `hardware_total`, computed in Python from the device samples the call already reads.
- Owner decision of 2026-12-21 on the timing of #1909: "es gibt keine messpflicht, es gibt nur die pflicht code so zu bauen dass man davon ausgehen kann die erwartungen zu erfüllen".
- So #1909 is judged by its code, not by a measurement: it adds no statement and no read, only work on values the call already holds in memory.
- Per listed device it adds two dictionary reads, one call of `share` (its comparisons and one division) and one subtraction (`disk_free`), and `hardware_total` sums the disk of the online devices with a fresh sample in one pass with at most five dictionary reads and three additions per device.
- The answer grows by at most 32 bytes per device (free space below 10 TB) and at most 90 bytes for the sums (88 at the volume above), at most about 9.8 KB or under 0.4 % of the 2.7 MB answer at 302 devices, computed from the encoding.
- V43 itself stays an open violation, owned by #1884; #1909 neither closes it nor worsens it beyond that growth.
- #1945 (2026-12-21) leaves the central executor's hosts out of the route: one new statement reads them once per answer (`agent_hub.platform.fleet.CENTRAL_HOSTS_SQL`, 22 statements per request instead of 21).
  The device read and both counts of `_summary` leave them out by their IDs (`NOT (d.id = ANY(...))`, an empty array while there is none), so their plans stay those of the base.
  A first form with the rule as a predicate per row took the summary's read of the VMs to 120.2 and 110.7 ms where the base had 84.3 and 84.0 ms; it was replaced before the merge.
  Measured at the hub with `test_fleet_timing.py` at the volume above, on a work VM with 1 core and PostgreSQL 16, three rounds of base and head alternating, the normal answer and one cut at 100 devices (`DEVICES_MAX`, so `_summary` counts in the database).
  The base is develop ea4135d with its own test; the head's estate has two central hosts more.
  The test's closing check `_complete` failed on the base after its figures were printed: it still counted the active CI VMs in `active_vms`, which ADR-1836 counts apart; #1945 repairs that assertion, and the figures are not affected.
  The slowest single figure of each round, base then head, in ms; normal answer: warm request 78.0, 84.5, 84.8 and 79.2, 87.7, 107.7; 8 clients at once 101.6, 95.9, 107.0 and 98.1, 105.3, 116.7.
  Normal answer, the changed device read: 2.7, 2.8, 3.4 and 2.6, 2.6, 2.9.
  Cut answer: warm request 60.9, 57.9, 120.8 and 56.7, 56.9, 60.9; 8 clients at once 77.4, 67.3, 139.9 and 77.7, 69.5, 93.4.
  Cut answer, the changed statements: the summary's read of the VMs 77.7, 111.6, 207.2 and 113.1, 53.2, 87.4; its device count 0.2 to 0.3 on both.
  The new read of the central hosts: at most 1.2 ms; the slowest statement of the normal answer is the unchanged read of the work VMs (101.3, 109.9, 121.0 and 71.4, 77.0, 82.1).
  That unchanged read was faster on the head in all three rounds; the change does not explain it, and base and head ran from two checkouts on the same work VM, so the runs differ in something besides the change, which this measurement does not isolate.
  The changed statements stay within the base's spread, and the new read adds at most 1.2 ms.
  The maxima of whole requests scatter between rounds of the same code by more than base and head differ (the cut answer's warm request of the base: 57.9 to 120.8 ms), so they show no difference beyond that scatter.
  Overruns this measurement saw on the head: the normal answer's warm request at 107.7 ms (the base stayed at most 84.8 ms there), 8 clients at once up to 116.7 ms (base 107.0 ms) and the summary's read of the VMs at 113.1 ms (base up to 207.2 ms).
  On one core the route and two of its statements exceed the bound with and without the change: it stays this violation until a run of CI measures it within the bound.
- #1994 (2026-12-22, ADR-1892) gives `GET /v1/me/devices` with a subscription purpose and `org` one more statement for an active admin of `org`: the organization's key holders (`eligibility.org_key_holders` over `ORG_KEY_HOLDER`), beside the admin check (`rights.can`).
  Measured with `test_org_owned_timing.py::test_the_device_choice_of_an_admins_login_answers_within_100_ms`: 302 devices of the organization assigned, online and holding its key, 200,000 key wraps of other owners; 20 warm requests per figure, the slowest at the client (the harness's contract check included), on a work VM with 1 core and PostgreSQL 16.
  The admitted admin's call (302 rows): 11.9 and 10.3 ms on the head (base: no row, 4.3 ms); a member's call over its own `CK`: 7.5 and 7.7 ms (base 30.1 ms, its first call); the admitted admin's plain list: 2.6 and 2.8 ms (base 2.7 ms).
  0 of 120 head requests over 100 ms; the route stays this violation until a run of CI measures it within the bound.
- #1992 (2026-12-22, task 01a29cae) adds `start_failures` to every device row of `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet`: one new statement per answer, the start failures of the listed devices (`agent_hub.scheduler.health.failures`, read through `session_start_failed`, `operation_workvm_start_failed` and the unique index `(session_id, seq)` of `hub.access_decision`).
  Measured at the hub with `test_fleet_timing.py` and `test_runner_version_timing.py` at their volumes, on a work VM with 1 core and PostgreSQL 16, three rounds of base (develop d4e343b) and head alternating from two checkouts.
  The new statement in the fleet answer: at most 3.3, 2.4 and 2.4 ms (27 runs each).
  Fleet answer, base then head, the slowest single figure of each round in ms: cold 168.3, 1243.0, 215.9 and 2401.9, 147.9, 216.2; warm 126.4, 76.2, 99.0 and 75.3, 78.5, 74.7; 8 clients at once 86.1, 87.6, 109.3 and 123.8, 97.5, 94.5.
  At the volume of `test_runner_version_timing.py`: `GET /v1/orgs/{org}/devices` 13.8, 15.4, 14.5 and 16.3, 15.3, 16.1; `GET /v1/platform/fleet` 15.4, 14.0, 13.9 and 17.4, 16.8, 23.4.
  The maxima of whole requests scatter between rounds of the same code by more than base and head differ (the base's fleet cold request: 168.3 to 1243.0 ms, its warm request 76.2 to 126.4 ms); the new statement adds at most 3.3 ms, and the overruns this measurement saw occur on base and head alike.
  So #1992 neither closes V43 nor worsens it beyond the new statement; the route stays this violation.
- #2113 (2026-12-22, task 01a29f27) adds `hub_starts` to the answer of `GET /v1/platform/fleet`: the hub's own starts, counted from the memory of the hub process (`agent_hub.health.restarts.State.served`), no new statement (19 statements per warm request on base and head).
  Measured at the hub with `test_fleet_timing.py` at the volume above, on a work VM with 1 core and PostgreSQL 16, three rounds of base (develop a01a2a9) and head (d6fa93c) alternating from two checkouts; on the head the start record held its most starts (`WINDOW_LIMIT`, 1000), so every answer counted them.
  The slowest single figure of each round, base then head, in ms: cold 153.0, 281.8, 202.9 and 195.8, 313.9, 169.9; warm 87.7, 89.8, 95.4 and 88.4, 107.1, 106.3; 8 clients at once 164.7, 112.4, 119.3 and 119.8, 134.0, 163.5.
  Requests over 100 ms, base then head: warm 0, 0, 0 and 0, 2, 1 of 20; 8 clients at once 10, 14, 2 and 10, 21, 13 of 40; every cold request on both.
  The added work in isolation: `served` over 1000 starts at most 0.16 ms (median 0.08 ms) in 200 calls on the same VM, and about 120 bytes of the answer.
  The statements of the start record (`hub.hub_start`, 50,000 rows, 1000 of them starts of the last 24 hours; three runs of 20 each): the newest row at most 0.09 ms, the starts of the last 24 hours (1000 rows) at most 0.65 ms, the row `start` at most 0.25 ms, the row `stop` at most 0.08 ms (`test_health_restarts_timing.py`); they run in the job `health.restarts` and the shutdown, not in a request.
  The head's warm request went over 100 ms in two rounds where the base did not (107.1 and 106.3 ms against at most 95.4 ms); the added in-process work of at most 0.16 ms does not explain that difference, and the whole requests scatter between rounds of the same code by more (the base's cold request 153.0 to 281.8 ms, its 8 clients 112.4 to 164.7 ms); this measurement does not isolate it.
  On one core the route exceeds the bound with and without the change; #2113 neither closes V43 nor removes those overruns, and the route stays this violation.
- #2059 (2026-12-22, ADR-2020 D-2020-15, package ML-21) adds the free figure to the `load` of every device row, read from stored columns only (`agent_hub.scheduler.load.LOAD_COLUMNS`).
  The routes: `GET /v1/orgs/{org}/devices`, `GET /v1/platform/fleet`, `GET /v1/workgroups/{wg}`, `…/device-candidates` and `GET /v1/monitoring/overview`.
  No new statement: `LOAD_COLUMNS` reads two more columns of `hub.device` and the history row of the newest measurement in one probe of its primary key, where the base took two probes of it.
  The heartbeat of the device socket (`/v1/device/ws`, open, section 5) that carries a measurement adds one statement in its transaction: the hub's reservations of that one device (`agent_hub.scheduler.diskroom.RESERVED_SQL`, bounded by its floor).
  That statement reads the indexes `work_start_granted_at`, `vm_device_counted`, `session_device_pending` and `vm_device_stopped`, and runs only for a device that reports its disk figures and container size.
  The heartbeat's insert into `hub.device_load` writes five more columns, its update of `hub.device` two more.
  `tests/platform/hub/stream/test_free_figure_timing.py` measures each single call at the hub against the bound: the heartbeat, `record_load`, the reservations of one device and the five lists; `E87_BASE=1` measures the base.
  Measured 2026-12-22 for #2059 on a work VM with 1 core (aarch64), 2 GiB and PostgreSQL 16.16, by a plain script on a freshly migrated hub database, through the hub's own recording (`agent_hub.http.timing`: every request at the hub, every statement under its owner; the heartbeat path under `timing.attributed`).
  Volume: 302 devices of one organization, 202 of them assigned to its workgroup and online, 100 certified platform devices not assigned (the candidates); 604,002 rows of `hub.device_load`, 302 session VMs and 1,000 granted work starts within the reservations' window; 100,001 tasks and 520,001 sessions (20,001 resting).
  The 500,000 ended sessions end an hour before (the test's `_ENDED`, as the product writes every stopped session), so the overview sees the 20,001 resting ones.
  The heartbeat and list figures below were taken while the ended sessions still lacked their end time, which none of these calls reads.
  Measured again 2026-12-22 after develop took #2025 (the repair of [V57](#v57)): 100 calls each, base (merge base 27e23d73, `E87_BASE=1`) and head 468aea2e alternating: base, head, base, head; the slowest single call in ms, base then head.
  The heartbeat with a measurement (`presence.heartbeat`, one transaction) 2.3, 2.8 and 4.8, 4.3 (median 0.6, 0.7 and 1.6, 1.5); `record_load` alone 0.5, 0.4 and 1.6, 1.5; the reservations of one device 2.0, 2.1 and 1.0, 0.8; the slowest statement of the heartbeat 0.6, 0.7 (base: its `COMMIT`, the presence update) and 1.9, 1.6 (head: `RESERVED_SQL`).
  `GET /v1/orgs/{org}/devices` 25.7, 26.3 and 27.9, 27.7 (slowest statement 10.4, 11.0 and 10.9, 14.1); `GET /v1/platform/fleet` 32.3, 38.4 and 39.8, 44.6 (10.6, 12.8 and 11.2, 14.7); `GET /v1/workgroups/{wg}` 9.1, 9.1 and 18.3, 10.5 (1.9, 1.4 and 3.0, 1.5); `…/device-candidates` 5.6, 5.5 and 6.2, 5.9 (1.3, 1.2 and 1.3, 1.8).
  A slowest statement of 3.0 ms or less there was the pool's reset of the returned connection.
  `GET /v1/monitoring/overview` with the 20,001 visible sessions, on the base 27e23d73, 100 requests: slowest 125.4 ms, median 102.0 ms, 62 of 100 over 100 ms; the visible sessions' statement (`monitoring.read`, `SELECT s.id, s.task_id, ... count(*) OVER ()`) 82.5 ms slowest, 70.2 ms median.
  That statement is one the change does not touch; it is [V57](#v57) (figures there), not caused by #2059.
  The round before #2025 (merge base c6cef679, same volume and machine) gave the same picture for the heartbeat and the lists: heartbeat 2.1, 2.5 and 2.9, 3.5, the lists at most 43.1 ms.
  So #2059 adds at most about 2.5 ms to the heartbeat's slowest call (about 1 ms to its median, `RESERVED_SQL` at most 1.9 ms) and nothing beyond the scatter between runs to the lists; the first two routes stay V43, the overview V57, the others not measured by CI.
  `test_free_figure_timing.py` holds the overview to the bound as well, so at its volume it stays red on V57 until that entry is repaired for 20,001 visible sessions.
- Measured: the CI run above; the earlier figures of work VMs follow (#1455, #1508).
- Until #1734 this entry was M38 (held); its record follows.
- Call: `GET /v1/me/devices` of the writer of an organization with 300 devices assigned to its workgroup and online, beside 100,000 tasks, 500,000 ended and 20,000 resting main sessions (`tests/platform/hub/scheduler/test_runner_version_timing.py`).
- 20 warm requests per run, two runs, the slowest (the first after the seed): 11.5 and 11.6 ms at the hub; 0 over 100 ms.
- Measured: 2026-12-17 by #1508 at the hub, from the request handed to the application to the last byte (ADR-1191 section 2), on a work VM with 4 cores; the test client took 34.9 and 35.2 ms for the same requests, its check of the answer against the contract included.
- Until #1734 this entry was M39 (held); its record follows.
- Call: `GET /v1/orgs/{org}/devices` of that organization, read by its writer, at the volume of [V43](#v43).
- 20 warm requests per run, two runs, the slowest (the first): 16.7 and 17.0 ms at the hub; 0 over 100 ms.
- Measured: as the record of M38 above; the test client took 106.6 and 104.4 ms for the same requests.
- Until #1734 this entry was M20 (held); its record follows.
- Call: `GET /v1/platform/fleet` with 12 devices and 150 running work VMs: 20 warm requests each, before #1415 → with it.
- While the rollup pass has never run: median 17.4 → 16.6 ms, slowest 20.9 → 21.3 ms.
- With the rollups and back-fills done and the pass 10 minutes back: median 18.4 → 19.1 ms, slowest 21.5 → 22.5 ms.
- Volume and source: as M19 (since #1734 [V28](#v28)).
- Before #1455 → with it (the active work and the paused devices in the summary): 14 devices, 60 agent VMs with two occupying sessions each, 20 pool VMs and 150 work VMs, each VM sampled every 15 s for 15 minutes; three runs of 20 warm requests each.
- Medians 14.7 to 15.9 → 16.5 to 17.3 ms, slowest 16.7 → 20.2 ms.
- Measured: 2026-12-16 by #1455, through the hub's application in a test process on a work VM with 4 cores and PostgreSQL 16, the hub's own time from `Server-Timing`.
- At the volume of [V43](#v43) (300 online devices, no VMs), 20 warm requests per run, two runs: the slowest (the first) 34.8 and 34.0 ms at the hub, measured 2026-12-17 by #1508; the test client took 151.1 and 150.5 ms.
- WORK-DISK (#1602) adds `work_starts` to every device row (`starts.waiting`, one grouped statement over the listed devices).
- At the volume of [V43](#v43), 20 warm requests per run, two runs each, the slowest at the hub: 42.6 and 42.3 ms on develop ad2afe5 → 49.9 and 45.3 ms on 99e1c6a with 1,000 live waiting tickets spread over the devices (`test_runner_version_timing.py`), measured 2026-12-18 on a work VM with 4 cores.

### V44

- Call: `POST /v1/device/central-builds/reports` with a report that moves a build from `building` to `upload` (a new row and its audit row).
- The same cause holds in [V18](#v18), `POST /v1/device/central-builds/steps`.
- #1847 adds the report `failed` with `refused` and its `placement` to this call: the same lock of its own build, one row and its audit row like `built`, no statement more; its figures are in [V18](#v18) (300 requests, slowest 6.50 ms on the plain disk) and it does not repair this entry.
- Until #1632 this entry was M12 (held): 100 requests, median 10.9 ms, p99 26.3 ms, slowest 46.8 ms, 0 of 100 over 100 ms (#1419).
- Without the wait for the replay nonce's flush M12 had median 4.27 ms and slowest 10.08 ms, on a disk whose flush takes 10 ms median 15.97 ms and slowest 24.54 ms (#1507).
- Cells over 100 ms: warm, 1 of 100 requests at 106.83 ms, found by #1632 on 2026-12-18 on its head 788871bd.
  - The test: `tests/platform/hub/centralbuilds/test_routes_timing.py` at V18's volume with every rule's 10 versions, on a work VM with 8 cores.
  - The disk: PostgreSQL 16 on a device-mapper `delay` disk (3 ms per write, 10 ms per flush, a commit 13 ms).
  - The load: a run of 605 tests with 4 workers (another PostgreSQL on the same VM) overlapped it.
- Reproduced by #1632 on purpose on the same VM, disk and volume, head 788871bd: 10 runs of the routes test and 3 of `test_loop_timing.py`.
  - Beside each run: that test run in a loop and, in the test's own database, the job's passes of `store.decide` one after the other (10 new heads each) and an executor's reports one after the other.
  - `reports`: 1,000 requests, median 79.5 ms, p99 155.7 ms, slowest 193.8 ms, 81 over 100 ms.
  - `steps`: 2,000 requests, median 83.4 ms, p99 180.0 ms, slowest 636.8 ms, 305 over 100 ms.
  - The passes of the loop test: 123, median 386.9 ms, slowest 576.9 ms, all over 100 ms.
- Where the time went, from the hub's statement timing per request, `pg_stat_activity` every 5 ms, `log_lock_waits` (`deadlock_timeout` 10 ms), `auto_explain` from 20 ms and `vmstat`:
  - In the requests over 100 ms the wait for the builds' lock `store.LOCK` took median 84.2 ms and up to 602.8 ms, then the wait for the audit lock up to 50.0 ms.
  - Their commit took median 15.0 ms, Python median 5.8 ms, the wait for a pooled connection under 1 ms, the replay nonce under 3.4 ms; no CPU steal, the VM's I/O wait up to 56 %.
  - Each request commits three times (the device's check, the replay nonce without the wait for its flush, the report); only the report's commit waits for a flush.
- The cause: every report took the one lock of the builds `store.LOCK` and held it to its commit, and so did every pass of the job.
  - A pass appended each audit row at once, so it held the audit lock from its first changed build to its commit, and waited for that lock behind the reports while it held `store.LOCK` (up to 611.7 ms).
  - So every report waited for every pass and for every report of every other build before it.
- Repair: in part by #1632 (`agent_hub.centralbuilds.store`, module docstring **Locks**).
  - A report takes the lock of its own build alone (`lock_build`), never `store.LOCK`.
  - A pass changes a build only while it gets that build's lock at once and the build is the row it read (`Changes.claim`, never a wait); a build a report holds or changed is left to the next pass.
  - A pass keeps its audit rows and appends them together at its end (`agent_hub.audit.chain.held`), so it holds the audit lock only for that insert and its commit.
  - Since 239c301b a pass first decides all its rows without a build's lock and keeps them per rule; only at its end does it claim each build (a try, never a wait) and append the rows, right before its audit rows and its commit (`Changes.commit`).
  - A rule one of whose builds a report holds or changed keeps none of the pass's rows; the placements run last (`_place`), so the audit lock of the first placement is taken only at the pass's end as well.
  - Review 1 at bc6e3942 found the gap this closes: a pass claimed a build at its first change of it and held the build's lock to its commit, so a report of a build the pass changed still waited for the rest of the pass, and the first placement held the audit lock from the middle of the pass on.
- With the first repair (head d9c9ff45), the same reproduction (same VM, disk, volume, load and number of runs):
  - `reports`: 1,000 requests, median 42.1 ms, p99 106.8 ms, slowest 200.8 ms, 12 over 100 ms.
  - `steps`: 2,000 requests, median 42.4 ms, p99 112.6 ms, slowest 160.3 ms, 29 over 100 ms; 5 of the 10 routes runs without a request over 100 ms (0 of 10 before).
  - The passes of the loop test: 123, median 143.9 ms, slowest 213.4 ms, 100 over 100 ms.
  - The wait for a build's lock is gone from every request (at most 0.6 ms).
  - Left in the requests over 100 ms: the wait for the audit lock (median 60 to 66 ms, up to 100.4 ms) and the request's own commit (median 45 to 48 ms, up to 107.7 ms).
  - Every audited write of the hub holds the audit lock (`agent_hub.audit.chain.AUDIT_LOCK`) to the end of its commit, so the hub's audited writes follow one another at the pace of the disk's flush.
  - The overlapping run slowed that flush from about 14 ms (the mean WAL sync per run, 13.5 to 16.6 ms) to single flushes of up to 107.7 ms.
  - The passes of the loop test now wait only for `store.LOCK` while a second loop's pass holds it (up to 106.1 ms); two passes at once need two hub processes, the job runs once a minute per process.
  - CPU steal 0, the VM's I/O wait up to 28 %.
- With the claim at the pass's end (head 239c301b), 10 routes runs and 3 loop runs again, on a work VM with 8 cores and PostgreSQL 16.16 on a device-mapper `delay` disk (3 ms per write, 10 ms per flush):
  - The load: a run of 613 targeted tests with 4 workers in a loop against a second PostgreSQL on the same delay disk.
    In the timing test's own database, the passes of `store.decide` (10 new heads each) and an executor's reports (`judge` and `fetch`) ran one after the other.
    The load starts once the test's seed is complete.
  - The earlier reproduction's scripts were not kept, so this one was built again from its description; its load and plugin are described in the text of #1632.
  - `reports`: 1,000 requests, median 39.2 ms, p99 54.1 ms, slowest 67.2 ms, 0 over 100 ms.
  - `steps`: 2,000 requests, median 39.2 ms, p99 56.0 ms, slowest 80.2 ms, 0 over 100 ms; all 10 routes runs without a request over 100 ms.
  - The passes in the loop test's database: the load's passes, back to back, held `store.LOCK` nearly always, so all 120 passes of the test itself found it held and left at once (at most 0.32 ms, nothing written).
    The load's 2,816 passes there took median 26.1 ms, p99 44.0 ms and at most 57.1 ms, and its 2,829 reports at most 54.0 ms.
  - The load in the routes tests' databases: 8,613 passes (median 41.9 ms, p99 66.0 ms, slowest 182.7 ms, 1 over 100 ms) and 15,283 reports (median 26.8 ms, p99 51.9 ms, slowest 182.9 ms, 1 over 100 ms).
    No pass found a build a report held or changed at its end (0 builds left to the next pass).
  - Lock waits over 10 ms (`log_lock_waits`, `deadlock_timeout` 10 ms): none for a build's lock and none for `store.LOCK`.
    All of them were for the audit lock: 14,374 in the routes runs (median 15.3 ms, p99 38.1 ms, slowest 137.2 ms) and 2,659 in the loop runs (median 12.5 ms, slowest 32.3 ms).
  - The one pass and the one report over 100 ms (182.7 and 182.9 ms) came after the last measured request of a routes run.
    They waited for the audit lock (137.2 ms) while a checkpoint the write-ahead log triggered wrote 13,385 buffers to the shared delay disk, which slowed one flush of the lock's holder.
  - The VM's I/O wait reached 37 %.
- Open: a request still waits for the audit lock behind every other audited write and for its own flush; neither is a lock of the builds.
- The audit lock is the hub's one lock of its hash chain (ADR-063), taken by every audited write of every route, which holds it to the end of its commit.
- On a shared disk, a single flush slowed by a checkpoint or another writer is therefore passed on to every audited write queued behind it (137.2 ms in the run of 239c301b).
- Removing that hold through the flush changes the audit chain of every route, an owner decision of ADR-063; #1632 does not do it.
- The entry stays a violation: the 106.83 ms request was seen under overlapping load, and runs without a request over 100 ms on the work VM do not clear it.
- Measured: 2026-12-18 by #1632 (the reproduction, its plugin and its figures in the text of #1632).
- Since Review 2 at d73d54d5 a pass takes the audit lock right before its claims (`store._audit_lock`), so it waits for the hub's other audited writes while it holds no build's lock, and a report of a build the pass changes never waits for that wait; the overlapping reproduction above was not run again on that head.

### V45

- Call: `POST /v1/platform/build-rules` with one new version of a rule (stored, with its audit row).
- Until #1632 this entry was M24 (held): 100 requests, median 13.0 ms, p99 18.3 ms, slowest 23.4 ms, 0 of 100 over 100 ms (#1397); the volume and measurement of [M23](#m23); the reads of a label's versions use the index `build_rule_label`, those of an ID's versions the primary key.
- #1632 on an earlier head (section 0b of its text), 2026-12-18 on a work VM with 8 cores, the volume of M23 plus V18's builds, slowest of 100 requests each, plain disk and 10 ms flush disk:
  - `POST /v1/platform/build-rules` 15.83 and 31.82 ms; `GET /v1/platform/build-rules` ([M23](#m23)) 11.00 and 26.55 ms; `POST /v1/platform/central-secrets` ([V46](#v46)) 11.39 and 31.97 ms.
  - Every statement of the three under 1.5 ms (`pg_stat_statements`: the newest version of every rule 1.45 ms, `PUBLISHED_ROWS` 0.92 ms).
- Cells over 100 ms: warm, 1 of 100 requests at 107.9 ms, found by #1632 on 2026-12-18 on its head d73d54d5.
  - The test: `tests/platform/hub/central/test_build_rules_timing.py` (the volume of M23 plus V18's builds), on a work VM.
  - The disk: PostgreSQL 16 on a device-mapper `delay` disk (3 ms per write, 10 ms per flush, a commit 13 ms).
  - No other load overlapped it; the request's one `COMMIT` took 101.4 ms of it.
  - Two runs of the same test on the same disk afterwards had their slowest request at 34.2 and 64.0 ms; they do not clear it.
- Where the time goes, from 10 runs of the same test by #1632 on its head ab2dabdc (2026-12-18, a work VM with 4 cores, PostgreSQL 16 on the same kind of `delay` disk over a loop file, no other load; every statement of every request in PostgreSQL's log, `log_min_duration_statement` 0, `log_lock_waits` with `deadlock_timeout` 10 ms, `log_checkpoints`, `vmstat` every second):
  - The request: the replay nonce of the root's signature (its own commit, without the wait for its flush, #1499), then one transaction - the lock of the build rules, the newest version of every rule, the rule's versions, its label, its fixed task, the insert, the audit row - and its one `COMMIT`, the only wait for a flush.
  - 1,000 requests: slowest 35.63 ms (slowest per run 22.02 to 35.63 ms, median per run 18.04 to 21.43 ms), 0 over 100 ms.
  - The statements of a request besides its `COMMIT`: 1.10 ms median, 1.77 ms at most; the slowest, the newest version of every rule, under 1 ms.
  - The waits for a lock: the build rules' lock 0.016 ms at most, the audit lock 0.014 ms at most; no lock wait over 10 ms in a measured request.
  - The `COMMIT`: 12.96 ms median (one write and one flush), 29.77 ms at most.
- The cause: the request's one durable `COMMIT` waiting for a single flush the disk slowed (101.4 of 107.9 ms); nothing else of the route takes time - no statement, no lock wait and no further flush.
  - The same 10 runs found the same in `POST /v1/platform/central-secrets` ([V46](#v46)), a route #1632 does not change: one request at 105.07 ms whose `COMMIT` took 98.99 ms, its statements 0.3 ms, its wait for the audit lock 0.006 ms.
  - In those 99 ms no other statement ran in the database, no checkpoint and no autovacuum ran, and the VM wrote about 1.4 MB/s; the flush itself was slow on the shared storage under the loop file.
  - It is the part of [V18](#v18) and [V44](#v44) that is not the audit lock: under concurrent audited writes a flush slowed like this is passed on through the audit lock of ADR-063 to every audited write queued behind it.
- Repair: none in #1632; the route has nothing to remove but its one durable commit, and leaving out the wait for its flush (`synchronous_commit`) would be a workaround, not a repair; a run on GitHub's runners decides, as for V18.
- Measured: 2026-12-18 by #1632.

### V46

- Call: `POST /v1/platform/central-secrets` with one new version of a `registry_token` (stored, with its audit row); #1632 leaves the route as it is on develop.
- Until #1632 this entry was M22 (held): 100 requests, median 10.5 ms, p99 16.0 ms, slowest 18.1 ms, 0 of 100 over 100 ms (#1397); the volume and measurement of [M23](#m23).
- #1632, 2026-12-18 on a work VM with 8 cores at the volume of M23 plus V18's builds, still with a read #1632 removed again: 100 requests, median 5.24 ms, p99 7.19 ms, slowest 8.87 ms; 0 over 100 ms.
- Cells over 100 ms: warm, 1 of 1,000 requests at 105.07 ms (run 5 of 10, its other 99 at most 48.13 ms), found by #1632 on 2026-12-18 on its head ab2dabdc with the measurement of [V45](#v45).
  - The request's `COMMIT` took 98.99 ms; its statements 0.3 ms, its wait for the audit lock 0.006 ms; median `COMMIT` of the 1,000 requests 12.96 ms.
- The cause: as [V45](#v45), a single flush the disk slowed.
- Repair: none (develop's route; #1632 changes nothing of it); a run on GitHub's runners decides.
- Measured: 2026-12-18 by #1632.

### V47

- Call: `GET /v1/orgs/{org}/pulls/open-counts` (ADR-1516), held alone as M41 from #1516 to #1697 (renamed to this entry); alone, with the summary figures `total` and `uncounted` since #1587: 200 requests, p95 5.6 ms, slowest 9.2 ms; 0 of 200 over 100 ms.
- With the query `age` of the age filter (ADR-1516 section 11, #2045), on a work VM of 1 core, `tests/platform/hub/pulls/routes/test_age_filter_timing.py`, 60 requests per read: `age` alone slowest 13.6 ms (`24h`), 12.9 ms (`3d`), 12.8 ms (`7d`); 0 over 100 ms.
- With `age` and `person` on the same machine: slowest 75.5 ms (`24h`), 38.8 ms (`3d`), 36.7 ms (`7d`), medians 33 to 39 ms; the read starts from the person's task links (`overview._mine_aged`) and runs without JIT and unprepared.
- The same read with `person` and without `age`, unchanged by #2045, took 146.4 ms, 95.4 ms and 52.5 ms at the slowest in three runs on that machine (`test_pull_overview_timing.py` and `test_age_filter_timing.py`): an existing violation of this entry on a slow machine, which #2045 names and does not repair; its path is not the age filter's.
- Cells over 100 ms, production of 2026-12-18 (the hub's log lines the owner gave in the instructions of task 01a28a00, not measured by a pull request): 686.9 ms (492 ms of statements), 312 ms and 154.1 ms; 533.2 ms with 33.9 ms of statements; 1481.6 ms with 418.7 ms; 3829.9 ms with 3582.9 ms, 3558 ms of them in the audit lock of `append_audits` (`hub.statement` `42389f250fe9`).
- The same instructions name the device calls of those minutes: in three minutes 475 slow `POST /v1/device/outbox` (one with 459 statements and 176.6 ms of thread wait), 223 `GET /v1/device/pull` and 220 `GET /v1/device/github-events`.
- Cause one: every database step of a request runs on the loop's one set of worker threads and borrows from the one pool of 10 connections; the device calls held both, so a browser read queued behind device work at each step.
- Cause two: the read log's first row of a read waited for a writer that held the global audit lock until its commit.
- Measured with `tests/platform/hub/pulls/routes/test_open_counts_device_load_timing.py`: the served executor of a 4-core host (8 threads), the served pool and read log, and at least 100 reads of a member, for at least 3 s, at the volume below.
- The device load: work that holds a connection for 0.5 s on every device thread with twice as many pieces waiting, and 4 more device borrowers, so every connection the device work can use is held and more of it waits.
- Before, develop 5775d4e3: median 5043.0 ms, p95 5575.9 ms, slowest 6064.5 ms, 100 of 100 over 100 ms; the device work 16.6 per second alone (with one set of threads and one pool, the reads themselves took device threads' places, so the threads were full during 52 of the reads).
- After, #1697 (device calls on their own threads and their own 10 connections, every other borrower on its own threads and a general pool of at most 10 connections): median 4.0 ms, p95 4.6 ms, slowest 10.2 ms, 0 of 732 over 100 ms, the device threads and connections full during 729 reads; the device work 18.7 per second alone and 18.0 beside the reads (at most 20).
- The audit-lock wait, measured with `tests/platform/hub/pulls/routes/test_open_counts_audit_lock_timing.py`: a writer holds the audit lock 2 s at a time throughout, every read is the first of its read-log key, 100 reads of a member at the volume below.
- Before, develop 5775d4e3, under the held audit lock: median 2012.7 ms, p95 2020.9 ms, slowest 2022.5 ms, 100 of 100 over 100 ms.
- After, #1653 (a read's first row takes the audit lock only with `pg_try_advisory_xact_lock` and otherwise waits in `hub.audit_read_wait`, ADR-063 section 3 amendment of 2026-12-18): median 4.8 ms, p95 6.0 ms, slowest 6.7 ms, 0 of 100 over 100 ms; at least 90 % of the reads met the held lock, every read's row in the chain afterwards, and the chain verifies.
- Measured: the device load on 2026-12-18 by #1697 in a work VM with 4 cores and PostgreSQL 16; the audit-lock wait on 2026-12-18 by #1653 in a work VM with 4 cores and PostgreSQL 16 (the figures above); alone, by #1587 at its head `ed553a4` in a work VM with 4 cores and PostgreSQL 16 (before: 2026-12-17 by #1516, p95 9.2 ms, slowest 10.7 ms, on the answer without the two figures).
- Volume and measurement: 50 repositories with 1,000 pull requests each (900 open), the setting at its 50 entries, more than production's 8 core repositories with about 280 open pull requests; each request whole through the hub's application (signature, rights, audit, statement, encoding), `tests/platform/hub/pulls/routes/test_pull_overview_timing.py`.
- The predicate `reconciled_at IS NULL` of #1820 (a dash until a repository's first completed reconciliation), alone with `test_pull_overview_timing.py`, three runs of 200 requests each, 4 cores and PostgreSQL 16 on 2026-12-19.
- Before, develop 6be68415: p95 4.6 to 4.8 ms, slowest 5.4 to 6.0 ms, 0 of 600 over 100 ms; after, #1820 at a7e257ca: p95 4.6 to 5.1 ms, slowest 5.9 to 6.1 ms, 0 of 600 over 100 ms.
- Repair: #1697 (merged) for the wait behind device work, #1653 for the audit-lock wait; the call holds under both loads only with both, and it stays a violation until a run of CI measures it within the bound (owner order of 2026-12-19).
- With the filter `person` of ADR-1516 section 6 (#1828): two statements before the count - the workgroups of the organization the caller reads by its own access (`overview.READABLE`, one statement whatever their number; a support release widens nothing) and the person's tasks in them -, and the count in one grouped pass over the task links of the claimed open pull requests.
- At the volume above with 9,000 of the open pull requests claimed and a person with 3,001 tasks, 200 requests each: with `person` p95 31.5 ms, slowest 33.2 ms; without it in the same run p95 4.3 ms, slowest 4.6 ms; 0 of 400 over 100 ms, which the test asserts for every request.
- Measured: by #1828 on its review fix after 4908065 (one statement for the readable workgroups) on 2026-12-19 in a work VM with 2 cores and PostgreSQL 16, `test_pull_overview_timing.py`; the call stays a violation as the line above says.
- After #1828 took #1889 (its head 03dfb69, on 2026-12-21 in a work VM with 2 cores and PostgreSQL 16, three runs of 200 requests each): with `person` p95 53.7 ms, slowest 61.0 to 63.3 ms; without it slowest 5.8 to 6.5 ms; 0 over 100 ms, which the test asserts for every request and statement.
- The slower figure is the test's setup, not the read: since #1889 the test saves the core organization's setting before the timed calls and the job `pulls.sync_overview` writes the reader's list while the first ones run; with the filter measured last the same request was p95 44.0 ms, slowest 46.4 ms, and the request measured first then rose instead.

### V48

- Call: `PUT /v1/me/credentials/{kind}`: the next version of the owner's own subscription with an `account_ref`, through the hub's application from the request to the last byte, 20 calls per case, the slowest named.
- Since #1496 the route reads whether the upload is a login of the same account and, for another account, ends the used-up marks of the own key before the write's audit rows; the decision after the commit decides again for the owner's two live sessions.
- Volume: the sessions, decisions, limits and observations of `tests/platform/hub/models/test_program_limits_timing.py`, the requests, records and notices of `tests/platform/hub/credentials/login_timing.py` and a naming of the account of every record (`hub.subscription_account`).
- A login of another account (a mark ended), base 250e7d1 / #1496 at 567982f: 40.7 and 37.8 / 31.8, 28.9 and 37.5 ms.
- #1496 at 7e3a246, with the lock of the owner's principal in `occasions.new_version` (0.9 ms with a mark to end): another account 26.9 ms, the same login again 30.5 ms (2026-12-18).
- #1496 at cad1f50 (the upload's naming as its own statement, `accounts.UPLOADED`): another account 27.2 ms, the same login again 36.1 ms; after it, with the upload naming timed by the hub and `same` reading it alone: 20.4 and 22.7 ms on a 2-core work VM (2026-12-18).
- #1496 at bc107c7, the seeded tables quieted before the timed calls (`tests/platform/hub/quiet.py`): another account 28.5 ms, the same login again 31.5 ms (2026-12-18, a 2-core work VM).
- #1496 at fbfa3a8, `accounts.SAME` locking the naming row it reads, after `quiet`: another account 34.0 ms, the same login again 25.9 ms (2026-12-18, a 1-core work VM).
- Base bdabf44 / #1496 at 9916bb9 (a repeat of the stored bytes names no account), after `quiet`: another account 32.7 / 22.6 ms, the same login again 13.7 / 22.9 ms (2026-12-19, one 1-core work VM).
- The same login again (the mark kept): 30.5 and 21.1 / 43.7, 32.4 and 42.4 ms.
- The first base run, on a cold cache right after the checkout, took 142.4 and 396.5 ms; the four runs after it on the same VM, base and head in turn, stayed under 45 ms.
- The second program's own subscription by the owner (`openai_subscription`, a block ended, `tests/platform/hub/credentials/test_program_login_store_timing.py`): base 23.8 ms, head 25.4 ms.
- Measured: 2026-12-17 by #1496 on a 4-core work VM with PostgreSQL 16, `tests/platform/hub/credentials/test_own_login_store_timing.py`.
- Cells over 100 ms: a cold cache right after the checkout, on the base 250e7d1 (the route before #1496) on a 4-core work VM: 142.4 and 396.5 ms (above); #1496's runs of its heads on work VMs had their slowest request at 43.7 ms.
- Until #1745 this entry was M53 (held), an ID #1734 had given to [M53](#m53) first; a request of the call over 100 ms measured on a work VM makes it a violation (owner order of 2026-12-19).
- Repair: none yet; a run of CI that measures the call within the bound decides.
- Release suites run 51039713383 (staging 5067207e, job `platform timing 13/27`, 2026-12-22), recorded by #2025: a `COMMIT` of 113.1 ms owned by the route, at `agent_hub/models/pending.py:313` (`decide`, the decision after the call, run at once by the test's queue, `tests/platform/hub/conftest.py:955`), in `tests/platform/hub/credentials/test_program_login_timing.py`; cause not determined.

### V49

- Call: `GET /v1/orgs/{org}/audit` with the filter `target`, alone and with `action`, `wg` or a cursor, as an admin and as a member; [M52](#m52) measured it beside the routes of the merge managers and carries every figure named here.
- Cells over 100 ms, on work VMs, all on the code before #1709: Review 2 of #1687 197 to 206 ms (`?target=<org>&action=org.merge_freeze`, 1,000,000 rows of one target among 9,000,000).
  - #1709's base statement at its production volume (11,800,000 audit rows): up to 2,053.7 ms (a member's organization target), first pages with the leaf or the group about 530 to 550 ms, behind a deep cursor up to 657.7 ms.
  - The same at the committed default of 2,000,000 audit rows: up to 357.8 ms; an earlier head of #1709 97 to 257 ms (Review 2 of #1709).
- Cause: the read walked every row of the target through `audit_org_target`; an earlier window of #1709 walked `audit_pkey` backwards over another organization's newest rows.
- Repair: #1709, a window of at most 2,000 of the target's newest rows over `audit_org_target_newest` and `audit_org_target_action_newest`: every statement at most 5.6 ms and every call at most 7.1 ms on a work VM, 0 of 4,600 calls over 100 ms.
- The repair is measured on work VMs only, so the call stays a violation until a run of CI measures it within the bound (owner order of 2026-12-19); the route without the filter `target` is not measured.
- Measured: 2026-12-18 by #1687 and #1709 at the hub on work VMs, in `tests/platform/hub/merging/test_merge_managers_timing.py` (details in [M52](#m52)); the entry is V49 since #1745.
- Cold first call, on the code of #1709: Review 2 of #1709 measured one first execution of 422 ms for a scattered target of 511 rows at 12,000,000 audit rows, directly after the bulk load, the target's pages not cached (work VM, PostgreSQL 16).
  - The same state again peaked at 9.6 ms; after a restart with the page cache dropped first executions took 21 to 60 ms.
  - The cause: the window read up to 2,000 of the target's rows from the table even when the page needed fewer, and on a cold cache every row of a scattered target is one random read of the table.
- #1755 reproduced it at 12,120,001 rows on a work VM with 8 cores and PostgreSQL 16, cold (PostgreSQL restarted, page cache dropped), first execution on a new connection, base → #1755 in ms:
  - A target of 2,000 rows, each on its own page, with a member clause that matches nothing: 67.9 and 76.3 → 23.5 (1,899 → 476 pages read from disk, planning 4.4 ms).
  - Full pages of 200: a scattered target of 514 rows 27.5 → 15.8, an old one of 500 rows 24.5 → 15.7, the dense organization target 20.0 → 10.3, its leaf action (540 scattered rows) 30.1 → 15.9, behind a deep cursor 24.6 → 12.2.
  - Short pages that read the whole window: the group `org` 20.1 → 21.3, a member 21.5 → 17.2, a scattered target of 514 rows as a member 29.3 → 28.3.
  - With a 3 GiB write running beside it, the same cold cells stayed at 19 to 29 ms (base) and 10 to 19 ms (#1755); the 422 ms did not reappear on that disk.
- Repair of the cold first call: #1755: the page takes the window's rows one by one and stops at `limit + 1`, the window's size is read only behind a short page, and `TARGET_SCAN` is 250 (500 until Review 2 of #1755), so one request reads at most 250 of the target's rows from the table; the time of a cold request is that count times the disk's random read time.
  - Review 2 of #1755 measured the window of 500 on 75f2997 cold on a disk with 0.1 ms per random 8 KiB read: a short page that reads the whole window 63 to 180 ms, with a window of 250 at most 51.9 ms; so 4a286f1 set `TARGET_SCAN` to 250, still more than a page of `LIST_MAX + 1` rows.
- The timing test asserts it right after its bulk load, before ANALYZE and VACUUM, on new connections, and that every scan of `hub.audit` in the plans of the 20 statements names the expected index; CI has not measured it yet, so the call stays a violation.
- Its cold phase on #1755 with the window of 500 (before 4a286f1) at 11,800,000 rows (`AGENT_HUB_AUDIT_TIMING_VOLUME=production`), first executions in ms: scattered targets of about 1,000 rows alone 3.9, with `wg` 4.3, as a member 2.7; the organization's target 2.1, its leaf 3.2, its group behind the deep cursor 1.9.
  - Its three explained first executions at most 1.7 ms: a full page read 201 rows and never the window's size, a window that matches nothing 500 rows.
  - The same run: the 20 statements at most 3.6 ms first and 1.4 ms warm, the calls at most 16.5 ms; at 2,000,000 rows the cold phase at most 4.0 ms and the calls at most 9.6 ms (work VM with 8 cores, PostgreSQL 16, page cache of the load warm).
- Again after the merge of develop, on 8df0dc0 at 11,800,000 rows (work VM with 4 cores, PostgreSQL 16 in Docker), with every scan of `hub.audit` in the 20 statements' plans asserted through the expected index: passed.
  - Cold first executions: scattered targets alone 19.0, with `wg` 29.2, as a member 3.0; the organization's target 3.5, its leaf 17.4, its group behind the deep cursor 6.1 ms; the three explained ones at most 1.6 ms.
  - The 20 statements at most 26.4 ms first and 0.9 ms warm without statistics, at most 1.8 ms first and 0.9 ms warm analyzed; the calls at most 7.1 ms, the end of a manager at most 5.9 ms.
  - At 2,000,000 rows on the same VM: cold first executions at most 4.1 ms, the statements at most 2.3 ms, the calls at most 5.1 ms.
- Cold again on 4a286f1 (window of 250) at 11,800,001 rows of three organizations, the newest tenth of another one, synthetic data (work VM with 8 cores, PostgreSQL 16, disk 0.064 ms per random 8 KiB read on average, 0.126 ms at the 99th percentile, fio at queue depth 1).
  - Before every cell PostgreSQL restarted and the OS caches dropped, then the first execution on a new connection, in 18 cells: scattered targets (every row on a page of its own), an old scattered and an old dense target, the organization's dense target, full pages and windows a `wg`, a group action or a leaf matches nothing in, behind the deep cursor, as an admin and as a member.
  - Worst first call 27.2 ms without statistics and 27.2 ms analyzed (a member, a scattered target with a group action that matches nothing); every window read whole read at most 257 pages from disk, so at 0.1 ms per read its reads take about 26 ms.
  - The timing test on 4a286f1 at 11,800,000 rows on the same VM: passed; its cold first executions at most 2.8 ms, its four explained ones at most 1.8 ms with 201 or 250 rows and 207 or 256 pages per page scan, the window's size behind a short page read no page from outside shared buffers.
  - The same run: the 20 statements at most 2.5 ms first and 0.9 ms warm without statistics, 1.7 and 0.8 ms analyzed; every call at most 5.4 ms (page cache of the load warm).
- Cold again after the merge of develop 6be6841 (window of 250) at 11,800,000 rows of 52 organizations, the newest tenth of another one, synthetic data (work VM with 2 cores, PostgreSQL 16, disk 0.021 ms per random 8 KiB read on average, fio at queue depth 1).
  - 18 cells, each three times, before each PostgreSQL restarted and the OS caches dropped, then the first execution on a new connection.
  - The cells: scattered targets (every row on a page of its own), an old scattered and an old dense target, the organization's dense target and a merge request's target; full pages and windows a `wg`, a group action or a leaf matches nothing in, behind a deep cursor, as an admin and as a member.
  - Worst first call: 21.1 ms without statistics and 23.8 ms analyzed; with PostgreSQL's reads capped at 10,000 per second (cgroup `io.max`, 0.0995 ms per random read on average in fio) 23.2 ms without statistics and 22.8 ms analyzed.
  - A request read at most 260 pages from disk: 256 for a window of 250 read whole, 4 more for a member's workgroups, 206 to 208 for a full page.
  - The cap lets short bursts through, so it does not model 0.1 ms for each of those reads; at 0.1 ms each they take 26 ms, beside at most 16 ms for the rest of a first call.

### V50

- Call: `POST /v1/github/webhooks` (GitHub's deliveries, ADR-798 A1), measured as ADR-1191 section 2 defines it, in the hub's process from uvicorn's hand-over to the last body sent; the record and its scripts are [measurements/github-webhooks.md](measurements/github-webhooks.md).
- Volume: 20 active hooks of 400 (the signing one compared last), 2,000,000 deliveries, 10,000,000 audit rows, the core pull tables of the read timing seed (50 repositories, 50,000 pull requests), 5 platform devices, a certified platform key; bodies of 4 KiB to 1 MiB and bursts of 16 x 4 KiB and 4 x 1 MiB.
- Cells over 100 ms, a first run on develop 6be68415 with the read timing seed unchanged (all 1,000 pull requests of a repository on one head, so a check recomputes 1,000) and the app built without the frozen start heap.
  It had 77 of 160 requests of the 4 KiB burst over 100 ms (slowest 180.0 ms), 7 of 40 of the 1 MiB burst (133.1 ms), and two single requests of 117.0 ms (push 4 KiB) and 362.4 ms (check_run 4 KiB).
- Cause: every stored delivery holds the advisory lock `hub.github_delivery` (`webhooks.store.LOCK`) until its commit, and the hand-off to the pull reader runs in that transaction, so deliveries that arrive together wait for each other's hand-off.
  Over a burst of that run `pg_advisory_xact_lock` took 30.5 ms on average and up to 70.4 ms per request, and most of the lock's holding was `handoff.recompute_head`.
- With a head of its own per pull request and the hub started as `agent-hub serve` starts it, two runs of 2,160 requests: 0 over 100 ms, slowest 96.7 ms and 81.3 ms (both in a burst), every request sent one at a time at most 49.3 ms.
- Measured: 2026-12-19 by #1844 on a work VM with 1 CPU and 2 GiB and PostgreSQL 16.
- Repair: #1866, `handoff.recompute_head` reads and locks only the pull requests whose rollup changes, so a check that leaves the rollup as it is holds the delivery lock no longer for a read of every pull request of its head.
  Before (develop 6be68415) and after (#1866), the hub started as `agent-hub serve`, all pull requests of a repository on one head, 2,160 requests each: 78 and 0 over 100 ms, slowest 291.2 and 97.4 ms, the 4 KiB burst at a median of 97.0 and 63.6 ms.
  After, with a head of its own per pull request: 0 of 2,160 over 100 ms, slowest 90.0 ms (2026-12-19, the same work VM).
- The repair is measured on a work VM only, so the call stays a violation until a run of CI measures it within the bound (owner order of 2026-12-19).
- ADR-1937 W1 (#1964) takes the hand-off out of the request: the route stores the delivery whole in one insert under its own short lock (`store.RAW_LOCK`) and answers, and the job `webhooks.relay` writes the feed row and the hand-off after the commit, one delivery per transaction, with a try lock that never waits.
  On a work VM with 1 CPU and 2 GiB, the hub started as `agent-hub serve` with its jobs: 688 requests, slowest 65.1 ms, 0 over 100 ms, 10 statements per stored delivery; bursts of 16 × 4 KiB at most 54.8 ms and 4 × 1 MiB at most 65.1 ms; no statement of the route or the relay over 100 ms ([measurements/github-webhooks.md](measurements/github-webhooks.md), "W1 of ADR-1937").
  Measured on a work VM only, so the entry stays as it is until a run of CI measures the call.

### V51

- Call: `PUT /v1/orgs/{org}/pull-overview` (ADR-1516), a write that takes the global audit lock and appends its audit row, as the hub's writes of the chain do; until #1807 the held entry M43.
- Alone, by #1516: unchanged, 200 requests, p95 4.3 ms, slowest 8.9 ms; changed for the core organization (the row, the audit row and the reader's list of the 8 core entries and 50 setting entries), 200 requests, p95 11.8 ms, slowest 22.1 ms; 0 of 400 over 100 ms; volume and measurement as [V47](#v47).
- Beside the read log's sweep (`tests/platform/hub/pulls/routes/test_read_log_audit_lock_timing.py`, phase 2): changed requests one after another while the sweep makes rounds of 1,000 windows with a repeat and 1,000 waiting first rows, at a chain of 2,000,000 rows and 2,000,000 chained waiting rows.
  - Before, develop 4b769d04: 357 requests, slowest 205.3 ms at the hub and 206.3 ms at the client, 2 over 100 ms; the sweep appended its 1,000 `audit.repeat` rows one by one in one transaction that held the audit lock for all of them.
  - After, #1807 in its final form (the read log takes the audit lock only with a try that answers at once, appends at most 200 rows per hold and stores what it cannot append to wait; ADR-063 section 3 amendment of 2026-12-19): five runs on a work VM with 4 cores, 348 to 415 requests each, slowest 6.9 to 22.1 ms at the hub, 0 over 100 ms.
  - A cell over 100 ms in the final form without stress: Review 2 of #1807 ran the same test at a369cdcf (whose code 492dbf7c keeps) on a work VM with 2 cores and PostgreSQL 16.
  - Its first run: 1 of 386 requests took 100.7 ms at the hub (102.2 ms at the client), and a `COMMIT` of the read log took 94.6 ms in the same phase; its second run: 373 requests, slowest 18.6 ms.
  - The test does not print the route's own statements, so the cause of that request is not known; a commit's flush that holds the audit lock (see the cause below) is the likely one.
  - Earlier heads of #1807, kept for the record: five runs at ac2c4bf9 (a try only, rows kept in memory), slowest 10.2 to 14.2 ms; three runs at 51bae4e5 (after eight misses a wait of at most 20 ms in the lock's queue, withdrawn by its review), slowest 9.3 to 19.1 ms; 0 over 100 ms in all.
  - The read log itself, phase 1 with the lock held 250 ms by another writer: before, its lock statements 250.6 and 254.9 ms and a regular sweep 527.9 ms; in the final form every statement of it at most 9.1 ms (in the runs that printed them), a regular sweep at most 66.5 ms (it stores the 1,000 repeat rows to wait, no lock) and the final flush 1 ms; at 51bae4e5 a statement took up to 30.0 ms.
- Cells over 100 ms under storage stress, all on work VMs (manual runs, commands below):
  - At ac2c4bf9: 524 requests, slowest 1872.8 ms at the hub, 97 over 100 ms; the `COMMIT`s up to 1875.5 ms, the inserts into `hub.audit` up to 639.5 ms, the read log's tries of the lock at most 25.0 ms.
  - Other statements over 100 ms at ac2c4bf9: a read's first-row `COMMIT` up to 521.4 ms (`ReadLog._store_first`, the request path of every authenticated read whose key is new), the read log's `_WAITING` read once 113.0 ms, `DELETE FROM hub.browser_watch WHERE until <= %s` of `task live.leases` once 330.3 ms.
  - In the final form: 452 requests, slowest 8172.1 ms at the hub, 115 over 100 ms (119 at the client); the route's `COMMIT` up to 6794.1 ms, its wait for the audit lock (`pg_advisory_xact_lock` of `agent_hub.pulls.overview.put`) 38 times over 100 ms, up to 1352.9 ms, its insert into `hub.audit` up to 123.8 ms and a `BEGIN` 115.9 ms.
  - Also in the final form: a read's first-row `COMMIT` up to 6233.8 ms; the read log's inserts into `hub.audit` up to 226.4 ms (12 over); the `COMMIT` of a pass of `readwait.chain`, which holds the audit lock until it ends, once 143.5 ms, and one of the test's own last pass 639.0 ms; `task live.leases` `DELETE` up to 216.8 ms; phase 1's sweeps at most 20.6 ms.
  - The runs: a work VM with 4 cores and PostgreSQL 16; `stress-ng --cpu 4 --hdd 2 --hdd-bytes 512M --timeout 60s`, and a loop of `CHECKPOINT`, `VACUUM hub.audit` and `VACUUM hub.audit_read_wait` in every test database `t_hub_%` every 0.2 s.
  - Both started 22 s after `pytest -q -s tests/platform/hub/pulls/routes/test_read_log_audit_lock_timing.py`, so they overlap its two phases.
- Cause of those: the flush of the WAL at each commit on a saturated disk, for every writer alike; a commit that holds the audit lock holds it for that flush, so the next writer waits for it too, whichever writer holds it - a pass of the read log as well.
- Their repair is a decision of its own, not made by #1807: the disk, the WAL and checkpoint settings, or commits that do not wait for the flush (for the read log's passes alone this would lose no row - a pass lost in a crash leaves its rows waiting - but it changes the durability of what readers see in between).
- Measured: 2026-12-19 by #1807 at the hub (`agent_hub.http.timing`, ADR-1191 section 2) on a work VM with 4 cores and PostgreSQL 16; the call stays a violation until a run of CI measures it within the bound (owner order of 2026-12-19).
- Repair: #1807 for the wait behind the read log's sweep; none yet for the flush of a saturated disk.
- #1807 named this entry V50, which #1844 took on develop first; the ID is V51.
- Production, figures the owner gave (on an older main, before #1807 reached it): a change of the core organization's list from 8 to 9 entries took 3383.5 ms at the hub with 41 statements, 3372.9 ms of them in statements, of which one `SELECT pg_advisory_xact_lock(%s)` (shape `a7d32fa8d7cc`) waited 3335.4 ms; pool wait 0.1 ms, thread wait 2.1 ms, no outbound call.
  - That shape is the statement of the save's audit lock (`overview.put`) and of the lock of the reader's list (`sync.sync_in`, `sync._locked_setting`) alike, so the figure names a wait for either lock, not which one or its holder.
- Reproduced by #1889 (`tests/platform/hub/pulls/routes/test_pull_overview_lock_timing.py`), another transaction holding the lock 500 ms at a time, 20 saves per cell, on develop fcdce54e with the test alone (work VM with 1 core and 2 GiB, PostgreSQL 16):
  - Audit lock held, changing: slowest 528.6 ms, 16 of 20 over 100 ms; the statement `SELECT pg_advisory_xact_lock(%s)` slowest 509.2 ms.
  - Audit lock held, unchanged (first of its write-log key): slowest 519.2 ms, 11 of 20 over.
  - Lock of the list held, changing: slowest 529.2 ms, 8 of 20 over, the same statement.
- Repair by #1889: the save takes neither lock and waits for no other transaction's.
  - The reader's list is written by the job `pulls.sync_overview` (every second, the lock of the list only with a try), a removal is out of effect at the save's commit (`github_access.IN_EFFECT`), and `list_pending` in the answer says whether the list lags.
  - The save's audit row `org.pull_overview` and the write log's first row of a key of this route (`request.write`, `request.refused`) are appended at once while the audit lock is free, else committed to `hub.audit_read_wait` before the answer leaves.
  - The rows of one organization keep the order of their saves.
  - This is for this route only, proposed for the owner's confirmation in #1889; every other route is unchanged.
  - After, at #1889's head 4d727d0b on the same work VM, all within 100 ms with every statement of the route and of the background work: audit lock held, changing 2.6 ms, unchanged in an open window 3.2 ms, unchanged first of its window 2.8 ms, refused first of its window 4.1 ms; lock of the list held 4.2 ms; beside the job and the read log's passes 22.0 ms, 0 of 120 requests over.
- At volume, by #1889 (`tests/platform/hub/pulls/routes/test_pull_overview_timing.py`, the scene's organization as the core organization, 50 repositories with 1,000 pull requests each, 100,000 rows waiting in `hub.audit_read_wait` and 1,000 waiting overview rows of other organizations, 200 calls each, the same work VM):
  - Slowest request: `GET` of the setting with `list_pending` 5.9 ms, an unchanged save 2.4 ms, a changing save of the core organization 3.2 ms, `open-counts` 3.5 ms.
  - Slowest run of each statement #1889 adds or changes: `github_access.AUTHORIZED` 0.3 ms, `store.listed` 0.4 ms, `handoff.listed_repos` (the webhook delivery's hand-off) 0.2 ms, `sync.pending` 0.1 ms.
  - The webhook delivery route `POST /v1/github/webhooks` ([V50](#v50)) was not measured whole for this change; only its changed statement was.
- The call stays a violation until a run of CI measures it within the bound (owner order of 2026-12-19); the flush of a saturated disk (above) is not repaired by #1889.

### V52

- Call: `PUT /v1/github-identities/{id}/installation` (ADR-1759 section 1), a write that takes the global audit lock and appends its audit row (`github.installation`); until #1807 held in [M59](#m59), which keeps its figures alone.
- Cells over 100 ms, production of 2026-12-19 (the hub's figures the owner gave in the instructions of task 01a28eb0, not measured by a pull request), the hub at agent-core 814752e7:
  - 14:42 UTC: 3250.5 ms, of it 964.4 ms in the statement `42389f250fe9` (`pg_catalog.current_setting` and `pg_catalog.pg_advisory_xact_lock`, the audit lock of `append_audits`), a thread wait of 1941.8 ms, a pool wait of 194.4 ms, no outbound call.
  - After 14:50:59 UTC: HTTP 200 in 403.1 ms, of it 358.7 ms in the same statement.
- Which transaction held the audit lock then is not known; the figures name the wait, not its holder.
- Beside the read log's sweep (`tests/platform/hub/github/test_installation_read_log_timing.py`, synthetic data: a chain of 2,000,000 rows, 2,000,000 chained waiting rows, rounds of 1,000 windows with a repeat and 1,000 waiting first rows), every call changing the choice:
  - Before, develop 4b769d04: 370 requests, slowest 226.0 ms at the hub, 2 over 100 ms; the statement `42389f250fe9` of the route 221.4 ms and 192.9 ms.
  - After, #1807 in its final form: three runs, 348 to 413 requests each, slowest 6.7, 7.5 and 25.9 ms at the hub, 0 over 100 ms; the route's lock statement at most 3.0 ms (in the runs that printed it).
  - Earlier heads of #1807, kept for the record: three runs at ac2c4bf9 and one at 51bae4e5, slowest 13.0, 15.7, 21.4 and 13.4 ms, 0 over 100 ms; the route's lock statement at most 7.1 ms.
- Not repaired by #1807: the thread wait (1941.8 ms) and the pool wait (194.4 ms) of the production call, and a wait for any other holder of the audit lock; a transaction that holds it until its commit makes the route wait for that long.
- Measured: 2026-12-19 by #1807 at the hub (`agent_hub.http.timing`, ADR-1191 section 2) on a work VM with 4 cores and PostgreSQL 16; the call stays a violation until a run of CI measures it within the bound (owner order of 2026-12-19).
- Repair: #1807 for the wait behind the read log's sweep; none yet for the rest.
- #1807 named this entry V51, which moved to V52 when #1844 took V50 on develop first.

### V53

- Call: `POST /v1/orgs/{org}/merge-managers/{manager}/end` and `POST /v1/orgs/{org}/merge-managers` (until #1762 held in [M52](#m52)).
- Cells over 100 ms: in a run of `test_merge_managers_timing.py` at 2,000,000 audit rows on a work VM (#1755), the hub's statement log named one `COMMIT` of the end at 115.5 ms, right after the seed's 3 GB of WAL.
- Five more runs of the test on the same VM did not repeat it: every `COMMIT` of both routes at most 0.5 ms, every call at most 11.9 ms.
- On a disk that delays each write by 10 ms (dm-delay, `fdatasync` 20 ms), with 4 writers at once in one organization: the end up to 141.2 ms (32 of 100 over 100 ms), an appointment up to 182.4 ms (94 of 100).
- Where the time goes there: each first end or appointment waits for the global audit lock (`AUDIT_LOCK`, `append_audit`) up to 100.2 ms, which the writer before holds until its commit has flushed, and an appointment also for the organization's lock up to 103.0 ms.
- Its own `COMMIT` is one flush of the WAL: 20 ms alone, up to 60.5 ms with 4 writers; a plain one-row write and commit beside them took up to 41.0 ms.
- With a bulk writer of WAL beside it, one writer at a time: the end up to 43.6 ms, an appointment up to 46.5 ms, the plain write up to 65.2 ms; none over 100 ms.
- On the work VM's own disk (`fdatasync` near 0 ms): a `VACUUM (FREEZE)` writing 3 GB of WAL beside them gave a `COMMIT` of at most 11.7 ms at 12,000,001 audit rows; the waits sampled were `WALSync` and `WALWrite`.
- Repair: #1762, the end of an ended manager reads its row without a lock and commits without a transaction ID, so it waits for no flush (on the delayed disk 0.4 ms instead of 21.3 ms, with 4 writers 1.1 instead of 43.3 ms).
- A repeated appointment answers before the organization's lock, so it waits for no other appointment's commit.
- Not repaired: a first end or appointment keeps its durable commit and the global audit lock until that commit, as every audited write of the hub does (ADR-063, the gapless chain); its time is the disk's flush and the queue of audited writers before it.
- That part is hub-wide, the cause of [V22](#v22) as well, and is no defect of these routes; the call stays a violation until a run of CI measures it within the bound.
- Measured: 2026-12-19 by #1762 on a work VM with 8 cores and PostgreSQL 16; the test prints the hub's slowest run of each statement of both routes and asserts none over 100 ms.
- #1762 named this entry V51, which #1807 took on develop first; the ID is V53.

### V54

- Call: six device reads under the mixed device load of #1863: `GET /v1/device/platform-key`, `GET /v1/device/subscriptions`, `GET /v1/device/tasks/{task}`, `GET /v1/device/workgroups/{wg}/audit`, `GET /v1/device/workgroups/{wg}/operations` and `GET /v1/device/workgroups/{wg}/tasks` (until then not measured), measured with [V55](#v55) and [V56](#v56).
- Measured: 2026-12-19 by #1863 at the hub (its own `hub.request` lines) on a work VM with 4 cores, 8 GiB and PostgreSQL 16.
- Load: the served hub (`scripts/hub_test_server.py`) on the volume data set of KOR-35 (`scripts/hub_test_volume.py`); eight threads of signed device reads of the volume device of eleven paths (below) for 600 s, with live session events at 50 per second.
- The load asked eleven paths: nine routes, the six of this entry, [V1](#v1), [V55](#v55) and [V56](#v56), and two paths that match no device route.
- Those two are `GET /v1/device/pr-links` without its parameters and a `GET` of `/v1/device/github-budgets` (a `POST` route); the web build's catch-all `GET /{rest:path}` answered them with 404 ([M40](#m40)).
- So `GET /v1/device/pr-links/{wg}/{epoch}/{tag}` and `POST /v1/device/github-budgets` were not measured; the latter is since #1914 the violation [V65](#v65) with its job `github_budgets.fold`.
- Counted from the 250th `GET /v1/device/state` on, since the first calls meet the cold database of the restored data set.
- Runs: base a5bcdce (run 12, an in-process memory probe that walks every object every 30 s) and #1863's code (run 13 with the probe, run 14 without it, the slowest single requests named per run).
- Cells over 100 ms, `GET /v1/device/tasks/{task}`: median 66 / 66 / 76 ms, p99 139 / 142 / 163 ms, slowest 218.2 / 183.8 / 205.0 ms, over 100 ms 11.9 % / 13.1 % / 23.9 % of 4,090 / 3,621 / 3,585 requests; its statements up to 138.0 ms.
- `GET /v1/device/platform-key`: slowest 124.5 / 131.2 / 130.3 ms, over 100 ms 0.2 % / 0.2 % / 0.6 %.
- `GET /v1/device/workgroups/{wg}/audit`: slowest 122.0 / 124.3 / 153.0 ms; `.../operations` 112.8 / 121.4 / 154.4 ms; `.../tasks` 118.8 / 134.9 / 148.7 ms; each 0.1 % to 0.4 % over 100 ms.
- `GET /v1/device/subscriptions`, every request answered 404 (the volume device holds no subscription): slowest 78.7 / 94.6 / 93.1 ms; over 100 ms once, 105.4 ms, in a further run of #1863's code with the probe (run 11).
- Cause: not measured per request; the reads share the eight device threads with `GET /v1/device/state` ([V1](#v1)), whose calls take 0.75 to 1.65 s each, and `GET /v1/device/tasks/{task}` has statements over 100 ms of its own.
- No call outside `/v1/device/` went over 100 ms in these runs (slowest 84.2 and 91.5 ms in runs 13 and 14).
- #1863 changes none of these calls; its release of freed memory (`health.memory_release`) left their figures within the spread of the base runs (base run 4 of the same load: 29.1 % of `GET /v1/device/tasks/{task}` over 100 ms).
- Repair: none yet.

### V55

- Call: `GET /v1/device/workgroups/{wg}/metrics` of a work VM's `cpu_ratio` over 6 hours, step 60 s, from the raw samples: 20 warm requests, median 7.9 ms, slowest 9.6 ms (before #1415: median 10.3 ms, slowest 12.4 ms).
- Until #1863 this entry was M21 (held); a request of the call over 100 ms measured on a work VM makes it a violation (owner order of 2026-12-19).
- Cells over 100 ms: under the mixed device load of [V54](#v54), every request answered 400 (the load named none of the query's parameters), so these are the route's refusals, not reads of metrics: slowest 132.7 / 116.1 / 150.5 ms (runs 12 / 13 / 14), 7 of 4,071 / 2 of 4,469 / 5 of 3,756 over 100 ms, median 17 / 17 / 22 ms.
- Measured: 2026-12-19 by #1863, the load and runs of [V54](#v54).
- Volume and source: as M32 (since #1734 [V34](#v34)), measured by #1415 on a work VM with 2 cores and PostgreSQL 16, the hub's own time from `Server-Timing`.
- Repair: none yet.

### V56

- Call: `GET /v1/device/pull` of a workgroup scope of 11,800,000 events (the size of the production scope of 2026-12-16 named in ADR-538 section 6a), warm, 40 requests per form, through the route with the device's signed request in the hub's test process.
- Until #1863 this entry was M33 (held); a request of the call over 100 ms measured on a work VM makes it a violation (owner order of 2026-12-19).
- Cells over 100 ms: under the mixed device load of [V54](#v54) (the device's own scope, a smaller one than below) the slowest single requests were 129.4 / 128.6 / 153.9 ms (runs 12 / 13 / 14), over 100 ms 0.4 % / 0.5 % / 1.1 %, median 29 / 29 / 36 ms.
- Measured: 2026-12-19 by #1863, the load and runs of [V54](#v54).
- Forms of #1392, with the state kinds one event in 200 / one in 20,000: the begin's first page (`kinds` of the begin, `heads=true`) median 17.3 / 13.8 ms, slowest 76.4 / 56.9 ms; a middle page 17.6 / 12.9 ms, slowest 72.5 / 52.4 ms; the last page 8.1 / 10.3 ms, slowest 11.3 / 12.9 ms.
- Also of #1392: one task's events (`task`) 10.3 / 13.5 ms, slowest 55.5 / 52.9 ms; one result by `ref` 7.4 / 10.9 ms, slowest 9.9 / 15.0 ms; one prompt by its position 8.2 / 10.1 ms, slowest 10.4 / 13.4 ms; `heads` of two scopes 9.4 / 11.2 ms, slowest 14.0 / 15.8 ms; 0 of 360 over 100 ms in each distribution.
- The pull without kinds before #1392 (base 1ae552d) and with it: the middle of the scope median 9.9 and 13.3 ms, slowest 54.6 and 65.2 ms; near the head 8.7 and 10.6 ms, slowest 27.1 and 29.6 ms.
- Alternating runs at 1,000,000 events, 100 requests each, before / with / before / with: the middle 11.7 / 12.7 / 9.2 / 9.3 ms and near the head 10.8 / 10.6 / 8.6 / 8.3 ms, so the difference above is the drift of the machine, not the change.
- Measured: 2026-12-16 by #1392 on a work VM with 16 cores and PostgreSQL 16; the events are copies of one stored event with their own position, kind, task and `ref`; the plan of the begin's statement reads the primary key or `event_kind_ref`, 0.3 ms.
- Repair: none yet.

### V57

- Call: `GET /v1/monitoring/overview` of an org whose sessions carry many work VMs.
- Until #1891 this entry was M17 (held); a request of the call over 100 ms measured on a work VM makes it a violation (owner order of 2026-12-19).
- Volume (`tests/platform/hub/monitoring/test_overview_workvm_timing.py`): 1,000 resting sessions of the org and 20,000 sessions of it that ended an hour before.
- Its work VMs: 1,000 running and 1,000 stopped ones of the resting sessions and 200 running ones that keep 200 ended sessions visible, each sampled every 15 s over the 15-minute grace, and 5,000 of the ended sessions that ended an hour before with 60 samples each.
- Measured: 2026-12-21 by #1891 at the hub (`HubTime`, from the request handed to the application to the last byte) and the hub's own statement timings, on a work VM with 4 cores and PostgreSQL 16; 1 cold and 20 warm requests per run, develop and the head alternating twice; develop is the head with its three repaired statements put back in a scratch copy (the test is the same file).
- Cells over 100 ms, develop, two runs: cold 155.4 and 150.1 ms, warm largest 219.6 and 204.7 ms, so the largest single request 219.6 ms; 21 of 21 over 100 ms in each run.
- Develop's statements, two runs: the read of the work VMs over every raw sample of the grace (`DISTINCT ON`) 106.4 and 102.5 ms, itself over the bound; the count of the work VM alarms 49.5 and 40.4 ms; the visible sessions with the raw-sample subquery 33.7 and 33.0 ms; the newest samples (`latest_samples`) 16.0 and 15.9 ms; every other statement at most 1.5 ms.
- Repair: #1891 reads the work VMs, the count of their alarms and the work VMs that keep an ended session visible from `hub.metric_latest` (index `metric_latest_recent`; the alarms by the raw sample's primary key).
- Repair figures, two runs on the same work VM: cold 73.2 and 72.3 ms, warm largest 66.6 and 69.1 ms, so the largest single request, the cold one included, 73.2 ms; 0 of 42 over 100 ms.
- Repair statements, two runs: the newest samples 16.7 and 15.7 ms, the visible sessions 14.9 and 15.0 ms, the count of the alarms 11.7 and 10.9 ms, the read of the work VMs 5.7 and 5.4 ms, every other statement at most 1.3 ms.
- CI measured it in release suites run 51039713383 (staging 5067207e, job `platform timing 17/27`, 2026-12-22), after #1891: cold 161.4 ms, 20 warm requests 131.7 to 156.6 ms, so 21 of 21 over 100 ms; no statement of the route over 100 ms (the run's statement budget named none), so the sum of its statements and its Python went over.
- Cause, shown by #2025 on the test's scene in a work VM with 1 core and PostgreSQL 16 (the test's own seed `_estate`, quieted, the objects frozen as `tests/platform/conftest.py` freezes them for a timing test):
  the visible sessions' statement was compiled by JIT (10 of its 14 ms, its estimate of the probe of `session_transition` per session passes `jit_above_cost`);
  the count of the alarmed work VMs filtered every one of the 21,000 sessions of the workgroups as a semi-join (13 to 19 ms);
  the newest samples took 14 ms and the Python about 15 ms.
- Repair: #2025 reads the overview without JIT (`SET LOCAL jit = off` in one transaction), counts the alarmed work VMs from the newest samples it reads anyway when the session cap cut no visible session (`read.memory_alarmed`) and, when it cut, probes each alarmed work VM's session by its key (`LATERAL ... OFFSET 0`, 4 ms), and turns a stored sample into JSON by position.
- Repair figures, the same scene and driver, two runs of 1 cold and 20 warm requests each: develop 2e41dc3c cold 91.7 and 104.5 ms, warm 72.9 to 86.6 ms, 1 of 42 over 100 ms; #2025 at d66b35dc cold 55.8 and 60.5 ms, warm 41.7 to 49.6 ms, 0 of 42 over; the visible sessions 3.6 to 6.4 ms, the alarm count not run (every session listed).
- Measured on develop 27e23d73 on a work VM with 1 core, 100 requests, 20,001 visible sessions: slowest 125.4 ms, median 102.0 ms, 62 of 100 over 100 ms, 19 statements per request.
- Its slowest statement was the visible sessions (`count(*) OVER ()`), 82.5 ms slowest, 70.2 ms median; at 1,201 visible sessions the slowest request took 91.5 ms.
- Cause, found by #2093: the statement read every visible session, probed its newest transition per row for the order (`COALESCE((SELECT received_at ... ORDER BY seq DESC LIMIT 1), created_at)`) and kept every row for its two window counts before the cap of 2,000 cut the list.
- Repair: #2093 keeps the order key on the session (`hub.session.active_at`, migration `20261222182519_session_active_order`), set with each transition in the writer's transaction.
- The number of open sessions per workgroup and VM is the folded total (`hub.session_open_count`) plus the delta rows statement triggers insert (`hub.session_open_delta`); the job `monitoring.session_counts` folds them every 10 s.
- No writer updates a shared counter row: Review 1 of #2093 found that an in-place counter made unrelated writers wait (up to 302.7 ms) and two of them deadlock, and the delta rows replace it.
- The list reads at most 2,000 open sessions per readable workgroup through the partial index `session_wg_active` and adds the ended sessions the grace or a running work VM keeps (index `session_wg_ended`); the counts sum the totals and the unfolded deltas.
- `sessions_total` and `summary.unassigned` keep their meaning (ADR-086); the test compares the list and both counts with the statement of develop read by the test's owner connection.
- Volume of #2093: the test runs two scenes, `listed` (1,000 resting sessions, 1,201 visible) and `capped` (19,800 resting sessions, 20,001 visible); every copied session has four transitions, the newest at its own time within an hour.
- Measured by #2093 on 2026-12-22 on a work VM with 1 core and PostgreSQL 16, at the hub (`HubTime`) and by the hub's statement timings, 1 cold and 99 warm requests per scene.
- Develop 91432064, `listed`: slowest 80.0 ms, median 44.8 ms, 0 of 100 over; the visible sessions 9.7 ms slowest, 3.5 ms median; 18.1 statements per request.
- Develop 91432064, `capped`: slowest 100.6 ms (the cold request), warm median 46.0 ms, 1 of 100 over; the visible sessions 25.3 ms slowest, 18.0 ms median; 19.1 statements per request.
- #2093 with the delta rows, `listed`: slowest 73.8 ms (one warm request), median 42.2 ms, 0 of 100 over; the visible sessions 8.8 ms slowest, 4.1 ms median; 18.1 statements per request.
- #2093 with the delta rows, `capped`: slowest 50.3 ms (the cold request), warm slowest 41.5 ms, median 32.6 ms, 0 of 100 over; the visible sessions 6.5 ms slowest, 5.1 ms median; 19.1 statements per request.
- The visible sessions' statement with unfolded delta rows of the workgroup at 20,001 visible sessions, 30 runs each: none 4.8 ms median, 11.2 ms slowest; 1,000 rows 4.8 ms median, 6.7 ms slowest; 10,000 rows 6.4 ms median, 8.0 ms slowest.
- The fold (`hub.session_open_fold()`) of 1,000 delta rows took 0.8 ms and of 10,000 rows 3.8 ms.
- The rest of a `listed` request is mostly the Python of its answer of 1,201 sessions and 2,200 work VMs (2.4 MB), which #2093 does not change.
- The call stays a violation until a run of CI measures it within the bound.
- Measured for #2059 on 2026-12-22 on develop 27e23d73 (with #2025's repair), work VM with 1 core (aarch64), 2 GiB and PostgreSQL 16.16, a plain script through the hub's own recording (`agent_hub.http.timing`), each scene quieted and its objects frozen as a timing test does, 100 requests each (the first one cold).
- #2025's own scene (the `_estate` of `test_overview_workvm_timing.py`: 21,001 sessions, 1,201 of them visible, 2,200 work VMs listed): slowest 91.5 ms, median 56.0 ms, 0 of 100 over 100 ms.
  Its slowest statement the samples of the listed work VMs (`SELECT e.id, s.ts, coalesce(s.cpu_ratio, ...`, three per request) 28.2 ms; the visible sessions at most 9.3 ms; the slowest request 48.2 ms of statements and 43.3 ms of Python.
- The volume of #2059's entry under V43 (302 devices, 100,001 tasks, 520,001 sessions: 20,001 resting and 500,000 that ended an hour before, so 20,001 visible, no work VMs): slowest 125.4 ms (the cold one), median 102.0 ms, 62 of 100 over 100 ms.
  19 statements per request (24 in the cold one), their sum median 89.1 ms (at most 109.5 ms), Python and the rest median 13.3 ms (at most 16.8 ms).
  The slowest statement is the visible sessions (`SELECT s.id, s.task_id, ... count(*) OVER ()`), 82.5 ms slowest, 70.2 ms median; the next the device rows (`SELECT d.id, d.kind, d.state, ...`) at most 10.7 ms.
- So V57 still holds at 20,001 visible sessions after #2025: the visible sessions' statement counts every visible session and probes its newest transition for the order before it keeps the 2,000 of `SESSIONS_MAX`, so it grows with the visible sessions (at most 9.3 ms at 1,201, 82.5 ms at 20,001).
- #1865 (DISK-SERIES): every sample of the test's scene carries the disk reads, and the overview leaves them out of its answer (`read.latest_samples` reads `read.FLEET_COLUMNS`); the series and the live frames serve them.
  An earlier head that answered them reached 102.7 ms once (a cold request).
  With them left out, the scene of #2025 and its driver in a 1-core work VM with PostgreSQL 16, 2026-12-22, develop bbd0895 (samples without disk) and #1865 in turn twice: develop cold 69.7 and 73.4 ms, warm at most 66.5 and 69.8 ms; #1865 cold 80.4 and 93.7 ms (the wider rows of the scene), warm at most 64.7 and 68.8 ms; 0 of 84 over 100 ms.
- Earlier figures of #1891 without ended sessions (head 4c818de, two runs): develop at most 163.7 ms, 21 of 21 over; the repair of two statements at most 88.9 ms; the work VM read alone, before the split, reached 105.1 ms.
- The record of M17: 20 warm requests, median 29.1 ms, slowest 32.3 ms with the rollups done (before #1415: median 25.2 ms, slowest 31.1 ms); median 24.9 ms, slowest 32.0 ms while the pass has never run; volume and source as M32 (since #1734 [V34](#v34)), measured by #1415.

### V58

- Call: `GET /v1/monitoring/series` (a work VM's `cpu_ratio`, the read log's first row of a new read key).
- Until #1900 this entry was M16 (held); a statement of the call over 100 ms measured on a work VM makes it a violation (owner order of 2026-12-19), and it stays one until a run of CI measures the call within the bound, whatever later runs on work VMs show.
- Cells over 100 ms: one statement, `COMMIT` 109.3 ms, owner `GET /v1/monitoring/series`, at `agent_hub/http/readlog.py:289` of f46ee71 (the `with transaction(self._pool)` of `ReadLog._store_first`, line 293 on develop a7559fa3: the transaction that stores the first row of a read key, committed durably before the answer leaves).
- Measured: 2026-12-21 on head f46ee71 of #1891, the teardown error of `tests/platform/hub/monitoring/test_workvm.py::test_work_vm_series_and_rights` (a work VM of the platform, PostgreSQL 16 in Docker); recorded by #1900.
- That run took no server log and no I/O figures (not a timing test), so the time inside the `COMMIT` is not split there; the request's own duration was not recorded.
- The `COMMIT` follows the request's replay nonce, stored with an asynchronous commit (`agent_hub.http.nonces`) a few milliseconds before; [V38](#v38) shows on a slow flush that such a durable `COMMIT` can wait for two flushes of the write-ahead log.
- Not evidence for this call: a `COMMIT` of 104.6 ms in the test fixture's sign-in (`tests/platform/hub/conftest.py:620`, `KeyRing.session`, called by `HubHarness.browser`, owner `(unattributed)`) on head 4c818de of #1891, in `test_overview.py::test_the_admin_sees_devices_vms_and_sessions`; no hub route ran it.
- Isolated measurement by #1900 (2026-12-21): a work VM with 1 core and 2 GiB, PostgreSQL 16 in Docker on the VM's own disk, `fdatasync` 34 µs by `pg_test_fsync`.
- Its server ran the settings of `scripts/ci_postgres_observe.sql` with `log_min_duration_statement` lowered from its 50 ms to 5 ms, so it logged every statement from 5 ms; no durability setting changed.
- It drove the hub's own code through its pool and timing: the replay nonce's asynchronous commit (`insert_nonce`), then `ReadLog.admit` of a new key.
- 300 requests per cell, one in each of the two cold cells after a restart, 296 with 8 threads.
- Cells, the largest single request / the largest `COMMIT` by the hub's timing / the largest pool wait in ms: cold after a restart of the server 10.5 / 0.4 / 0.03; one after another 4.7 / 0.4 / 0.1.
- 8 threads at once 24.3 / 8.0 / 8.7 (253 of the 296 first rows waited in `hub.audit_read_wait`); beside the copy and drop of databases as the test harness does them 15.8 / 6.7 / 0.9.
- Beside a CPU-bound thread in the same process 37.1 / 7.1 / 7.7; beside bulk WAL and 20 checkpoints 10.7 / 5.6 / 0.9.
- 0 of 1,498 requests and no statement of the hub over 100 ms.
- The harness's own `CREATE DATABASE ... TEMPLATE` and `DROP DATABASE ... WITH (FORCE)` took up to 367.9 ms in the cell beside them.
- PostgreSQL logged no `COMMIT` of these cells over 6.6 ms; the waits sampled inside the `COMMIT`s were `IO:WALSync`, `IO:WALWrite`, the `WALWrite` and `WALInsert` locks, `Client:ClientRead` and samples on the CPU without a wait event, most of them `IO:WALSync`.
- Baseline without the hub, a one-row durable commit: alone at most 1.2 ms, 5 ms after an asynchronous commit of another connection at most 1.3 ms (300 each).
- The fixture's three inserts and their `COMMIT` (`KeyRing.session`): alone 7.3 / 0.5 ms, after a nonce 4.3 / 1.1 ms, beside the copies of databases 11.7 / 6.3 ms (the largest transaction / its `COMMIT`).
- The tests themselves on that server: `test_work_vm_series_and_rights` and `test_the_admin_sees_devices_vms_and_sessions` 10 times, and `test_workvm.py`, `test_overview.py` and `test_series.py` three times (156 tests), all passed.
- In those runs the server logged no `COMMIT` of 5 ms or more, while the harness's `CREATE DATABASE ... TEMPLATE` and `DROP DATABASE ... WITH (FORCE)` took up to 148.9 ms and forced 309 checkpoints in 60 s.
- So on a disk with fast flushes the call's work besides its durable `COMMIT` stays far below the bound, and the time of that `COMMIT` is the flush of the write-ahead log; the flush times of the work VM of f46ee71 were not recorded, so the cause of the 109.3 ms is not proven, and this measurement repairs nothing: the call stays a violation.
- Production: no figure; the log store the platform reads holds no `hub.statement` line of the hub, and no timing test of CI calls the route.
- Repair: none.
- The disk series of #1865 (DISK-SERIES: `guest_root_used_bytes` and the other peaks from the rollups' `_max`, the low watermarks from `_min`, `disk_coverage` from `disk_probed` and `disk_missing`), at the hub (`HubTime`) for one work VM with 7 hours of raw samples and 91 days of 5-minute rollups carrying its disk, 21 requests per metric and range, 1-core work VM, PostgreSQL 16, 2026-12-22:
  `6h` (raw) at most 5.7 ms, `7d` 8.4 ms, `30d` 9.0 ms, `90d` 18.2 ms; `cpu_ratio` beside them at most 15.3 ms; the series statement at most 12.9 ms; 0 over 100 ms. A local scene, not a test of the repository.
- The record of M16: 20 warm requests over 6 hours at step 60 s from the raw samples, median 9.3 ms, slowest 13.1 ms (before #1415: median 9.3 ms, slowest 11.2 ms); volume and source as M32 (since #1734 [V34](#v34)), measured by #1415.

### V59

- Call: `PUT /v1/github-identities/{id}/head-read-installation` (ADR-1778 section 9, behind the switch `head_read_installation`), new with #1890, a write that appends its audit row (`github.head_read_installation`) the same way as [V52](#v52).
- Without another holder of the audit lock (`tests/platform/hub/github/test_head_read_installation_timing.py`, 50,000 company records of other organizations with a chosen and an authorized installation and 50,000 overview settings, synthetic data):
  200 calls after 20 warm ones, slowest / p99 / median in ms: a changed authorization 3.9 / 3.7 / 2.0, the same one again 3.6 / 3.1 / 2.0; every statement at most 0.6 ms.
  The job `centralbuilds.loop` reads at use, outside every request, the current authorization (`HEAD_READ_BOUND`) and the overview setting (by its primary key), 200 runs: at most 0.42 and 0.15 ms.
- Cells over 100 ms, `tests/platform/hub/github/test_head_read_installation_lock_timing.py` at #1890 on develop fcdce54e: another transaction holds the global audit lock 500 ms at a time, 20 ms apart, and every request is sent while it is held; 20 requests per kind.
  - A changed authorization: 20 of 20 over, slowest 503.8 ms; a withdrawal: 20 of 20 over, slowest 498.6 ms; both in the statement `42389f250fe9` (`append_audit`'s wait for the audit lock), as [V52](#v52).
  - The same authorization again: 1 of 20 over, slowest 496.3 ms; the record's own installation, refused `400`: 1 of 20 over, slowest 403.7 ms; both the write log's first row of its key (`request.write`, `request.refused`), which waits for the lock the same way.
  - The job's statements beside them (`centralbuilds.jobs.head_allowed`, `binding.HEAD_READ_BOUND`) take no lock: none over 100 ms.
- Measured: 2026-12-21 by #1890 at the hub (`agent_hub.http.timing`, ADR-1191 section 2) on a work VM with 1 core and PostgreSQL 16.
- Repair: #1890 after #1889's merge: the route's row and its write log rows take the route-specific way of `agent_hub.audit.readwait` (`ORDERED`, `ROUTES`, migration `20261221113000_audit_wait_head_read` widening the check of `hub.audit_read_wait` by exactly this route), measured on #1890 after its merge of develop f9d61795 (with #1889) on a work VM with 1 core and PostgreSQL 16, 2026-12-21:
  - Under the held lock, three runs of 80 requests: 0 over 100 ms; slowest per kind changed 14.6, same 5.8, rejected 6.3, withdrawn 10.8 ms; the slowest statement of the job beside them 2.7 ms; every route row waited for its place (40 per run) and reached the chain in the order of the writes, the chain verified.
  - Each run sent its requests into one or two holds of 500 ms, because the requests no longer wait for them.
  - Without another holder, at the volume above: changed 8.8 / 7.6 / 3.3, the same one again 3.4 / 3.3 / 2.4; the job's statements at most 0.52 ms.
  The call stays a violation until a run of CI measures it within the bound (owner order of 2026-12-19).

### V64

- Call: `GET /v1/monitoring/runner-hours` (`range=90d`), the used device capacity per hour of 91 days.
- #2025 recorded this entry as a second V60, which #1851 had already given `GET /v1/tasks/{task}`; #2052 renumbered it to V64.
- Until #2025 this entry was M18 (held); a request of the call over 100 ms measured on CI makes it a violation (owner order of 2026-12-19).
- Volume and measurement: `tests/platform/hub/monitoring/test_test_vm_timing.py`, 20 people with their hours of 91 days in the four kinds of `hub.runner_usage_hour`, its kinds and days, 300 work VMs sampled over the grace, 200,000 rows of `hub.test_vm` and of `hub.ci_vm` each;
  measured on CI in release suites run 51039713383 (below) and by #2025 on that scene in a work VM with 1 core and PostgreSQL 16, 2026-12-22.
- Cells over 100 ms: release suites run 51039713383 (staging 5067207e, job `platform timing 20/27`, 2026-12-22), the slowest of 20 requests 106.5 ms (the median is not in the log); the same job logged a `COMMIT` of 113.2 ms and a `RESET ALL` of 106.1 ms elsewhere.
- Cause, shown by #2025 in a work VM with 1 core and PostgreSQL 16 on the test's scene (its own seed, quieted, frozen): the statement of the lines (`runner_hours.LINES`) took 31.5 to 32.4 ms of a request of 40.7 to 41.6 ms (medians);
  it read the shown people's lines from `runner_usage_hour`, one row per hour and kind (about 26,000 rows at 90 days), and computed the hour index in `numeric` for every row read.
- Repair: #2025 keeps the sums per workgroup, UTC hour and person in `runner_usage_person_hour` (migration `20261222135242_runner_usage_person_hour`, filled by the rollup pass and its back-fill, `rollup.PERSON_HOURS_FILL` and `PERSON_HOURS_RANGE`) and reads the people's lines from it.
- At 5fea9f6c, with only that, the lines' statement still took 22.6 to 24.8 ms (request median 31.5 to 33.9 ms, slowest 34.3 to 44.7 ms): reading the rows took 2.1 ms (kinds 1.2, people 0.9), the sorted aggregation of the lines' arrays, some 19,000 values at 90 days, the rest; a single sorted `array_agg` over the kinds alone took 4.1 ms.
- So #2025 reads the lines as one row per hour with a value per line (`runner_hours.lines_statement`, summed in `numeric` and cast at the output) and one row of the lines' totals summed from the hourly `numeric` values, and fills the hourly lines in Python from those rows (`_lines`); the hour starts are formatted once per day (`_starts`).
- Every range answers exactly as develop, compared answer by answer as JSON on the scene and in five more cases (4, 2 and no people, the back-fill's bound inside the window, the back-fill not started).
- Repair figures, the same scene and driver, develop's answer and #2025's in turn three times per run, two runs, 20 requests at 90 days each after a warm one:
  develop median 29.5 to 40.3 ms, slowest 39.2 to 46.5 ms; #2025 median 20.0 to 23.0 ms, slowest 21.6 to 25.4 ms;
  the lines' statement median 21.1 to 31.1 ms against 14.5 to 16.4 ms; the test's own measure of the route at 90 days, slowest 22.4 and 20.0 ms.
- The answer alone on one connection, 42 calls per side: develop median 33.8 to 36.6 ms, #2025 16.9 to 17.7 ms (slowest 20.1 ms); at 30 days 11.0 to 11.5 against 5.8 to 6.0 ms.
- Margin: develop's slowest request of 39 to 46 ms in this work VM was 106.5 ms on CI, a factor of 2.3 to 2.7; #2025's slowest request of 25.4 ms here gives at most about 69 ms there, about a third below the bound.
- Only a run of CI shows that margin.
- The rollup's new statements at that volume: the pass's `PERSON_HOURS_FILL` median 24.7 to 27.0 ms, slowest 27.3 ms (develop's `HOUR_KINDS_FILL` beside it 25.0 to 27.0 ms, slowest 29.1 ms); one back-fill step of two days, `PERSON_HOURS_RANGE`, median 5.1 to 8.1 ms, slowest 10.5 ms.
- The call stays a violation until a run of CI measures it within the bound.
- The record of M18: `range=24h`, 20 warm requests, median 7.5 ms, slowest 10.1 ms (before #1415: median 7.6 ms, slowest 9.5 ms); volume and source as M32 (since #1734 [V34](#v34)), measured by #1415; the worst case of the route is in [08-monitoring.md section 6.3a](spec/08-monitoring.md#63a-used-device-capacity-per-hour-feature-start_device_capacity-adr-1291).

### V61

- Call: `POST /v1/device-requests` of a `program.login` that is stored (`tests/platform/hub/credentials/test_program_login_timing.py`, the volume of `login_timing.estate`: 500,000 device requests, 100,000 records and 500,000 change notices of other users).
- Cells over 100 ms: release suites run 51039713383 (staging 5067207e, job `platform timing 13/27`, 2026-12-22), the slowest of 20 calls 145.2 ms, measured around the call by the test (`slowest_sent`); the refused case (`409 peer_outdated`) 30.7 ms.
- The same test logged a `COMMIT` of 113.1 ms owned by `PUT /v1/me/credentials/{kind}` ([V48](#v48)) and the fixtures' `COMMIT`s of 104.5 to 121.2 ms; no statement of `POST /v1/device-requests` over 100 ms.
- Measured: on CI, release suites run 51039713383 (staging 5067207e, 2026-12-22), job `platform timing 13/27`, `tests/platform/hub/credentials/test_program_login_timing.py::test_the_second_programs_login_and_record_answer_within_100_ms_at_production_volume`; recorded by #2025.
- Cause: not determined.
- In a work VM with 1 core and PostgreSQL 16 at the test's volume (quieted) #2025 measured 40 calls at the hub, 12.1 to 22.8 ms, with no statement over 16 ms; the user's open requests are read by `device_request_user` (0.05 ms).
- Repair: none.

### V62

- Call: `PUT /v1/tasks/{task}/modes/{mode}`.
- Cells over 100 ms: release suites run 51039713383 (staging 5067207e, job `platform timing 14/27`, 2026-12-22), in `tests/platform/hub/coordinator/test_coordinator_timing.py`: two `COMMIT`s of the route, 187.3 and 132.6 ms, at `agent_hub/modes/routes.py:91` (`run`); the requests' own durations were not recorded.
- Measured: on CI, release suites run 51039713383 (staging 5067207e, 2026-12-22), job `platform timing 14/27`, the statement budget of `tests/platform/hub/coordinator/test_coordinator_timing.py::test_the_coordinator_jobs_stay_below_100_ms`; recorded by #2025.
- The same test logged seven further `COMMIT`s of 105.4 to 229.4 ms, six of them in the test's own statements and one of the coordinator's sweep (`agent_hub/coordinator/jobs.py:42`, 112.5 ms).
- Cause: not determined; [V38](#v38) shows that a durable `COMMIT` can wait for two flushes of the write-ahead log on a slow flush, which this run did not split.
- Until #2025 the route was partly measured in [P8](#p8) (slowest 7.6 ms there).
- Repair: none.

### V60

- Call: `GET /v1/tasks/{task}`, its newest model switch (`agent_hub.tasks.read.model_switch`, statement 283a68a9c3df; [A4](#a4)), until #1851 held in M26.
- Production 2026-12-19, 17:34-17:38 UTC (live commit 0ebd5e0): 115 of 242 requests over 100 ms, slowest 1,997.4 ms with 1,990.7 ms in the database.
- The statement alone was 89 times over 100 ms there, slowest 1,961.9 ms.
- Cause: the statement named its action as a parameter, so a generic plan of the prepared statement cannot use a partial index, and no index held `session.model_switched` by task (`audit_task_action` leaves it out): it walked `audit_task` (task, seq) and filtered the action row by row, all of a long task's history when the task has no switch.
- Scene: that of `tests/platform/hub/tasks/test_rare_audit_plan_timing.py`, per task 400,000 audit rows of other actions, 16 executions per connection, plan cache auto and `force_generic_plan`.
- Cells over 100 ms: develop's statement without the index on a task without a switch, plan cache auto, 187.3 ms.
- Within the bound there: the same with a generic plan 80.5 ms, a task whose switch is its oldest row 34.6 and 33.9 ms; the closing check of [A1](#a1) beside it at most 70.7 ms.
- Measured: 2026-12-22 by #1851 on a work VM with 1 core and PostgreSQL 16, every execution timed to its last row.
- Repair: #1851, migration `20261219184500_audit_task_rare` (a partial index of `hub.audit` by task, action and `seq DESC` with `at`, built concurrently) and the action as a literal (`MODEL_SWITCH_SQL`); the same scene: at most 0.8 ms (auto) and 0.5 ms (generic), the closing check at most 0.2 ms; the generic plans read `audit_task_rare` (asserted by the test).
  The call stays a violation until a run of CI measures it within the bound (owner order of 2026-12-19).
- The figures of the held entry M26 (#1394, WM-09), whose last route was `GET /v1/tasks/{task}`, kept here as they were:

- Since #1734 the timeline is the violation [V30](#v30): a request over 100 ms was measured (figures there), and no run of CI has measured it within the bound since.
- Calls of #1394 (work package WM-09): the board's view, cards and lanes, the timeline, `GET /v1/tasks/{task}` and `GET /v1/workgroups/{wg}/tasks` with the reader's day, and `PUT /v1/tasks/{task}/fields` with a due date; measured on the code of head 223fd1a.
- Its board statements are the repair of #1423 (merged, its entry [V32](#v32)): these figures are the board calls with WM-09's reader's day on top of that repair, and the repair's own figures before and after are #1423's.
- Since #1734 the board's three rows are the violations [V21](#v21) (the view) and [V32](#v32) (cards and lanes), the timeline is [V30](#v30) and `PUT /v1/tasks/{task}/fields` [V39](#v39); `GET /v1/tasks/{task}` named this entry until #1851 (since then the violation V60, which this text is part of), and `GET /v1/workgroups/{wg}/tasks` is the violation [V16](#v16) (until #1447 the held entry M7).
- Method: ADR-1191 sections 1 to 3 ("one request over 100 ms breaks it", "taken per route and for every single request", "A statement that alone needs longer than 100 ms breaks the rule") and section 6 (a volume like production's).
- Measure: the hub's own recording (`agent_hub.http.timing`: a fresh recording per request, then the route's request and its longest owned statement), as the volume test of #1382 does.
- The database was quieted first as #1407 does (`VACUUM (ANALYZE)` of the seeded tables, no autovacuum worker, `CHECKPOINT`), and the server logged every checkpoint and autovacuum run.
- The hub froze its start objects (`freeze_start_heap`, ADR-1300) right before the timed requests, and the measuring code kept no object per request alive.
- Cells: 1,000 warm requests of each call, round by round in the same rounds as the controls; then 20 requests of each on fresh connections (every idle connection of the pool closed and replaced, as #1382 does).
- Every request counted, the first ones after the start included: their first five are listed below and are inside the 1,000.
- Board (three columns, swimlane by epic, 501 lanes): the view median 34.8 ms, slowest 54.5 ms; the cards of a column, first page of 50, median 28.7 ms, slowest 46.4 ms; the next page median 28.8 ms, slowest 48.4 ms; the lanes, first page of 50, median 27.4 ms, slowest 49.8 ms; the next page median 27.4 ms, slowest 45.8 ms.
- Timeline: the first page of 50 with `tz` median 34.2 ms, slowest 73.1 ms; the widest window (731 days, 100 rows) median 38.9 ms, slowest 89.4 ms; the next page median 34.2 ms, slowest 79.1 ms; the children of an epic median 29.7 ms, slowest 48.3 ms.
- `GET /v1/workgroups/{wg}/tasks` (50 rows): with `tz` median 14.2 ms, slowest 25.2 ms; with the query `due < startOfDay()` median 14.2 ms, slowest 35.9 ms; ordered by `due` median 31.8 ms, slowest 67.5 ms.
- `GET /v1/tasks/{task}` with `tz` median 12.7 ms, slowest 52.3 ms; `PUT /v1/tasks/{task}/fields` with a due date median 12.5 ms, slowest 41.9 ms.
- 0 of 14,000 warm and 0 of 280 fresh requests over 100 ms; the longest statement 27.5 ms (the timeline's first page), the longest of the board 26.9 ms (the view's one grouped read).
- Fresh connections: the slowest request 62.5 ms (the timeline's first page), the board's 62.4 ms (the cards).
- The first five requests after the start: the view 29.5 to 40.5 ms, the cards 30.8 to 44.7 ms, the lanes 22.4 to 29.6 ms, the timeline 25.2 to 42.1 ms, the list 10.7 to 32.9 ms.
- Controls in the same run: `GET /v1/tasks/{task}` median 12.6 ms, slowest 35.9 ms; `GET /v1/me/host` 7.6 ms, slowest 31.1 ms; `GET /v1/me/invitees` ([M5](#m5)) 7.6 ms, slowest 33.2 ms; `GET /v1/me/pr-involvement` ([V30](#v30)) 8.0 ms, slowest 20.1 ms; 0 of 4,000 over 100 ms.
- Machine baseline in the same run, through the hub's pool: `SELECT 1` median 0.33 ms, slowest 0.75 ms; one task by its primary key median 0.23 ms, slowest 1.28 ms; the longest full collection of the process 2.9 ms.
- An earlier probe kept each request's recording alive through the test's patching (about 13,000 recordings): its full collections grew to 80 to 109 ms and made 1 to 5 of 1,000 requests of the board, the timeline and the control `GET /v1/me/pr-involvement` exceed 100 ms with 5 to 29 ms of statements in them and no CPU steal.
- That was the probe's heap, not the routes'; with the recordings released and the start frozen, as the served hub does, those requests stay under 90 ms.
- The timeline before its repair inside #1394 took 220 to 590 ms: the epic filter called `hub.task_level` for every task of the topic, and the summary's sub-selects per task crossed the planner's JIT threshold (476 ms of compilation).
- #1394 writes the filter out, reads the epics through the index `task_topic_epic`, takes the children's bars from one grouped join and answers at most 100 rows a page.
- The due-day job `dates.due` (no API call): a step of 200 due tasks, one transaction with its notifications and audit rows, 93 to 196 ms; every statement of it below 10 ms.
- Volume: 40,000 tasks in one workgroup and one topic (500 epics with 20 children each, 29,500 plain tasks), a workflow with two own statuses that half of the tasks stand in, every task with dates, 2,000 `blocks` links.
- Machine: a work VM with 8 cores, PostgreSQL 16 as the non-root test user; the verdict holds for that machine.
- Measured: 2026-12-16 by #1394.

### V63

- Call: `GET /v1/platform/github-capacity/breakdown` (ADR-1914 addendum, new with #1914), the requests of one GitHub credential per hour by outcome, endpoint, caller and task.
- Cells over 100 ms: on #1914's code before 7aad3acb, whose breakdown read up to 168 hours (never pushed, so no head of the branch holds it; 7aad3acb, the breakdown's first commit, records the figure), the first, cold statement over 168 hours took 271.2 ms (the outcomes over 50,400 rows of `hub.github_call_hour`), on a work VM with 1 core; its other figures were not recorded.
- Measured: 2026-12-21 (the 271.2 ms, and cd7eda0) and 2026-12-22 (12a0c96) by #1914 at the hub (`agent_hub.http.timing`) on a work VM with 1 core and PostgreSQL 16; today's code reads at most 24 hours (`breakdown.MAX_HOURS`), at the volume of [M70](#m70) (20 budgets with 300 labels in each of 720 hours, 4,320,000 rows; 288,000 task rows).
  100 requests a run, median / p99 / slowest in ms, none over 100 ms: on cd7eda0 42.29 / 51.58 / 59.31, 42.62 / 48.49 / 68.54, 43.34 / 67.15 / 67.95, 42.17 / 57.64 / 60.75; on 12a0c96 serially under coverage (`tests/platform/hub/monitoring/test_github_breakdown_read_timing.py`) 48.46 / 65.93 / 86.79, 43.58 / 48.13 / 65.78.
- Repair: #1914 (open), the cap of the window to 24 hours (`breakdown.MAX_HOURS`, the request's `hours` 1 to 24), in its commit 7aad3acb; no run on CI yet.
  The call stays a violation until a run of CI measures it within the bound (owner order of 2026-12-19).

### V65

- Call: `POST /v1/device/github-budgets` (ADR-1914 section 2b, changed by #1914) and every pass of its hub job `github_budgets.fold` (new with #1914).
  A pass is one transaction that takes the oldest budget reports the route kept, deletes them (gap G6, the owner's exception to E-66 of 2026-12-22) and writes the hours, the changes of the limit, the breakdown, the wait counters and last the audit rows of their holds.
- The route itself on its current code: every request within 100 ms in every run of [M70](#m70) (slowest 59.74 ms).
  On earlier code of #1914 it went over: on 2ea9666, whose request wrote the hours, the limit changes, the breakdown and the defects itself, the slowest of four runs were 151.31, 72.88, 64.86 and 59.48 ms (one request of 800 over).
  With one statement per budget (fac9a7e) it took 107.89 ms, in pipeline mode single reports 106 to 139 ms, and a report of 3,200 labels 126 ms in one statement or 220 to 500 ms as one statement per budget.
  So that work left the request, and a report carries at most 400 labels and 200 session counts.
- Scene: `tests/platform/hub/monitoring/test_github_budgets_fold_timing.py`, 175,200 hour rows, 4,320,000 breakdown rows, 288,000 task rows and 300,000 audit rows; 100 rounds of the two largest reports the route takes (one report at the contract's maximum per pass); every pass, its hold of the global audit lock and, since 9275c94, its `COMMIT` measured on its own.
- Run conditions of every figure here: a work VM with 1 core and PostgreSQL 16, the file run alone and serially under `coverage run`, as the job `timing` runs it; no run on a CI timing runner yet.
- Within the bound: four runs on cd7eda0 (slowest pass 59.91, 40.86, 41.02, 57.95 ms, audit lock at most 34.33 ms), four on c8a239f (45.06, 52.33, 39.27, 54.31 ms), two on the split 12a0c96 (58.14, 87.62 ms; audit lock 26.12, 61.95 ms); on fffb43a, which appended each report's audit rows before folding the next, slowest passes 41.11 to 62.26 ms.
- Cells over 100 ms (the fold), every run recorded:
  - eaa4156 order (the reports deleted after the audit append, 32 reports per pass), two of two runs: `COMMIT` 104.8 and 116.4 ms; passes 142.85 and 155.89 ms; audit lock held 117.70 and 128.70 ms;
  - fcd15ff (deleted before the writes, 32 reports per pass), one of six runs: one `COMMIT` 143.7 ms, its pass 182.38 ms, audit lock held 155.94 ms; the other five slowest passes 63.62, 58.57, 65.97, 53.50, 58.62 ms;
  - 9275c94 (8 reports and a work of 250 per pass), run 1 of six: two consecutive passes 149.9 and 231.1 ms, their `COMMIT`s 113.8 and 194.0 ms (by the test 194.51 ms), audit lock held up to 205.24 ms; median `COMMIT` 0.79 ms.
- Within the bound on 9275c94, runs 2 to 6, slowest pass / `COMMIT` / audit lock held in ms: 66.15 / 3.17 / 26.34, 56.28 / 3.35 / 18.32, 66.30 / 31.83 / 42.38, 49.67 / 3.10 / 21.02, 70.48 / 2.54 / 16.02; median `COMMIT` 0.60 to 0.76 ms.
  Run 4 failed on another job's statement in the same environment: `DELETE FROM hub.browser_watch WHERE until <= %s` of develop's task `live.leases`, 100.8 ms.
- Hypothesis, not proven: the overruns are stalls of the write-ahead log's flush on the work VM's disk - each is a `COMMIT` whose statements had ended, the median `COMMIT` stays under 1 ms, no checkpoint was logged during the passes of fcd15ff's failed run, and a job of develop overran in the same environment.
  The test folds one report at the contract's maximum per pass, which the lower bounds of 9275c94 do not shrink, so the WAL of that `COMMIT` did not grow or shrink with them.
- Open measurement: the fold file on a CI timing runner (job `timing`), which tells a disk of the work VM from the work of the pass.
- Measured: 2026-12-21 (2ea9666, fac9a7e, fffb43a, cd7eda0, c8a239f) and 2026-12-22 (12a0c96, eaa4156, fcd15ff, 9275c94) by #1914 at the hub (`agent_hub.http.timing` for the route, the whole transaction of each pass and its `COMMIT` for the job) on a work VM with 1 core and PostgreSQL 16, since 12a0c96 serially under coverage.
- Repair: #1914 (open), for the route: the move of the hours, the limit changes, the breakdown and the defects out of the request into the job `github_budgets.fold`, in its commit fffb43a, and the bound of 400 labels and 200 session counts per report.
  For the fold's `COMMIT` none yet: the work per pass lowered to 8 reports and a work of 250 in 9275c94 did not end the overruns; no bound was raised and no run on CI yet.
  The call stays a violation until a run of CI measures it within the bound (owner order of 2026-12-19).

### V66

- Call: `POST /v1/device/run-placements/cancel` (#1776, ADR-1776): the source ends its attempt of a placed test run; the route locks the ticket, then the attempt, ends the attempt `cancelled` and closes the ticket, in one transaction whose end commits (`agent_hub/runplace/routes.py:68`).
- Cells over 100 ms: warm, one request of 111.2 ms, its `COMMIT` 107.9 ms, the ninth of 20 measured cancels (median 2.7 ms) in one of 65 runs of `tests/platform/hub/capacity/test_run_placement_timing.py` at production volume, the second run at 29210dc on a 1-core work VM (2026-12-19).
- The next slowest cancel of that run took 15.9 ms, the slowest of each of the five other runs on that VM 3.1 to 5.7 ms; in the other runs whose cancel figures were kept (the six on the second VM and the passing runs at 8ee456e and 8fbe69f) the slowest cancel was under 6 ms, and the cancel figures of the other runs were not kept; details and the run order below.
- Evidence kept: the statement budget's line and the request's time at the hub; the run's WAL fsync mean 0.00 ms over 868 syncs; no lock wait, wait event or statement log of it was recorded.
- Cause: not known; not shown to lie in the route's writes or outside them; a `COMMIT` of 294.9 ms of the work-start of kind `run` ([V23](#v23), below) and one of 126.2 ms under [V1](#v1) are the same kind of finding, and [V51](#v51) and [V53](#v53) record commits of the hub's writes over the bound on work VMs whose disk was slow or saturated.
- Also `POST /v1/device/run-placements/report` (#1776), the target's reports of its attempt, since Review 2 of #1776: in one combined run of `tests/platform/hub/stream/test_run_placed_end_to_end.py` on a 1-core work VM two of its three tests failed their bound, and the call of the second one over 100 ms was not kept.
  - Every route that test bounds may be that call (the work start, the report, the cancel and the device state), so none of them is shown to hold by it, as for a test whose bounded call went over 100 ms on CI where the log does not name the call (Coverage, #1734); the report had been held, with the figures below, until then.
  - Every report measured at production volume (below) stayed within the bound (figures there); the first test's call over the bound was a work start ([V23](#v23)).
- Repair: none yet; both calls stay a violation until a run of CI measures them within the bound (owner order of 2026-12-19).
- Measured: 2026-12-19 by #1776 at the hub on a work VM; #1776 named it V50, V51, V53, V57, V58, V59 and V63, which #1844, #1807, #1762, #1891, #1900, #1890 and #1914 took on develop first.
- The figures of every call of placed runs, measured by #1776 (until its Review 2 the held entry M62):

- Calls of #1776 (rule E-92, ADR-1776, placed test runs): `POST /v1/device/work-start` with the kind `run` on its paths, `POST /v1/device/run-placements/report` (`accepted`, `alive`, `started`, `ended`, `refused`) and `POST /v1/device/run-placements/cancel`.
- The kind `run` of `POST /v1/device/work-start` is measured here on its own paths; the row of the route stays the violation [V23](#v23) of its other kinds, which these figures do not decide.
- No call carries the stream: its frames pass on the devices' sockets `GET /v1/device/ws` (an open call of ADR-1191 section 5), handed on as background work of the sockets without a statement per frame (`agent_hub.runplace.stream`).
- Volume: that of `tests/platform/hub/capacity/test_work_start_timing.py` (300 devices of the workgroup, 100,000 tasks, 500,000 ended and 20,000 resting sessions, 1,000,000 closed and 200 waiting tickets).
- Every device is a certified platform device of the class sold that announced `run.placed`, and each measured session has a `test.run` of its own (`tests/platform/hub/capacity/test_run_placement_timing.py`).
- The estate also holds 600 running placed runs, two on each device, and 200,000 ended attempts, so every figure below is measured with them (second measurement of 2026-12-19, after the occupancy counted running placed runs).
- Measure: each single call at the hub (ADR-1191 section 2, the timer around the app's whole ASGI stack), 20 calls per path; every statement within 100 ms by the statement budget of the test run.
- Slowest and median in ms: run admission placed (every device ranked, the bookings of all of them read at once, the count of the ticket's failed attempts) 20.7 and 11.6; the poll of a live attempt 1.7 and 1.3.
- Report and cancel at 8ee456e to bfc7414 (before 14133a3, see below), each locking the ticket's row before the attempt's, slowest of the passing runs at 8ee456e and 8fbe69f and the median of a run: report `accepted` 2.3 and 1.4, `alive` 2.4 and 1.3, `started` 2.2 and 1.5, `ended` 1.9 and 1.5, `ended` repeated by a restarted target (with `keep_until`) 2.1 and 1.5; cancel 2.5 and 1.6.
- A report `alive` while a poll of the same ticket holds its row (made certain: a transaction of the test holds the row as a poll does and releases it 21 ms after the report is seen waiting in `pg_locks`, the slowest placing poll here being 20.7 ms): slowest 33.2, medians of three runs 25.3, 26.5 and 27.7 - each figure includes the 21 ms hold.
- Admission with every other target booked full (every target weighed) 10.8 and 9.3; admission without an eligible device (`ineligible`) 6.8 and 6.2.
- `GET /v1/device/state` with the section `run_placements` at the same volume: the caller (121 sessions of its own) 53.0 and 36.1; a target 22.7 and 12.0.
- In the three runs whose figures stand in the line above, the slowest single call of the caller's device state was 77.1 ms, the first call of a run (median 36.0); the runs over the bound are counted below.
- The runs below: 65 complete runs of this test, each with the statement budget, which fails a run on any hub statement over 100 ms: 37 at 8ee456e and later code (6 at 8ee456e, 31 at 8fbe69f to bfc7414, whose code under `src/` is the same), 10 on one fresh work VM at bfc7414 and 14133a3, 6 on a second and 6 on a third at bfc7414 and 29210dc, 6 on a fourth at d11f6e4 and after (orders below).
- Two further runs of a faulty first version of the overlap check in the test are left out of that count, their only statement over the bound being that check's own hold of 5 s; so is one run at 7513538 that was stopped for the next code, its figures not kept.
- P1 finding, over the bound and not explained: in 6 of the 65 runs one call of the caller's `GET /v1/device/state` was over 100 ms, and each of those runs failed its bound: 152.9, 119.3, 116.0, 100.0, 104.3 and 138.5 ms; the slowest call of each of the 59 other runs was 48.1 to 98.9 ms.
  Later runs of the same test: 143.3 ms on the first call of the run on 12172df, and 104.7 ms in one of the eight runs of the history trigger below (2026-12-22); as in [V1](#v1).
  - 152.9 ms: one of the 37 runs (the third call of its 20, median 36.0); the slowest call of each of the 36 others was 48.1 to 67.3 ms.
  - 119.3 and 116.0 ms: the first two of the 10 runs, at 14133a3 (the first call of a run each); 100.0 ms: the fourth of them, the first at bfc7414 (its first call; the test requires less than 100 ms); the order was three runs at 14133a3, three at bfc7414, then 14133a3 and bfc7414 in turn twice.
  - 104.3 ms: the fifth of the 6 runs on the second VM, at 29210dc (its first call); 138.5 ms: the second of the 6 runs on the third VM, the first at bfc7414 (its first call); on both the order was 29210dc and bfc7414 in turn three times.
  - The statement budget of each of those runs reported no hub statement over 100 ms, so no call was one slow statement; the first trace beyond that was not kept (the work VM was replaced later).
  - Diagnostic of #1776's share in 10 of the runs above (every section of `active_state` and every statement timed per request, 400 device states of the caller and a target): no request over 100 ms, the slowest `active_state` 56.5 ms.
  - In that diagnostic the section of #1776 (`run_placements`) took at most 0.51 ms in any single request, its one statement about 0.23 ms.
  - The slowest requests of the diagnostic are made of sections from before #1776: the sessions section 21.7 to 23.9 ms and the profiles section 14.4 to 15.7 ms (its recursive chain statement 13.0 to 14.2 ms).
  - It recurs on both sides: at bfc7414 (the code before 14133a3 and 29210dc) as well as at 14133a3 and 29210dc, neither of which changes the device state; five of the six calls were the first of their run, three of them at bfc7414 or 14133a3 on a VM's first runs.
  - Unknown: what makes those calls take that long.
  - The device state is violation [V1](#v1) of this inventory, with single calls over 100 ms recorded there before #1776 (warm 105 to 165.3 ms, cold up to 289 ms); it is held to the bound by its own repair (ADR-1191 section 6), and this call stays a finding to explain, not a figure to drop.
- P1 finding, over the bound and not explained: in one of the 65 runs (a diagnostic run at 8fbe69f), a `COMMIT` of an unmeasured `POST /v1/device/work-start` (kind `run`, the path of #1776, a setup poll of the test) took 294.9 ms, and the statement budget failed that run.
  - Every measured work-start of the same run stayed under 27 ms.
  - Evidence kept of that request: only the statement budget's line (owner, `COMMIT`, 294.9 ms, `agent_hub/device/routes.py:101`); its own time was not measured, and no lock wait, wait event or statement log of it was recorded.
  - PostgreSQL's log shows no checkpoint during the measured phase of that run: the test's forced checkpoint ended at 18:01:20.76, and the next one began at 18:01:24.68 in its teardown.
  - A repeat poll of kind `run` writes one `UPDATE` of its ticket for a live attempt (its grant, `starts._placed_run`) or while its retry time has not come, and two when it judges the ticket (its lease with its judgement, or with its placement; `starts.py:454`, `:477` and `:471` at bfc7414).
  - Those are the same statements develop's poll of the other kinds writes (`starts.py:388`, and `:394` with its judgement, at a545535).
  - Neither history trigger fires on those writes: no needless write was found.
  - Commit-level evidence in 15 of the 37 runs (PostgreSQL logging every statement of 50 ms and more, lock waits and WAL I/O timing): no `COMMIT` of 50 ms or more, no hub statement of 50 ms or more outside the test's seeding and maintenance, lock waits only between the test's own `VACUUM`s; 24,365 WAL syncs took 4,482.5 ms together (no single-sync maximum is recorded).
  - Unknown: the cause of the slow `COMMIT`, and whether the write of the run's attempt contributed to it; no `COMMIT` of a work-start was over 100 ms in the 64 other runs, and neither is shown either way.
  - The route is violation [V23](#v23) (`POST /v1/device/work-start`, single warm calls over 100 ms on its other paths before #1776), and a `COMMIT` of 126.2 ms is recorded under [V1](#v1) before #1776 (volume test run 6 on 55c30f5); this one stays a finding to explain.
  - Isolated conditions of the same work VM class outside the hub (2026-12-19): 3,367,032 single 8 KiB writes with `fdatasync` took at most 11.8 ms; 20,000 client-timed `COMMIT`s each took at most 0.5 ms idle, 5.1 ms beside three CPU-bound processes and 17.2 ms with 1.8 GiB of the RAM held - none of these alone comes near 295 ms.
- P1 finding, over the bound and not explained: in one of the 65 runs (the second at 29210dc on the third VM), one measured `POST /v1/device/run-placements/cancel` took 111.2 ms (the ninth of its 20, median 2.7 ms), of which its `COMMIT` took 107.9 ms (`agent_hub/runplace/routes.py:68`), and the statement budget failed that run.
  - The cancel is #1776's route and unchanged since 8fbe69f (it locks the ticket, then the attempt, ends the attempt and closes the ticket); the next slowest cancel of that run took 15.9 ms, and the slowest cancel of each of the five other runs of that VM 3.1 to 5.7 ms.
  - Evidence kept: only the statement budget's line and the request's time at the hub; the run's I/O figures name a WAL fsync mean of 0.00 ms over 868 syncs, and no lock wait, wait event or statement log of it was recorded.
  - The cancel route is therefore the violation [V66](#v66).
  - It is the second `COMMIT` over 100 ms on a route of #1776 in these runs (with the 294.9 ms above), and a `COMMIT` of 126.2 ms is recorded under [V1](#v1) before #1776; unknown: the cause, which is not shown to lie in #1776's writes or outside them.
- The source gone (14133a3 and 29210dc): every report of a live attempt reads one statement more, `store.source_gone` (the ticket, its session, its task by their primary keys and the operation by its own); a report that finds the source gone writes the attempt's end and its ticket (`_gone`) and answers `cancelled`.
  - Every report event before (bfc7414) and after (29210dc), six runs of this test on one work VM, the two codes in turn three times, slowest and median of each run in ms:
  - `accepted` before 4.4/1.9, 3.4/2.0, 3.2/2.0, after 3.5/1.9, 3.9/1.9, 3.1/2.1; `alive` before 2.5/1.6, 3.0/1.8, 2.0/1.6, after 2.8/1.7, 2.9/1.7, 2.3/1.9; `started` before 2.8/1.8, 3.4/2.1, 2.5/1.9, after 2.5/1.9, 3.0/1.8, 2.5/2.1.
  - `ended` before 2.9/1.9, 3.0/2.1, 2.4/1.9, after 2.7/1.9, 2.9/1.9, 2.9/2.2; `ended` repeated before 2.8/2.0, 2.6/2.1, 2.4/1.9, after 2.1/1.8, 2.3/2.0, 2.7/2.0; meeting a poll (with the 21 ms hold) before 30.5/27.0, 35.1/26.8, 34.9/28.8, after 36.6/27.0, 33.5/26.5, 35.1/26.4.
  - Cancel (not changed) before 2.9/2.2, 2.6/2.3, 2.7/2.1, after 3.1/2.3, 2.5/2.2, 5.4/2.2; the poll of a live attempt (it renews the grant for one attempt lease) before 3.4/2.4, 2.6/2.1, 2.7/2.2, after 2.1/1.7, 2.4/1.7, 2.6/2.1.
  - The report that finds the source gone (`run report, source gone`, after only; 20 per run, the four reasons in turn: an ended operation, an ending session, a closed task, a lapsed ticket time): 2.6/2.1, 3.0/2.2, 3.0/2.0.
  - Every report, poll and cancel stays far under the bound on both sides; the added statement is not measurable beyond the spread of the runs.
  - Ten earlier runs at bfc7414 and 14133a3 on another fresh work VM gave the slowest report `accepted` per run before 4.5, 5.1, 3.4, 6.3, 3.7 and after 5.7, 5.8, 10.6, 3.5, 3.3 ms (its other figures were not kept).
- The admission at 29210dc: `store.failed_attempts` reads every attempt of the ticket with the end of the newest (`count(*) FILTER`, `max(ended_at)` over `run_placement_ticket`) instead of a filtered count, and `store.place` writes the grant's end (`expires_at`) with its target.
  - Before (bfc7414) and after (29210dc), six runs on the third work VM in turn, slowest and median of each run in ms: admission placed before 55.5/17.6, 39.9/16.4, 41.9/17.0, after 32.2/16.8, 34.1/15.4, 32.3/14.0; every target booked full before 16.4/15.0, 13.6/12.5, 14.7/13.4, after 13.9/12.6, 13.0/11.5, 13.4/11.8.
  - Admission without an eligible device before 12.0/10.4, 9.2/8.5, 10.0/9.1, after 9.7/8.9, 8.2/7.6, 9.3/8.0; the count of a ticket's attempts (`run attempts counted`) before 0.5/0.2, 0.3/0.2, 0.4/0.2, after 0.5/0.1, 0.3/0.1, 0.2/0.1 - not slower.
- After d11f6e4 `store.failed_attempts` also counts the attempts ended `source_gone` before their start (one more condition in its `FILTER`, the same rows over `run_placement_ticket`); the target asks `accepted` until the hub answers, no statement more.
  - Before (d11f6e4) and after, six runs on a fourth work VM in turn, slowest and median of each run in ms: the count of a ticket's attempts before 0.3/0.1, 0.3/0.1, 0.3/0.1, after 0.3/0.1, 0.3/0.1, 0.3/0.1; admission placed before 30.7/14.3, 35.5/14.4, 33.7/13.6, after 30.1/15.2, 35.1/15.0, 31.0/14.0.
  - Admission without an eligible device before 7.9/7.5, 8.1/7.3, 19.3/7.9, after 8.4/8.1, 8.6/7.8, 8.7/7.4; report `accepted` before 3.6/2.3, 3.6/2.0, 3.6/2.1, after 3.5/2.1, 3.6/2.1, 3.8/2.1; the caller's device state before 70.0, 76.3, 65.6, after 73.2, 76.3, 74.2 (slowest) - all six runs within the bound.
- The history trigger of `work_start` that watches `reason` and `memory_mib` as well (migration `20261222151509_work_start_history_reason`): it now fires when a run ticket starts to wait or names another reason (`busy`, `ineligible`, `refused`) and on the placement's grant as before.
  - Before (without the migration) and after (with it), eight runs of test_run_placement_timing.py in turn on one 1-core work VM, slowest per run in ms: admission with every target booked full before 29.0, 35.1, 28.8, 31.6, after 31.9, 32.2, 29.3, 30.8; admission ineligible before 18.7, 21.3, 18.2, 18.8, after 21.0, 23.4, 19.4, 20.1.
  - Admission placed, its first and slowest call, before 70.2, 73.0, 68.4, 67.5, after 90.5, 97.5, 66.1, 69.5 (medians 32.5 to 34.9 on both sides); the two highest came in the first two runs after and did not recur in the next two, so the trigger shows no cost beyond the spread, and every admission stayed within the bound.
  - In one of the four runs after, the caller's `GET /v1/device/state` took 104.7 ms (the violation [V1](#v1), not changed here); the other seven runs 66.4 to 84.9 ms.
- The poll of a run ticket that places nothing without the placement lock (`starts._unjudged_run`, Review 2 of #1776 on 35a511f).
  Until then every poll of a run ticket took the global audit lock, also one with a live attempt every 2 s and one of a closed ticket every 5 s.
  - Before (the call of `_unjudged_run` replaced by none, as at 35a511f) and after in turn, two runs each of test_run_placement_timing.py on one 1-core work VM, slowest per run without a writer on the lock: poll of a live attempt before 2.8 and 3.2 ms, after 2.8 and 3.6 ms; poll of a closed ticket before 3.0 and 3.5 ms, after 3.4 and 4.2 ms.
  Admission placed, in the same runs, before 55.1 and 48.9 ms, after 51.8 and 62.5 ms.
  - While another transaction holds the audit lock, the poll before waits for its end like every judgement (V23 above); after, it answers without it, which `test_a_poll_of_a_run_that_places_nothing_never_waits_for_the_placement_lock` asserts for a live attempt and a closed ticket.
  - The four runs of this comparison had no call over 100 ms (the test bounds every call it measures).
- The judgement of a run's targets on the test VM's needs (`starts._run_ranked`, Review 2 of #1776 on 759e5d5): the admission reads the workgroup's candidates with `load.candidates` and ranks them in memory, without the reads that judge the target of a new session (the model's announcement and the wrap of the owner's credential key), so it runs no statement more.
  Since Review 1 on 0476a2e that read takes `run`: its class condition keeps only the organization rule of ADR-1085 D15 (`load.RUN_CLASS_ALLOWS`), not the session VM's size, the same statement with one condition less.
  After it, two runs of the same test on one 1-core work VM, slowest / median: admission placed 71.8/28.4 and 57.1/29.0 ms (the first call), booked full 27.7/26.2 and 27.9/26.2 ms, `ineligible` 16.8/15.9 and 16.5/15.7 ms; no call over 100 ms.
  Since Review 2 on e2e0771 a run's targets keep their whole reservations, its own workgroup's pending session VMs included (`load._reserved`): the same statements, only the reduction in memory is left out.
  After it, two runs on one 1-core work VM, slowest / median: admission placed 70.2/33.2 and 61.4/30.2 ms, booked full 28.4/27.5 and 27.4/26.2 ms, `ineligible` 19.0/17.0 and 17.6/15.6 ms, the poll of a live attempt 9.8/3.5 and 3.9/2.7 ms; no call over 100 ms.
  Since Review 2 on ff37061 a new attempt hints `reconcile` to its target after the work start's commit (`Effects.flush` of the route, in memory), so the target reads its orders at once; no statement more.
  The cap of ADR-2054 for a run above one core while the switch is on: the close first, ending only an attempt that has not started (`starts._close` with `unstarted`), then `starts.RUN_STARTED` (one probe of the unique index `run_placement_operation_started`); every other start runs no statement more.
  Timed in test_run_placement_timing.py (`_capped`: `starts.dispatch` with every switch on, from the start of its transaction to its end), slowest / median, before (e2e0771's cap: the close of everything, no read of a start) one run and after two.
  A waiting ticket refused 1.1/0.8 and 1.9/1.3, 1.9/1.5 ms; a run that started and ended 0.4/0.3 ms answered `cap` before (the defect), 1.8/1.4 and 2.0/1.6 ms answered its outcome after.
  - After, at 52b1c27, two runs of test_run_placement_timing.py on one 1-core work VM, slowest / median per run: admission placed 54.0/28.4 and 83.4/35.2 ms (its first call; every other call 41.1 ms or less), every target booked full 28.5/27.2 and 30.0/27.4 ms, `ineligible` 17.8/16.9 and 17.5/16.3 ms.
    Before, the same test with the earlier judgement: admission placed 51.8 and 62.5 ms (above), its first call 66.1 to 97.5 ms in four runs, booked full 29.3 to 32.2 ms and `ineligible` 19.4 to 23.4 ms (WORK-START in [V23](#v23)).
  - The poll of a live attempt 3.2 and 4.2 ms and of a closed ticket 3.3 and 3.9 ms in the same runs; no call of the two runs over 100 ms, the caller's `GET /v1/device/state` 53.4 and 62.5 ms.
  - A run above one core while `work_vm_one_core_all` is on (ADR-2054) ends before the judgement, on #2054's path of a constant comparison and the close of the ticket, which for a run also ends a live attempt that has not started (one indexed update); timed with the paths `run above the cap` of test_run_placement_timing.py (above).
- The over-bound calls of the runs of this entry (the caller's device state, one cancel) are counted in the P1 findings above, those of the caller's device state also in [V1](#v1).
- A work VM sample of a placed run's VM (`handlers_metrics.session_of_workvm`, the metrics item of `POST /v1/device/outbox`, an open call and [V2](#v2)): the target holds the VM under the run's session.
  - The common path keeps the statement from before unchanged (`SESSION_OF_WORKVM`); only a sample it would refuse reads `hub.run_placement` by session and target as well (`PLACED_ON`, the index `run_placement_session`), so no item that was stored before runs a statement more.
  - Measured in turn, 200 times each per run, for a session with 200,000 ended attempts on another device, the probe's worst case (`tests/platform/hub/outbox/test_test_vm_timing.py`), slowest per run: the common path 0.80, 0.83, 1.18 ms; the probe 4.04, 3.20, 3.19 ms (2026-12-19, a 1-core work VM).
  - A first form at f8ddbf6 put the probe into the common statement: 0.78 to 1.34 ms before, 4.01 to 5.18 ms after, slower on every sample of the open call, so it was split.
  - Since develop checks an item's samples in one batch (`handlers_metrics.owners`, task 01a298c9), the probe of a whole item is one statement (`PLACED_MANY`) for the sessions the rule would refuse, and none when it refuses none; the three reads before it are unchanged.
  - Measured as above with the 1000 session IDs an item may name at most, the seeded session among them, three runs on a 1-core work VM on 2026-12-22, slowest per run: the common path 2.12, 0.94, 0.97 ms; `PLACED_ON` 5.52, 4.27, 3.93 ms; `PLACED_MANY` 5.03, 3.27, 3.79 ms.
- Over the bound, in the end-to-end scene, not at volume: in one combined run on the merged tree of develop e21e7a9, two of three tests of `tests/platform/hub/stream/test_run_placed_end_to_end.py` failed their bound.
  - The first `POST /v1/device/work-start` of kind `run` of one test took 164.6 ms, while lint and type checks of the same work VM shared its one core.
  - The call over 100 ms of the other failed test and its figure were not kept; it may have been any call that test bounds, so the report is the violation [V66](#v66) with the cancel since Review 2 of #1776.
  - Three runs of the file alone right after passed, every request under 100 ms; the cause of both is not shown beyond that load, and they stay recorded here.
- `GET /v1/device/state` before and after #1776 (violation V1; `tests/platform/hub/scheduler/test_runner_version_timing.py`, its estate of 300 devices and 500,000 sessions, the old device, 20 calls per run, five runs each on develop 4e3c4e1 and on the branch in turn, the same test file on both):
  - statements of one request, the device announcing `run.placed`: 130 before, 130 after - the section's one statement (its feature and its live attempts at once, `store.announced_orders`) is offset by the profiles section reading its two flags in one statement (`features_of`);
  - slowest per run in ms, the device not announcing it: before 39.6, 33.5, 41.3, 36.4, 36.5, after 34.9, 34.3, 37.1, 43.9, 37.0; announcing it: before 27.5, 37.7, 27.7, 28.9, 29.7, after 28.0, 30.5, 28.6, 29.2, 29.2;
  - the medians of the runs scatter between about 18 and 26 ms on this machine on both sides (before 21.4, 25.4, 25.9, 18.4, 18.0 and 14.8, 25.9, 14.3, 14.7, 21.7; after 27.5, 25.6, 27.5, 18.4, 29.0 and 25.9, 18.4, 26.1, 18.0, 25.9), so a difference of their medians is not shown beyond that spread; the statement count decides.
- The bookings of a device (`room.booked_mib`) keep develop's statements for every caller (the work-start moves, the capacity move, the balance, the child placement); only the placed run reads `room.booked_many`, measured above with the admission.
- The occupancy count (`agent_hub.scheduler.occupancy.counts` with the placement lock, every device of the workgroup, which every placement path reads) before and after its branch of running placed runs whose lease lives, at the same volume (third run of 2026-12-19, after the lease filter of the branch): before 1.9 and 1.8, after 1.7 and 1.7 - not slower.
- The partial index `run_placement_target (target, expires_at)` serves the branch; every other call of that run stayed within the figures above (the caller's device state 47.0 and 34.8).
- The disk reservations of #1855 (`diskroom.RESERVED_SQL`, read by every work start, by the run admission before and after the placement lock and by every placement) count since 2e2da40 the live attempts placed on a device after its measurement, one more subquery by `run_placement_target`.
  - Measured with `tests/platform/hub/capacity/test_work_start_timing.py` (its `disk reservations`: one statement over all 302 devices, 20 calls per run; its volume plus 200,000 ended attempts and one live attempt per recent grant, 5 per device).
  - Before (the statement without the subquery, in a scratch copy of the same tree run with its own `src` first on the path) and after in turn, 2026-12-21 on a work VM with 1 core and 2 GiB, PostgreSQL 16.
  - Slowest per run in ms: before 9.4, 8.8, 9.3, 9.0, 10.3; after 10.2, 9.5, 10.1, 11.2, 13.3, 10.2; the plan reads `run_placement_target` and no table sequentially.
  - So the statement is about 1 to 3 ms slower with the subquery, far within the bound.
  - The admission paths of the same runs, slowest call of any path per run: before 94.4, 67.5, 54.9, 53.8, 55.1 ms; after 104.9, 90.8, 57.0, 64.1, 74.8, 73.1 ms.
  - Over the bound: in the first run after, one call of `admission, disk never here, later elsewhere` of 104.9 ms (the eleventh of 20, median 24.1 ms), with no hub statement over 100 ms; no run before had a call over the bound.
  - Whether the slower statement (read up to three times by that path: the caller, the candidates, again after the lock) contributed is not shown either way; the call stays a finding under [V23](#v23), the route's violation.
  - Earlier runs of the same day (eleven, of which one run had a call of `admission, targets booked full` of 178.4 ms with a `COMMIT` of 129.4 ms and one failed on an admission call whose figures were not kept) ran the head's code on both sides, because the scratch copy imported the installed head; they are no figures before the change, and their two calls over the bound are calls of the head.
- Since Review 2 of #1776 the report `accepted` gives the ticket's grant back in the same statement (`store.ACCEPTED`, one `UPDATE` of the attempt with the `UPDATE` of its ticket, both by primary key), and the occupancy counts accepted attempts as well (`occupancy.COUNTS`, the partial index `run_placement_target`).
  - Measured with `tests/platform/hub/capacity/test_run_placement_timing.py`, before (`store.py` and `occupancy.py` of 423f202 in a scratch copy run with its own `src`) and after in turn, three runs each, 2026-12-21 on a 1-core work VM; slowest / median per run in ms.
  - Report `accepted`: before 6.2/3.4, 5.1/2.8, 4.0/2.4; after 6.2/3.6, 4.5/3.3, 5.2/3.2.
  - Occupancy: before 10.1/5.0, 2.9/2.7, 4.5/2.4; after 2.6/2.4, 2.7/2.4, 2.8/2.4.
  - The paths measured for the first time (Review 2 of #1776), after: report `refused` 4.5/3.8, 4.3/2.9, 4.1/2.8; the source's `close` of a ticket with a live attempt 3.7/3.4, 3.8/2.6, 3.6/2.5; the poll of that closed ticket 3.5/3.0, 2.8/2.3, 3.0/2.3 (before, the same code: 4.4/3.7, 4.0/3.5, 3.6/2.9; 3.8/3.2, 3.7/3.1, 3.2/2.5; 3.5/2.8, 3.3/2.7, 3.5/2.3).
  - Every other call of the six runs within the bound (admission placed at most 65.6 ms, the caller's device state at most 68.2 ms); no hub statement over 100 ms.
- Since Review 1 of #1776 at 82fd19a an open run ticket without a reason (its start placed, from `accepted` without a grant) is no waiting start and holds no turn of its source: `starts.waiting` and `starts.AHEAD` filter it out (`starts.NOT_PLACED_RUN`, one condition more on the rows they already read).
  - Measured with `tests/platform/hub/capacity/test_work_start_timing.py`, before (the filter switched off in a scratch copy run with its own `src`) and after in turn, three runs each, 2026-12-21 on a 1-core work VM.
  - The fleet's count of waiting starts: before 0.3, 0.2, 0.3 ms, after 0.3, 0.3, 0.3 ms; the admission with grant (which reads `AHEAD`), slowest / median: before 102.0/49.4, 56.8/44.8, 48.4/44.0 ms, after 50.1/44.6, 57.0/46.2, 54.6/46.2 ms.
  - Over the bound: the first run before had one call of the admission with grant of 102.0 ms (median 49.4 ms), without the filter; it is recorded under [V23](#v23).
- What the stream adds to the device socket, at the same volume, each single one in a transaction of its own: the check of an end when it opens (`stream.admitted`, in a worker thread of the socket) slowest 0.2 and median 0.1; the count of a ticket's failed attempts (`store.failed_attempts`) 0.2 and 0.1.
- The record of a sign of a device for the lease's grace (`store.served`, on every heartbeat and `run.*` frame of the device socket and every request of placed runs) is in memory and makes no statement: slowest 6.2 µs in 100,000 calls on the same machine.
- The handling of one heartbeat on the open device socket (`on_heartbeat` timed whole, `tests/platform/hub/stream/test_ws_connect_timing.py`, among 2,000 further devices), base 4e3c4e1 against #1776 at 3ec02d8, the same test run on each in turn: 200 heartbeats per run, slowest and median in ms, base 5.2 / 2.1, 5.0 / 2.0, 5.4 / 2.1, #1776 4.7 / 2.2, 3.7 / 2.1, 7.3 / 2.1.
- The two do not differ beyond the spread of the runs (the record adds at most 6.2 µs); every heartbeat stays far under 100 ms.
- The device socket's opening before and after #1776 (`tests/platform/hub/stream/test_ws_connect_timing.py`, upgrade to `hello` among 2,000 further devices, 20 tries): base f04c6dc slowest 8.9 ms, #1776 slowest 8.1 ms - not slower.
- A slow or absent receiver holds up no call: in `tests/platform/hub/stream/test_run_stream.py`, a receiver that reads nothing (20 calls) and eight absent receivers at once (30 calls) left every `GET /v1/device/state` made meanwhile under 100 ms, measured from the request to its last byte.
- In the end-to-end runs that held their bound (`tests/platform/hub/stream/test_run_placed_end_to_end.py`, on the scene of that test, not at the volume above): `POST /v1/device/work-start` (kind `run`) slowest 21.0 ms, report 7.3 ms, `GET /v1/device/state` 52.3 ms.
- In those runs alone no request and no statement of these calls was over 100 ms; the one combined run whose first work start took 164.6 ms (above) is not among them.
- This says nothing of the volume runs, where the P1 findings over the bound (the caller's device state in 6 of 65 runs, 100.0 to 152.9 ms; the `COMMIT`s of 294.9 ms and 107.9 ms) and the `read_log` statement below stand as recorded.
- Over the bound and not explained, outside these calls: once in one of three earlier runs of the volume test, a statement of the hub's background task `read_log` (`agent_hub.audit.readwait.chain_all`, not changed by #1776, fed by the read audit of the device states) took 246.7 ms; it did not recur in the later runs.
  On 2026-12-22, in one of eight runs of the timing test of placed runs, its `SELECT max(id) FROM hub.audit_read_wait WHERE chained_seq IS NULL` (`agent_hub/audit/readwait.py`) took 105.4 ms once.
- Over the bound, outside these calls and not a route of #1776: on cc07ca4 one test of `tests/platform/hub/stream/test_run_placed_end_to_end.py` ended with the statement budget's report of a `SELECT seq, hash FROM hub.audit ORDER BY seq DESC LIMIT ?` of 103.1 ms under `POST /v1/orgs` in its setup (`agent_hub/audit/chain.py` `_append`), on a 1-core work VM; its cause is not known.
- A job is no call (ADR-1191 section 3), but that statement over 100 ms stays a finding to explain.
- Not measured: the cold page cache.
- Machine: a work VM with 1 core and 2 GiB, PostgreSQL 16 of Ubuntu 24.04 on the same VM; the verdict holds for that machine.
- Measured: 2026-12-19 by #1776 on its branch; #1776 kept these figures as a held entry named M59, M60, M61 and M62 in turn (develop gave those IDs to other entries first), and since its Review 2 they belong to this violation, named V59, V60 and V61 before #1890, #1851 and #2025 took those IDs on develop first.

## Held

A call held is a call measured per request with no request and no statement over 100 ms in any measurement recorded for it, on CI or a work VM, of its current code or an earlier one, on this scene or another (owner order of 2026-12-19); a recorded request or statement over 100 ms makes it a violation until a run of CI measures the call within the bound.
A call without such a request or statement holds only where it was measured at a volume like production's; a figure of the same call on another scene is named in its entry.
The volume test's scene leaves some tables empty; an entry that rests on it names the tables its call reads on no rows and the kind of read, and holds only where those reads are probes by a key, not ranges or whole-table reads.

### M4

- Call: `GET /v1/orgs/{org}/costs/value` (`period=30d&tasks=all`): 1,000 requests, median 30.9 ms, p99 46.9 ms, slowest 66.0 ms; the first request after a start 26.0 to 28.6 ms.
- Measured by #1300 (merged 2026-12-15).

### M5

- Call: `GET /v1/me/invitees`: the first request after a start 19.5 to 25.1 ms, after a new platform log entry 6.1 to 6.9 ms.
- Measured by #1300 (merged 2026-12-15); no series of warm requests.

### M9

- Call: `GET /v1/device/tasks/{task}/ci` (`limit=50`, newest page) of a task with 42,001 events, 2,001 of them `ci.check`, in a workgroup scope of 442,001 events, warm, on a work VM with PostgreSQL 16.
- The route through the in-process test client: 30 requests, median 8.5 ms, p95 10.4 ms, slowest 26.4 ms; 0 over 100 ms.
- Its statement (`agent_hub.device.ci.task_checks`): newest page median 2.7 ms, p95 3.2 ms, slowest 3.4 ms, an older page median 2.6 ms, slowest 3.2 ms, 50 each; the plan is a bitmap AND of `event_kind_ref` and `event_task` with a top-N sort, 669 buffers.
- Measured: 2026-12-16 by #1420, which adds the route.

### M10

- Call: `PUT /v1/device/tasks/{task}/modes/{mode}/driver`, beside 202,000 ended main sessions, 220,000 delivered monitor notices and 2,000 hosted orchestrators of other users (`tests/platform/hub/modes/test_driver_timing.py`).
- Measured 2026-12-16 for #1417 on one 4-core work VM, interleaved base 5f61542 (its merge base) and head, four rounds, 100 warm requests per path and run (a copy of `_measure` that keeps every request's duration), so 400 per path and side; p50, p95, p99 and slowest in ms; 0 of 1,600 over 100 ms.
- A mode with a device driver (the report kept): base 13.4, 16.6, 23.8, 28.4; head 12.4, 15.1, 19.0, 69.8.
- A mode without one (`auto_merge`): base, where it was kept, 13.5, 16.9, 31.0, 64.9; head, where it is refused `404` before any database statement (ADR-1417), 8.0, 9.0, 9.3, 12.6.

### M23

- Call: `GET /v1/platform/build-rules` (the newest version of every build rule): 100 requests, median 8.5 ms, p99 12.8 ms, slowest 14.3 ms; 0 of 100 over 100 ms.
- Volume: 201 rules in 2,100 versions (production holds a handful), 200 central secrets in 2,000 versions, 100,000 tasks, 1,000,000 audit rows.
- Measured: 2026-12-16 by #1397 at the hub, from the request handed to the application to the last byte, in the test `tests/platform/hub/central/test_build_rules_timing.py` on a work VM with 4 cores.
- #1632: the answer lists `published`, the newest image of every external rule (`agent_hub.centralbuilds.store.PUBLISHED_ROWS`), read through the partial index `central_build_published` of migration `20261218133619_central_build_external` (a bitmap scan of 1,000 published rows, never the whole table).
- #1632 volume: as above plus `hub.central_build` at V18's volume, 200 rules with 10,000 builds in 60,000 rows, 1,000 of them published with a digest and a tag (100 external rules).
- #1632 figures, 2026-12-18 on a work VM with 8 cores: 100 requests, median 5.51 ms, p99 7.61 ms, slowest 7.62 ms; 0 over 100 ms; `POST /v1/platform/build-rules` ([V45](#v45)) median 6.85 ms, slowest 10.55 ms at the same volume.
- #1632 on its head ab2dabdc with the measurement of [V45](#v45) (10 runs on the 10 ms flush disk, no other load): 1,000 requests, median per run 3.85 to 6.25 ms, slowest 32.01 ms; 0 over 100 ms.

### M37

- Call: `POST /v1/device/central-transfers/take` (the receiver took a value of the relay), at the volume of [V19](#v19), 300 requests per run.
- Measured: 2026-12-17 by #1507 with the timing test named in [V1](#v1), on a work VM with 4 cores, same base before and after.
- Plain disk: median 4.14 ms, p99 6.25 ms, slowest 8.11 ms with the nonce's flush; 3.68, 4.53 and 5.36 ms without it (the change #1499 brought); 0 over 100 ms.
- On a disk whose flush takes 10 ms: median 23.64 ms, p99 27.08 ms, slowest 37.70 ms with the nonce's flush; 13.85, 22.72 and 26.30 ms without it.
- The staging run 50105205581 of the same test failed on the other routes of the protocol ([V20](#v20)); this call's figures of that run were not in the part of its log read for #1507.

### M34

- Call: `GET /v1/workgroups/{wg}/merge-orders` (the 49 open orders and the newest 100 of 1,951 ended ones, `cut`): 200 requests, median 4.5 ms, p99 9.4 ms, slowest 10.5 ms; 0 of 200 over 100 ms.
- Volume: the core pull requests' timing scene (50 repositories with 1,000 pull requests each, about 303,000 task links) and 100,000 merge orders, 98,000 of other workgroups, 1,951 ended and 49 open ones of the measured workgroup (production holds a handful).
- Measured: 2026-12-16 by #1433 at the hub, from the request handed to the application to the last byte, in the test `tests/platform/hub/automerge/test_merge_orders_timing.py` on a work VM with 4 cores.
- The same test measured the pr-watch report and assignment of a candidate link, which read the covering order with every link (`orders.COVERING`): `POST /v1/device/pr-watch` slowest 12.6 ms, `GET /v1/device/pr-watch` slowest 7.3 ms.

### M40

- Calls: the pages of the deep link of a pull request (PR-DEEP-LINK), `GET /github/{owner}/{repo}/pull/{number}` and `GET /github/{owner}/{repo}/pull/{number}/all`, and the catch-all `GET /{rest:path}` for a spelling it answers with 200 (`/GitHub/…/PULL/1526/`, `DEEP_LINK`) and for another path below `/github/` it answers with 404.
- 200 warm requests per path after 20 not counted, two runs: the route 1.1 and 1.0 ms slowest, the sub-page 1.3 and 1.3 ms, the catch-all's 200 0.9 and 1.0 ms, its 404 0.8 and 0.9 ms; medians 0.5 to 0.6 ms; 0 of 1,600 over 100 ms.
- Each request reads `index.html` of the build and, on the catch-all, matches one regular expression; no statement.
- Measured: 2026-12-17 by #1527 at the hub, from the request handed to the application to the last byte (ADR-1191 section 2), in `test_the_pages_of_the_deep_link_answer_within_100_ms` of `tests/platform/hub/core/test_static_headers.py` on a work VM with 4 cores.
- Under the mixed device load of [V54](#v54) (2026-12-19, #1863), the 404 of the catch-all for two device paths without a route: 8,290 / 8,991 / 7,343 requests (runs 12 / 13 / 14), median 8.1 / 8.1 / 10.0 ms, p99 40.3 / 43.0 / 48.1 ms, slowest 76.8 / 84.2 / 91.5 ms, 0 over 100 ms.

### M42

- Call: `GET /v1/orgs/{org}/pull-overview` (ADR-1516): 200 requests, p95 3.3 ms, slowest 8.5 ms; 0 of 200 over 100 ms.
- Volume and measurement: as [V47](#v47).

### M64

- Call: `GET /v1/orgs/{org}/pulls/open-history` (ADR-1516 section 8), the history of the open pull requests, longest window of 30 days with all 1,440 slots.
- With `age` (ADR-1516 section 11, #2045) over 30 days of 1,440 slots and 40 person rows each, on a work VM of 1 core, `tests/platform/hub/pulls/routes/test_age_filter_timing.py`, 60 requests per read: slowest 67.6 ms alone and 49.2 ms with `person`; the longest statement of the reads 57.5 ms; 0 over 100 ms.
- Volume: 50 repositories with 1,000 pull requests each (45,000 open), half of the open ones linked to tasks of 20 people in 3 workgroups, the setting at 50 entries, and 30 days of snapshots with their 28,800 rows per person and workgroup.
- 100 requests each, slowest / median in ms: everyone 9.4 / 7.9, one person 17.4 / 9.6; 0 of 200 over 100 ms.
- The job `pulls.open_history` at the same volume, every statement of its pass: the counts (`overview.counts`) at most 3.3 ms, each page of 250 open pull requests with their responsible person (`history.PERSONS`) at most 2.8 ms.
- Measured: 2026-12-19 at the hub, from the request handed to the application to the last byte, in `tests/platform/hub/pulls/routes/test_open_history_timing.py` on a work VM with 2 cores and PostgreSQL 16; the test asserts every request and every statement within 100 ms.

### M70

- Calls of #1914 (ADR-1914): `GET /v1/platform/github-capacity?hours=168` and every pass of the job `github_budgets.hub_meter`.
- `GET /v1/platform/github-capacity/breakdown` (24 hours, top 25), measured with them, is the violation [V63](#v63): its earlier code went over 100 ms; its figures below share this entry's scene.
- `POST /v1/device/github-budgets` and its job `github_budgets.fold`, which folds the reports the route keeps, are the violation [V65](#v65): the route's earlier code went over 100 ms (below) and the fold's `COMMIT` did; the figures of the report below share this entry's scene, and [V65](#v65) lists every one over 100 ms.
- The report at its maximum, two forms, each run 100 times: 64 budgets, each with holds in every lane (192 audit and counter rows) and 200 sessions of the window, and a breakdown of 400 labels and 200 session counts in the whole report (the hub's bound per report) - spread over every budget, or in one budget (about 580 KB each, below the body bound of 1 MiB).
- Its request writes the words, the minutes, the windows and the kept report (`store.record`); the job `github_budgets.fold` deletes the reports it takes and writes the hours, the changes of the limit, the breakdown and the defects in one transaction, run in the test after each report until no report is left (ADR-1914 section 2b and gap G6).
- Volume: `hub.github_budget_hour` with 20 budgets of a year of hours (175,200 rows), `hub.github_budget_count` with 10 budgets of 30 days of minutes (432,000 rows), `hub.github_call_hour` with 20 budgets of 30 days at 300 labels an hour (4,320,000 rows), `hub.github_task_hour` with 20 tasks per budget and hour (288,000 rows), 300,000 audit rows.
- Four runs on #1914's head cd7eda0, median / p99 / slowest in ms; no request, pass or statement over 100 ms in any run; the capacity and breakdown routes (`capacity.py`, `breakdown.py`, `routes.py`) are unchanged since that head, the report and the fold changed after it and have their current figures under [V65](#v65), and the meter's pass changed and is measured again below:
  - report (200 requests a run): 21.48 / 29.41 / 39.92, 21.93 / 29.23 / 48.04, 22.22 / 33.59 / 56.44, 21.41 / 26.01 / 36.13;
  - capacity: 22.52 / 25.08 / 26.38, 23.13 / 25.48 / 28.06, 23.34 / 30.13 / 31.78, 22.45 / 25.39 / 27.18;
  - breakdown: 42.29 / 51.58 / 59.31, 42.62 / 48.49 / 68.54, 43.34 / 67.15 / 67.95, 42.17 / 57.64 / 60.75;
  - pass of `github_budgets.hub_meter`: 1.96 / 2.48 / 2.55, 2.31 / 2.73 / 2.79, 2.47 / 3.16 / 3.18, 2.09 / 2.76 / 2.85.
- On the meter's pass of 1fa1143 and the word rule of Review 2 of 0070dd5 (`tests/platform/hub/monitoring/test_github_hub_meter_timing.py`, same volume, 1-core work VM): pass of `github_budgets.hub_meter` 2.52 / 5.11 / 5.83 ms (median / p99 / slowest of 100 passes), none over 100 ms.
- Four runs on #1914's head c8a239f, whose request keeps a budget with the device's merged word of its window, median / p99 / slowest in ms, none over 100 ms:
  - report: 21.55 / 28.64 / 34.78, 22.29 / 26.55 / 35.32, 21.43 / 25.78 / 30.36, 22.00 / 29.42 / 34.09.
- On fffb43a, whose fold appended the audit rows of each report before folding the next, the report took 22.02 to 23.10 ms median and 33.57 to 49.45 ms slowest in four runs.
- A kept report row takes 1,853 bytes stored at production's shape (12 budgets, 36 labels, 12 session counts), 8,116 bytes with 360 labels and 16,882 bytes at the contract's maximum (`pg_column_size` of the row, jsonb compressed); since the owner's decision of 2026-12-22 (ADR-1914 gap G6) the fold deletes each row in the pass that folds it, so the table holds only the reports not folded yet.
- Before the fold, the report wrote the hours, the changes of the limit, the breakdown and the defects in its request: on 2ea9666 its slowest of four runs were 151.31, 72.88, 64.86 and 59.48 ms (median about 52 ms), one request of 800 over the bound, so that work left the request.
- The report writes the minutes and windows of all its budgets in one statement each: with one statement per budget for everything (head fac9a7e) a rerun of the same test took 69.30 / 83.98 / 107.89 ms, over the bound.
- Pipeline mode for the report's statements was measured and left out: single reports stalled to 106 to 139 ms in three runs.
- A report's breakdown of 3,200 labels in one statement took 126 ms, and as one statement per budget the report took 220 to 500 ms, so a report carries at most 400 labels and 200 session counts in all its budgets.
- An earlier breakdown over 168 hours took 271.2 ms in its first, cold statement (the outcomes over 50,400 rows), so the breakdown covers at most 24 hours.
- Measured: 2026-12-21 at the hub, from the request handed to the application to the last byte, in one test file on a work VM with 1 core and PostgreSQL 16; the test asserts every request and the suite's guard every statement within 100 ms.
- Since 2026-12-22 one timing file per path, each seeding the same volume of the tables its path reads or writes (`tests/platform/hub/monitoring/github_capacity_volume.py`), so each stays within the part budget of 180 s and pytest's limit per test:
  - `test_github_capacity_read_timing.py` (capacity; seeds the hours), `test_github_breakdown_read_timing.py` (breakdown; the hours, calls and tasks), `test_github_budgets_report_timing.py` (report; the minutes), `test_github_budgets_fold_timing.py` (fold pass and audit lock; the hours, calls, tasks and audit rows) and `test_github_hub_meter_timing.py` (hub meter pass; the hours and audit rows);
  - each file checks the first answer of its route against the contract and skips the client's check for the others, outside the measure as before;
  - `hub.github_call_hour` is seeded with its CHECK constraints added back `NOT VALID` after the seed, since their patterns took 91 to 93 s of the 1-core work VM for the 4.3 million rows; every row the hub writes is still checked.
- Two runs per file on 2026-12-22 (the split on #1914's head 12a0c96), serial under coverage on a work VM with 1 core, median / p99 / slowest in ms, none over 100 ms:
  - capacity: 31.20 / 41.95 / 42.81, 30.87 / 32.53 / 46.12;
  - breakdown: 48.46 / 65.93 / 86.79, 43.58 / 48.13 / 65.78;
  - report: 27.17 / 41.54 / 50.64, 25.64 / 37.28 / 46.10;
  - hub meter pass: 3.75 / 4.71 / 7.70, 3.62 / 7.61 / 9.54.
- With the deletion of gap G6 (owner's decision of 2026-12-22), the report, serial under coverage on the 1-core work VM, median / p99 / slowest in ms: 28.13 / 43.07 / 59.74 (one run with 32 reports per fold pass), then 24.88 / 35.75 / 52.77 and 25.86 / 34.67 / 35.78 (8 reports and a work of 250 per pass, 9275c94); all passed.
- `POST /v1/device/outbox` (open in ADR-1191 sections 5 and 6) with one `session_wait` of `cause: github_quota` that names a new end: #1914 adds the counter upsert `defects.COUNT` and one append of the audit row `github.quota_wait` (`defects.session_wait`).
- Measured in `tests/platform/hub/outbox/test_session_wait_timing.py` with 300,000 audit rows, 100 pushes each after a warm one, median / p99 / slowest in ms on 2ea9666, two runs: with the defect 8.17 / 15.26 / 18.40 and 7.83 / 13.16 / 18.87; before (develop's handler, the defect left out) 6.80 / 8.47 / 8.62 and 6.47 / 10.50 / 13.60; none over 100 ms.

### M46

- Call: `GET /v1/health/subscriptions` (HEALTH-SUBSCRIPTIONS), the count of one organization's subscriptions that wait for their owner, for the internal monitor with its bearer token.
- The request runs no database statement: it reads the state the job `health.subscription_state` stored in the process (ADR-1191 section 4).
- 24 requests at the hub, 12 answered `200` with the token and 12 refused `401` without it: largest 1.55 ms, mean 0.55 ms, 0 over 100 ms, 0 statements owned by the request.
- Context, not a request: the job at 1000 subscriptions released to one organization (named and pooled, 322 waiting) and granted token files runs 11 statements per run, the longest 2.3 ms (`released_in`); the whole computation took a median of 20.6 ms and at most 89.0 ms over 30 runs, in a background job.
- Measured: 2026-12-18 by #1575 at the hub (`agent_hub.http.timing`, from the request handed to the application to the last byte, ADR-1191 section 2) on a work VM with 4 cores.
- The test `test_route_answers_within_100_ms_without_a_statement` of `tests/platform/hub/core/test_health_subscriptions_route.py` asserts the bound and no statement on every run; the job figures come from a run of the job at that volume that this pull request does not keep.

### M47

- Call: `GET /platform/fleet/work-starts`, the page of the web client with every device with central work starts of the platform overview (WORK-DISK, `06-web.md` §7.6), one route of `SPA_ROUTES`.
- 200 warm requests after 20 not counted, two runs: slowest 3.0 and 0.5 ms, p99 0.8 and 0.5 ms, median 0.4 and 0.4 ms; 0 of 400 over 100 ms.
- Each request reads `index.html` of the build; no statement.
- Measured: 2026-12-18 by #1605 at the hub, from the request handed to the application to the last byte (ADR-1191 section 2), in `test_the_page_of_the_central_work_starts_answers_within_100_ms` of `tests/platform/hub/core/test_static_headers.py` on a work VM with 4 cores and PostgreSQL 16.

### M48

- Call: the page of the full list of a task's children (WM-08), `GET /o/{org}/t/{task}/children`, a route of `SPA_ROUTES` since #1604.
- 200 warm requests after 20 not counted, two runs: slowest 0.4 and 0.4 ms, p99 0.4 and 0.4 ms, median 0.3 and 0.3 ms; 0 of 400 over 100 ms.
- Each request reads `index.html` of the build; no statement.
- Measured: 2026-12-18 by #1604 at the hub, from the request handed to the application to the last byte (ADR-1191 section 2), in `test_the_page_of_a_tasks_children_answers_within_100_ms` of `tests/platform/hub/core/test_static_headers.py` on a work VM with 4 cores (aarch64); the ID is M48 since #1605 took M47 first.

### M49

- Calls: the eight routes of merge grants, merge requests and the merge freeze (ADR-1660), 200 requests each after 20 warm ones, slowest / p99 / median in ms; 0 of 2,000 over 100 ms.
- `GET /v1/workgroups/{wg}/merge-requests` (the 500 live requests, the list's cap, and the newest 100 of 1,901 ended ones, `cut`): 7.2 / 6.0 / 4.9.
- `POST /v1/workgroups/{wg}/merge-requests`: a new request with its audit row 4.1 / 3.7 / 3.0; the repetition with the same key (unchanged) 2.6 / 2.5 / 2.2.
- `POST /v1/workgroups/{wg}/merge-requests/{request}/cancel` (a queued request, with its audit row): 3.2 / 3.2 / 2.8.
- `GET /v1/workgroups/{wg}/merge-grants` (199 open and the newest 100 revoked grants): 5.5 / 4.3 / 2.9.
- `POST /v1/workgroups/{wg}/merge-grants`: a new grant with its audit row 3.9 / 3.6 / 2.9; the same open grant again 2.8 / 2.7 / 2.3.
- `POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke` (with its audit row): 3.2 / 3.1 / 2.7.
- `GET /v1/orgs/{org}/merge-freeze`: 2.3 / 2.2 / 1.8; `PUT /v1/orgs/{org}/merge-freeze` (a freeze with its audit row): 3.3 / 3.2 / 2.6.
- Volume: the core pull requests' timing scene (50 repositories with 1,000 pull requests each, about 303,000 task links), 1,000 pull requests of `dfxswiss/agent` linked to the measured task, 100,401 merge requests (98,000 of other workgroups, 500 live of the measured one) and 10,298 merge grants (10,000 of other workgroups).
- Measured: 2026-12-18 by #1660 at the hub, from the request handed to the application to the last byte, in the test `tests/platform/hub/merging/test_merging_timing.py` on a work VM with 4 cores and PostgreSQL 16.
- Since #1687 the writes of grants and the freeze also check the merge manager, and the two reads answer `can_manage`; the same test on #1687's head, on a work VM with 2 cores: slowest 11.3 ms (a new grant), every other route at most 7.7 ms.
- Since #1682 a new request is pinned to `mergepolicy.engine.VERSION`, writes the index `merge_request_next`, and a cancel of a request that waits in its base's merge queue marks it; the same test on a work VM with 4 cores, slowest / p99 / median in ms over 200 requests after 20 warm ones, at 4607483 (before #1729).
- `GET .../merge-requests` 16.1 / 14.9 / 4.8; a new request 4.5 / 3.8 / 3.1; its repetition 2.6 / 2.6 / 2.3; the cancel of a queued request 3.8 / 3.5 / 2.9; the cancel of an enqueued request 7.9 / 5.6 / 2.8.
- `GET .../merge-grants` 3.7 / 3.4 / 3.0; a new grant 4.0 / 3.4 / 2.9; the same grant again 2.8 / 2.8 / 2.3; a revoke 3.4 / 3.4 / 2.8; `GET` and `PUT` of the freeze 2.5 / 2.3 / 1.9 and 4.7 / 3.9 / 3.0.
- At 59b77cb, #1682 with develop's #1729 (a read without a lock, then the lock and a second read for a change): `GET .../merge-requests` 10.7 / 9.8 / 4.9; a new request 4.3 / 3.8 / 3.1; its repetition 2.9 / 2.9 / 2.3; the cancel of a queued request 4.2 / 4.2 / 3.3; the cancel of an enqueued request 4.2 / 4.2 / 3.1; the cancel of an ended request 2.9 / 2.7 / 2.1.
- At 59b77cb as well: `GET .../merge-grants` 4.2 / 4.1 / 3.2; a new grant 4.2 / 4.2 / 3.1; the same grant again 3.2 / 2.9 / 2.3; a revoke 5.8 / 5.1 / 3.1 and the revoke of a revoked grant 3.0 / 2.8 / 2.2; `GET` and `PUT` of the freeze 2.4 / 2.4 / 1.9 and 4.2 / 3.6 / 2.9, the same freeze again 3.6 / 2.9 / 2.1.
- Since #1729 the cancel of a queued request and the revoke of an open grant are the violation [V22](#v22) (requests over 100 ms on GitHub's runners on develop 82805c81); their repetitions are measured below, and both routes stay the violation [V22](#v22).
- A repetition that changes nothing still wrote: the cancel of an ended request, the revoke of a revoked grant and a freeze with the state it has took their row `FOR UPDATE` before they found nothing to change, a durable commit of a row lock alone.
- #1729 answers them from a read without a lock; only a change is locked and read again (one statement more for it), so a row changed between the two reads is kept.
- Before and after #1729 (the test's rows `(repeated)` and `(unchanged)`), durable commits, WAL (median), statements and slowest / p99 / median in ms follow.
- Cancel of an ended request: 1 → 0, 520 → 0 B, 13 to 14 → 13 to 14, 6.2 / 5.3 / 3.0 → 4.8 / 4.7 / 2.7.
- Revoke of a revoked grant: 1 → 0, 520 → 0 B, 15 to 16 → 15 to 16, 4.2 / 4.2 / 3.0 → 6.5 / 5.9 / 2.8.
- The same freeze again: 1 → 0, 520 → 0 B, 13 to 14 → 13 to 14, 5.3 / 5.3 / 3.4 → 4.8 / 4.7 / 2.9.
  The changing calls keep their one commit and WAL, with one statement more: cancel 9.4 / 7.1 / 4.5 → 6.9 / 6.8 / 4.1, revoke 6.1 / 6.0 / 4.1 → 6.8 / 6.7 / 4.2, freeze 7.0 / 6.8 / 4.5 → 9.2 / 8.2 / 4.7.

### M54

- Call: `PUT /v1/device/credentials/{owner}/{kind}`: the next version of the owner's second program's subscription by the device answering the owner's `program.login`, a block of the family's key ended, through the hub's application, 20 calls, the slowest named.
- Since #1496 the route ends the used-up marks of the own key before the write's audit rows, unless the write is a renewal of the stored login.
- Volume: as [V48](#v48) without the namings.
- Base 250e7d1: 17.5 ms; #1496 at 567982f: 17.0 ms.
- Since 7e3a246 the route's only added work is the lock of the owner's principal in `occasions.new_version`, 0.9 ms with a mark to end, a lock the write takes next anyway (`records.put_record`).
- Measured: 2026-12-17 by #1496 on a 4-core work VM with PostgreSQL 16, `tests/platform/hub/credentials/test_program_login_store_timing.py`.

### M55

- Call: `POST /v1/me/credentials/rotate`: the rotation of every record of the owner to the next epoch, through the hub's application from the request to the last byte, 20 calls, the slowest named.
- Since #1496 the rotation keeps the upload naming of the owner's primary record made since its last version current (`records._NAMED_SINCE`), so a later upload of the same account still counts as the same login; since fbfa3a8 it leaves the namings of further records as they are, and a rotation chosen as a deadlock victim runs once more.
- Volume: as [V48](#v48), with a naming of every record of the owner as well.
- Base b4b17bf: 17.5 ms; #1496 at f1ce39f: 18.1 and 21.1 ms, at 7e3a246: 23.8 ms, with `seen_at` never moved back (`GREATEST`): 24.9 ms; the statement `_NAMED_SINCE` alone 0.4 and 0.5 ms (f1ce39f), 0.5 ms with `GREATEST`.
- #1496 at bc107c7, the seeded tables quieted before the timed calls: 23.0 ms; `_NAMED_SINCE` alone 0.5 ms (2026-12-18, a 2-core work VM).
- #1496 at fbfa3a8, `_NAMED_SINCE` on the primary record's upload naming only, after `quiet`: 20.5 ms; `_NAMED_SINCE` alone 0.3 ms (2026-12-18, a 1-core work VM).
- Measured: 2026-12-18 by #1496 on a 4-core work VM with PostgreSQL 16, `tests/platform/hub/credentials/test_own_login_store_timing.py`.

### M57

- Call: `GET /v1/orgs/{org}/pr-intents` (ADR-1661, #1754, `agent_hub.prflow.view`), as an admin and as a member, 200 requests each after 20 warm ones, slowest / p99 / median in ms; 0 of 400 over 100 ms.
- The statement after the right's check reads the organization's newest 201 intents along `core_pull_intent_org_recorded (org_id, recorded_at DESC, id DESC)` (hub migration `20261219082502_core_pull_intent_org_recorded`), each run's outcome along `core_pull_intent_run_key` and the repository's name from `hub.core_repo`.
- The route never prepares it (`view.read`, `prepare=False`), so PostgreSQL plans each execution with the organization's value; a forced generic plan walks `core_pull_intent_recorded` backwards across the other organizations' newer intents.
- Volume: 50,000 intents, 30,000 of the measured organization (the oldest) and 20,000 newer ones of 8 other organizations; every second one `live` with its claim, about three in four of those with an outcome as well (25,000 claims and about 18,700 outcomes).
- Every figure below is the largest of the three runs of the test with this volume (the before figures of two of them).
- Calls: admin 4.6 / 4.1 / 3.3, member 7.6 / 7.4 / 3.2.
- Statement, slowest of the first 5 executions on a new connection and of the 15 after them: without column statistics 5.7 / 3.6 (a bitmap read of the organization's rows and a sort), analyzed 2.0 / 0.9 (the index in its order); the forced generic plan 2.2.
- Before, without the new index (analyzed): 2.3 / 1.1 along `core_pull_intent_recorded`, which walks the other organizations' 20,000 newer intents first and grows with them.
- Measured: 2026-12-19 by #1754 at the hub, from the request handed to the application to the last byte (ADR-1191 section 2), in `tests/platform/hub/merging/test_pr_intents_timing.py` on a work VM with 4 cores and PostgreSQL 16.

### M52

- Since #1762 the appointment and the end of a merge manager are the violation [V53](#v53) (a commit of 115.5 ms in a run of #1755, and over 100 ms behind the audit lock on a delayed disk); `GET /v1/orgs/{org}/merge-managers` holds.
- #1762 measures the end of an ended manager as well, 200 calls after 20 warm ones at 2,000,000 audit rows: 7.7 / 7.6 / 4.2 and 4.4 / 4.3 / 2.6 in two runs.
- Calls: the three routes of the merge managers and `GET /v1/orgs/{org}/audit` with the filter `target` (ADR-1660, owner decision of 2026-12-18), 200 requests each after 20 warm ones, slowest / p99 / median in ms; 0 of 1,600 over 100 ms.
- The read of the audit is since #1745 the violation [V49](#v49) by its figures over 100 ms below (before #1709); this entry holds for `GET /v1/orgs/{org}/merge-managers` only, the appointment and the end are the violation [V53](#v53) since #1762.
- `GET /v1/orgs/{org}/merge-managers` (98 live and the newest 100 of 1,000 ended managers, `cut`): admin 14.3 / 12.4 / 4.0, member 5.6 / 5.3 / 3.9.
- `POST /v1/orgs/{org}/merge-managers`: a new manager with its audit row 7.8 / 7.0 / 4.5; the same live manager again 5.5 / 5.4 / 4.0.
- `POST /v1/orgs/{org}/merge-managers/{manager}/end` (with its audit row): 49.9 / 10.5 / 3.3, the slowest a single outlier.
- `GET /v1/orgs/{org}/audit?target=` (400 rows of the target among 1,000,000 rows of the organization, pages of 50 and 200): admin 4.8 / 4.7 / 3.1; with `action` and `wg` 4.9 / 4.2 / 3.1; a member 5.2 / 5.2 / 3.4.
- Since #1755 the cold first call of the read is part of [V49](#v49) (a first execution of 422 ms), and a list with `target` reads at most 250 of the target's newest rows (`TARGET_SCAN`): the page stops at `limit + 1` rows, and the window's size is read only behind a short page (figures in [V49](#v49)); the figures of the read above stay as measured.
- A timing run of #1755 at 2,000,000 audit rows named one `COMMIT` of `POST /v1/orgs/{org}/merge-managers/{manager}/end` at 115.5 ms, right after the seed's 3 GB of WAL; that figure and the routes of the merge managers it concerns are since #1762 the violation [V53](#v53), so this entry does not hold for that route.
- Volume: 21,099 merge managers (20,000 of other organizations) and 1,000,000 audit rows of the measured organization over 50,001 targets.
- Measured: 2026-12-18 by #1687 at the hub, from the request handed to the application to the last byte, in the test `tests/platform/hub/merging/test_merge_managers_timing.py` on a work VM with 2 cores and PostgreSQL 16.
- Review 2 of #1687 measured 197 to 206 ms for the target filter combined with another filter (`?target=<org>&action=org.merge_freeze`, 1,000,000 rows of one target among 9,000,000): the read walked every row of the target through `audit_org_target`.
- Since #1709 a list with `target` reads at most `agent_hub.audit.query.TARGET_SCAN` (2,000) of the target's newest rows per request and filters only them; a page the window does not fill names where the next one goes on.
- Review 2 of #1709 found that window ordered by `seq DESC` walking `audit_pkey` backwards over another organization's newest 1,200,000 rows (97 to 257 ms, until a generic plan took the index after about ten executions).
- The window now orders by `(- seq)`, which only `audit_org_target_newest` and, for a leaf action, `audit_org_target_action_newest` return (migration `20261218203702_audit_target_action`).
- Each index serves only its own window: `audit_org_target_newest` holds `seq > 0`, which only the window of a target alone states, and `audit_org_target_action_newest` `action IS NOT NULL`, which only `action = $n` proves (Review 2 of #1709 at 8f5acd5: before them a generic plan of a leaf's window took the first index).
- A cursor above 2^53 - 1 (`query.SEQ_MAX`, canonical JSON's largest integer) is `400 request_invalid`, and every cursor bound is cast `::bigint`.
- The test asserts that index and no `audit_pkey` in the forced custom and the forced generic plan (`EXPLAIN EXECUTE` with the real parameters) of 20 real statements, without column statistics (no ANALYZE, autovacuum held) and analyzed, and times each in both states.
- The 20 statements: the 12 combinations as an admin's first page; behind a cursor deep in the organization's dense target the target alone, with the group `org` and with the leaf `org.merge_freeze`; a member's statement with the member clause for the organization's target, the merge request's target with `wg`, and the group behind the deep cursor; the largest cursor alone and with the leaf.
- Volume: `AGENT_HUB_AUDIT_TIMING_VOLUME=production`, 11,800,000 audit rows: the newest 1,180,000 of another organization, a quarter of the rest of a third one, the measured organization's own target on every odd row of the rest (its dense target, one in 20,000 `org.merge_freeze`), a merge request's target scattered over the range (400 rows), the rest over 50,000 targets.
- Beside them 21,097 merge managers: 20,000 of other organizations, 97 live and 1,000 ended in the measured organization, which the run brings to 99 live.
- Statements, the slowest of the first 5 executions on a new connection (custom plans) and of the 15 after them (prepared), in ms, before (`AGENT_HUB_AUDIT_TIMING_BASE=1`: the base's plain statement over `audit_org_target`) and after (the window).
- Before, first pages: the organization's target alone 206.2 / 193.1, with the leaf 540.3 / 547.3, with the group 529.3 / 533.9, with `wg` 4.6 / 184.4; every other combination at most 1.7 / 0.7.
- Before, deep cursor: with the group 657.7 / 514.4, with the leaf 497.6 / 552.2, the target alone 1.6 / 0.8; the largest cursor 208.2 / 192.4, with the leaf 558.8 / 554.6.
- Before, member: the organization's target 2,053.7 / 2,008.9, the group behind the deep cursor 351.3 / 615.2, the merge request's target with `wg` 3.3 / 0.9.
- After, without statistics: every one of the 20 at most 5.6 / 2.2 (the leaf's first page 5.6 / 1.2).
- After, analyzed: every one of the 20 at most 4.3 / 2.3 (deep cursor at most 4.2 / 2.0, member at most 3.2 / 1.6, largest cursor at most 3.3 / 2.2); 0 of 800 executions over 100 ms.
- Calls, 200 each after 20 warm ones, slowest / p99 / median in ms: 12 first pages as an admin at most 6.6 / 5.9 / 4.7, 2 as a member at most 4.6 / 4.6 / 3.7, next pages (`before` the deep cursor) as an admin at most 6.4 / 6.4 / 4.8 and as a member 5.7 / 5.3 / 3.5.
- The merge-manager routes in the same run at most 5.4 / 5.4 / 4.0; 0 of 4,600 calls over 100 ms.
- The committed default (`CI_AUDIT_ROWS`, 2,000,000 rows, 8 cores): before up to 357.8 ms (the member's organization target), after at most 4.7 ms per statement without statistics, 4.3 analyzed, and 7.1 ms per call.
- Measured: 2026-12-18 by #1709 at the hub, from the request handed to the application to the last byte (ADR-1191 section 2), in `tests/platform/hub/merging/test_merge_managers_timing.py` on a work VM with 8 cores and PostgreSQL 16.

### M56

- Calls of #1608 (the design DFX Work): `GET /v1/orgs/{org}/tasks/counts` and `GET /v1/me/tasks/counts`, each without a filter, with `work_state` set to each of `merge`, `waiting`, `working`, `noagent` and `done`, and with `people=1`.
- Also `GET /v1/workgroups/{wg}/tasks` (`limit=50`) with `work_state` set to each of the five and with `done_today=UTC`; its row stays the violation [V16](#v16), which these figures do not decide.
- Measured on the code of head 4907dec; the figures of head 673963a that this entry carried before are replaced, and the two named below are kept for the comparison.
- The statements #1608 changes: the counters' one grouped read of the tasks and their attention records, with the new column `fresh` (`agent_hub.tasks.read._counted`).
- The read of `people`, with the join of `hub.task_attention` and its five counts per task state (`agent_hub.tasks.people.PEOPLE_SQL`); since 4907dec it counts per subject first and looks up the agent once per subject, not once per task.
- The list's filters `work_state` (`work_state_clause` in an `EXISTS`) and `done_today` (`DONE_SINCE_SQL`, `agent_hub.tasks.read.TicketFilter.clauses`); since 4907dec `done_today` reads the IDs of the workgroup's tasks closed since the instant first (`t.id = ANY(ARRAY(...))` over `task_attention_wg`).
- The filter `work_state` of the counters adds no statement: `count_tasks` applies it to the grouped rows in the process.
- Method: ADR-1191 sections 1 to 3 and 6, as M26 (now in [V60](#v60)).
- Measure: the hub's own recording (`agent_hub.http.timing`, a fresh recording per request), the route's request and its longest owned statement.
- The database was quieted first as `tests/platform/hub/quiet.py` does (`VACUUM (ANALYZE)` of the seeded tables, no autovacuum worker, `CHECKPOINT`), and autovacuum stayed off during the measurement.
- The hub froze its start objects (`freeze_start_heap`, ADR-1300) right before the timed requests; every 200 requests, outside the timed request, the test process's objects were collected and frozen.
- Cells: 1,000 warm requests of each of the 20 cells, cell by cell, then 20 of each on fresh connections (every idle connection of the hub's pool of production's size closed and replaced, as the volume test does).
- Every request counted, the first five of each cell included.
- Volume: 40,000 tasks in one workgroup of the reader's organization, as M26 (now in [V60](#v60)), each with its attention record, seeded in SQL from a task the hub built.
- Of them 70 % closed (39 of them today), 10 % to do, 5 % idle with a result, 4 % with a question, 2 % waiting for their merge, 4 % working, 3 % failed and 2 % assigned to a person; three responsible people.
- The kinds are interleaved (the n-th seeded task has the kind of n modulo 1,000), and the 39 newest closed tasks are the ones closed today.
- `/v1/orgs/{org}/tasks/counts`, warm: without a filter median 11.9 ms, slowest 18.4 ms; with `work_state` medians 11.9 to 12.4 ms, slowest 14.8 to 17.6 ms; with `people=1` median 18.4 ms, slowest 25.7 ms.
- `/v1/me/tasks/counts`, warm: without a filter median 12.4 ms, slowest 18.1 ms; with `work_state` medians 11.9 to 12.5 ms, slowest 16.3 to 17.8 ms; with `people=1` median 18.4 ms, slowest 24.3 ms.
- The list, warm: with `work_state` medians 4.7 to 5.2 ms, slowest 5.8 to 8.5 ms; with `done_today=UTC` (39 rows) median 3.9 ms, slowest 5.7 ms.
- Fresh connections: the counters medians 15.5 to 19.2 ms, slowest 25.8 ms; with `people=1` medians 24.5 and 25.6 ms, slowest 27.9 ms; the list medians 11.7 to 13.5 ms, slowest 17.5 ms.
- The first five requests of each cell: the counters 11.9 to 17.0 ms, with `people=1` 18.4 to 20.3 ms, the list 4.3 to 8.5 ms.
- 0 of 20,000 warm and 0 of 400 fresh requests over 100 ms, and no statement over 100 ms.
- The longest statement 16.6 ms (the counters' grouped read, on a fresh connection), warm 14.6 ms; of `people` 9.0 ms; the list's read at most 2.2 ms, with `done_today` 0.8 ms.
- Second volume: 100,000 tasks in the same proportions and layout (99 closed today, the page of 50 full), the same method and cells.
- `/v1/orgs/{org}/tasks/counts`, warm: without a filter median 20.0 ms, slowest 31.1 ms; with `work_state` medians 20.1 to 20.4 ms, slowest 25.3 to 28.0 ms; with `people=1` median 32.3 ms, slowest 41.4 ms.
- `/v1/me/tasks/counts`, warm: without a filter median 20.4 ms, slowest 26.6 ms; with `work_state` medians 20.4 to 20.5 ms, slowest 26.7 to 27.2 ms; with `people=1` median 32.4 ms, slowest 41.6 ms.
- The list, warm: with `work_state` medians 4.7 to 6.3 ms, slowest 6.4 to 10.0 ms; with `done_today=UTC` median 4.6 ms, slowest 7.9 ms.
- Fresh connections: the counters medians 23.0 to 24.1 ms, slowest 29.5 ms; with `people=1` medians 35.5 and 36.7 ms, slowest 39.6 ms; the list medians 10.4 to 13.0 ms, slowest 14.8 ms.
- The first five requests of each cell: the counters 19.8 to 25.2 ms, with `people=1` 32.5 to 34.6 ms, the list 4.7 to 10.0 ms.
- 0 of 20,000 warm and 0 of 400 fresh requests over 100 ms, and no statement over 100 ms.
- The longest statement 27.1 ms (the counters' grouped read, warm); of `people` 16.2 ms; the list's read at most 3.3 ms, with `done_today` 1.0 ms.
- `done_today` and the plan of a prepared statement: from the sixth request on a connection psycopg prepares the list's read, and PostgreSQL may take its generic plan.
- On head 673963a that generic plan walked every task of the workgroup along `task_wg` (19.6 ms at 40,000 tasks).
- On 4907dec both plans read the IDs closed since the instant over `task_attention_wg` and then the tasks by their primary key (`EXPLAIN ANALYZE` of the prepared read with `plan_cache_mode`, median of five runs each).
- At 40,000 tasks the generic plan took 0.22 ms and the plan for the instant 0.21 ms; at 100,000 tasks 0.31 ms and 0.29 ms.
- The statement of `people` against the base's (`develop` 2fd7533, without the join and the five counts), at 100,000 tasks, 200 runs each in two rounds on the hub's pool: base median 14.64 and 14.75 ms, head 11.35 and 11.41 ms (on head 673963a 28.8 ms).
- JIT: the base's estimated cost (248,296) passes `jit_above_cost` (100,000), and its plan compiles (JIT 3.4 to 3.7 ms of 17.6 to 18.0 ms in `EXPLAIN ANALYZE`); the head's estimate is 8,478 and uses no JIT (13.6 to 13.8 ms).
- At 40,000 tasks the same probe: base median 7.88 and 7.86 ms (with JIT, estimate 100,902), head 6.28 and 6.27 ms (no JIT).
- The order of the tasks matters for the list with `work_state=done`: a first pair of runs on the same head seeded the kinds in blocks, every open task newer than every closed one.
- There that cell took a median of 9.5 ms (slowest 13.0 ms, its read 6.2 ms) at 40,000 tasks and 18.5 ms (slowest 23.6 ms, its read 17.6 ms) at 100,000 tasks, because the newest closed tasks lie behind every open task in the list's order.
- The other cells' medians of those runs lay within 2 ms of the figures above, and 0 of their 40,800 requests went over 100 ms.
- Machine baseline through the hub's pool, in the runs above: `SELECT 1` median 0.06 ms, slowest 0.51 and 0.49 ms; one task by its primary key median 0.07 ms, slowest 0.47 and 0.51 ms.
- Read on no rows: per listed task the tables [V16](#v16) names (`pr_link`, `task_key`, `task_mode`, `monitor`, `work_log`), and `hub.agent` in `PEOPLE_SQL`; all are probes by a key.
- Not measured: a workgroup above 100,000 tasks, and the cold page cache of the operating system.
- Machine: a work VM with 4 cores and 8 GiB (aarch64), PostgreSQL 16.16 in Docker; the verdict holds for that machine.
- Measured: 2026-12-18 by #1608 on head 4907dec, with a measuring test outside the repository on a scene seeded in SQL; #1608 named it M53 (#1660 had taken M49, #1668 M50, #1663 M51 and #1687 M52 first), which #1734 had given to [M53](#m53) first; the ID is M56 since #1745.

### M53

- Call: the read of the UI health counters by platform operators, `GET /v1/platform/ui-health` (`agent_hub.telemetry.store.rows`), since #1733; the reports it sums are the violation [V35](#v35).
- #1733 added it to M50 beside `POST /v1/telemetry/ui`; since #1734 the report is the violation V35 and the read holds here, because no request or statement of the read over 100 ms is recorded.
- It sums the 8 slots of every day, version and view (`hub.ui_health_slot`) with the rows of `hub.ui_health_daily`.
- Volume: `hub.ui_health_slot` with every slot of every view of the 1,095 days beside `hub.ui_health_daily` (928,560 and 116,070 rows), `tests/platform/hub/telemetry/test_ui_report_timing.py`.
- On a disk that delays each write by 5 ms, 20 requests each, two runs: 7 days slowest 14.9 and 15.6 ms, median 3.8 and 3.9; 90 days slowest 39.6 and 42.6 ms, median 28.1 and 28.8; no `hub.statement` line.
- On the same VM without the delay: 7 days slowest 5.6 ms, median 3.9; 90 days slowest 30.1 ms, median 28.0.
- 16 slots instead of 8 read 90 days in up to 69.7 ms, so the table has 8.
- Measured: 2026-12-19 by #1733 at the hub with the timer of the auto-fix timing test around the app's whole ASGI stack (ADR-1191 section 2), PostgreSQL 16 in Docker on 127.0.0.1:55432 (and 55433 for the delayed disk), on a work VM with 4 cores; CI has not reported a figure of it.

### M58

- Calls: `GET /v1/me` with the count of a person's open model access decisions (`access_decisions`, one indexed statement of `hub.access_pending`) and `POST /v1/tasks/{task}/model-consent`, which since #1673 writes one open row of `hub.access_pending` and leaves the decision to the notification worker after the answer.
- Volume: that of [V25](#v25), `tests/platform/hub/urgency/test_timing.py` and `test_timing_held.py`: 200,000 sessions, 100,000 ended holds and 20 further subscriptions with a reading each.
- Median and slowest of 30 requests in ms, two rounds each, "nothing held / every session held".
- `GET /v1/me` (head only): 4.7, 5.3 and 4.8, 5.9 / 4.6, 5.6 and 4.7, 6.0.
- Consent (one session): base e3dc522 8.7, 10.5 and 10.9, 14.0 / 9.5, 11.2 and 11.4, 13.6; head 11.0, 13.2 and 11.2, 14.0 / 11.2, 14.1 and 11.0, 13.3.
- No request or statement of either call over 100 ms is recorded; the worker's statements after a consent are bound with those of [V25](#v25).
- Measured: 2026-12-18 by #1673 with the client as the tests measure (an upper bound of ADR-1191 section 2), on one work VM with 4 cores (aarch64) and PostgreSQL 16; CI has not reported a figure of them.
- #1673 named it M57, which #1754, merged beside it, gave to `GET /v1/orgs/{org}/pr-intents` (named M57 in ADR-1661 and the API specification as well); the ID is M58 since #1768.

### M59

- Calls: `PUT /v1/github-identities/{id}/installation` (ADR-1759 section 1, the organization's choice of the installation of its record's App) and `PUT /v1/github-identities/{id}` with the same App, whose upsert of `hub.github_app` #1759 changed (`records._store_app` keeps the choice of the same App).
- Volume: 50,000 company records of other organizations, each holding the App with a chosen installation.
- `PUT .../installation`, 200 calls after 20 warm ones, slowest / p99 / median in ms: a changed choice with its audit row 4.3 / 3.5 / 2.5, the same choice again 3.9 / 3.2 / 2.1; every statement of it at most 4.0 ms (the hub's own figures under the route).
- `PUT /v1/github-identities/{id}` with the same App, 50 new versions: base (develop's upsert) 7.0 / 7.2 / 5.1, head 6.5 / 6.7 / 5.0; the upsert at most 0.2 ms in both.
- Measured: 2026-12-19 by #1759 at the hub, from the request handed to the application to the last byte, in `tests/platform/hub/github/test_installation_timing.py` on a work VM with 1 core and PostgreSQL 16.
- Since #1807 `PUT .../installation` is the violation [V52](#v52) (requests over 100 ms in production); this entry holds `PUT /v1/github-identities/{id}` alone, and its figures of `PUT .../installation` stay here as measured.

### M63

- Call: `GET /v1/orgs/{org}/pulls/open-list` (ADR-1516 section 5), one page of 50 of one repository's open pull requests, at the volume of [V47](#v47): the first page p95 3.5 ms, slowest 4.5 ms; a page after number 101 p95 3.1 ms, slowest 5.6 ms.
- With `age` (ADR-1516 section 11, #2045), on a work VM of 1 core, `tests/platform/hub/pulls/routes/test_age_filter_timing.py`, 60 requests per read: slowest 14.6 ms alone and 37.7 ms with `person`; 0 over 100 ms.
- With `person` (ADR-1516 section 6; 9,000 claimed open pull requests, a person with 3,001 tasks; two statements before the page, as V47 names them): p95 15.5 ms, slowest 22.3 ms; 200 requests each, 0 of 600 over 100 ms, which the test asserts for every request.
- Measured: by #1828 on its review fix after 4908065 on 2026-12-19 in a work VM with 2 cores and PostgreSQL 16, each request whole through the hub's application, `tests/platform/hub/pulls/routes/test_pull_overview_timing.py`.

### M62

- Calls: the pages of the one entry "Pull Requests" (ADR-1516 section 5), `GET /o/{org}/pulls/repos` and `GET /o/{org}/pulls/repos/{owner}/{name}`, both `index.html` of the build from `SPA_ROUTES`.
- 200 requests per path after 20 not counted, two runs: `/pulls/repos` 0.6 and 0.6 ms slowest, `/pulls/repos/{owner}/{name}` 0.5 and 0.5 ms; p99 0.5 ms, medians 0.3 ms; 0 of 800 over 100 ms.
- Each request reads `index.html` of the build; no statement.
- Measured: 2026-12-19 by #1828 at the hub, from the request handed to the application to the last byte (ADR-1191 section 2), in `test_the_pages_of_the_repositories_of_pull_requests_answer_within_100_ms` of `tests/platform/hub/core/test_static_headers.py` on a work VM with 2 cores.

### M60

- Calls: the two routes of the merge constraints (ADR-1316 D-7, ADR-1660 amendment of 2026-12-19; no device route, KONZEPT E-88), 200 requests each after 20 warm ones, slowest / p99 / median in ms; 0 of 1,400 over 100 ms.
- The figures are the run at head b0a0538 (the fix of Review 2 of #1751, the device route removed; the next head changes only this text and a contract description).
- `GET /v1/workgroups/{wg}/merge-constraints`: 1.6 / 1.6 / 1.5.
- `PUT /v1/workgroups/{wg}/merge-constraints`: a new publication by the settings' author with its audit row 2.8 / 2.7 / 2.5; unchanged 2.7 / 2.6 / 1.8; refused `settings_stale` 2.2 / 2.2 / 2.0; refused `not_settings_author` 2.3 / 2.3 / 2.0.
- The same route, a person who did not write the settings with other values: a dispute of the author's constraints (the row marked and its audit row committed, then `409`) 2.8 / 2.8 / 2.5; a publication for a disputed event 2.4 / 2.3 / 2.0.
- The executor's check (`agent_hub.mergepolicy.constraints`, a job, held to the same bound), 200 executions each: `NEWEST` 0.1 / 0.1 / 0.1 (through `event_wg_settings`, asserted by the plan), `KEPT` 0.4 / 0.1 / 0.1, `FACTS` 0.8 / 0.3 / 0.2.
- Auto-merge's read of the workgroups it may hand over (`constraints.JUDGED` in `automerge.store._judged`, once per report inside `POST /v1/device/pr-watch`), 200 workgroups at once, about half of them judged, 200 executions: 0.8 / 0.4 / 0.4 (through `event_wg_settings`, asserted by the plan).
- Two earlier runs of the same head: every request at most 16.1 ms (a new publication in the first, while another job of the work VM was ending; 7.2 ms in the second), every statement at most 1.0 ms.
- Earlier heads of #1751 (56c81a7, bca54e6, the head after fbe85e9) measured the same routes, then with the device route, at most 9.1 ms per request and 1.9 ms per statement.
- The executor's end with the workgroup criteria's own reason (`approvals_missing`, `checks_not_green`, `branch_protected` instead of `assessment_failed`, Review 2 of #1751) adds no statement: the end writes its reason in the same update of the request (`executor._settle`), and auto-merge reads it with the same statements (`_EXECUTED`, `Prefetched.executed_of`).
- The stop of a handed attempt whose workgroup is no longer judged (`automerge.store.decide`) takes the same read from `Prefetched.judged`: at most one `JUDGED` per report, never one per link; whether its organization is still writable comes from memory (`Prefetched.writable`), with no statement.
- `POST /v1/device/pr-watch`, which runs `JUDGED`, stays the violation [V17](#v17) (its 50-candidate report over 100 ms on develop as well); the report before and after #1751 is measured there and is not slower (no median more than 1.7 ms above develop's of the same case).
- The p99 lies at or below the slowest: until this measurement the statements were executed 50 times, and the exclusive percentile of `figures` over 50 values lies beyond the slowest one (the earlier `KEPT` 0.6 / 0.8 and `FACTS` 0.9 / 1.1).
- Volume: 300,000 events of the measured workgroup's scope after its settings events, 20,000 settings events and kept constraints of other workgroups, 20,000 merge requests and 20,000 check runs (60 of the measured head).
- Measured: 2026-12-19 by #1751 at the hub, from the request handed to the application to the last byte, in `tests/platform/hub/merging/test_merge_constraints_timing.py` on a work VM with 4 cores (aarch64) and PostgreSQL 16 in Docker; CI has not reported a figure of them.
- #1751 named it M56, which #1745 had given to the task counters first, then M58, which #1768 gave to [M58](#m58), then M59, which #1759 took on develop first; the ID is M60.

### M61

- Calls: the two routes of the release approvals (ADR-1821, behind `merge_requests`), 100 requests each after 10 warm ones, slowest / p99 / median in ms; 0 of 300 over 100 ms (`tests/platform/hub/release/test_release_timing.py`).
- The figures are the runs at the head that checks the trusted configuration (`agent_hub.release.trust`, memory only) and reads the real mailbox of #1827 (`hub.deploy_target`, `hub.deploy_entry`, one primary-key statement each), two runs, the slower of each named.
- Volume: 20,000 release requests (half of them of other workgroups, half of other pull requests of the scene's workgroup) with two approvals each, and 5,000 kept facts of other organizations.
- `GET /v1/workgroups/{wg}/release-approvals`: 4.6 / 4.6 / 2.8.
- `POST /v1/workgroups/{wg}/release-approvals`: an idempotent repetition 11.2 / 11.2 / 2.9; the second approval that checks the trust, the target and the allowlist, verifies both signatures and creates the merge request 11.7 / 11.7 / 7.6.
- The executor's release check (`agent_hub.release.gate.check_merge`, a job, held to the same bound), 100 executions: 1.1 / 1.1 / 0.6.
- The background void of a collecting request whose observed facts moved (`agent_hub.release.stale.sweep_once`, the job `release.facts`, ADR-1821 section 6), one statement over the partial index `release_request_open` and the audit row, 100 executions each in a transaction rolled back, measured 2026-12-19 on a work VM with 1 core at the same volume: 1.4 / 1.4 / 0.7.
- Since Review 1 of 2e71cdb8 the approval, the executor's check and the void also read the reader's recorded changes since the request's creation (`hub.core_pull_change` by `core_pull_change_pull` and `core_pull_change_head`), and the approval the delivered signature entry (`deploy_entry_signature`).
- Measured again with 100,000 recorded changes of the repository added to the volume, 1 core: `GET` 2.5 / 2.5 / 1.6, the repetition 3.6 / 3.6 / 2.2, the second approval that orders 6.7 / 6.7 / 4.5, the executor's check 2.0 / 2.0 / 0.5, the background void 1.8 / 1.8 / 0.8; 0 of 500 over 100 ms.
- Every statement lies within its request's figure, so none is over 100 ms; the test suite's statement guard reported none over the bound.
- Measured: 2026-12-19 on a work VM with 2 cores, head of #1830 after the merge of #1827; the p99 equals the slowest over 100 values.
- Before the trust check (head d4c0a417): 6.3, 7.8, 14.4 and 1.3 ms as the slowest of the same calls.

### M65

- Call: `GET /v1/device/core-pulls/{owner}/{name}/{number}?session=<id>` (ADR-1417 addendum of 2026-12-21, `agent_hub.pulls.device_pull`), the answer `kept` true, which runs all three statements (the session, the pull request with its repository, the task's writes).
- Volume: 51 core repositories with 200 pull requests each, 50,000 operations of other tasks and 500 of the session's task.
- 200 calls after 20 warm ones, slowest / p99 / median in ms: 5.4 / 4.8 / 2.0; 0 of 200 over 100 ms, which the test asserts for every call; every statement of the route at most 2.8 ms (`COMMIT`; the pull request 2.0, the task's writes 1.4, the session 0.5; the hub's own figures under the route).
- Measured: 2026-12-21 by #1948 at the hub, from the request handed to the application to the last byte, in `tests/platform/hub/contexts/test_core_pull_read_timing.py` on a work VM with 1 core and PostgreSQL 16.

### M66

- Call: `GET /v1/orgs/{org}/access` (ADR-1811, #1811, `agent_hub.orgs.access`), the first page of 200 members (which asks the job for the totals and reads them) and the next page, 100 requests each after 10 warm ones, slowest / p99 / median in ms; 0 of 200 over 100 ms.
- Volume: 1,000 members (and 3,000 accounts of other organizations), each with 3 passkeys and 1 removed, 4 valid and 150 ended or expired browser sessions, 2 active and 40 revoked agent pairings.
- Calls: first page 28.7 / 28.7 / 18.4, next page 37.4 / 37.3 / 17.6.
- Statements, the hub's own figures under the route: at most 8.0 ms.
- The members of the page are read by `org_member`'s key with their joining entry by the key of `membership_entry`, their passkeys by `passkey_user`, their valid sessions by `browser_session_live` (`user_id`, `expires_at`) `WHERE ended_at IS NULL` (hub migration `20261219151152_browser_session_live`), their agents by `agent_user`, the stored totals by the key of `org_access_totals`.
- The totals of the organization are no work of the request: the job `orgs.access_totals` counts them in steps of at most 200 members (hub migration `20261219165512_org_access_totals`); one step at most 13.3 ms, median 12.0, measured on its own in the same test, so neither the call nor a step grows with the organization.
- Before (head 4edeea83, the totals counted in the request): 57.4 ms at the same volume, its totals statement 43.5 ms and growing with the members.
- Measured: 2026-12-22 by #1811 on the route's code of head 68666061 with the test's corrected seed (an inner join of the members' joining entries; the seeded members join at the genesis entry), at the hub, from the request handed to the application to the last byte (ADR-1191 section 2), in `tests/platform/hub/orgs/test_access_timing.py` on a work VM with 1 core and PostgreSQL 16.
- Earlier figures of 2026-12-19 on a work VM with 4 cores (calls 18.0 and 17.2 ms, statements 3.3 ms, a step 10.6 ms) were taken with a join that did not require the joining entry.
- #1811 named it M60, which #1751 took on develop first, then M61, which #1830 took on develop first (M62 to M64 by #1828 and #1831), then M65, which #1948 took on develop first; the ID is M66.

### M67

- Calls: the person's step confirmation of ADR-1750 gap G1 (behind `step_confirmation`), measured around the hub app's whole ASGI stack, 100 calls each after 10 warm ones, slowest / p99 / median in ms; 0 of 600 over 100 ms (`tests/platform/hub/stepconfirm/test_step_confirmation_timing.py`).
- Volume: 200,000 rows of `hub.step_confirmation` of other users and agents, used, declined and expired, and 2,000 rows of the measured user and agent on other targets.
- The gate refusing a new request of an agent (a new row with the decisive fields of its body, its audit and the refusal): 4.6 / 4.6 / 2.7; naming the same open request again: 4.3 / 4.3 / 1.5; consuming a confirmed request and admitting it: 5.3 / 5.3 / 3.2.
- `GET /v1/me/step-confirmations` with 50 open confirmations, each with its decisive fields, and the cut: 2.2 / 2.2 / 1.5.
- `POST /v1/me/step-confirmations/{confirmation_id}/confirm` with a fresh passkey assertion: 5.7 / 5.7 / 3.0.
- `POST /v1/me/step-confirmations/{confirmation_id}/decline`: 3.2 / 3.2 / 2.2.
- Statements on a new connection, first and warm execution in ms: the consumption 0.7 and 0.1, the lookup of the open or declined request 0.6 and 0.1, the insert 0.4 and 0.1, the person's open list 0.9 and 0.2.
- Measured: 2026-12-21 on a work VM with 1 core and PostgreSQL 16, head of #1840 with the decisive fields of the body (after fa1dd32).
- #1840 named it M62, then M65, which #1948 took on develop first, then M66, which #1811 took on develop first; the ID is M67.

### M68

- Call: `GET /v1/orgs/{org}/pulls/open-all` (ADR-1516 section 10, behind the switch `pulls_one_page`), every open pull request of the repositories of the overview setting, one page of 50 with its total, filters and order (`agent_hub.pulls.every`).
- Statements of a request: the right's check, the workgroups the caller reads, with `person` the person's tasks, with `after` whether that row is the organization's, and the one statement of the page and its total.
- Volume: 7 repositories of the setting with 50 open pull requests each (350, 14 of them release pull requests) and 2,000 ended ones each (14,000), 3,000 closed tasks of three persons, two in three open pull requests linked to a task and one in five named by its title.
- Measured lists, three rounds each, every page: the feature list in each of the four orders, the release list, each of the six states, each of the three ages, each of three persons and `none`, and each of the 7 repositories; 207 requests per run, every one measured.
- Two runs, slowest request at the client / at the hub / longest statement in ms: 14.4 / 13.7 / 8.5 and 20.9 / 20.2 / 15.3 (the statement of the page and its total); 0 of 414 over 100 ms, which the test asserts for every request and every statement.
- A third run on the head that took develop 91667169 (1,809 statements): 11.1 / 10.6 / 6.4 ms; 0 of 207 over 100 ms.
- After the statement reads the one-review waiver of each row's repository (`hub.core_repo.one_review_authors`), two runs: 14.5 / 13.9 / 9.2 and 14.0 / 13.3 / 8.5 ms; a third run with a waiver list of three logins on every repository: 14.5 / 13.9 / 8.4 ms; 0 of 621 over 100 ms.
- Measured: 2026-12-22 by #2021 at the hub (`agent_hub.http.timing`) and at the client, in `tests/platform/hub/pulls/routes/test_pulls_open_all_timing.py` on a work VM with 1 core and PostgreSQL 16.
- #2021 named it M66, which #1811 took on develop first, then M67, which #1840 took on develop first; the ID is M68.
- With the age filter at the top (ADR-1516 section 11, #2045, `pulls_age_filter` on): `age` takes `24h`, `3d` and `7d`, and the test measures each alone and with each of the three persons and `none` instead of the list's own ages; 37 lists, 306 requests per run.
- Two runs on a work VM with 1 core and PostgreSQL 16, slowest request at the client / at the hub / longest statement in ms: 19.0 / 18.3 / 13.6 and 21.3 / 20.6 / 16.3 (the statement of the page and its total); 0 of 612 over 100 ms.
- Per age, slowest request at the client in the two runs: `24h` alone 5.7 and 6.2, with a person 18.8 and 19.9; `3d` alone 5.4 and 5.6, with a person 19.0 and 17.7; `7d` alone 5.4 and 5.1, with a person 18.2 and 21.3.
- Measured: 2026-12-22 by #2045 on its head after `develop` b4610e73, in `tests/platform/hub/pulls/routes/test_pulls_open_all_timing.py`.

### M69

- Call: `GET /v1/tasks/{task}/follow` (#1957, the repair of [V39](#v39)), the state of the sub-tasks that follow a moved task after the request: one read of the follow and two counts of the task's sub-tasks (index `task_parent`).
- Volume and method of [V39](#v39) (100,000 tasks in the topic, the served hub), 3 first and 1,000 warm requests per cell, warm median, p99 and slowest in ms: a story with 0 sub-tasks 2.0, 5.8, 9.9; 50: 2.3, 3.5, 8.2; 500: 3.0, 7.4, 11.4; 0 of 3,009 over 100 ms, 7 statements per request, the longest 3.0 ms.
- Measured: 2026-12-22 at the hub's own timing (`agent_hub.http.timing`) on a work VM with 1 core and PostgreSQL 16.16, in `tests/platform/hub/volume/test_fields_subtasks_at_volume.py`, which asserts every request and every statement within 100 ms.
- Measured again on head e3ecad62 by the same test: 0 sub-tasks 1.4, 3.6, 5.6; 50: 1.4, 2.4, 2.9; 500: 1.7, 2.5, 3.6; 0 of 3,009 over 100 ms, 7 statements per request, the longest 1.8 ms.
- #1957 named it M65, which #1948 took on develop first; the ID is M69.

### M72

- Calls: the three routes of the minimal VM launcher (ADR-2020 section 4, ML-03, behind the switch `vm_launcher`), `GET /v1/device/launcher/orders`, `POST /v1/device/launcher/orders/{id}/result` and `POST /v1/device/launcher/report` (`agent_hub.launcher`), and one pass of its job `launcher.expire`.
- Each call is measured around the hub app's whole ASGI stack, the job around its function, slowest / p99 / median in ms.
- No route and no pass waits for the global audit lock: the rows `device.launcher_order` and the write log's first rows of the two `POST` routes are appended at once while the lock is free, else stored in `hub.audit_read_wait` (`agent_hub.audit.readwait.record_targeted`, `LAUNCHER_ROUTES`).
- Volume: 1,000,000 ended orders over 201 platform devices (20,000 of the measured device), 8 queued orders on each other device, a report of each, and 200,000 rows of `hub.row_history` of the two tables.
- Lock free, 200 calls each after 20 warm ones, two runs on head of #2109 with the non-waiting audit path: `GET .../orders` with the largest answer (32 queued starts with 16 KiB of boot data each, every one signed) 8.2 / 8.1 / 7.0 and 9.7 / 8.5 / 7.0.
- `POST .../result`, the first `done` of a start (the update, its history row and the audit row): at most 4.3; a repeated `done`: at most 3.0; the first `failed` with a tail of 2,048 characters: at most 6.6.
- `POST .../report`, the regular report (no history row): at most 3.1; one that changes the instances (a history row): at most 9.4; the largest evidence snapshot (200 processes, a history row): at most 10.3.
- Statements on a new connection, slowest of the first 5 / of 15 more executions in ms, in the slower of the two runs: the open orders 1.0 / 0.1, the end of an order 2.7 / 0.2, the count of open orders 0.6 / 0.1, the report's upsert 1.9 / 0.5, the queue's count 0.5 / 0.0, its lock 0.5 / 0.0, its insert 0.7 / 0.1, one batch of the job over 100 overdue orders 5.7 / 4.3.
- With another transaction holding the global audit lock during every call (`LockedRun`, the pattern of `test_work_start_lock_wait_timing.py`), 30 calls or passes each, slowest / median in the two runs:
  `GET .../orders` (32 starts) 7.6 / 6.8 and 7.3 / 6.7; the first `done` 4.0 / 2.4 and 3.3 / 2.4; a repeated `done` 5.4 / 2.1 and 3.1 / 1.7; an unknown order (`404`) 7.7 / 3.4 and 5.8 / 2.3.
  The report 9.4 / 3.2 and 2.7 / 2.2; one pass of the job over 100 overdue orders 13.6 / 11.8 and 12.7 / 10.3.
- Every row that waited was appended by `readwait.chain_all` once the lock was free; none was lost.
- Before the non-waiting path (head 96178dea, the same volume, lock free, three runs): `GET .../orders` at most 17.2, `POST .../result` at most 4.0, `POST .../report` at most 11.3; their audit rows were appended with a wait for the lock then.
- On this head 0 of 3,160 calls and passes and 0 statements over 100 ms, which `tests/platform/hub/launcher/test_launcher_timing.py` and `test_launcher_lock_timing.py` assert for every call, pass and statement.
- Measured: 2026-12-22 by #2109 at the hub, from the request handed to the application to the last byte, with a plain script running `tests/platform/hub/launcher/timing.py` on a work VM with 1 core and PostgreSQL 16.
- #2109 named it M69 until it took `develop` 791c104 (#1957 had taken M69 first), then M70 until it took `develop` 5dce3f9 (#1914 had taken M70 first); the ID is M72, because open #2098 names M71.

## Partly measured

A call measured per request only on an older version of its code, only on a small scene, or only as a percentile, with no request or statement over 100 ms recorded: not held at a volume like production's; a recorded request or statement over 100 ms makes it a violation instead (owner order of 2026-12-19).

### P2

- Since #1734 `GET /v1/orgs/{org}/pulls` is the violation [V37](#v37): a request over 100 ms was measured (figures there), and no run of CI has measured it within the bound since.
- Calls: `GET /v1/orgs/{org}/pulls`, `GET /v1/orgs/{org}/pulls/summary` and `GET /v1/tasks/{task}/glance`.
- Before #1315 (merged 2026-12-15): p95 of `pulls` 122.8 ms and of the summary 88.6 ms (heavy suite run 49555973701).
- After #1315 their timing tests passed at the 95th percentile on develop b95144a; no figure per request is published (#1315).
- On staging run 50105205581 (heavy suite, GitHub's runners) the p95 of `pulls` was 105.2 ms and of the summary 98.3 ms.
- #1502 repairs both: the summary counts the open pull requests in one grouped read over the covering index `core_pull_open_counts` and the ignored ones from the caller's rows, `pulls` formats its times with `isoformat` and decodes the `ci_counts` of a page in one `json.loads`.
- Before and after #1502, 200 requests each, measured with the client as the test measures (`tests/platform/hub/pulls/routes/test_pulls_read_timing.py`), on one 4-core work VM with PostgreSQL 16, base 250e7d1: summary p95 44.9 → 17.9 ms, slowest 49.1 → 20.7 ms; `pulls` p95 32.8 → 27.9 ms, slowest 36.5 → 29.4 ms.
- The summary's statement alone on the same scene: 45.3 ms (13 ms of it JIT compilation) → 14 ms, 6.4 ms once the table is vacuumed and the counts are read from the index alone.

There is no P3 since #1382: its call `GET /v1/me/host` was measured at a volume like production's and is the entry M8, since #1734 the violation [V27](#v27).

### P5

- Since #1734 the approval passkey begin and finish and `POST /v1/passkeys/register/finish` is the violation [V38](#v38): a request over 100 ms was measured (figures there), and no run of CI has measured it within the bound since.
- Calls: the four routes of the approval passkeys, `POST /v1/passkeys/register/finish` (a further passkey, a first registration, a recovery) and `DELETE /v1/me/registration`, over 100,000 sign-in passkeys, 100,000 approval passkeys and 100,000 used ceremonies of other users (`tests/platform/hub/auth/test_approval_passkeys_timing.py`).
- Since #1680 the test measures `POST /v1/passkeys/register/begin` with `add` and `POST /v1/recovery/finish` on the same scene as well.
- On staging run 50103289851 (heavy suite, GitHub's runners) single requests went over 100 ms: approval passkey finish 296.8 ms (p99 25.0, median 7.0), first registration 236.4 ms, recovery 120.5 ms; the other routes stayed below 100 ms in that run, among them the list (max, p99, median 21.0, 17.1, 3.8 ms) and the approval begin (25.3, 23.8, 7.5 ms).
- The approval begin went over 100 ms in release suites run 50334678209 (149.7 and 210.0 ms) and is the violation [V38](#v38).
- Measured 2026-12-17 for #1505 on one 4-core work VM with PostgreSQL 16, 200 requests per route after 20 warm ones, base 250e7d1 and the head of #1505 (which only adds `quiet` after the seed): every request of every route below 12 ms on both, the slowest of each route 2.7 to 11.3 ms at the head.
- What made the requests on the runners slow is not proven: the seed was not quieted before the measurement, and staging run 50105205581 (job timing 15/18) logged `COMMIT` statements of 156.9 and 214.9 ms in the set-up of the auto-fix timing test, which already calls `quiet`; the work VM reproduced neither.
- Until #1734 all routes here were partly measured although requests over 100 ms were seen on GitHub's runners; since #1734 the routes with such requests are the violation [V38](#v38), and the others stay partly measured until a run of the quieted test on GitHub's runners measures them.
- Fewer durable commits (#1680): the two begins (`POST /v1/me/approval-passkeys/register/begin`, `POST /v1/passkeys/register/begin` with `add`) each waited for three flushes of the write-ahead log.
- They wrote the consumed proof ceremony, then the passkey's counter with the audit row of the proof, then the new ceremony, each in a transaction of its own; `POST /v1/recovery/finish` with a valid proof wrote the rotated challenge, then the new ceremony.
- #1680 stores the new ceremony in the transaction of the proof's counter and audit row (`ceremonies.insert_ceremony`), and in that of the rotated challenge: two flushes per begin, one per recovery finish.
- What stays a commit of its own: the consumed proof ceremony of a begin and of every finish (`take_ceremony`), so a failed assertion or registration consumes its challenge as well (one attempt per challenge); the replay nonce of a signed request, which waits for no flush (#1499).
- Measured by #1680 at the hub with this test's scene and timer, 200 requests per cell after 20, on a work VM with 4 cores, PostgreSQL 16 on a device-mapper `delay` device (3 ms per write, 10 ms per flush: a synchronous commit 13 ms) and on the VM's own disk; slowest, p99 and median in ms, then transactions with a write per request (the replay nonce's included) and statements.
- `POST /v1/me/approval-passkeys/register/begin` on the slow disk: 80.9, 58.2, 45.5 before, 66.6, 46.1, 31.8 after; 4 transactions with a write before, 3 after; 27 statements before, 24 after; on the own disk 9.5, 9.4, 5.7 before, 7.6, 7.4, 4.9 after.
- `POST /v1/passkeys/register/begin` with `add` on the slow disk: 77.5, 70.7, 46.2 before, 47.4, 45.4, 31.9 after; 4 transactions with a write before, 3 after; 27 statements before, 24 after; on the own disk 8.1, 8.0, 6.0 before, 16.4, 14.7, 5.6 after.
- `POST /v1/recovery/finish` on the slow disk: 36.5, 36.4, 34.1 before, 22.8, 22.3, 20.3 after; 2 transactions with a write before, 1 after; 13 statements before, 10 after; on the own disk 9.7, 8.6, 7.4 before, 10.1, 9.1, 6.8 after.
- Unchanged, two necessary commits (the consumed ceremony and the stored passkey) besides the nonce: `POST /v1/me/approval-passkeys/register/finish` (slow disk 45.9, 45.7, 31.9 before, 45.4, 44.1, 31.4 after) and `POST /v1/passkeys/register/finish` of a further passkey (48.9, 48.1, 33.7 before).
- The WAL bytes per request are the same before and after within the runs' spread (the same rows; a commit record fewer).
- The timing test measures both calls since #1680 (`POST /v1/passkeys/register/begin (add)`, `POST /v1/recovery/finish`); its run on the work VM's own disk at #1680's head: 8.0, 6.7, 5.6 and 7.9, 7.9, 7.0 ms, every other route of the test below 25 ms; a run of the test on GitHub's runners decides whether they hold there, as for the other calls of this entry.
- On the own disk a flush takes well under 1 ms, so the times there are the same within the spread: two more runs, before and after in turn, gave slowest 10.0 and 8.2 ms before, 6.6 and 9.4 ms after for the approval begin, 8.4 and 8.9 ms before, 7.3 and 7.8 ms after for the add begin (16.4 ms in the first run after) and 10.6 and 8.5 ms before, 8.4 and 7.2 ms after for the recovery finish.
- One commit per approval begin and finish (#1825, [V38](#v38)): the consumed ceremony and the work commit together (`agent_hub.auth.ceremonies.consumed`).
- The work runs in a savepoint, so a failed assertion or registration still consumes its challenge and leaves nothing else, and the ceremony is locked with `SKIP LOCKED` after the caller's principal row (the lock order of `agent_hub.auth.jobs._release`).
- Measured by #1825 at the hub with this test's scene and timer (200 calls per route after 20), on a 4-core work VM with PostgreSQL 16 in Docker; before is develop 6be6841, after the head of #1825; slowest, p99 and median in ms of the approval begin, then the approval finish.
- Own disk (`fdatasync` 36 µs): begin 9.6, 9.1, 6.2 before and 8.6, 8.0, 4.7 after; finish 8.4, 8.3, 5.3 before and 9.4, 9.3, 5.8 after (the same within the spread).
- A device-mapper `delay` device of 3 ms per write and 10 ms per flush (`fdatasync` 13 ms): begin 45.5, 45.5, 32.2 before and 34.8, 32.5, 17.9 after; finish 44.7, 44.0, 32.3 before and 30.0, 29.5, 17.8 after.
- The same device with 25 ms per flush: begin 90.7, 90.1, 62.6 before and 63.5, 63.5, 35.6 after; finish 91.6, 89.1, 61.9 before and 62.6, 62.1, 35.8 after.
- The same device with 50 ms per flush, where a single `COMMIT` took about 60 ms and up to 125 ms: begin 227.3, 194.9, 127.4 and finish 195.2, 194.8, 128.4 before, every call over 100 ms, which reproduces V38; after: begin 131.5, 125.2, 68.0 and finish 131.3, 129.6, 68.0, 12 and 18 of 200 calls over 100 ms.
- Each of these remaining calls over 100 ms is the one durable `COMMIT` of the request (`consumed`), which alone took 100.5 to 121.5 ms: a statement over the bound that no rebuild of these two routes removes while the ceremony, the passkey and the audit row stay durable at the answer, so the routes stay a violation where a single commit of the disk takes longer than 100 ms.
- In every run the other routes of this test were unchanged within the spread; on the 25 ms device the first registration (111.1 ms), the add begin (111.5 ms) and the recovery's registration (114.7 ms) went over 100 ms before and stayed below it in the run after only by chance of the spread, since #1825 does not change them.

### P8

- Calls: the routes ADR-1528 (#1528) opened to the hosted orchestrator and the four writes of the laptop bridge whose refusal #1568 moved from the gate to the handler, each in the cases named below, for the person and for an agent paired to a session whose task is the hosted orchestrator's.
- Volume: the volume scene of `tests/platform/hub/volume/scene.py`, as `test_hub_calls_at_volume.py` builds it: 1,625 tasks, 12,036,018 audit rows, 5,385,500 session transitions, 5,295,875 task transitions, 2,642,256 events, 22,750 sessions, 15.8 GB, vacuumed and analyzed with its unvacuumed tail.
- On the scene: a watched pull request link, a pull request of the central state for auto-fix, a monitor and the paired agents of the writer and the admin.
- Measured: 2026-12-18 by #1568 at the hub (`agent_hub.http.timing`, from the outermost middleware to the last body byte), 20 warm requests per case and side, one side after the other on one 8-core work VM with PostgreSQL 16, each side in a scene of its own, with a measurement copied into the clones and not committed; the page cache was warm.
- Sides: before is 191b1ac (the base of #1528) for the routes of #1528 and c09a79b (the base of #1568) for the bridge; after is 1663cd4 (#1568).
- Figures: median and slowest in ms, statements of the slowest request; a refusal is named with its status.
- `PUT /v1/tasks/{task}/modes/{mode}`, the mode `test`: person 6.2, 7.4 (21) before and 6.4, 7.3 (21) after; the orchestrator 403 4.6, 7.4 before and 6.6, 7.6 (23) after; since #2025 the route is the violation [V62](#v62) (two `COMMIT`s over 100 ms on CI).
- `DELETE /v1/tasks/{task}/modes/{mode}`, the mode `test`: person 6.1, 8.5 (19) before and 6.0, 8.1 (19) after; the orchestrator 4.6, 6.5 (21) before and 6.2, 6.9 (21) after.
- `PUT /v1/tasks/{task}/monitor`, a pause and a resume: person 8.3, 43.8 (36; its statements 40.8 ms) before and 7.9, 11.2 (36) after; the orchestrator 9.5, 12.0 (38) before and 8.4, 9.0 (38) after.
- `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge`, the setting `on` and `off`: person 6.5, 13.2 (19) before and 6.3, 46.1 (19; its statements 9.1 ms) after; the orchestrator 403 2.0, 3.6 before and 6.6, 8.2 (21) after.
- #2085 changes the statements behind it: a person's `on` or `inherit` also takes back the `off` of the other links of the pull request in the workgroup (`agent_hub.automerge.store._TAKE_BACK`), and the answer reads the link with `PULL_OFF` (`_LINKS`).
- #2085 measures them in `tests/platform/hub/automerge/test_opt_out_timing.py` on a work VM with 1 core (2026-12-22), 200 calls each: the take-back max 1.1 ms, the links of a report of 50 max 24.2 ms; the request as a whole is not measured there.
- #2085 adds the trigger `core_pull_task_link_pull` to every task link the hub writes (`hub.pr_link_auto_merge_pull()`: the setting row of the link, if any, takes the link's pull request anew); the same test measures a new involvement row with its task link of a link with a setting row, max 1.4 ms per pair of statements.
- `POST /v1/orgs/{org}/log`, a workgroup's creation by the admin: person 9.8, 54.6 (276) before and 9.5, 12.0 (23) after; the orchestrator 403 3.0, 3.5 before and 12.9, 22.7 (50) after.
- `POST /v1/orgs/{org}/log`, the paired agent's batch with a `trust` entry: 403 3.1, 3.8 before and 403 4.6, 5.3 after (`orgs.append.trust_entry`, a check of the posted entries without a statement).
- The org log's extra statements are not the route's own: every accepted append revokes the organization's session orchestrators whose session no longer fits (`agents.orchestrator.revoke_unfit` from `orgs/append.py`), and the scene's paired session fits none (`not_private`), so each accepted batch also revoked the agents the measurement had paired, 42 at once in the person's first batch before.
- The laptop bridge's four writes for the writer's agent paired to a session, refused before by the gate (`403 forbidden`) and after by the handler's `hostbridge.service.require_personal` (`403 forbidden` `personal_agent_only`), in a run of their own on the same scene.
- The bridge: `PUT /v1/me/host` 2.9, 4.3 (10) before and 5.2, 6.9 (16) after; `PUT /v1/workgroups/{wg}/host` 3.1, 4.5 (12) and 5.6, 6.6 (18); `POST /v1/me/host/poll` 2.9, 3.7 (10) and 5.3, 5.8 (16); `POST /v1/me/host/answer` 2.9, 3.4 (10) and 5.2, 6.9 (16).
- The refused poll answers at once: `require_personal` runs in the first round's transaction, before the hold of 20 s; the six more statements are the handler's work up to the refusal, among them that check's read of the agent by its primary key.
- Measured besides, in the same runs: `PUT /v1/tasks/{task}/fields` with `urgency` ([V39](#v39)): person 7.0, 8.4 (23) before and 7.0, 9.4 (23) after, the orchestrator 403 2.5, 4.9 before and 7.1, 8.8 (25) after.
- Besides as well: `PUT .../auto-fix` ([V17](#v17)): person 4.9, 7.0 (22) before and 4.8, 6.9 (22) after, the orchestrator 403 2.2, 3.3 before and 5.6, 6.8 (22) after; `POST .../merge-orders` and `.../end` (then M35 and M36, since #1738 and #1741 [V22](#v22)) by the admin: 4.2 to 5.0 median, slowest 6.0 ms, before and after.
- The resolver's statement alone, by `EXPLAIN ANALYZE` on copied rows (300,000 sessions, 200,000 tasks, 100,000 agents): an index scan, 0.010 to 0.016 ms before and 0.009 to 0.014 ms after the added `a.session_id IS NOT NULL`.
- 0 of the 900 requests of this entry over 100 ms.
- Partly measured because only these cases are: the other modes, the monitor's other changes, the link's conditions, every other batch of the org log and the bridge's paths for the personal agent tool are not.

### P9

- Calls: the nine routes of the deploy targets and their sealed mailbox (ADR-849 sections 3 and 4, 03-api.md section 4.21), the entries read once by the device and once by a member (`tests/platform/hub/deploy/test_deploy_timing.py`).
- Volume: 100,000 targets of other workgroups with 200,000 entries, and 5,000 entries of the measured target before the measured ones; seeded, analyzed and quieted before the first timed request.
- Measured: 2026-12-19 by #1827 at the hub with the timer of the approval passkeys' test (from the hand-over to the app to its last body byte), 200 requests per route after 20 warm ones, on one 2-core work VM with PostgreSQL 16; the rate limits lifted.
- Slowest, p99 and median in ms: create 7.2, 5.5, 3.6; list (50 per page) 4.3, 4.2, 2.7; one target 6.5, 4.0, 1.9; people to ask 6.1, 6.1, 3.2; retire 6.5, 6.3, 3.6; proposal 4.8, 4.2, 3.0; status 4.3, 4.2, 2.8; signature 4.7, 4.7, 3.5; entries by the device 2.7, 2.7, 1.9; entries by a member 3.5, 3.5, 2.4.
- 0 of the 2,000 requests over 100 ms.
- Each statement reads by a key: the target by its primary key, an entry's repeat by `(target_id, id)`, the hour's entries of a kind by `deploy_entry_kind`, the next `seq` and a page by the primary key `(target_id, seq)`; the device's nonce is one autocommit insert into `hub.request_nonce`.
- Partly measured until a run of the test on GitHub's runners measures it.

## Findings

These are listed as the owner asked; they are no calls of their own.

### F1

- What: the fixed cost of every signed request, in the signature gate before a route's work.
- It reads the agent key with a check of the orchestrator session, inserts the request's nonce and deletes old nonces, and updates `last_used_at`: three transactions and 13 of the 35 statements the database logs for one request of `GET /v1/me/pr-involvement`.
- Fully cold, in the database: the nonce insert 2.8 ms (5.0 ms in another run), the delete 0.4 ms, the key read 0.2 ms, `last_used_at` 0.04 ms, each plus its round trip; warm all below 0.2 ms.
- A fresh database connection pays about 1 ms per statement for its plan and the catalog, so these statements weigh most in the cold cells of every route.
- Measured: 2026-12-16 by #1370; repair of the nonce part: #1499 (its commit waits for no disk flush) and #1510 (one statement in autocommit, no delete of old nonces; open on 2026-12-17); the key read and `last_used_at` stay as they are.
- #1372 (merged into develop on 2026-12-16, after this file's base) takes an audit append inside a transaction from six round trips to three; its effect on these figures is not measured.

### F2

- What: `agent-platform pr responsible` end to end, the owner's measure for finding the task of a pull request.
- The rule's measure is the hub call (M1, since #1734 the violation [V30](#v30) for its observed requests over 100 ms); the command as a whole takes 236 ms, p95 251 ms, of it about 202 ms in the tool itself (the import of `agent_platform.cli` about 102 ms, the parser of all commands 18 ms) and 36 ms in its 6 requests.
- Measured: 2026-12-16 by #1370, against a local hub on loopback.
- The command as a whole is listed as open in KONZEPT part D by #1370's row, which reached develop with #1370's merge on 2026-12-16, after this file's base a1345c1.

### F3

- What: the statements of the hub job `capacity.rebalance` (no route: every 15 s in every hub process, `agent_hub.capacity.rebalance.run`: the clearing of unanswered release marks, the queue rule of ADR-953, the moves of ADR-631 and the balancing moves of ADR-1452), work package ML-14 of ADR-2020 (`docs/platform/runner-host-inventory.md`, defect d).
- A job is no call (ADR-1191), so it stands here and not under "Violations"; its statements are held to the same 100 ms.
- Cells over 100 ms, production of 2026-12-22 (the hub's figures named in the brief of ML-14, not measured by a pull request): the job's `pg_advisory_xact_lock` of the global audit lock (`AUDIT_LOCK`, `rebalance._locked`) waited 150 ms to 2.1 s.
- Cause: the job took the audit lock with a waiting `pg_advisory_xact_lock` in three places - `rebalance._locked` (every release it asks: ADR-631, ADR-953 through `rebalance.consider`, and the balancing moves), `marks.expire` and the once-per-cooldown read of `stuck.record`.
  Every audited write of the hub holds that lock until its commit, so the job waited for whichever writer held it, as long as that writer's transaction and commit lasted.
  A fourth statement waited for a row: the clearing of a stale flag `move_after_turn` in `stuck.consider` updated the task without a lock of its own, so it waited for a task writer that holds the row and then waits for the audit lock (`taskstate.lock_tasks`).
- Repair: #2058, the job takes the lock only with `pg_try_advisory_xact_lock` (`audit.chain.try_audit_lock`, shared with the auto-fix sweep) and the task row of the stale flag `FOR NO KEY UPDATE SKIP LOCKED` after it (`stuck.clear_stale`).
  While another transaction holds the audit lock, the step is rolled back (`audit.chain.AuditHeld`) and tried again in a new transaction every 10 ms, at most 1 s per step and 5 s per round (`agent_hub.capacity.steps`); a step that still finds it held is skipped and counted (`metric agent_capacity_rebalance_skipped_total step=<kind>`), and the round goes on with the next item.
  No timeout, no raised limit and no error: no statement waits, the pauses hold no lock and no connection, and a skipped step leaves nothing behind and is tried again 15 s later.
- Measured by #2058 on a work VM with 1 core and PostgreSQL 16, a freshly migrated hub database: the three steps called as the job owns them (`timing.attributed`, the hub's own statement figures), 20 calls each, every call sent into a hold of 500 ms of the audit lock by another transaction (20 ms between holds).
  - Before, the statement of develop c6cef679 (`SELECT pg_advisory_xact_lock(%s)`, shape `a7d32fa8d7cc`) at the three places: 60 of 60 calls over 100 ms, each step's median 496.7 to 498.8 ms and slowest 501.6 to 506.0 ms; the lock statement alone 20 of 20 over per step, slowest 500.8 (`_locked`), 502.2 (`expire`) and 505.3 ms (`record`) - the rest of each hold.
  - After, #2058 at 2a1821fe (a try only, no retry): each step 20 of 20 calls skipped at once; the lock statement `SELECT pg_catalog.pg_try_advisory_xact_lock(%s)` at most 0.1 ms, the slowest call 0.5 ms; 0 of 60 calls and 0 statements over 100 ms.
  - After, #2058 with the retries (`steps.Steps.run`, each call one step, the same holds): 60 of 60 steps done in the gap after their hold, none skipped; each step 500.1 to 514.3 ms in all, of it the pauses of about 40 tries of `SELECT pg_catalog.pg_try_advisory_xact_lock(%s)` (each at most 1.0 ms); the slowest statement 3.2 ms, 0 statements over 100 ms.
    A step's duration is no statement and no request: between its tries it holds no lock and no connection.
- The timing test `tests/platform/hub/capacity/test_rebalance_lock_timing.py` (the job `timing` of CI) runs whole rounds of the job per kind of its work - short device, unanswered mark, stuck start, stale flag, no room, balancing move - into such holds.
  It asserts every statement of the owner `job capacity.rebalance` within 100 ms, every kind's work done within three rounds while the holds go on, and no round longer than its retry time and 1 s.
  CI has not run it yet, so the finding stays open until it does (owner order of 2026-12-19).

## Statements

Reads of hub.audit that no index of hub.audit fits (the indexes per organization, actor, task, session, workgroup, agent and principal by `seq`, the ones by `at`, and the partial `audit_task_action`, `audit_session_action` and `audit_link_outcome`); each scans every audit row of its task or organization in the worst case.
They are suspected, not measured: verified in the code of `develop` a1345c1, none with a figure - except [A1](#a1) and [A4](#a4), which #1851 measured and repaired with the partial index `audit_task_rare` (their entries name the figures); A10 reads hub.notification.
The reads of `capacity/stuck.py` and `scheduler/load.py` named in earlier reviews use `audit_session_action` and `audit_task_action` since migration `20261214164819_routing_indexes` and are no longer listed.

### A1

- `agent_hub.contexts.watch._may_restart`: `EXISTS` of a `task.close` row of the session's task since the session's creation (task's rows, action not indexed until #1851).
- Measured and repaired by #1851 (figures in [V17](#v17)): the partial index `audit_task_rare` holds the task's `task.close` rows with their time.

### A2

- `agent_hub.contexts.watch._AUDITED`: per candidate of the untold pass, `EXISTS` of a `pr.conflict` row with its target, reason and epoch (task's rows, filtered in the row's detail).

### A3

- `agent_hub.operations.register._replay`: the oldest audit row of an operation by task and target (`ORDER BY seq LIMIT 1` over the task's rows).

### A4

- `agent_hub.tasks.read.model_switch`: the newest `session.model_switched` row of a task (`ORDER BY seq DESC LIMIT 1` over the task's rows, all of them without such a row, until #1851).
- Measured and repaired by #1851 (figures in [V60](#v60)): the partial index `audit_task_rare` and the action as a literal.

### A5

- `agent_hub.tasks.service.IMPORTED_QUERY`: the `task.create` row of a task with `imported` in its detail (the oldest row of the task).

### A6

- `agent_hub.invites.orgs._opened`: the first `invite.lookup` row per invitation of an organization (`min(at)` over the organization's rows).

### A7

- `agent_hub.notifications.rules._ANSWERED` for `credit_exhausted`: the newest `credit.changed` row of an organization (`max(at)` over the organization's rows).

### A8

- `agent_hub.audit.query` lists (`GET /v1/orgs/{org}/audit` and the account audit) with an action filter: `ORDER BY seq DESC LIMIT` over the organization's rows until enough rows match.

### A9

- `agent_hub.analysis.reads`: the counts per action and result of a workgroup over a period (`_groups`), over every row of the workgroup in the period.

A read of another table that no index fits, found by #1382 (2026-12-16); its cost was measured on a small scene, its reach in production is not known.

### A10

- `agent_hub.push.store.unread`: `SELECT count(*) FROM hub.notification WHERE recipient_id = %s AND read_at IS NULL AND org_id IS NOT NULL`, the unread count of a user, in `GET /v1/me`, in marking notifications read, in `agent_hub.notifications.rules.publish_rows` after every route that writes notifications (V6's follow-up to an offline device among them) and in the offline signal job.
- No index covers `read_at` or `org_id` (the recipient's index is `notification_recipient (recipient_id, created_at DESC, id DESC)`), so it reads every notification of the user, read ones too; nothing caps a user's notifications or removes them except the cleanup of an orphaned user (`agent_hub.auth.jobs.USER_ROWS`).
- Measured by #1382 on head 2633a82 through the hub's pool, N unread rows of one recipient, median of 30: 1,000 0.39 ms (index scan), 10,000 1.29 ms (bitmap heap scan), 100,000 7.50 ms (parallel seq scan).
- In the volume test's run 5 it took 578.6 ms at 2,617,875 unread rows of one recipient, a count that came from copying the scene's template (V6); how many notifications production's users have is not known.

A statement whose plan passed the JIT thresholds at volume, found by #1907 and repaired by #1930 (2026-12-21).

### A11

- `agent_hub.subscriptions.shared.RELEASED`, the one release statement of the shared subscriptions (ADR-788), behind `GET /v1/me/subscriptions` and its summary (`usable_by`), the device state (`store.shared_for`), the model picker and the access decision.
- The scene of both measurements is `tests/platform/hub/models/test_release_statement_timing.py`: 1,000 released records of five organizations with 200 each, among 20,000 other organizations with three members each and 20,000 private organizations of one member each (80,000 more rows of `hub.org_member`), analysed and quieted.
- It asks for 5, 100, 1,000 and 5,000 organizations at once (the five and others; the device state and the occasions ask with lists no bound limits), 20 calls on a fresh connection, each in a transaction of its own; one-core work VM, four runs.
- The statement walks the elements of each record's use (`jsonb_array_elements_text`), which the planner estimates at a hundred rows each, with a probe of the membership table for each: its estimate is 846,803, past the JIT thresholds, while its work takes a few milliseconds.
- Before #1930 it ran with the server's JIT, and every call compiled with inlining and optimization: the first call took 115 to 146, 117 to 122, 119 to 130 and 132 to 165 ms for 5, 100, 1,000 and 5,000 organizations, the fastest of 20 82 to 97, 84, 88 and 101 to 102 ms (three runs).
- Since #1930 `released_in` runs it with `SET LOCAL jit = off`, the statement unchanged: the first call takes 5.1 to 5.4, 5.8 to 6.0, 10.3 to 11.0 and 24.3 to 25.3 ms, the slowest of 20 5.1 to 5.4, 5.8 to 6.0, 10.3 to 11.0 and 24.3 to 26.9 ms.
- In the same runs `store.shared_for` took 8.4 to 9.7 ms and `usable_by` 4.7 to 5.6 ms for five organizations, each the slowest of 20 calls.
- What production holds: "a few dozen" released subscriptions (ADR-788 consequences), far below the volume where the former plan compiled.

A `COMMIT` over 100 ms in a request that decides a session's model access, found by #1942 (2026-12-21); its cause is not known.

### A12

- The `COMMIT` of the transaction of an access decision at 1,000 candidates (`agent_hub.models.access.decide`, which appends its row with every candidate to `hub.access_decision`): 188.6 ms in one decision of 180 (239 ms in all) in a timing run of #1942 on a one-core work VM, the other decisions about 50 ms.
- Not the row: the row of 1,000 candidates holds 240 KB of JSON before and 41 to 45 KB after compression (about 49 KB of WAL per decision); 300 commits of such a row took at most 0.40 ms (0.12 ms for 10 candidates), at most 2.5 ms during a checkpoint with many dirty buffers, and no `COMMIT` of 1,600 further decisions took more than 2.0 ms.
- [V7](#v7) records a `COMMIT` of 168.8 ms in run 10 of the volume test as well.
- Repair: none; the cause (the work VM's disk, the server, a lock) is not known.
- An open overrun, not solved: measured in an earlier timing run of #1942 on a one-core work VM (its head not recorded), source `tests/platform/hub/models/test_access_candidates_timing.py`, not reproduced since.
- The owner's decision of 2026-12-21 (option D on #1942) keeps it recorded here; option C (#1963) removes the decision's work from the request, and whether that removes this `COMMIT` is not known.
- By the owner's decision of 2026-12-22 for #1942 (quoted in [V7](#v7)) it is part of the open priority 1 defect of [V7](#v7) and [V33](#v33) at 1,000 candidates, not solved, whose follow-up is #1963; the timing test lists no statement, so its statement budget still fails on such a `COMMIT`.

## Candidates the owner must decide

Calls that look like one of the kinds of ADR-1191 section 5 (a channel that stays open, a held request, a large transfer, a call to another system) but are not named there; listed for the owner's decision, not decided here.
The open calls were compared with the routes of the snapshot fc514f6 for every kind of name section 5 uses (C4 lists the pages that entered later).
A search of the routes the app is built from found no other route with a body limit above 1 MiB, a streaming answer, a hold or a file answer beyond the web build's, and no other outbound client in a request path (`httpx` in `src/agent_hub` outside the jobs and workers is used only by `agent_hub.loki`).

### C1

- Call: `POST /v1/github/webhooks` (GitHub's deliveries, body up to 1 MiB).
- Why: another system calls the hub, and in the same request a delivery of a core repository is written into the core pull tables (`agent_hub.pulls.handoff`) after one HMAC per active hook secret.

### C2

- Calls: `POST /v1/device/central-transfers/peek`, `/take`, `/answer`, `/redeliver` and `POST /v1/device/central-checks` (the operation hand-over of ADR-538, after the snapshot of ADR-1191 section 6).
- Why: they carry sealed values of operations (results, git states) between devices through the hub, sized by the operation, not by the hub.

### C3

- Call: `GET /v1/device/github-events` (the feed of every hooked owner's deliveries for the platform devices).
- Why: a feed the devices poll after a hint; its page is bounded by count, not in bytes.

### C4

- Calls: the pages `index.html` of the 21 routes of `SPA_ROUTES` that entered `develop` after the snapshot fc514f6 of ADR-1191 section 6 and are not measured (81 routes then, 109 now as `test_static_headers.py` asserts after #2052, two of the snapshot's gone).
- The two pages of the deep link of a pull request entered after them as well and hold as [M40](#m40); so do the two pages `/o/{org}/pulls/repos` and `/o/{org}/pulls/repos/{owner}/{name}` of #1828, which hold as [M62](#m62).
- Under `/o/{org}`: `GET /costs/value` with `/assumptions`, `/models`, `/people`, `/subscriptions` and `/tasks`, `GET /monitoring/runner-usage`, `GET /pulls/obligations` and `/pulls/people`, `GET /repos/{former}` and `/repos/{owner}/{name}`.
- Also under `/o/{org}`: `GET /t/{task}/pulls`, `GET /w/{wg}/pulls/obligations` and `/w/{wg}/pulls/people`; and `GET /offers` and `GET /subscriptions/limits/{subscription}`.
- Since #2052, also under `/o/{org}`: `GET /t/{task}/watchers` and `/t/{task}/worklogs` of WM-17 (#1838), and `GET /topics`, `/topics/all` and `/topics/{topic}` of WM-18, screens of the web client the hub had answered with 404 on a direct load.
- Why: each answers the whole page file in one answer like the pages section 5 names, but section 5 names the pages of the snapshot only; by section 6 these have the full duty until the owner decides, so they are `not measured` here.

## Routes

Every route of the hub, one row per route and method (`HEAD` of a `GET` left out), as `python scripts/hub_routes.py` prints them, with the state described in [How it is kept](#how-it-is-kept).
Auth is the route's auth class, kind the kind the hub's request timing gives its requests.
`POST /v1/device/central-checks/route` is changed by #1384 (open on 2026-12-16): its answer names `channel`, the executor's newest archive channel address, read by the statement `channel.NEWEST` on the index (`executor_id`, `id` DESC) of `hub.central_channel`.
Its figures with that change are [V19](#v19) (until #1507 the held entry M30).

| Method | Path | Auth | Kind | State |
|---|---|---|---|---|
| GET | `/` | anon | plain | open, section 5 |
| GET | `/agents.md` | anon | plain | open, section 5 |
| GET | `/app` | anon | plain | open, section 5 |
| GET | `/assets/{name:path}` | anon | plain | open, section 5 |
| GET | `/build-manifest.json` | anon | plain | open, section 5 |
| GET | `/community` | anon | plain | open, section 5 |
| GET | `/connect` | anon | plain | open, section 5 |
| GET | `/downloads/runner/{name}` | anon | plain | open, section 5 |
| GET | `/github/{owner}/{repo}/pull/{number}` | anon | plain | holds [M40](#m40) |
| GET | `/github/{owner}/{repo}/pull/{number}/all` | anon | plain | holds [M40](#m40) |
| GET | `/icons/{name}` | anon | plain | open, section 5 |
| GET | `/invite` | anon | plain | open, section 5 |
| GET | `/login` | anon | plain | open, section 5 |
| GET | `/manifest.webmanifest` | anon | plain | open, section 5 |
| GET | `/monitors` | anon | plain | open, section 5 |
| GET | `/monitors/all` | anon | plain | open, section 5 |
| GET | `/notifications` | anon | plain | open, section 5 |
| GET | `/o/{org}` | anon | plain | open, section 5 |
| GET | `/o/{org}/audit` | anon | plain | open, section 5 |
| GET | `/o/{org}/billing` | anon | plain | open, section 5 |
| GET | `/o/{org}/costs` | anon | plain | open, section 5 |
| GET | `/o/{org}/costs/models` | anon | plain | open, section 5 |
| GET | `/o/{org}/costs/people` | anon | plain | open, section 5 |
| GET | `/o/{org}/costs/people/{user}` | anon | plain | open, section 5 |
| GET | `/o/{org}/costs/people/{user}/models` | anon | plain | open, section 5 |
| GET | `/o/{org}/costs/tasks` | anon | plain | open, section 5 |
| GET | `/o/{org}/costs/value` | anon | plain | not measured |
| GET | `/o/{org}/costs/value/assumptions` | anon | plain | not measured |
| GET | `/o/{org}/costs/value/models` | anon | plain | not measured |
| GET | `/o/{org}/costs/value/people` | anon | plain | not measured |
| GET | `/o/{org}/costs/value/subscriptions` | anon | plain | not measured |
| GET | `/o/{org}/costs/value/tasks` | anon | plain | not measured |
| GET | `/o/{org}/devices` | anon | plain | open, section 5 |
| GET | `/o/{org}/github` | anon | plain | open, section 5 |
| GET | `/o/{org}/members` | anon | plain | open, section 5 |
| GET | `/o/{org}/messages` | anon | plain | open, section 5 |
| GET | `/o/{org}/messages/all` | anon | plain | open, section 5 |
| GET | `/o/{org}/messages/{member}` | anon | plain | open, section 5 |
| GET | `/o/{org}/messages/{member}/all` | anon | plain | open, section 5 |
| GET | `/o/{org}/milestones` | anon | plain | open, section 5 |
| GET | `/o/{org}/milestones/all` | anon | plain | open, section 5 |
| GET | `/o/{org}/milestones/new` | anon | plain | open, section 5 |
| GET | `/o/{org}/milestones/{milestone}` | anon | plain | open, section 5 |
| GET | `/o/{org}/milestones/{milestone}/edit` | anon | plain | open, section 5 |
| GET | `/o/{org}/milestones/{milestone}/items` | anon | plain | open, section 5 |
| GET | `/o/{org}/milestones/{milestone}/prs` | anon | plain | open, section 5 |
| GET | `/o/{org}/milestones/{milestone}/tasks` | anon | plain | open, section 5 |
| GET | `/o/{org}/monitoring` | anon | plain | open, section 5 |
| GET | `/o/{org}/monitoring/runner-usage` | anon | plain | not measured |
| GET | `/o/{org}/monitoring/unassigned` | anon | plain | open, section 5 |
| GET | `/o/{org}/open-pulls` | anon | plain | not measured |
| GET | `/o/{org}/open-pulls/all` | anon | plain | not measured |
| GET | `/o/{org}/people` | anon | plain | open, section 5 |
| GET | `/o/{org}/pulls` | anon | plain | open, section 5 |
| GET | `/o/{org}/pulls/all` | anon | plain | open, section 5 |
| GET | `/o/{org}/pulls/obligations` | anon | plain | not measured |
| GET | `/o/{org}/pulls/people` | anon | plain | not measured |
| GET | `/o/{org}/pulls/repos` | anon | plain | holds [M62](#m62) |
| GET | `/o/{org}/pulls/repos/{owner}/{name}` | anon | plain | holds [M62](#m62) |
| GET | `/o/{org}/repos` | anon | plain | open, section 5 |
| GET | `/o/{org}/repos/all` | anon | plain | open, section 5 |
| GET | `/o/{org}/repos/{former}` | anon | plain | not measured |
| GET | `/o/{org}/repos/{owner}/{name}` | anon | plain | not measured |
| GET | `/o/{org}/s/{session}` | anon | plain | open, section 5 |
| GET | `/o/{org}/settings/pull-overview` | anon | plain | not measured |
| GET | `/o/{org}/settings/task-handling` | anon | plain | open, section 5 |
| GET | `/o/{org}/situation` | anon | plain | open, section 5 |
| GET | `/o/{org}/skills` | anon | plain | open, section 5 |
| GET | `/o/{org}/starts` | anon | plain | open, section 5 |
| GET | `/o/{org}/t/{task}` | anon | plain | open, section 5 |
| GET | `/o/{org}/t/{task}/children` | anon | plain | holds [M48](#m48) |
| GET | `/o/{org}/t/{task}/pulls` | anon | plain | not measured |
| GET | `/o/{org}/t/{task}/watchers` | anon | plain | not measured |
| GET | `/o/{org}/t/{task}/worklogs` | anon | plain | not measured |
| GET | `/o/{org}/tasks` | anon | plain | open, section 5 |
| GET | `/o/{org}/tasks/all` | anon | plain | open, section 5 |
| GET | `/o/{org}/topics` | anon | plain | not measured |
| GET | `/o/{org}/topics/all` | anon | plain | not measured |
| GET | `/o/{org}/topics/{topic}` | anon | plain | not measured |
| GET | `/o/{org}/w/{wg}` | anon | plain | open, section 5 |
| GET | `/o/{org}/w/{wg}/all` | anon | plain | open, section 5 |
| GET | `/o/{org}/w/{wg}/pulls` | anon | plain | open, section 5 |
| GET | `/o/{org}/w/{wg}/pulls/all` | anon | plain | open, section 5 |
| GET | `/o/{org}/w/{wg}/pulls/obligations` | anon | plain | not measured |
| GET | `/o/{org}/w/{wg}/pulls/people` | anon | plain | not measured |
| GET | `/o/{org}/w/{wg}/settings` | anon | plain | open, section 5 |
| GET | `/o/{org}/w/{wg}/whiteboard` | anon | plain | open, section 5 |
| GET | `/o/{org}/whiteboard` | anon | plain | open, section 5 |
| GET | `/o/{org}/workgroups` | anon | plain | open, section 5 |
| GET | `/offers` | anon | plain | not measured |
| GET | `/orchestrator` | anon | plain | open, section 5 |
| GET | `/platform/fleet` | anon | plain | open, section 5 |
| GET | `/platform/fleet/all` | anon | plain | open, section 5 |
| GET | `/platform/fleet/work-starts` | anon | plain | holds [M47](#m47) |
| GET | `/platform/fleet/{device}` | anon | plain | open, section 5 |
| GET | `/platform/invites` | anon | plain | open, section 5 |
| GET | `/recover` | anon | plain | open, section 5 |
| GET | `/security` | anon | plain | open, section 5 |
| GET | `/settings` | anon | plain | open, section 5 |
| GET | `/settings/connections` | anon | plain | open, section 5 |
| GET | `/settings/connections/vault` | anon | plain | open, section 5 |
| GET | `/settings/preferences` | anon | plain | open, section 5 |
| GET | `/subscriptions` | anon | plain | open, section 5 |
| GET | `/subscriptions/access` | anon | plain | open, section 5 |
| GET | `/subscriptions/all` | anon | plain | open, section 5 |
| GET | `/subscriptions/limits/{subscription}` | anon | plain | not measured |
| GET | `/subscriptions/manage` | anon | plain | open, section 5 |
| GET | `/subscriptions/manage/all` | anon | plain | open, section 5 |
| GET | `/subscriptions/usage` | anon | plain | open, section 5 |
| GET | `/subscriptions/usage/all` | anon | plain | open, section 5 |
| GET | `/subscriptions/usage/people` | anon | plain | open, section 5 |
| GET | `/subscriptions/usage/{subscription}` | anon | plain | open, section 5 |
| GET | `/support` | anon | plain | open, section 5 |
| GET | `/support/{org}/{wg}` | anon | plain | open, section 5 |
| GET | `/support/{org}/{wg}/{task}` | anon | plain | open, section 5 |
| GET | `/sw.js` | anon | plain | open, section 5 |
| POST | `/v1/agent-accounts` | anon | plain | not measured |
| POST | `/v1/agent-pairings` | anon | plain | not measured |
| GET | `/v1/agent-pairings/{pairing_id}` | anon | plain | not measured |
| POST | `/v1/agent-pairings/{pairing_id}/orchestrator-handover` | browser | plain | not measured |
| POST | `/v1/agent/claim` | agent | plain | not measured |
| GET | `/v1/agent/handover` | agent | plain | not measured |
| POST | `/v1/agent/identity` | agent | plain | open, section 5 |
| GET | `/v1/agent/me` | agent | plain | not measured |
| GET | `/v1/community` | browser | plain | not measured |
| POST | `/v1/community/epochs` | browser | plain | not measured |
| POST | `/v1/community/join` | browser | plain | not measured |
| GET | `/v1/community/messages` | browser | plain | not measured |
| POST | `/v1/community/messages` | browser | plain | not measured |
| DELETE | `/v1/community/messages/{id}` | browser | plain | not measured |
| GET | `/v1/community/moderators` | root | plain | not measured |
| POST | `/v1/community/moderators` | root | plain | not measured |
| GET | `/v1/community/mutes` | browser | plain | not measured |
| DELETE | `/v1/community/mutes/{user}` | browser | plain | not measured |
| PUT | `/v1/community/mutes/{user}` | browser | plain | not measured |
| PUT | `/v1/community/read` | browser | plain | not measured |
| PUT | `/v1/community/request` | browser | plain | not measured |
| POST | `/v1/community/request/reject` | browser | plain | not measured |
| GET | `/v1/community/requests` | browser | plain | not measured |
| POST | `/v1/community/requests/wraps` | browser | plain | not measured |
| POST | `/v1/community/wraps` | browser | plain | not measured |
| GET | `/v1/config` | anon | plain | not measured |
| GET | `/v1/deploy-targets/{id}` | browser | plain | partly measured [P9](#p9) |
| PUT | `/v1/deploy-targets/{id}/ask` | browser | plain | partly measured [P9](#p9) |
| GET | `/v1/deploy-targets/{id}/entries` | anon_or_browser | plain | partly measured [P9](#p9) |
| POST | `/v1/deploy-targets/{id}/proposals` | anon | plain | partly measured [P9](#p9) |
| POST | `/v1/deploy-targets/{id}/retire` | browser | plain | partly measured [P9](#p9) |
| POST | `/v1/deploy-targets/{id}/signatures` | browser | plain | partly measured [P9](#p9) |
| PUT | `/v1/deploy-targets/{id}/status` | anon | plain | partly measured [P9](#p9) |
| POST | `/v1/device-requests` | browser | plain | violation [V61](#v61) |
| GET | `/v1/device-requests/{id}` | browser | plain | not measured |
| GET | `/v1/device/attachments/{object}/chunks/{index}` | device | plain | open, section 5 |
| POST | `/v1/device/auto-merge-attempts` | device | plain | not measured |
| POST | `/v1/device/central-builds/reports` | device | plain | violation [V44](#v44) |
| POST | `/v1/device/central-builds/steps` | device | plain | violation [V18](#v18) |
| POST | `/v1/device/central-checks` | device | plain | violation [V20](#v20) |
| POST | `/v1/device/central-checks/route` | device | plain | violation [V19](#v19) |
| GET | `/v1/device/central-secrets` | device | plain | not measured |
| POST | `/v1/device/central-transfers/answer` | device | plain | violation [V20](#v20) |
| POST | `/v1/device/central-transfers/peek` | device | plain | violation [V20](#v20) |
| POST | `/v1/device/central-transfers/redeliver` | device | plain | violation [V20](#v20) |
| POST | `/v1/device/central-transfers/take` | device | plain | holds [M37](#m37) |
| GET | `/v1/device/contexts/{object}` | device | plain | not measured |
| GET | `/v1/device/contexts/{object}/chunks/{index}` | device | plain | open, section 5 |
| PUT | `/v1/device/contexts/{object}/chunks/{index}` | device | plain | open, section 5 |
| POST | `/v1/device/contexts/{object}/commit` | device | plain | not measured |
| GET | `/v1/device/core-pulls/{owner}/{name}/{number}` | device | plain | holds [M65](#m65) |
| GET | `/v1/device/core-repos` | device | plain | not measured |
| GET | `/v1/device/credentials/{owner}/{kind}` | device | plain | not measured |
| PUT | `/v1/device/credentials/{owner}/{kind}` | device | plain | holds [M54](#m54) |
| POST | `/v1/device/enroll` | device_enroll | plain | not measured |
| GET | `/v1/device/fix-orders` | device | plain | violation [V17](#v17) |
| POST | `/v1/device/fix-orders/{id}` | device | plain | violation [V17](#v17) |
| POST | `/v1/device/github-budgets` | device | plain | violation [V65](#v65) |
| GET | `/v1/device/github-events` | device | plain | not measured |
| GET | `/v1/device/github-identities` | device | plain | not measured |
| GET | `/v1/device/github-identities/{id}` | device | plain | not measured |
| PUT | `/v1/device/github-identities/{id}` | device | plain | not measured |
| POST | `/v1/device/host/request` | device | long_poll | open, section 5 |
| GET | `/v1/device/launcher/orders` | device | plain | holds [M72](#m72) |
| POST | `/v1/device/launcher/orders/{id}/result` | device | plain | holds [M72](#m72) |
| POST | `/v1/device/launcher/report` | device | plain | holds [M72](#m72) |
| GET | `/v1/device/logs` | device | plain | not measured |
| POST | `/v1/device/loki/claim` | device | plain | not measured |
| POST | `/v1/device/loki/query` | device | plain | open, section 5 |
| GET | `/v1/device/mailboxes` | device | plain | not measured |
| PUT | `/v1/device/mailboxes/{id}` | device | plain | not measured |
| POST | `/v1/device/mailboxes/{id}/use` | device | plain | not measured |
| POST | `/v1/device/mailboxes/{id}/write-use` | device | plain | not measured |
| POST | `/v1/device/minted-handovers` | device | plain | not measured |
| POST | `/v1/device/minted-handovers/confirm` | device | plain | not measured |
| GET | `/v1/device/model-credentials/{owner}/{kind}` | device | plain | not measured |
| PUT | `/v1/device/model-credentials/{owner}/{kind}` | device | plain | not measured |
| GET | `/v1/device/notices` | device | plain | violation [V24](#v24) |
| POST | `/v1/device/notices/{id}` | device | plain | violation [V24](#v24) |
| POST | `/v1/device/operations` | device | plain | violation [V33](#v33) |
| POST | `/v1/device/orchestrator-pairings` | device | plain | not measured |
| POST | `/v1/device/outbox` | device | plain | open, section 5; violation [V2](#v2) |
| GET | `/v1/device/personal-rules/{owner}` | device | plain | not measured |
| POST | `/v1/device/platform-join` | device | plain | not measured |
| GET | `/v1/device/platform-key` | device | plain | violation [V54](#v54) |
| POST | `/v1/device/platform-key/wraps` | device | plain | open, section 5 |
| GET | `/v1/device/platform-log` | device | plain | not measured |
| POST | `/v1/device/pr-involvement` | device | plain | not measured |
| POST | `/v1/device/pr-links` | device | plain | not measured |
| GET | `/v1/device/pr-links/{wg}/{epoch}/{tag}` | device | plain | not measured |
| POST | `/v1/device/pr-outcomes` | device | plain | violation [V9](#v9) |
| GET | `/v1/device/pr-watch` | device | plain | violation [V17](#v17) |
| POST | `/v1/device/pr-watch` | device | plain | open, section 5; violation [V17](#v17) |
| GET | `/v1/device/pull` | device | plain | open, section 5; violation [V56](#v56) |
| POST | `/v1/device/relay-grants` | device | plain | not measured |
| POST | `/v1/device/renewal-handovers` | device | plain | open, section 5 |
| POST | `/v1/device/renewal-handovers/confirm` | device | plain | not measured |
| GET | `/v1/device/requests/{id}` | device | plain | not measured |
| POST | `/v1/device/requests/{id}/picture` | device | plain | not measured |
| POST | `/v1/device/requests/{id}/responses` | device | plain | not measured |
| POST | `/v1/device/run-placements/cancel` | device | plain | violation [V66](#v66) |
| POST | `/v1/device/run-placements/report` | device | plain | violation [V66](#v66) |
| POST | `/v1/device/sessions/{session}/browser/live` | device | plain | not measured |
| GET | `/v1/device/sessions/{session}/orchestrator` | device | plain | not measured |
| GET | `/v1/device/state` | device | plain | violation [V1](#v1) |
| GET | `/v1/device/subscriptions` | device | plain | violation [V54](#v54) |
| GET | `/v1/device/subscriptions/{id}` | device | plain | not measured |
| PUT | `/v1/device/subscriptions/{id}` | device | plain | not measured |
| GET | `/v1/device/tasks/{task}` | device | plain | violation [V54](#v54) |
| GET | `/v1/device/tasks/{task}/ci` | device | plain | holds [M9](#m9) |
| PUT | `/v1/device/tasks/{task}/modes/{mode}` | device | plain | not measured |
| PUT | `/v1/device/tasks/{task}/modes/{mode}/driver` | device | plain | holds [M10](#m10) |
| PUT | `/v1/device/tasks/{task}/monitor/check` | device | plain | not measured |
| GET | `/v1/device/tasks/{task}/monitor/check/{version}` | device | plain | not measured |
| PUT | `/v1/device/tasks/{task}/monitor/interval` | device | plain | not measured |
| PUT | `/v1/device/tasks/{task}/monitor/mutes/{digest}` | device | plain | not measured |
| PUT | `/v1/device/tasks/{task}/monitor/runs/{run}` | device | plain | open, section 5 |
| GET | `/v1/device/tasks/{task}/monitor/runs/{run}/sealed` | device | plain | not measured |
| PUT | `/v1/device/tasks/{task}/monitor/turns/{ref}` | device | plain | not measured |
| PUT | `/v1/device/tasks/{task}/monitor/wakes/{wake}` | device | plain | not measured |
| PUT | `/v1/device/telegram/{owner}` | device | plain | not measured |
| WEBSOCKET | `/v1/device/terminal/{request}` | device | websocket | open, section 5 |
| POST | `/v1/device/vault/items/{id}/use` | device | plain | not measured |
| WEBSOCKET | `/v1/device/vnc/{request}` | device | websocket | open, section 5 |
| POST | `/v1/device/work-start` | device | plain | violation [V23](#v23) |
| GET | `/v1/device/workgroups/{wg}/audit` | device | plain | violation [V54](#v54) |
| GET | `/v1/device/workgroups/{wg}/metrics` | device | plain | violation [V55](#v55) |
| GET | `/v1/device/workgroups/{wg}/operations` | device | plain | violation [V54](#v54) |
| GET | `/v1/device/workgroups/{wg}/tasks` | device | plain | violation [V54](#v54) |
| GET | `/v1/device/workgroups/{wg}/usage` | device | plain | not measured |
| GET | `/v1/device/wraps` | device | plain | not measured |
| POST | `/v1/device/wraps` | device | plain | not measured |
| WEBSOCKET | `/v1/device/ws` | device | websocket | open, section 5 |
| GET | `/v1/direct-messages` | browser | plain | not measured |
| POST | `/v1/direct-messages` | browser | plain | not measured |
| GET | `/v1/direct-messages/conversations` | browser | plain | not measured |
| PUT | `/v1/direct-messages/read` | browser | plain | not measured |
| GET | `/v1/direct-messages/{id}` | browser | plain | not measured |
| POST | `/v1/events` | browser | plain | open, section 5 |
| PUT | `/v1/github-defaults/{scope}/{scope_id}` | browser | plain | not measured |
| DELETE | `/v1/github-identities/{id}` | browser | plain | not measured |
| GET | `/v1/github-identities/{id}` | browser | plain | not measured |
| PUT | `/v1/github-identities/{id}` | browser | plain | open, section 5; holds [M59](#m59) |
| PUT | `/v1/github-identities/{id}/head-read-installation` | browser | plain | violation [V59](#v59) |
| PUT | `/v1/github-identities/{id}/installation` | browser | plain | violation [V52](#v52) |
| PUT | `/v1/github-identities/{id}/primary` | browser | plain | not measured |
| PUT | `/v1/github-identities/{id}/workgroups` | browser | plain | not measured |
| POST | `/v1/github/webhooks` | anon | plain | violation [V50](#v50) |
| GET | `/v1/health` | anon | plain | not measured |
| GET | `/v1/health/backup` | anon | plain | not measured |
| GET | `/v1/health/subscriptions` | anon | plain | holds [M46](#m46) |
| POST | `/v1/invites/lookup` | anon | plain | not measured |
| DELETE | `/v1/mailboxes/{id}` | browser | plain | not measured |
| GET | `/v1/mailboxes/{id}` | browser | plain | not measured |
| PUT | `/v1/mailboxes/{id}` | browser | plain | open, section 5 |
| PUT | `/v1/mailboxes/{id}/write` | browser | plain | not measured |
| GET | `/v1/me` | browser | plain | holds [M58](#m58) |
| DELETE | `/v1/me/agents` | browser | plain | not measured |
| GET | `/v1/me/agents` | browser | plain | not measured |
| POST | `/v1/me/agents` | browser | plain | open, section 5 |
| DELETE | `/v1/me/agents/{agent_id}` | browser | plain | not measured |
| GET | `/v1/me/approval-passkeys` | browser | plain | partly measured [P5](#p5) |
| POST | `/v1/me/approval-passkeys/register/begin` | browser | plain | violation [V38](#v38) |
| POST | `/v1/me/approval-passkeys/register/finish` | browser | plain | violation [V38](#v38) |
| DELETE | `/v1/me/approval-passkeys/{credential_id}` | browser | plain | partly measured [P5](#p5) |
| GET | `/v1/me/attention/summary` | browser | plain | violation [V14](#v14) |
| GET | `/v1/me/audit` | browser | plain | not measured |
| GET | `/v1/me/bundles/recovery` | browser | plain | not measured |
| PUT | `/v1/me/bundles/{slot}` | browser | plain | not measured |
| GET | `/v1/me/credentials` | browser | plain | not measured |
| POST | `/v1/me/credentials/rotate` | browser | plain | open, section 5; holds [M55](#m55) |
| DELETE | `/v1/me/credentials/{kind}` | browser | plain | not measured |
| GET | `/v1/me/credentials/{kind}` | browser | plain | not measured |
| PUT | `/v1/me/credentials/{kind}` | browser | plain | violation [V48](#v48) |
| GET | `/v1/me/devices` | browser | plain | violation [V43](#v43) |
| GET | `/v1/me/github-identities` | browser | plain | violation [V29](#v29) |
| GET | `/v1/me/host` | browser | plain | violation [V27](#v27) |
| PUT | `/v1/me/host` | browser | plain | partly measured [P8](#p8) |
| POST | `/v1/me/host/answer` | browser | plain | partly measured [P8](#p8) |
| POST | `/v1/me/host/poll` | browser | long_poll | open, section 5; partly measured [P8](#p8) |
| GET | `/v1/me/invitees` | browser | plain | holds [M5](#m5) |
| GET | `/v1/me/mailboxes` | browser | plain | not measured |
| GET | `/v1/me/model-credentials` | browser | plain | not measured |
| DELETE | `/v1/me/model-credentials/{kind}` | browser | plain | not measured |
| PUT | `/v1/me/model-credentials/{kind}` | browser | plain | not measured |
| GET | `/v1/me/orchestrator` | browser | plain | violation [V5](#v5) |
| GET | `/v1/me/personal-rules` | browser | plain | not measured |
| GET | `/v1/me/pr-involvement` | browser | plain | violation [V30](#v30) |
| GET | `/v1/me/push-subscriptions` | browser | plain | not measured |
| POST | `/v1/me/push-subscriptions` | browser | plain | not measured |
| DELETE | `/v1/me/push-subscriptions/{id}` | browser | plain | not measured |
| GET | `/v1/me/quotas` | browser | plain | not measured |
| POST | `/v1/me/recovery/begin` | browser | plain | not measured |
| DELETE | `/v1/me/registration` | browser | plain | partly measured [P5](#p5) |
| PUT | `/v1/me/settings` | browser | plain | violation [V25](#v25) |
| GET | `/v1/me/step-confirmations` | browser | plain | holds [M67](#m67) |
| POST | `/v1/me/step-confirmations/{confirmation_id}/confirm` | browser | plain | holds [M67](#m67) |
| POST | `/v1/me/step-confirmations/{confirmation_id}/decline` | browser | plain | holds [M67](#m67) |
| GET | `/v1/me/subscriptions` | browser | plain | violation [V10](#v10) |
| GET | `/v1/me/subscriptions/summary` | browser | plain | violation [V11](#v11) |
| GET | `/v1/me/subscriptions/usage` | browser | plain | not measured |
| GET | `/v1/me/subscriptions/usage/hours` | browser | plain | not measured |
| GET | `/v1/me/tasks/counts` | browser | plain | holds [M56](#m56) |
| GET | `/v1/me/telegram` | browser | plain | not measured |
| POST | `/v1/me/telegram/test` | browser | plain | violation [V42](#v42) |
| GET | `/v1/me/vault-confirmations` | browser | plain | not measured |
| GET | `/v1/modes` | browser | plain | not measured |
| GET | `/v1/monitoring/capacity` | browser | plain | violation [V28](#v28) |
| GET | `/v1/monitoring/job` | browser | plain | not measured |
| GET | `/v1/monitoring/overview` | browser | plain | violation [V57](#v57) |
| GET | `/v1/monitoring/runner-hours` | browser | plain | violation [V64](#v64) |
| GET | `/v1/monitoring/runner-usage` | browser | plain | violation [V34](#v34) |
| GET | `/v1/monitoring/series` | browser | plain | violation [V58](#v58) |
| GET | `/v1/monitors` | browser | plain | not measured |
| GET | `/v1/notifications` | browser | plain | not measured |
| POST | `/v1/notifications/read` | browser | plain | not measured |
| GET | `/v1/operations/{id}` | browser | plain | not measured |
| POST | `/v1/orgs` | browser | plain | open, section 5 |
| GET | `/v1/orgs/{org}` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/access` | browser | plain | holds [M66](#m66) |
| DELETE | `/v1/orgs/{org}/agent-profiles/{name}` | browser | plain | not measured |
| PUT | `/v1/orgs/{org}/agent-profiles/{name}` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/attention` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/attention/summary` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/audit` | browser | plain | violation [V49](#v49) |
| GET | `/v1/orgs/{org}/audit/verify` | browser | plain | violation [V41](#v41) |
| GET | `/v1/orgs/{org}/billing` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/boards/{board}` | browser | plain | not measured |
| PUT | `/v1/orgs/{org}/boards/{board}` | browser | plain | violation [V40](#v40) |
| POST | `/v1/orgs/{org}/boards/{board}/archive` | browser | plain | violation [V31](#v31) |
| GET | `/v1/orgs/{org}/boards/{board}/backlog` | browser | plain | violation [V31](#v31) |
| GET | `/v1/orgs/{org}/boards/{board}/backlog/tasks` | browser | plain | violation [V31](#v31) |
| GET | `/v1/orgs/{org}/boards/{board}/columns/{column}/cards` | browser | plain | violation [V32](#v32) |
| GET | `/v1/orgs/{org}/boards/{board}/lanes` | browser | plain | violation [V32](#v32) |
| GET | `/v1/orgs/{org}/boards/{board}/sprints` | browser | plain | violation [V31](#v31) |
| POST | `/v1/orgs/{org}/boards/{board}/unarchive` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/boards/{board}/view` | browser | plain | violation [V21](#v21) |
| GET | `/v1/orgs/{org}/catch-up` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/costs` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/costs/people/{user}` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/costs/value` | browser | plain | holds [M4](#m4) |
| GET | `/v1/orgs/{org}/costs/value/settings` | browser | plain | not measured |
| PUT | `/v1/orgs/{org}/costs/value/settings` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/credentials/rotate` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/devices` | browser | plain | violation [V43](#v43) |
| GET | `/v1/orgs/{org}/invites` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/invites` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/invites/{id}/revoke` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/issue-types` | browser | plain | not measured |
| PUT | `/v1/orgs/{org}/issue-types/{type_id}` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/issue-types/{type_id}/archive` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/issue-types/{type_id}/unarchive` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/log` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/log` | browser | plain | open, section 5; partly measured [P8](#p8) |
| GET | `/v1/orgs/{org}/main-agents` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/market-prices` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/merge-freeze` | browser | plain | holds [M49](#m49) |
| PUT | `/v1/orgs/{org}/merge-freeze` | browser | plain | holds [M49](#m49) |
| GET | `/v1/orgs/{org}/merge-managers` | browser | plain | holds [M52](#m52) |
| POST | `/v1/orgs/{org}/merge-managers` | browser | plain | violation [V53](#v53) |
| POST | `/v1/orgs/{org}/merge-managers/{manager}/end` | browser | plain | violation [V53](#v53) |
| GET | `/v1/orgs/{org}/milestones` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/milestones` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/milestones/{milestone}` | browser | plain | not measured |
| PUT | `/v1/orgs/{org}/milestones/{milestone}` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/milestones/{milestone}/cancel` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/milestones/{milestone}/items` | browser | plain | not measured |
| PUT | `/v1/orgs/{org}/milestones/{milestone}/items/{item}/done` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/milestones/{milestone}/items/{item}/end` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/milestones/{milestone}/prs` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/milestones/{milestone}/prs/{link}/end` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/milestones/{milestone}/tasks` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/milestones/{milestone}/tasks/{link}/end` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/models` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/people/agents` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/pr-intents` | browser | plain | holds [M57](#m57) |
| GET | `/v1/orgs/{org}/pull-overview` | browser | plain | holds [M42](#m42) |
| PUT | `/v1/orgs/{org}/pull-overview` | browser | plain | violation [V51](#v51) |
| GET | `/v1/orgs/{org}/pulls` | browser | plain | violation [V37](#v37) |
| GET | `/v1/orgs/{org}/pulls/auto-fix` | browser | plain | violation [V17](#v17) |
| GET | `/v1/orgs/{org}/pulls/changes` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/pulls/ignores` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/pulls/ignores` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/pulls/ignores/{id}/remove` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/pulls/open-counts` | browser | plain | violation [V47](#v47) |
| GET | `/v1/orgs/{org}/pulls/open-list` | browser | plain | holds [M63](#m63) |
| GET | `/v1/orgs/{org}/pulls/open-all` | browser | plain | holds [M68](#m68) |
| GET | `/v1/orgs/{org}/pulls/open-history` | browser | plain | holds [M64](#m64) |
| GET | `/v1/orgs/{org}/pulls/summary` | browser | plain | partly measured [P2](#p2) |
| GET | `/v1/orgs/{org}/pulls/{owner}/{name}/{number}` | browser | plain | not measured |
| PUT | `/v1/orgs/{org}/pulls/{owner}/{name}/{number}/auto-fix` | browser | plain | violation [V17](#v17) |
| GET | `/v1/orgs/{org}/quotas` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/repo-overview` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/repo-watches` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/repo-watches` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/repo-watches/{id}/remove` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/resolutions` | browser | plain | not measured |
| PUT | `/v1/orgs/{org}/resolutions/{resolution}` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/resolutions/{resolution}/archive` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/resolutions/{resolution}/unarchive` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/session-starts` | browser | plain | violation [V12](#v12) |
| GET | `/v1/orgs/{org}/sprints/{sprint}` | browser | plain | violation [V31](#v31) |
| PUT | `/v1/orgs/{org}/sprints/{sprint}` | browser | plain | violation [V31](#v31) |
| POST | `/v1/orgs/{org}/sprints/{sprint}/archive` | browser | plain | violation [V31](#v31) |
| POST | `/v1/orgs/{org}/sprints/{sprint}/complete` | browser | plain | violation [V31](#v31) |
| GET | `/v1/orgs/{org}/sprints/{sprint}/health` | browser | plain | violation [V31](#v31) |
| POST | `/v1/orgs/{org}/sprints/{sprint}/start` | browser | plain | violation [V31](#v31) |
| POST | `/v1/orgs/{org}/sprints/{sprint}/unarchive` | browser | plain | violation [V31](#v31) |
| GET | `/v1/orgs/{org}/subscription-transfers` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/subscription-transfers` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/subscription-transfers/{id}` | browser | plain | not measured |
| PUT | `/v1/orgs/{org}/subscription-transfers/{id}/items/{subscription}` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/subscriptions` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/support` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/task-handling` | browser | plain | not measured |
| PUT | `/v1/orgs/{org}/task-handling` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/tasks/counts` | browser | plain | holds [M56](#m56) |
| GET | `/v1/orgs/{org}/topics/work` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/topics/{topic}/boards` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/topics/{topic}/keys/start` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/topics/{topic}/keys/{number}` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/topics/{topic}/timeline` | browser | plain | violation [V30](#v30) |
| GET | `/v1/orgs/{org}/topics/{topic}/types` | browser | plain | not measured |
| PUT | `/v1/orgs/{org}/topics/{topic}/types` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/topics/{topic}/work` | browser | plain | not measured |
| PUT | `/v1/orgs/{org}/topics/{topic}/workflow` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/usage/hours` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/workflows` | browser | plain | not measured |
| GET | `/v1/orgs/{org}/workflows/{workflow}` | browser | plain | not measured |
| PUT | `/v1/orgs/{org}/workflows/{workflow}` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/workflows/{workflow}/archive` | browser | plain | not measured |
| POST | `/v1/orgs/{org}/workflows/{workflow}/unarchive` | browser | plain | not measured |
| POST | `/v1/passkeys/login/begin` | anon | plain | not measured |
| POST | `/v1/passkeys/login/finish` | anon | plain | not measured |
| POST | `/v1/passkeys/register/begin` | anon_or_browser | plain | partly measured [P5](#p5) |
| POST | `/v1/passkeys/register/finish` | anon_or_browser | plain | violation [V38](#v38) |
| DELETE | `/v1/passkeys/{credential_id}` | browser | plain | not measured |
| DELETE | `/v1/personal-rules/{id}` | browser | plain | not measured |
| GET | `/v1/personal-rules/{id}` | browser | plain | not measured |
| PUT | `/v1/personal-rules/{id}` | browser | plain | open, section 5 |
| GET | `/v1/platform/central` | root | plain | not measured |
| POST | `/v1/platform/central` | root | plain | not measured |
| GET | `/v1/platform/build-rules` | root | plain | holds [M23](#m23) |
| POST | `/v1/platform/build-rules` | root | plain | violation [V45](#v45) |
| GET | `/v1/platform/central-secrets` | root | plain | not measured |
| POST | `/v1/platform/central-secrets` | root | plain | violation [V46](#v46) |
| PUT | `/v1/platform/devices/{device}/pause` | browser | plain | not measured |
| POST | `/v1/platform/devices/{device}/retire` | browser | plain | not measured |
| PUT | `/v1/platform/devices/{device}/vm-class` | browser | plain | not measured |
| GET | `/v1/platform/enrollments` | root | plain | not measured |
| GET | `/v1/platform/fleet` | browser | plain | violation [V43](#v43) |
| GET | `/v1/platform/github-budgets` | browser | plain | not measured |
| GET | `/v1/platform/github-capacity` | browser | plain | holds [M70](#m70) |
| GET | `/v1/platform/github-capacity/breakdown` | browser | plain | violation [V63](#v63) |
| GET | `/v1/platform/github-hooks` | browser | plain | not measured |
| POST | `/v1/platform/github-hooks` | browser | plain | not measured |
| POST | `/v1/platform/github-hooks/{id}/retire` | browser | plain | not measured |
| GET | `/v1/platform/invites` | browser | plain | not measured |
| POST | `/v1/platform/invites` | browser | plain | not measured |
| POST | `/v1/platform/invites/{id}/revoke` | browser | plain | not measured |
| GET | `/v1/platform/key` | root | plain | not measured |
| POST | `/v1/platform/key` | root | plain | open, section 5 |
| GET | `/v1/platform/log` | browser | plain | not measured |
| POST | `/v1/platform/log` | root | plain | violation [V26](#v26) |
| PUT | `/v1/platform/support/{user}` | root | plain | not measured |
| GET | `/v1/platform/ui-health` | browser | plain | holds [M53](#m53) |
| GET | `/v1/platform/users/{user}` | root | plain | not measured |
| GET | `/v1/platform/waiting` | root | plain | not measured |
| GET | `/v1/public/vm-offers` | anon | plain | not measured |
| GET | `/v1/push/key` | browser | plain | not measured |
| POST | `/v1/recovery/begin` | anon | plain | not measured |
| POST | `/v1/recovery/finish` | anon | plain | partly measured [P5](#p5) |
| GET | `/v1/scopes/{scope_id}/events` | browser | plain | open, section 5 |
| GET | `/v1/scopes/{scope_id}/removed-events` | browser | plain | not measured |
| POST | `/v1/session/end` | browser | plain | not measured |
| POST | `/v1/session/renew` | browser | plain | not measured |
| GET | `/v1/sessions/{session}` | browser | plain | violation [V4](#v4) |
| POST | `/v1/sessions/{session}/control` | browser | plain | not measured |
| GET | `/v1/sessions/{session}/orchestrator` | browser | plain | not measured |
| POST | `/v1/sessions/{session}/orchestrator` | browser | plain | not measured |
| WEBSOCKET | `/v1/sessions/{session}/terminal/{request}` | browser | websocket | open, section 5 |
| GET | `/v1/stream` | browser | stream | open, section 5 |
| DELETE | `/v1/subscriptions/{id}` | browser | plain | not measured |
| GET | `/v1/subscriptions/{id}` | browser | plain | not measured |
| PUT | `/v1/subscriptions/{id}` | browser | plain | open, section 5; violation [V25](#v25) |
| GET | `/v1/subscriptions/{id}/limits` | browser | plain | not measured |
| GET | `/v1/support/releases` | browser | plain | not measured |
| POST | `/v1/tasks` | browser | plain | violation [V7](#v7) |
| POST | `/v1/tasks/rank` | browser | plain | not measured |
| GET | `/v1/tasks/{task}` | browser | plain | violation [V60](#v60) |
| PUT | `/v1/tasks/{task}/agent-profile` | browser | plain | not measured |
| GET | `/v1/tasks/{task}/charges` | browser | plain | not measured |
| POST | `/v1/tasks/{task}/close` | browser | plain | not measured |
| GET | `/v1/tasks/{task}/consumption` | browser | plain | not measured |
| GET | `/v1/tasks/{task}/contexts` | browser | plain | not measured |
| PUT | `/v1/tasks/{task}/fields` | browser | plain | violation [V39](#v39) |
| GET | `/v1/tasks/{task}/follow` | browser | plain | holds [M69](#m69) |
| PUT | `/v1/tasks/{task}/github-identity` | browser | plain | not measured |
| GET | `/v1/tasks/{task}/glance` | browser | plain | partly measured [P2](#p2) |
| PUT | `/v1/tasks/{task}/handling` | browser | plain | not measured |
| GET | `/v1/tasks/{task}/links` | browser | plain | not measured |
| POST | `/v1/tasks/{task}/links` | browser | plain | not measured |
| DELETE | `/v1/tasks/{task}/links/{link}` | browser | plain | not measured |
| GET | `/v1/tasks/{task}/logs/{object}` | browser | plain | not measured |
| GET | `/v1/tasks/{task}/logs/{object}/chunks/{index}` | browser | plain | open, section 5 |
| POST | `/v1/tasks/{task}/mentions` | browser | plain | not measured |
| PUT | `/v1/tasks/{task}/model` | browser | plain | violation [V25](#v25) |
| POST | `/v1/tasks/{task}/model-consent` | browser | plain | holds [M58](#m58) |
| DELETE | `/v1/tasks/{task}/modes/{mode}` | browser | plain | partly measured [P8](#p8) |
| PUT | `/v1/tasks/{task}/modes/{mode}` | browser | plain | violation [V62](#v62) |
| GET | `/v1/tasks/{task}/monitor` | browser | plain | not measured |
| PUT | `/v1/tasks/{task}/monitor` | browser | plain | partly measured [P8](#p8) |
| GET | `/v1/tasks/{task}/operations` | browser | plain | not measured |
| DELETE | `/v1/tasks/{task}/pin` | browser | plain | not measured |
| PUT | `/v1/tasks/{task}/pin` | browser | plain | not measured |
| PUT | `/v1/tasks/{task}/placement` | browser | plain | not measured |
| POST | `/v1/tasks/{task}/prompts` | browser | plain | violation [V6](#v6) |
| POST | `/v1/tasks/{task}/prompts/{event}/withdraw` | browser | plain | violation [V8](#v8) |
| GET | `/v1/tasks/{task}/queue` | browser | plain | violation [V3](#v3) |
| GET | `/v1/tasks/{task}/transitions` | browser | plain | not measured |
| DELETE | `/v1/tasks/{task}/watch` | browser | plain | not measured |
| PUT | `/v1/tasks/{task}/watch` | browser | plain | not measured |
| GET | `/v1/tasks/{task}/watchers` | browser | plain | not measured |
| POST | `/v1/tasks/{task}/watchers` | browser | plain | not measured |
| GET | `/v1/tasks/{task}/worklogs` | browser | plain | not measured |
| POST | `/v1/tasks/{task}/worklogs` | browser | plain | not measured |
| POST | `/v1/tasks/{task}/worklogs/{worklog}/void` | browser | plain | not measured |
| POST | `/v1/telemetry/ui` | anon | plain | violation [V35](#v35) |
| GET | `/v1/users/lookup` | browser | plain | not measured |
| GET | `/v1/users/{user}/identity` | browser | plain | not measured |
| GET | `/v1/vault/items` | browser | plain | not measured |
| GET | `/v1/vault/items/{id}` | browser | plain | not measured |
| PUT | `/v1/vault/items/{id}` | browser | plain | open, section 5 |
| PUT | `/v1/vault/items/{id}/confirmations/{operation}` | browser | plain | not measured |
| PUT | `/v1/vault/items/{id}/policy` | browser | plain | not measured |
| POST | `/v1/vault/items/{id}/revoke` | browser | plain | not measured |
| PUT | `/v1/vault/items/{id}/send` | browser | plain | not measured |
| PUT | `/v1/vault/items/{id}/vm` | browser | plain | not measured |
| PUT | `/v1/vault/items/{id}/vm/sessions/{session}` | browser | plain | not measured |
| WEBSOCKET | `/v1/vnc/{request}` | browser | websocket | open, section 5 |
| GET | `/v1/whiteboards` | browser | plain | not measured |
| GET | `/v1/whiteboards/{entry}/history` | browser | plain | not measured |
| GET | `/v1/workgroups/{wg}` | browser | plain | not measured |
| PUT | `/v1/workgroups/{wg}/agent-default` | browser | plain | not measured |
| GET | `/v1/workgroups/{wg}/agent-profiles` | browser | plain | not measured |
| DELETE | `/v1/workgroups/{wg}/agent-profiles/{name}` | browser | plain | not measured |
| PUT | `/v1/workgroups/{wg}/agent-profiles/{name}` | browser | plain | not measured |
| GET | `/v1/workgroups/{wg}/attachments/{object}/chunks/{index}` | browser | plain | open, section 5 |
| PUT | `/v1/workgroups/{wg}/attachments/{object}/chunks/{index}` | browser | plain | open, section 5 |
| POST | `/v1/workgroups/{wg}/attachments/{object}/commit` | browser | plain | not measured |
| GET | `/v1/workgroups/{wg}/auto-merge` | browser | plain | not measured |
| PUT | `/v1/workgroups/{wg}/auto-merge` | browser | plain | not measured |
| GET | `/v1/workgroups/{wg}/charges` | browser | plain | not measured |
| GET | `/v1/workgroups/{wg}/deploy-targets` | browser | plain | partly measured [P9](#p9) |
| POST | `/v1/workgroups/{wg}/deploy-targets` | browser | plain | partly measured [P9](#p9) |
| GET | `/v1/workgroups/{wg}/device-candidates` | browser | plain | not measured |
| PUT | `/v1/workgroups/{wg}/host` | browser | plain | partly measured [P8](#p8) |
| GET | `/v1/workgroups/{wg}/logs` | browser | plain | not measured |
| PUT | `/v1/workgroups/{wg}/logs` | browser | plain | not measured |
| GET | `/v1/workgroups/{wg}/mac-booking` | browser | plain | not measured |
| POST | `/v1/workgroups/{wg}/mac-booking` | browser | plain | not measured |
| POST | `/v1/workgroups/{wg}/mac-booking/end` | browser | plain | not measured |
| PUT | `/v1/workgroups/{wg}/mac-booking/holder` | browser | plain | not measured |
| GET | `/v1/workgroups/{wg}/merge-constraints` | browser | plain | holds [M60](#m60) |
| PUT | `/v1/workgroups/{wg}/merge-constraints` | browser | plain | holds [M60](#m60) |
| GET | `/v1/workgroups/{wg}/merge-grants` | browser | plain | holds [M49](#m49) |
| POST | `/v1/workgroups/{wg}/merge-grants` | browser | plain | holds [M49](#m49) |
| POST | `/v1/workgroups/{wg}/merge-grants/{grant}/revoke` | browser | plain | violation [V22](#v22) |
| GET | `/v1/workgroups/{wg}/merge-orders` | browser | plain | holds [M34](#m34) |
| POST | `/v1/workgroups/{wg}/merge-orders` | browser | plain | violation [V22](#v22) |
| POST | `/v1/workgroups/{wg}/merge-orders/{order}/end` | browser | plain | violation [V22](#v22) |
| GET | `/v1/workgroups/{wg}/merge-requests` | browser | plain | holds [M49](#m49) |
| POST | `/v1/workgroups/{wg}/merge-requests` | browser | plain | holds [M49](#m49) |
| POST | `/v1/workgroups/{wg}/merge-requests/{request}/cancel` | browser | plain | violation [V22](#v22) |
| GET | `/v1/workgroups/{wg}/release-approvals` | browser | plain | holds [M61](#m61) |
| POST | `/v1/workgroups/{wg}/release-approvals` | browser | plain | holds [M61](#m61) |
| GET | `/v1/workgroups/{wg}/placement` | browser | plain | not measured |
| PUT | `/v1/workgroups/{wg}/placement` | browser | plain | not measured |
| POST | `/v1/workgroups/{wg}/pr-involvement` | browser | plain | not measured |
| GET | `/v1/workgroups/{wg}/pr-involvement/{epoch}/{tag}` | browser | plain | not measured |
| GET | `/v1/workgroups/{wg}/pr-links` | browser | plain | violation [V36](#v36) |
| POST | `/v1/workgroups/{wg}/pr-links` | browser | plain | not measured |
| DELETE | `/v1/workgroups/{wg}/pr-links/{epoch}/{tag}` | browser | plain | not measured |
| GET | `/v1/workgroups/{wg}/pr-links/{epoch}/{tag}` | browser | plain | not measured |
| PUT | `/v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee` | browser | plain | not measured |
| PUT | `/v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge` | browser | plain | partly measured [P8](#p8) |
| GET | `/v1/workgroups/{wg}/tasks` | browser | plain | violation [V16](#v16) |
| POST | `/v1/workgroups/{wg}/vms/{vm}/switch` | browser | plain | not measured |
| GET | `/v1/wraps` | browser | plain | not measured |
| POST | `/v1/wraps` | browser | plain | open, section 5 |
| GET | `/{rest:path}` | anon | plain | open, section 5; holds [M40](#m40) |
