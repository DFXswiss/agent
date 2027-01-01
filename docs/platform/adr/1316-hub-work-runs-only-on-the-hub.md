# ADR-1316: Hub work runs only on the hub - runner devices run CI, sessions and VMs

Status: Accepted (2026-12-15; rule E-88 of the owner).
D-2 to D-6 of section 9 and the new D-7 were decided by the orchestrator on 2026-12-15 (22:15 CET, the recommended option for each) under the owner's mandate of 2026-12-15 (finish every open pull request, decide alone), and the owner may reverse each of them.
D-1 was decided by the owner on 2026-12-18 for the merge (P6) with a separate GitHub App of the hub; the owner superseded that App on 2026-12-19 (next line), and the hub's merge writer takes its tokens from the hub's shared credential provider of that one App, per repository and operation ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 7).
Amended on 2026-12-19 by the owner's decision on D-1 ([hub-only-merge-github-enforcement.md](../runbooks/hub-only-merge-github-enforcement.md)): the hub writes with the one existing App "DFX Agent" (6080269) through a private key of its own, delivered through the per-device age/YubiKey process, with no further App and no copy of an existing key.
That holds for the production hub only: by the owner's rule of the same day the hubs of DEV and STG hold no key of the App and no other real DFX credential and have no real access to a DFX repository ([hub-only-merge-github-enforcement.md](../runbooks/hub-only-merge-github-enforcement.md#production-only)).
Amended on 2026-12-21 by the owner's decision on D-1 for the process writes (section 9, D-1): David May, 21.12.2026, "D-1 of ADR-1316 is extended from merges to these process writes: review comments, label `ci`, closing comment, Ready."
The hub makes them for the pull request of a task in the working mode `coordinator` with the same App and the same credential provider as the merge, through its coordination executor ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 7, [ADR-1417](1417-coordinator-mode-the-pull-request-process-on-the-hub.md) section 6).
The statements below that D-1 is open, and the exception to E-62 and KM-36 it names, are carried by the single-App work.
That single-App work is [ADR-1759](1759-one-github-app-for-dfx-agent.md): one shared credential provider on the hub holds that key; section 9 keeps the question as it was asked.
Amended 2026-12-16 by [ADR-538](538-a-runner-is-only-hardware.md) section 4c (pull request #1396): for image builds D-6 is narrowed - the build VM receives no registry token and no read token; the central executor reads the code and pushes.
The loop of the image builds - the heads of the build rules' branches, their queue and the placement of the build VM - is the part of P11b for image builds and runs on the hub; the central executor carries out only the calls with a credential, on the hub's order.
Work package P9a done by pull request #1965 (2026-12-22, stacked on P3, #1968): the branch keeper (`github/keeper.py`, `github/keeper_migrations.py`, the daemon task `github_branch_keeper`) left the runner as D-4 decided;
the hub's auto-fix of ADR-1088 detects a conflict and instructs the responsible session, the watch tells every watching session without a GitHub read of its own for a conflict the hub names, and the moved-target check (P9b, D-5) is still open.
Open from P9a, not done: the keeper's migration notices (`keeper.TEXTS` `FINDINGS`, `BEHIND` and `NO_WORKFLOWS` at the base 647f014, which told an idle or suspended session that the base took its migration number or that its migrations must be renamed) have no counterpart on the hub.
The hub tells no session of a migration finding today; the device names it only in the status `agent/migrations` (`agent_runner/ci/migrations.py`) and in the refusal of `github.merge` (`agent_runner/github/merge.py:796`, `github/migration_note.py`).
The notice is dropped until a separate pull request builds it on the hub.
Sharpened by [ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) (2026-12-22, rule [E-96](../KONZEPT.md#e-96)): the execution that stays on a runner device runs inside its VMs; on macOS only the launcher of ADR-2020 runs.
Amended by [ADR-3765](3765-the-platform-decides-who-reaches-a-repository.md) (2026-12-28): D-2 - the hub's coordination covers every repository its Apps are installed on, but it acts for a workgroup only in repositories assigned to it; D-7 - the merge criteria, separate duties and protected branches are rules of the repository, which the hub holds itself, so nobody publishes them any more.
Amended on 2026-12-31 (pull request #4743): D-7 - while a workgroup's constraints are still published, a save by a person's connected agent counts as the person's, and a missing or disputed publication is named, told and repaired (section "Amendment of D-7 (2026-12-31)").

- [KONZEPT](../KONZEPT.md): [E-88](../KONZEPT.md#e-88), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-62](../KONZEPT.md#e-62), [E-83](../KONZEPT.md#e-83), [E-60](../KONZEPT.md#e-60)
- Deviates from DESIGN.md: no
- Summary: A runner device does exactly three things: it runs CI jobs, it runs the sessions of tasks and it runs Ubuntu VMs, plus only what these strictly need.
  Everything else is coordination and runs on the hub and nowhere else: every GitHub read and write for coordination, telling sessions, scheduling, cleanup, audits and every periodic or background job that does not execute a task.
  The hub decides and carries out coordination itself, with its own GitHub credentials and its own rate-limit budget; a read failure is shown loudly with GitHub's error and the account's quota, never as a silent wait.
  There is no device fallback.
  The inventory `runner-coordination-inventory.md` lists every job and module of the device with its class and the work packages P1 to P12 that move the coordination; the guard `tests/platform/test_runner_coordination.py` fails on every new coordination shape on the device.

The owner, 2026-12-15:

> Hub work has to happen on the hub and nowhere else.

Later the same day:

> Hub work happens on the hub and nowhere else.
> If any other activity that has nothing to do with executing tasks lives on the runner devices, it must be corrected completely.
> The central coordination is the hub; the runners do CI, Claude sessions and Ubuntu VMs.

(Numbered after its pull request, `adr/README.md`.)

Amends:

- [ADR-820](820-a-device-decides-nothing.md): its split "the hub decides, the device carries out" no longer holds for coordination (section 7).
- [ADR-538](538-a-runner-is-only-hardware.md) §1 and §6: a runner device takes orders only for the three kinds of execution; the branch keeper's round that §6 keeps on the runner moves to the hub.
- [ADR-695](695-auto-merge-per-task-and-pull-request.md) §5 and §10: the hub merges itself; "the watching device carries the merge out" is replaced.
- [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md): the hub's state of the pull requests becomes the source of coordination; the hub writes with the one existing App of DFX Agent (6080269) through its shared credential provider, as the owner settled D-1 on 2026-12-19 (the separate merge App decided on 2026-12-18 is not created).

## Context

### The incident of 2026-12-15

From 18:30 to 19:10 UTC auto-merge stayed `waiting - unread` for ten finished pull requests.
The chain in the code (line numbers of `develop` 6bb135b, paths below `src/`):

- The device's pull request watch (`agent_runner/github/watch.py`, run by the loop `github_branch_keeper` of `github/tasks.py` every tick of 120 seconds) handles each assigned link in `_one`.
- `_one` first runs `_link_round`, which reads the pull request with the session's identity; when that client's budget is low (`client.low()`, `watch.py` lines 1189 to 1192), only `_link_round` ends, with `checking` and the reason `quota`.
- `_one` then calls `_auto_merge` for every link that is an auto-merge candidate, whatever `_link_round` found (`watch.py` lines 1487 to 1489).
- `_auto_merge` reaches `automerge.facts_of`, which reads the facts of the head (`read_facts`) through `merger_client`, a client of the merge account (`automerge.py` lines 1683 to 1717); neither checks `client.low()`, so the facts reads go on spending the bucket while it is low.
- With the bucket spent such a read fails as `rate_limited`, either from GitHub's own refusal (`client.py` lines 631 to 634) or from the device's closed rate gate, which refuses it locally without sending it when the wait exceeds 60 seconds (`RATE_WAIT_MAX_S`, `client.py` lines 92 and 530 to 542).
- `facts_of` catches every exception, logs only its type and returns `None` (`automerge.py` lines 1715 to 1717).
- The hub turns `facts is None` into `waiting` with the reason `unread`, without the error and without the quota (`agent_hub/automerge/conditions.py` lines 240 and 241, `agent_hub/automerge/store.py` lines 695 to 703).
- `agent-platform pr show` reads through the device request `github.pull_status` whenever the kept state is missing or not current (`agent_platform/pulls.py` lines 43 and 44; `_with_states` reads stale states by default, `read_stale=True`, lines 613 and 631), with `--fresh` and for every kept conflict (lines 47 and 48, 780 to 782).
- `pr list --fresh` (lines 44 and 45) and `pr fix-conflicts` read through the same device request (`agent_runner/github/pull_status.py`), and all of them failed the same way.

The merge account is the company GitHub record the workgroup's auto-merge switch names (`hub.auto_merge_release.identity_id`), which the hub accepts only as a `github` credential record owned by the organization and enabled for the workgroup (`agent_hub/automerge/store.py` lines 908 to 915).
The device opens it as such a company record (`automerge.identity_data`, owner kind `org`) with `ops.identity_client`, scoped to the link's repository.
A company record holds either a token or a GitHub App with its installations ([ADR-681](681-github-app-company-identity.md) section 1); with the App form every `github.*` operation of an enabled workgroup acts with tokens of the same installation, which share one rate limit.
Which form the DFX record holds is sealed for the organization's devices; the code does not show it, and the hub's table of App records was not read for this decision.

Proven:

- The installation 189561978 of the company's GitHub App, with a limit of 7850 requests per hour, was spent at 14:12, 19:12 and 19:35 UTC on 2026-12-15, as the platform's quota answers of that day name it.
- The facts reads of the watch were the largest consumer measured in the analysis of pull request #1309 (about 15 to 30 REST requests per candidate on every tick of 120 seconds).

Not proven:

- No count of requests per consumer exists from production; the share of the facts reads is the analysis of #1309, not a measurement.
- The device's logs of that time (`auto_merge unread ... error=<type>`) could not be read, so the type of the exception behind each `unread` is inferred from the spent bucket, not seen.

Nobody could see why ten finished pull requests did not merge: the device read and failed silently, and the hub showed a reason without a cause.

### Why ADR-820 did not prevent it

ADR-820 took every decision off the device and left the execution there: "the hub decides, the device carries out".
For coordination that split puts the GitHub reads, the writes and the timing on the device, with the device's credential and the device's share of a bucket that the sessions use as well.
The hub then decides on facts it did not read and cannot explain.
Rule E-88 removes the split for coordination: the hub decides and carries it out.

## Decision

### 1. What a runner device does

A runner device does exactly three things:

1. it runs CI jobs (the check itself, in a VM the hub orders);
2. it runs the sessions of tasks (the agent program in a session VM, its operations, prompts, subagents and model access);
3. it runs Ubuntu VMs (work VMs, guests, the pool).

Beside these it does only what they strictly need: pairing, heartbeat and capacity, receiving its own jobs and reporting their results, and the support of ADR-820 §3 (transport, local store, retention of its own files, metrics, self-check).

### 2. What is coordination

Everything else is coordination and belongs on the hub only, in particular:

- every GitHub read and write for coordination: the state of a pull request, the pull request watch, the auto-merge facts, the merge, the ready marking, the dispatch of the CI gate, conflict detection and the instructions about conflicts;
- telling sessions: every notice to a session that is not the answer of its own operation;
- scheduling, cleanup jobs and audits;
- every periodic or background job that does not execute a task.

A session operation (`github.merge`, `github.get_pull_request` and the others) that a session requests is execution: it runs on the device that runs the session, for that session, with the identity of the task.
A side effect of a session operation that serves coordination (for example the gate dispatch of `pull_update.start_gate`) is coordination.

### 3. The hub carries out coordination itself

- The hub reads and writes GitHub for coordination with its own credentials, never through a device.
- The hub keeps its own rate-limit budget per credential, coalesces its reads and holds them on GitHub's limits, as ADR-1137 section 3 does for the core repositories (its rate budget, the coalescing of reads per pull request and its guard with the state `throttled`).
- New beyond ADR-1137: the hub caches what it read and asks GitHub with conditional requests (`ETag` with `If-None-Match`), so an unchanged answer costs no request of the budget.
- Coordination never spends the bucket of the sessions.

### 4. Read failures are loud

- Every read failure of coordination is stored with GitHub's error (status, message, the request) and the account's quota (remaining, limit, reset), and shown wherever the result is shown.
- A coordination state never says "unread" or "waiting" without the cause: the reason names the failed read, its error and the quota.
- A session or a person who waits for coordination sees the cause at once, never a silent wait.

### 5. No device fallback

- There is no path on which a device carries out coordination when the hub cannot.
- Where the hub cannot carry it out, the coordination fails visibly on the hub (section 4).

### 6. The guard and the inventory

- [runner-coordination-inventory.md](../runner-coordination-inventory.md) lists what the runner's registries hold, every device route its code names and every module that calls GitHub, with its class (`execution:CI`, `execution:session`, `execution:VM`, `execution:support`, `credential`, or the work package of coordination), what moves where, and the work packages P1 to P12.
- `tests/platform/test_runner_coordination.py` reads the runner's own registries (`agent_runner.registry`), so a name is the one the runner runs however a module builds it, and scans the source of `src/agent_runner`, `src/agent_guest` and the legacy modules the runner imports (the list of ADR-820 section 1).
  It fails on every entry the files of `tests/platform/runner_coordination/` do not name:
  - a daemon task (`<area>/tasks.py:TASKS`);
  - a device request kind (`<area>/requests.py:HANDLERS`);
  - a reconcile step (`<area>/reconcile.py:STEPS`);
  - a WebSocket hint kind (`<area>/hints.py:HANDLERS`);
  - a route of the hub's device API (a string starting with `/v1/device/`);
  - a module that calls GitHub (a GitHub API path, a GraphQL call or an identity client).
- An entry of execution is listed in `execution.json` with its class; an entry of coordination in the file of its work package (`P1.json` to `P12.json`, `P11a.json`), as `runner_decisions/` does for ADR-820, so parallel packages never edit the same file.
- Each package file has its own `ceiling`, equal to its entries, which only goes down: `tests/platform/test_runner_coordination_ceiling.py` compares every package file with the merge base on `origin/develop` and fails when its `ceiling` or its entries grew; a package file the base does not have counts from zero.
- A listed entry the guard no longer finds fails as well, so the lists shrink with every move.
- The scan is a net, not a proof; the review rule of `REVIEW.md` ("Hub work runs only on the hub") covers what it cannot see.

### 7. Amended decisions

- **ADR-820**: the device still decides nothing (E-76 stays); for coordination it also carries out nothing.
  Section 4 ("the hub sends the result") and section 7 apply to execution only; the timing of the branch keeper's round, which section 7 moves to the hub and leaves to the runner to carry out, moves to the hub as a whole.
  Every item of `runner-logic-inventory.md` that belongs to coordination moves with the work package of this decision that moves its job, not with its ADR-820 package.
- **ADR-538 §1**: a runner device "takes orders" only for the three kinds of section 1.
  **ADR-538 §6**: the branch keeper's round, which §6 keeps on the runner, leaves the runner (P9).
- **ADR-695**: "the hub decides and the watching device carries the merge out" (§5, §10) becomes "the hub decides and merges"; the hub merges itself with the one App of DFX Agent through its shared credential provider (P6, decision D-1 as the owner settled it on 2026-12-19, ADR-1660).
  The workgroup's own condition `criteria` is checked right before the merge call (D-7; for the hub's own merges the switch `merge_criteria_hub`, ADR-1660 section 5, never with the hub's own conditions in its place).
- **ADR-1137**: the hub's reader stays read-only; the hub keeps every linked pull request of every repository its Apps are installed on (D-2); the hub's write credential is the shared credential provider of DFX Agent's one App (D-1, 2026-12-19), no separate merge App.
- **[E-62](../KONZEPT.md#e-62) and KM-36** (`key-model.md`): the hub's key of DFX Agent's one App, made for the hub alone, is the further exception beside the read-only App of E-83 that the owner granted with D-1 (2026-12-18, settled on 2026-12-19).
- **[E-76](../KONZEPT.md#e-76)** and **[E-78](../KONZEPT.md#e-78)**: sharpened by E-88; a device that only runs CI, sessions and VMs is the "plain, interchangeable VM host" of E-78.

### 8. The work packages

Each package is its own pull request; it removes its entries from its own file `tests/platform/runner_coordination/<package>.json`, lowers that file's `ceiling` and moves nothing else.
The inventory lists them with their items:

- P1: delete the device reader of ADR-1035 (`github/overview.py`, `/v1/device/repo-overview`).
- P2: `pr show`, `pr list` and `pr fix-conflicts` answer from the hub's state; the request kind `github.pull_status` goes.
- P3: the watch's state comes from the hub's reader (ADR-1137) instead of the device's reads.
  Status of 2026-12-21 (pull request #1968): done for the core repositories - the report names a covered link's pull request, the hub serves its own state of the link derived from the reader's row (only for a pull request its records tie to the link's task) and decides when the text is judged again, and the device reads no state of it, also not as a fallback (section 5);
  a link of another repository waits for the reader of D-2, and the files of a conflict (P9) and, when the hub asks, the pull request, base tip and rule for the text (P7) are still read on the device, so the entries of `P3.json` stay (runner-coordination-inventory.md, "Pull request watch").
- P4: a generic route for orders from the hub to a session; the hub writes every notice, also those the device writes itself today (the watch's `_told`, `automerge.tell_text` with the device's own notices, the keeper's `notice_of`, the monitor notices).
- P5: the auto-merge facts are read on the hub, with loud read errors (section 4).
- P6: the auto-merge is carried out on the hub (with the write credential of D-1, `criteria` as D-7 says); the owner settled D-1 on 2026-12-19, and ADR-1660 builds the hub's merge executor on the shared credential provider of DFX Agent's one App.
- P7: the pull request text rule runs on the hub.
- P8: outcomes and obligations of merged pull requests come from the hub's state.
  Status of 2026-12-23 (pull request #2178, first slice): the hub compares first - behind the switch `pr_outcomes_compare` its job `contexts.pr_outcomes_compare` derives the outcome of every link a session made for which the watch serves its reader's state.
  It keeps that outcome beside the booked one with the kind of their difference (`agent_hub.tasks.hub_outcomes`, `hub.pr_link_outcome_compare`, the counts per day in `hub.pr_link_outcome_compare_day`).
  Nothing switches yet: the device still reads and reports, and the entries of `P8.json` stay (runner-coordination-inventory.md, "Outcomes and obligations").
  Status of 2026-12-23 (pull request #2242, second slice): behind its own switch `pr_outcomes_book` the comparison's pass books the hub's outcome of a covered link of an open task whose kind is not `same` (`agent_hub.tasks.hub_booking`, `hub.pr_link_outcome_booking`), never over a booked merge the hub does not show.
  The switch runs the comparison's pass by itself, so the comparison keeps running beside it; the device's report stays the fallback for every link the hub has not booked, and its item for a link the hub booked is counted per day as agreeing or differing (`hub.pr_link_outcome_report_day`), not written, until the pass writes that the link left coverage.
  From then on the device's report books such a link again, except over a merge the hub booked.
  Since #2495 the pass books an end only once the link's watch row shows it, and books only from a reader's row read or reconciled at most `pulls.device_pull.FRESH_S` ago and not older than the booked outcome (`hub_outcomes.current`): a row behind GitHub books nothing over a booked end the hub saw after the row's read, nor over a reopen reported after its read once the comparison keeps the link.
  Since #2594 the pass also books an end no device's watch can report: the device its assignment names reported that it cannot open the link (`unopened`), or no device reported the link for more than `watch.BOUND_S` (`hub_outcomes.unwatched`).
  Next slice: the review facts at the merged head from the hub's state and the merge obligation's instruction as a hub notice (P4); later the links of repositories the hub's reader does not keep (D-2) and the removal of the device code.
- P9: the branch keeper and the moved-target check run on the hub (D-4, D-5); P9a, the branch keeper, is done (#1965), except its migration notice to a session, which no hub code replaces yet and stays open (status lines above).
  Status of 2026-12-23 (P9b, pull request #1970): the moved-target check runs as D-5 decided - the guest applies the hub's text rule and names only its version, and the hub decides from its own state and answers through its notices (kind `moved_target`, contracts/changes/ADR-1316-P9b.md); the runner's `github/moved_target.py` is gone, and the task `github_pr_watch` runs only the conflict watch.
- P10: the approval gate runs as a job of the hub (its check run `agent/approval` with the write credential of D-1; it moves into the hub process as D-3 says); it waits for the owner's decision D-1.
- P11a: the coordination part of the CI controller moves to the hub (its statuses, check runs and gate dispatches with the write credential of D-1); the owner decided D-1 for it on 2026-12-30.
  Built on that day (#4534).
  `agent_hub.cicontrol` runs in the hub: it reads the open pull requests from the hub's own records, orders the checks, writes `agent/<check>`, `agent/ci` and `agent/migrations`, and opens the release pull requests.
  It leads only once no device's CI controller has asked for its starts for 5 minutes (`cicontrol.lead`), and time in which the hub was down itself does not count, so no switch is needed: uninstalling the service of the device, or the loss of the device, hands over by itself.
  Only a platform device with a workgroup in an organization whose repository the platform checks counts as such a controller, so an organization's own device never silences the hub.
  It runs light checks only: the owner forbade heavy checks in the CI on 2026-12-30.
  The dispatches of the light checks and their check runs already ran on the hub (`agent_hub.prflow`).
  `agent/migrations` is written only as `success`: the merge judges the migrations on the hub, also beside a green status, and never lifts another state of this status.
- P11b: the CI job queue lives on the hub (WP-20 of ADR-820, E-78); a CI job gets its code as D-6 says.
  Built on 2026-12-30 (#4534): `hub.ci_head` and `hub.ci_check` are the queue, `hub.ci_placement` puts each check on any platform device with room, and the device runs it in a fresh VM (`agent_runner.ci.hub_checks`, device feature `ci.hub_check`).
  D-6 holds: the device downloads the code by GitHub's short-lived link, and the hub never holds it.
  The queue does keep the command of each check, a text of the definition `.agent/ci.json` on the base branch: it says which checks run and holds nothing of a head, so E-67 stays kept.
- P12: the rest: the alarms of the App webhooks, the trimmed event feed, the operator audit, WP-12 (the mode drivers) and WP-34 (the Telegram bridge).

### 9. Decisions

The owner did not answer these questions.
D-2 to D-6 and the new D-7 were decided by the orchestrator on 2026-12-15 (22:15 CET, the recommended option for each) under the owner's mandate of 2026-12-15 (finish every open pull request, decide alone); the owner may reverse each of them.
D-1 was left open by that mandate (it touches a secret); the owner decided it on 2026-12-18 for the merge (header).

- **D-1 A write credential on the hub (decided by the owner on 2026-12-18 for the merge and on 2026-12-30 for P11a; open for P10).**
  Decided on 2026-12-18: the hub merges with a GitHub App of its own (contents and pull requests write), separate from the read-only App of ADR-1137.
  Settled by the owner on 2026-12-19: no separate merge App is created; the hub merges with the one existing App of DFX Agent (6080269) through its shared credential provider, with a key of that App made for the hub alone and delivered through the per-device age/YubiKey process ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 7).
  Checks write, commit statuses write and actions write (P10, P11a) are not part of it; for P11a the owner decided them on 2026-12-30 (below), and P10 still waits for the owner.
  Extended by the owner on 2026-12-21 to the process writes of the working mode `coordinator`, in the owner's words: "D-1 of ADR-1316 is extended from merges to these process writes: review comments, label `ci`, closing comment, Ready."
  (David May, 21.12.2026).
  The hub makes them with DFX Agent's App on the merge writer's credential path, only for what a job of the coordinator's state machine produces, only on the pull request of a task with the mode; it never writes code, never pushes and never deletes, and `merge_base` and the resolution of a conflict stay with the session because they write code.
  Ready comes with the open pull request #1939 (WP-29b); until it is merged, the session asks for Ready as before.
  The review comments, the label `ci` and the closing comment are written by the hub's coordination executor `agent_hub.coordinator.writes`.
  It writes through the shared provider's role `coordinator` and its operation `pull.comment` (pull requests write, metadata read; no contents, so no ref moves).
  It never writes through the merge executor, which sends only the merge and, before it, the merge of the base into the checked head ([E-93](../KONZEPT.md#e-93) point 7, [ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4).
  Merge, ready marking and gate dispatch need a GitHub credential that can write, and so do check runs and commit statuses: the approval gate writes the check run `agent/approval`, and the CI controller writes statuses and check runs and dispatches the gate (`src/agent_runner/ci/github.py` lines 22, 79 and 83).
  P6, P10 and P11a need it; P10 waits for the owner's decision on its permissions, and no code, App or key is built for it until then.
  Decided for P11a and P11b by the owner's order of 2026-12-30 to take the CI roles off the pool device: the hub writes commit statuses and release pull requests and starts workflows with the one App of DFX Agent and the role `coordinator`.
  Confirmed by the owner on 2026-12-30 (14:24 UTC) for the three write permissions of the App (checks, commit statuses, actions), with the order to finish the whole move.
  A permission the installation lacks at GitHub is refused (`permission_missing`), never worked around.
  The key of the App on the pool device is retired, never copied or moved.
  Superseded by the owner's decision of 2026-12-19 (one App of DFX Agent through the hub's shared credential provider, no second App); kept as the record of 2026-12-15.
  Recommendation of 2026-12-15: a second GitHub App held only by the hub, beside the read-only App of ADR-1137, as a further exception to [E-62](../KONZEPT.md#e-62) and KM-36.
  It would have exactly the write permissions needed: contents and pull requests write for the merge and the ready marking, actions write for the gate dispatch, checks write and commit statuses write.
  Its key would live in the hub's service environment like the key of the reader App, and creating and installing it would be an operator step.
- **D-2 Repositories that are not core repositories.**
  ADR-1137 reads only the core repositories.
  Decided: the hub's coordination covers every repository the hub's Apps are installed on.
  The hub stores the repository and the number of every linked pull request in the clear, as ADR-1137 does for the core repositories.
  Status of 2026-12-22 (contracts/changes/PR-LINK-PULLS.md): built only for the end of a linked pull request.
  The hub keeps the pull request of every link a device's involvement row or a member names (`hub.pr_link_pull`) and reads, with its own installation, whether one of a closed task's links ended (`agent_hub.pulls.linked`), so the link leaves the open list.
  A repository no installation of the hub reaches is not read, and its link stays open.
  The rest of the coordination of those repositories (merge, text rule, Ready, reviews, the watch's conflict) is not built.
- **D-3 What of the central executor of ADR-538 moves into the hub.**
  Decided: everything of the central executor that is coordination moves into the hub process: the approval gate, the measuring of quotas and subscriptions, and the audits of webhooks and Apps.
  The custody of credentials for sessions (the model relay, the logins) stays with ADR-538 P4 to P6.
- **D-4 The branch keeper's commits.**
  Decided: the hub only detects and instructs; the session makes every commit itself with its own operations.
  The branch keeper writes no commit.
  Amended on 2026-12-31 (#4680): one commit on a task's branch is the hub's own, GitHub's merge of the base into a finished pull request that is only behind ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4, "The base is taken in").
  The hub names only the pull request and its head; it writes no content and resolves no conflict, and it waits while a session writes the branch.
- **D-5 The moved-target check.**
  It reads the text of a session's turn end, which the hub must not read.
  Decided: the guest applies a rule the hub sends for the text check (ADR-820 D-820-5).
  Its GitHub part comes from the hub's state.
- **D-6 How CI jobs get code without a device credential.**
  A CI job checks out the head it tests.
  Decided: the hub queues the CI jobs and mints, per job, a short-lived read token for one repository that only the job's CI VM receives.
  An image build pushes the same way, with a registry token per job.
  Narrowed 2026-12-16 for image builds by [ADR-538](538-a-runner-is-only-hardware.md) section 4c point 6 (pull request #1396): the build VM receives no token; the central executor fetches the code and pushes.
- **D-7 The auto-merge condition `criteria`.**
  The condition `criteria` covers the merge criteria of the workgroup, separate duties, protected branches and that the merger is no author, committer or reviewer.
  Decided: it is checked only right before the merge call, by the pre-merge check under the merge lock.
  A breach is a loud refusal that names the rule.
  The hub builds every other fact of the auto-merge itself.
  This is decision A of [ADR-695](695-auto-merge-per-task-and-pull-request.md) (P5): the coordinating session of the task chose it on 2026-12-15 while building pull request #1325 and asked the owner about it, who did not answer.

### Amendment of D-7 (2026-12-19): the hub keeps the workgroup's constraints

The owner ordered for the hub's own merges: the hub retains every existing merge constraint of a workgroup itself and applies it; it never substitutes weaker criteria.
The device's check under the merge lock stays for the device's merges; for the hub's merges (ADR-1660) the hub keeps the constraints in the clear, published by a holder of the workgroup key - a person with `wg:write` after each save of the settings, through the Agent API - and accepted only for exactly the newest settings event the hub holds.
No device publishes them: a device coordinates nothing ([E-88](../KONZEPT.md#e-88); [E-78](../KONZEPT.md#e-78), runner devices get no new functions), so there is no runner step and no device route for it, and a workgroup no person published keeps the device's way (fail-safe).
With the switch `merge_criteria_hub` on, the hub checks them before its merge and refuses loudly with the rule's reason: no current constraints (`merge_criteria`), a protected base, passed verdicts (the hub cannot count them, so never met), or checks and approvals of exactly the head that its own fresh facts do not show.
The details are in ADR-1660, amendment of 2026-12-19.

Status of 2026-12-21 (WP-29a, item RG-04, [ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)): the device's way has ended.
No device merges an auto-merge attempt or checks `criteria` under the merge lock any more; the hub hands every attempt to its merge executor, which applies the kept constraints.
A workgroup no person published waits `constraints_unjudged` instead of keeping the device's way, and is decided again at its next report.

### Amendment of D-7 (2026-12-31): a connected agent's save counts as its person's, and no save stops the merges silently

A connected agent signs the settings it saves under its own ID, so the settings event names the agent and the publication its person.
The hub took such a publication for one of a stranger and refused it (`not_settings_author`); the kept constraints stayed old, and every merge of the workgroup waited or was refused without saying why (pull request #4743).

- **Author.**
  The settings event of a connected agent counts as its person's.
  The hub reads whose agent it is from its own rows, never from the request: `hub.agent` by the event's `author_id` and the publishing `user_id`, and either no `session_id` (an agent paired from a computer) or a session whose task runs the profile `orchestrator` (the person's hosted orchestrator, ADR-1528).
  Another person's agent, another person and the agent of any other session set nothing, and a session still publishes nothing.
  Whether the agent is still connected is not asked: the hub verified the event when it took it, and the person must be able to repair the publication after the agent left.
- **Repair.**
  The person or their connected agent publishes the newest event again at any later time, without a new settings event.
  Disputed constraints stay disputed until the next settings event.
- **State.**
  `GET /v1/workgroups/{wg}/merge-constraints` answers `state`: `current`; `stale`, the newest settings event has no published constraints; `disputed`, two publications of that event differ; `unpublished`, there is neither a settings event nor a publication.
  The state lies stored ([E-101](../KONZEPT.md#e-101)): `hub.wg_merge_constraints_state`, one row per workgroup (hub migration `20261231214800_merge_constraints_state`), `unpublished` being no row.
  Two triggers of the database write it in the transaction of the change itself, on the insert of a `settings.workgroup` event and on every publication or dispute.
  A trigger and no code of the routes, because every writer moves it then: both ways the hub takes events, the previous hub code during a deploy, and a restore.
- **Selected event (amendment of 2027-01-01).**
  The newest settings event is, for the hub as for every client and the runner (ADR-039), the latest by its signed time and then by its ID among the events signed at most 120 seconds after the hub received them, in whatever order they arrived.
  The stored state names it (`newest_seq`, `newest_ts`, `newest_id`; hub migration `20270101120000_merge_constraints_selected_event`), its triggers keep it, and the publication, the merge check, the hand-over and the tree of the merge conditions read it from there.
  So the constraints the hub keeps and applies are always those of the settings every member reads; a workgroup whose settings events were all signed out of time has none selected, as for its clients.
  The migration leaves a workgroup whose newest event is the same by number and by signed time as it is; where they were different events, the workgroup is `stale` until the constraints of the selected one are published, and its admins are told once.
- **Bound by the signature (amendment of 2027-01-01).**
  A settings event names the digest of its merge constraints in its signed header field `ref`: `mc1:` and the SHA-256, in hex, of the canonical JSON (04-crypto.md section 1) of `{merge_criteria, protected_branches, separate_duties}` in the form of the publication, every criterion named with its default and the patterns in their order.
  The header is signed and in the clear, so the hub verifies the digest with the event and stores it (`hub.event.ref`); the form of the event, its contract and the checks of the runner and of the clients stay as they are, and all of them take an event with or without it.
  The hub sets the constraints of such an event only for a publication with exactly that digest, whoever of the author and the author's connected agent sends it; any other publication sets nothing, disputes nothing and is `409 conflict` `constraints_not_of_event`, and the author or the author's agent publishes the constraints of the saved settings.
  An event without the digest is one of a client from before it.
  A person's own one is set as the person publishes it, as before.
  A connected agent's one is not taken: `POST /v1/events` refuses a `settings.workgroup` event an agent signed whose `ref` is not such a digest with `409 client_outdated` (`agent_hub.events.store`, check 6b, the form of the refusal of check 6a) and stores nothing.
  The save fails as a whole, so the workgroup stays as it was: the settings event selected before stays selected, its kept constraints stay `current` and its merges go on; the agent's tool is updated and the settings are saved again.
  Only a new event is checked: a replay of a stored event is not checked again, a restore writes the stored events without this check, and an agent's event without the digest that was stored before stays valid and sets nothing when it is published (`409 conflict` `settings_event_unbound`): the person, or their agent with full access, saves the settings again with a current client.
  Constraints the hub kept for an event before stay as they are, with or without the digest, so no workgroup changes its state with this amendment.
- **Compared by the clients (amendment of 2027-01-01).**
  The hub cannot open the settings, so it cannot compare the digest an event names with the settings the event seals; every client that can open them does.
  The settings page and `agent-platform` (`wg settings`, and `repos allow` and `repos disallow` that change nothing) compare the kept constraints of the selected event with its settings, both in the form of the publication: every criterion named with its default, the patterns in their order.
  Settings that name no criterion therefore equal kept defaults.
  On a difference a person with `wg:write` publishes the constraints of the settings; the hub then holds two publications of one event that differ and disputes them: it merges nothing for the workgroup and tells the admins until the settings are saved again.
  A reader publishes nothing and is shown no `current`.
  Nothing is compared or published for settings the client cannot read, for settings that do not fit their contract and for constraints of another event.
- **Cause.**
  Every merge that waits or is refused for it names the cause and the step that repairs it (`agent_hub.mergepolicy.kept`):
  a waiting link in its `detail` (`code`, `message`) and its audit row (`code`), a pull request without a link in `pr.merge_held` (`cause`), a refused merge request in the code behind `merge_criteria` in its `blockers`, and the tree of the merge conditions in the value `state` of `criteria_kept`.
  The reasons themselves keep their names.
- **Alarm.**
  Every admin of the organization gets the notification `workgroup.merge_constraints`, at most once per workgroup, settings event and cause (`stale`, `disputed`).
  A dispute after a stale notice of the same event is told as well, because it needs another repair: saving the settings again instead of publishing them again.
  A publication refused for its author and a dispute tell them at once.
  An event whose publication never came is told by the hub's own pass (`hubdecide.sweep`) once the state lasts longer than 60 seconds, whether a merge waits for it or not: every save is `stale` between its event and its publication.
  The pass asks one statement over the workgroups nobody was told of (partial index `wg_merge_constraints_state_untold`), at most 50 per pass, and queues the telling on the notification worker.
  The settings event the admins were told of is kept in the row (`told_seq`), written with the notifications under the lock of the row, so neither a second pass nor another process tells it again.
  The trigger that stores a publication or a dispute clears `told_seq` in the same transaction (hub migration `20270101124100_merge_constraints_dispute_told`).
  While one event is selected and the kept row is its own, its state moves only from `stale` to `current` to `disputed`, so no cause is told twice.
  The trigger holds the stored state to the kept row for every write of it, also by the hub code of the release before and by a restore in either order (hub migration `20270101170500_merge_constraints_kept_follow_selected`).
  A kept row of another event than the selected one makes the workgroup `stale` in the same transaction, the selected event stays, and the admins are told of that once more; the constraints of the selected event, published again, make it `current`.
  Without a selected event the stored number is 0 and only the constraints of no event are `current`; the check reads the same and takes kept constraints of an event with a number only for exactly the selected event (`constraints.SELECTED`).
  The trigger on the settings events clears nothing: it meets a `told_seq` with the number of its new event only when a restore wrote the disputed constraints first and the admins were told of that dispute already.
  A publication that makes the constraints current ends the telling; a notification already written stays, since notifications have no resolved state.
  After the migration of the stored state the admins of a workgroup that is stale by then are told once.
  After the later one, so are those who were told of the selected event by then, but not of its present state.
  `unpublished` and a publication for an event that is not the newest (`settings_stale`) alarm nobody.
- **Live.**
  A settings event the hub took and a publication that sets or disputes the kept constraints send the readers of the workgroup the content-free frame `merge_constraints` (`org_id`, `wg_id`) on `GET /v1/stream` after their commit, and an open page reads the constraints again.
  The settings event keeps its own frame `event` beside it.
- **Resume.**
  A publication the hub accepts makes the merges that waited for it, or were refused only for it, due at once in the hub's own decision (`agent_hub.automerge.hubdecide.again`), as the workgroup's merge switch does.
  A merge a person ordered through the API and that was refused only for it is taken up again as well (`agent_hub.merging.resume`, in the same pass, which the publication wakes).
  - The same request goes back from `refused` to `queued`, audited `requeued`, and its next claim decides everything again: rights, grant, head, base, freeze, policy version and the whole assessment.
    A new request would need a key of its own, and the client that repeats its order with the first key would find the refusal; so the refusal is final for every other reason and not for this one.
  - Only a request whose blockers are exactly `merge_criteria` and its cause, refused since the constraints stopped being current (`held_since`), not cancelled, the newest one of its pull request, and the pull request open at the pinned base and head.
  - At most 50 refusals per workgroup and pass by a partial index (`merge_request_held`); the place moves on behind them, so the rest follows and a restart loses nothing.
    The place is the end and the ID of the last one looked at (`held_since`, `held_id`), so more than a page of refusals that ended at the same instant are all looked at, each once.
  - Its wait for the hub's facts counts from then on (`merge_request.facts_since`), and a wait for a merge of its base from before the refusal is over.
  - A refusal and a publication never miss each other: the executor waits for a publication on its way before it refuses for this rule, and a request whose constraints became current during its assessment is assessed again.
  - The hub's own merges are ordered anew by the decision above, and a release is renewed by its approval (ADR-1821), so neither is taken up here.
- **Not done.**
  The settings event and its publication stay two requests: one transaction for both would put the constraints in the clear into the route of sealed events, and the parts above repair and show every lost second request.

## Consequences

- No behaviour changes with this decision itself; the work packages move the coordination.
- A pull request that adds coordination to `src/agent_runner` or `src/agent_guest` fails the guard or is a defect of the review.
- Until P5 and P6, auto-merge still depends on the device's reads; the incident can repeat until then.
