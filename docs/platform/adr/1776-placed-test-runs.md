# ADR-1776: Placed test runs - the hub places a test run's VM by itself, and the workspace streams in flight

Status: Accepted (2026-12-19); the implementation of rule [E-92](../KONZEPT.md#e-92) ([ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md)) for `test.run`: it closes the gaps V2 and V3 of ADR-1774 section 5 and carries the acceptance of its section 6 (V9) for test runs; the gaps V1, V4 to V8 and V10 stay open (section 9).
Amended on 2026-12-27 by the owner's instruction ([amendment](#amendment-of-2026-12-27-the-violations-of-section-8-are-no-condition-any-more)): the violations V1, V7, V23 and V66 are no condition any more for switching `placed_test_runs` on in `stg` or `prd`; the physical acceptance run stays one.
Amended on 2026-12-28 ([amendment](#amendment-of-2026-12-28-the-hub-knows-the-vault-items-of-a-run)): the hub knows which vault items a run names, places such a run on own devices of the organization only and answers its target for them.

- [KONZEPT](../KONZEPT.md): [E-92](../KONZEPT.md#e-92), [E-67](../KONZEPT.md#e-67), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: The hub places every `test.run` on the least loaded eligible device of the task's workgroup, the session's own device judged like every other, and reassigns only that run when its device refuses, goes silent or does not get its workspace before the start; the session never moves.
  The order, the exported workspace and the result travel sealed end to end between the two devices as frames on their own device sockets, which the hub hands on in flight as background work with credit flow control; no hub API call carries a transfer, and the hub keeps nothing.
  The run starts exactly once per operation, by the hub's authorization; one device or two makes no difference.

(Numbered after its pull request, `adr/README.md`.)

## Context

Pull request #4234 of a DFX repository met the built state: two work VMs of 50 GiB filled the 100 GiB quota of the session's device, fresh test VMs of 1 and 2 cores did not fit there, and a test run had no way to another device but moving the whole session (ADR-631).
The ADR-631 addendum of 2026-12-12 had withdrawn the handover of test runs through a workspace copy at the hub, and named a relay that stores nothing as the way back (its option 3).
Rule E-92 decided it: the binding is not accepted, a test run moves without a copy at the hub, and moving a task is no way to place one of its VMs.

## Decision

### 1. One path for every device

A runner that announces `run.placed` never obtains a test run's VM itself while the hub places its runs.
It asks the hub with a work start of kind `run` (`POST /v1/device/work-start`), and the hub answers `placed` with an attempt on a device - on another device or on the session's own, by the same path - or `unplaced` with its reason.
The hub's word that it places a device's runs is the section `run_placements` of the device's desired state, sent to every device that announced the feature (also empty); the runner records it from every desired state (`agent_runner.runplace.reconcile`).
There is no local fallback: where the hub places the runs and the source cannot take part now (no desired state yet, no hub connection, no identity) the run fails retryable, and a device the hub cannot use as a source has its run wait `ineligible`.
Only a hub without placed runs - an older or rolled back hub, which sends no such section - leaves the runner on the path it had before; that is the hub's word, not a decision of the device.

### 2. Independent placement (gap V3)

The hub judges every device of the task's workgroup that may take a placed run with the same checks, in the order of ADR-1452: the size in the device's own class, no other open grant, not strained, the disk of the size now, and the reported RAM against the size and everything booked on it.
A target is never judged as the target of a new session: the room for a session VM, a class that offers the workgroup's session VM size, the workgroup's refusal, the subscription, the model and the wrap of the owner's credential key decide nothing for a test VM.
The hub reads them with `agent_hub.scheduler.load.candidates` with `run`, which keeps only the organization rule of the classes of ADR-1085 D15, and ranks them with `agent_hub.capacity.starts._run_ranked`.
The one-core rule of the work VMs (ADR-2054) does not cap the kind `run`, whatever its switch says (corrected on 2026-12-24).
A device may take part when it is active, of a known class and announced `run.placed`, and is a certified platform device (its keys in every runner's verified platform log) or an own device of the task's organization (its keys in that organization's verified membership log, which every device of its workgroups holds) - `agent_hub.runplace.store.PARTICIPANT_SQL`.
The bookings of every ranked device are read at once (`agent_hub.capacity.room.booked_many`), so no device is left unweighed; the source's class, cores limit and image decide nothing.
The run's resource declaration (its cores, and its RAM and disk where the command's script names them, ADR-390) goes with the work start (`declared`): the hub places the run only on a class whose table holds all of it (`agent_hub.capacity.starts.run_classes`), and the source checks the declaration against every class's table, never only its own.
The first device that passes gets the attempt: the ticket's grant names it and books its RAM.
A device that refuses, goes silent or does not get the workspace within the transfer window before the start loses only that attempt and is held back for that ticket for 60 s (never for good); the next poll places the run again.
The backstop of WORK-START bounds the waits `ineligible` and `disk` (`BOUNDED` of `agent_hub.capacity.starts`); `busy`, a device with room that is taken now, keeps the runner's queue deadline as every other start.
Nothing eligible: the ticket waits with its reason (`ineligible`, `disk`, `busy`) and is judged again every retry; the platform overview shows the reason (`GET /v1/platform/fleet`, `work_starts.reasons`).
A ticket whose devices are left out only by that hold waits `refused` instead, which the backstop does not bound: the hold ends, and the attempts are bounded by `RUN_ATTEMPTS`.
Until the target accepts the attempt, the ticket's open grant counts the run on the target and books its RAM there; with `accepted` the target holds the VM, the grant goes back in the same statement (`store.ACCEPTED`), and the accepted or running attempt counts the run there while its lease lives, so the next placement weighs it (`agent_hub.scheduler.occupancy`).
So the transfer of the workspace never holds the target's own work and CI VMs or other placed runs, and the open run ticket without a grant is no waiting start and no turn of its source (`starts.NOT_PLACED_RUN`).
The source renews its ticket's time for one attempt lease (90 s, the time a target has) with every ask, also while it streams the workspace, so a transfer or a slow request of the source never makes it look gone.
The backstop of a waiting run ticket counts from its first judgement with a reason the backstop bounds after its last attempt or after a judgement with another reason (`starts.counted`), however long before that the last judgement was.

### 3. One authorization per operation

The ticket is bound to the actual `test.run` (type, session, task, device, accepted or executing) before anything is placed or a duplicate is answered, and to its cores for good.
At most one live attempt of an operation and at most one that ever started (two unique indexes of `hub.run_placement`); a duplicate ticket gets the existing attempt.
The target starts the command only after `started` with a fresh token answers `go: true`, which the hub gives once per operation and again to the same token (a lost answer).
The hub judges a lease only once it has had signs of its devices (heartbeats and frames on their sockets, the requests of placed runs) without a gap of more than 20 s for one whole lease.
After a restart, or after its devices could not reach it, it waits one lease before it judges any target silent, so a run goes on while the hub is away (E-78); a target reports its lease from the first moment, also while its VM starts.
A lease that runs out after the start ends the attempt `lost`, and the run is never started again; a repeated `accepted` of a running attempt (a target that lost its run) never renews that lease.
A hub that answers the source no more, because its switch `placed_test_runs` went off or it closed the ticket, ends the run the same way: `error` with `vm_lost`, once the source sent the target the whole workspace or heard of the start, and also when it cannot know (after its own restart).
A source that hears of it only once the switch is on again gets its started attempt as `cancelled` with the reason `switched_off` and ends the run `vm_lost` as well; every other cancellation stays one.
Only a run whose command cannot have started fails retryable, and its next attempt then runs on the session's own device.
A restarted target never starts an attempt again that runs; it goes on with the job of one whose VM still runs, and its reports `alive` renew the lease as before (amended by [ADR-3021](3021-a-restart-never-throws-away-a-test-run.md) point 9).

### 4. The stream: frames on the devices' own sockets, kept nowhere (rules E-67, E-87)

No hub API call carries a transfer, and no call of the hub stays open for it: the two ends are the devices' existing sockets `GET /v1/device/ws` (03-api.md section 6.2; an open call of ADR-1191 section 5, which this change does not make slower).
Each end sends text frames `run.*` on its socket (`run.open`, `run.data`, `run.credit`, `run.close`; the hub answers `run.paired` and `run.closed`), and the hub hands each frame of one end to the other end's socket as background work of the two sockets (`agent_hub.runplace.stream`), without a statement per frame.
Each end names its role, which the hub checks once, when the end opens, against the attempt's recorded device, state and lease (`admitted`, in a worker thread, a statement or two over the primary key); the order of arrival decides nothing, and a second end of a role is refused.
A record travels as fragments of at most 40 KiB (base64url inside the socket's existing frame bound of 64 KiB, which this change leaves as it is); the receiving runner puts them together again up to the record bound.
Flow control is the receiver's: every fragment costs a credit the receiving end granted (`run.credit`, at most 16 held), so a sender can never put more into the hub than its receiver granted - a fragment beyond ends the transfer (`flow`) - and a slow or absent receiver only stops its own sender.
On the receiver's socket the frames wait behind its hints; one socket holds at most 4 ends of placed runs (a further end gets `run.closed {reason: busy}` and opens again later).
Since #3341 each end has a lane of its own, which holds every frame it may be handed (16 data + 16 credit + 2), and the socket sends one frame of each lane in turn; before, one queue of 136 frames served all ends, so one end's fragments delayed the others and a full queue could end a transfer that kept to its credit.
A grant beyond the window ends the transfer (`flow`), as a fragment beyond the credit does, and a sender whose credit does not come within 60 s breaks its end (`stalled`) and begins again.
The hub never retains, buffers or queues a workspace, encrypted or not, beyond the fragments a receiver granted.
The hub bounds the pairing (60 s) and a transfer (1 h); the same frames serve a placement on the session's own device, whose one socket then holds both roles.
Since [ADR-4674](4674-data-between-two-devices-passes-a-process-of-its-own.md) this section describes the way of a device whose runner does not know the relay process of the hub; two devices that know it use the relay, with the same credit and the same admission.

### 5. Sealed end to end

The order and the workspace parts are sealed to the target's key (HPKE of RFC 9180 for the order and its data key, AES-256-GCM per part of at most 1 MiB), the result to the source's key; each side signs with its Ed25519 device key.
Each runner reads its peer's keys only from its own verified logs - the platform log for a platform device, the organization's membership log for an own device of that organization - never from the hub.
No credential travels: vault items named by the run are opened by the target through the platform's per-task release, as on the session's device.

### 6. Durable handover, exactly once; the hub decides every wait (rule E-76)

The session's device records the run's result before it acknowledges it; the target keeps the sealed result in its store until then, offers it again after its own restart, and deletes it once taken or after 30 minutes.
A report of `ended` the hub did not confirm (it was away) is sent again before every offer of the result.
The hub, not a device, decides how long a run waits and how often it is tried (`agent_hub.runplace.store`).
An attempt that stays accepted for the transfer window (1 h) without starting ends `lost` (`transfer_timeout`) on the next poll of its source or report of its target, and the run is placed again; after five attempts that ended before their start the ticket ends `impossible` (`wait`).
A source offers the workspace whenever the hub answers that the attempt waits for it, also after its target's `S` (a target that lost it asks again); a target waits for the workspace while the hub keeps the attempt and keeps a sealed result until the hub's `keep_until`, its answer to `ended` - no time of a device decides these waits (E-76, ADR-820), and nothing starts without the hub's one `go`.
A result is open for 30 minutes after the end; after that the hub answers `result_expired`, and the source ends the run `result_lost`; a silent target's lease ends its attempt `lost` (`vm_lost`).
A result the source already checked and whose result files alone were still on their way stands instead, without the files ([ADR-2488](2488-a-test-run-hands-over-result-files.md)).
A restart of the session's device leaves its placed run alone: the next runner follows the attempt by the ticket the one before it kept, and cancels it at the hub when it cannot (amended by [ADR-3021](3021-a-restart-never-throws-away-a-test-run.md) point 8).
When a run ends before its result, also by a stop of its session, the source sends one close of its ticket, whether it knows the attempt or not: the hub may place the run right after an answer that named no attempt, and the close ends that attempt as well (#3315).
A run whose attempt the hub answers as lost, cancelled or expired (`result_expired`) ends without that close, because the hub closed its ticket itself.
The close is a single try: after a crash of the source, a failed close, a close that overtakes the ticket's first ask, or a daemon stop that already closed its hub client, the ticket's lease and the hub's end of an attempt without its source (next sentence, `source_gone`) end what is left.
The hub ends a live attempt whose source no longer holds it on the target's next report, whether or not that cancel arrived: its session ends (`stopping`, `stopped`, `failed`), its task closed or its operation ended (before and after the start), or before the start its ticket's time lapsed past the hub's grace (`source_gone`).
The source renews that time with every ask, also after the ticket gave its grant back at `accepted`.
A session suspended for being idle, or one that resumes into a new sandbox, keeps its placed run, as a run on its own device went on.
The attempt then ends `cancelled` and the target stops; after `source_gone` the ticket stays open, so a source that asks again is placed anew.
The target needs no session row and nothing from the source to run: it makes the task's key for its own scratch files in its own store on first use (`agent_runner.taskkeys`), and its existing wipe sweep asks the hub about every task it holds a key of (`agent_runner.taskwipe.wipe.Wiper.sweep`), so the task's wipe reaches it as well.
Its kept result is sealed to the source's key, which the target does not hold; it goes once taken or at the latest after 30 minutes, not with the wipe.

### 7. The same run on one device and on two (V9)

The target runs the job with the same code as the session's device (`TestRuns._execute_job` and `TestRuns.conclude`): the workspace mirrored with its files and execute bits, the time limit, the output mirror, the cancel.
The run VM's lifetime of ADR-1849 is the target's, which holds the VM: it reads the hub's policy before it obtains the VM and bounds setup (the transfer of the workspace included), job and finalization from the VM's allocation there; a policy it cannot read refuses the attempt `decision_missing` before any VM, and the hub places the run elsewhere.
Setup on the target runs from `accepted` to `started`; when the lifetime ends it, the target deletes the VM first and then reports the attempt `refused` with the reason `lifetime`, nothing having run, and the hub places the run elsewhere (counted toward `RUN_ATTEMPTS`); only a job the lifetime ends after `started` is `timed_out` with the reason `lifetime`.
The run's row and events stay on the session's device; the VM on the target belongs to the session and task (its billing key) and is deleted with the run.

### 8. Timing (rule E-87, ADR-1191)

Every new or changed request is a few indexed statements, measured whole at production volume (hub call inventory, entry V66).
Only a judgement of a run ticket, which may place it, takes the placement lock (since #2805 alone, without the global audit lock); the poll of a closed run ticket, of one with a live attempt and of one before its retry time answers without it, as the report and the cancel do (`starts._unjudged_run`, as #1850's `_unjudged` for the other kinds).
Since #2805 a judgement whose request meets that lock or a row of the start held, and since #4170 every judgement, is made right after the answer by the hub's worker (`agent_hub.capacity.later`), and the answer `unplaced` names in `poll_after_ms` when the source asks again.
Over the bound and not explained, recorded there: one cancel of 111.2 ms, its `COMMIT` 107.9 ms (the violation V66), one `COMMIT` of 294.9 ms of a work start of kind `run` (V23), the caller's device state in 6 of 65 runs, at the code before and after (V1), and one first work start of kind `run` of 164.6 ms in the end-to-end scene while other jobs shared the work VM's one core.
The caller's device state again on 2026-12-22 (V1): 143.3 ms on 12172df, 104.7 ms in one of eight runs, and, since the hint of f2d87cc, 128.5 ms and 103.4 ms in the end-to-end scene at abb0dbd.
On the merge with develop 5dce3f9 (2026-12-22) the first call of `POST /v1/tasks` (V7) went over the bound in 3 of 15 runs of its placement timing test (106.1 and 107.9 ms, one not kept), and in none of five runs of develop's own code; its disk reservations' read is about 0.2 ms slower with this change, which does not explain it; the cause is not known.
V1, V7, V23 and V66 of the inventory hold every figure; this list names the overruns, the inventory their runs.
Also under V23, in the runs of 2026-12-21 of the work start with this change's disk reservations: one admission call of 178.4 ms with a `COMMIT` of 129.4 ms, one admission call over the bound whose figures were not kept, and one admission call of 104.9 ms; the five runs of the code before had none, and the reservations' statement is about 1 to 3 ms slower with its subquery.
The same day one admission call with grant took 102.0 ms with this change's code without its filter of placed run tickets (`starts.NOT_PLACED_RUN`).
In the same end-to-end run a second test failed its bound on a call that was not kept; since it may have been the report, the report is part of the violation V66 with the cancel.
On 2026-12-27 one `POST /v1/device/work-start` took 116.0 ms in the end-to-end scene (run `tr-f4632643f579`), on #3315's state with develop 2627acc9 and two test processes side by side; it did not recur in 10 rounds of each state in one process alone, which did not repeat that condition; the cause is open, and V23 holds the figures.
The stream adds no call; what it adds to the device socket - one check per opened end in a worker thread, a frame handed to a queue, an in-memory record of each heartbeat and frame for the lease's grace - is measured as well, the heartbeat's handling before and after.
A slow or absent receiver holds up no call of the hub (`tests/platform/hub/stream/test_run_stream.py`: every call made meanwhile within 100 ms, also with many absent receivers).

## 9. Required and verified

Verified on a work VM (PostgreSQL 16), no production device involved:

- the hub's placement, binding, authorization, bounds and stream against PostgreSQL (`tests/platform/hub/capacity/test_run_placement.py`, `tests/platform/hub/stream/test_run_stream.py`) and their timing at production volume (`test_run_placement_timing.py`);
- the runners' channel, source and target (`tests/platform/runner/runplace/`), and the two runners with their own stores, fakes of Lima and the job helper, real sealing and `TestRuns` (`tests/platform/runner/workvm/test_placed_run.py`; the hub there is an in-memory stand-in of its protocol);
- every device a process of its own against the real hub, over the production device socket (`tests/platform/hub/stream/test_run_placed_end_to_end.py`).

Required and not verified here: a run between two physical devices with real VMs through a deployed hub, and the platform's own CI on the pull request.

The switch `placed_test_runs` (`agent_hub.features.PLACED_TEST_RUNS`, the owner's decision A of 2026-12-22) holds all of this; its environments are in `src/agent_hub/features.json`.
Off, nothing of the placement runs and the hub behaves as before this decision: `GET /v1/device/state` names no `run_placements`, so every runner keeps its test runs on its own path; a work start of the kind `run` is `request_invalid` (a close is still answered).
The report and the cancel are no route, and the device socket admits no end of a run's stream (`tests/platform/hub/capacity/test_run_placement_switch.py`).
Four reads keep their clause of placed runs, on no rows while the switch is off, the first two of them the disk reservations' subquery of live attempts and the work start's filter of placed run tickets.
The third is the occupancy count's branch of accepted or running attempts (`occupancy.COUNTS`, in every placement judgement, `POST /v1/tasks` of V7 included).
The fourth is the metrics item's `PLACED_ON` and `PLACED_MANY`, only for a sample the rule would otherwise refuse.
The physical acceptance run above is the condition for switching it on, first in `dev`; the open violations of section 8 (V1, V7, V23 and V66 of the hub call inventory) are repaired before it goes on in `stg` or `prd`.
The second half of that sentence no longer holds since the [amendment of 2026-12-27](#amendment-of-2026-12-27-the-violations-of-section-8-are-no-condition-any-more); the first half does, with the exception its point 2 names for `dev`.

Open gaps of ADR-1774 section 5, each its own change: V1 (the development work VM), V4 (the browser VM), V5 (a subagent's binding to its parent), V6 (CI checks on their controller), V7 (the credentials of an image build), V8 (checkpoints above the hub's bound and runner-local state), V10 (`AGENTS.md` does not name the rule yet).

## Consequences

- Deploy order: the hub first, then the runners (contracts/changes/ADR-1776.md); a rolled back hub, or one with the switch `placed_test_runs` off, sends no `run_placements`, and the runners keep their earlier path until it does.
- The record `hub.run_placement` holds metadata only and is never deleted (E-66); the old values of its `state` and `target` are kept in `hub.row_history`.
- A grant of a work start, a placed run's included, overwrites the ticket's wait `reason`, and a placement its `memory_mib`: `work_start_history` watches both since migration `20261222151509_work_start_history_reason` (next to `granted_at`, which `20261222143700_work_start_history_granted_at` of #2060 watches).
  Their old values are kept in `hub.row_history` (E-66), and the static check of E-66 sees the overwrites as kept.

## Amendment of 2026-12-27: the violations of section 8 are no condition any more

The owner's instruction of 2026-12-27: a call over 100 ms is not repaired; it is entered with its real value and an ignore entry.
For this work the instruction goes before the strict rule of 100 ms per request (ADR-1191).

The occasion: section 9 lets `placed_test_runs` go on in `stg` or `prd` only after V1, V7, V23 and V66 are repaired, and by the instruction none of them is repaired any more, so the condition could never be met.

Decision:

1. The condition of section 9 that V1, V7, V23 and V66 of the hub call inventory are repaired before `placed_test_runs` goes on in `stg` or `prd` is lifted.
2. The physical acceptance run of section 9 on two devices with real VMs stays the condition for switching it on, first in `dev`.
   In `dev` the switch goes on first, as the means of that run, by the owner's order of 2026-12-26; `stg` and `prd` need the passed run.
3. **The switch goes on with these known values.**
   The four stay in the inventory as violations, and none is called repaired or within the bound because of this amendment.
   The newest values the inventory holds, read on 2026-12-27:
   - [V1](../hub-call-inventory/V1.md), `GET /v1/device/state`: in production on 2026-12-27, 04:20 to 04:27 UTC, 183 of 227 requests over 100 ms, slowest 1,058 ms.
     In a single test run 129.1 ms, the slowest of 14 requests over the bound among 6,400.
   - [V23](../hub-call-inventory/V23.md), `POST /v1/device/work-start`: in production on 2026-12-26 a median of 0.6 to 3.1 s.
     #2805 has since taken the global audit lock, the cause named there, off this call; the entry holds no production value from after it.
     In single test runs of 2026-12-27 34 of 368 requests over 100 ms, slowest 513.4 ms, one request of 116.0 ms and one `COMMIT` of 579.3 ms.
   - [V7](../hub-call-inventory/V7.md), `POST /v1/tasks`: the entry holds no production value.
     In single test runs one `COMMIT` of 150.6 ms on 2026-12-26 and one of 107.3 ms on 2026-12-27.
   - [V66](../hub-call-inventory/V66.md), the report and the cancel of a placed run: the entry holds no production value.
     The two routes exist only while the switch `placed_test_runs` is on (its environments in `src/agent_hub/features.json`); the acceptance run of point 2 is the condition for switching it on, with the exception point 2 names for `dev`.
     In a single test run of 2026-12-19 one cancel of 111.2 ms; in the run measured with #2845, on a small scene, the slowest report took 17.5 ms.
4. No repair of these overruns is planned, by the owner's instruction; that is the answer to who repairs an ignored row of these calls.
5. The rows of these calls in `docs/platform/measurements/response-times.csv` are within the bound today and carry no ignore entry, because that list measures the hub of the tests, not production.
   A row that a real run puts over 100 ms gets that value and an ignore entry through `scripts/response_times.py`.
   An entry lasts at most 30 days ([ADR-2777](2777-a-row-of-the-two-lists-can-be-ignored-until-a-time.md)) and is renewed while the owner's instruction holds.
   No value and no entry is written without such a run, and no limit, test or timeout is changed for it.

This amendment switches nothing on.

## Amendment of 2026-12-28: the hub knows the vault items of a run

Section 5 lets the target open the vault items of a run through the platform's per-task release.
As built, the hub answered an item only to the session's own device (`agent_hub.contexts.store.own_session`), so a run with items on another device ended `error` with `vault_refused`.

Decision:

1. The source names the IDs of the run's items, never a value, with its ticket (`vault` of `POST /v1/device/work-start`), as it names the model access (ADR-2970): the hub cannot read the sealed parameters of the operation.
   The first ticket binds them to the operation (`hub.work_start.vault_items`).
   A `close` that names other items than its ticket is `409` and ends nothing; one that names none is taken, because a runner that gives a run up after its restart names only the start, and a refusal would leave the attempt running.
2. The hub places a run with items on own devices of the task's organization only.
   A platform device never opens a credential (rule [E-62](../KONZEPT.md#e-62), [ADR-538](538-a-runner-is-only-hardware.md) sections 4 and 6), so it is no eligible target; that is a boundary of eligibility as [ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md) section 1 names them, not a binding to the session's device.
3. The hub answers the target of the attempt like the session's device, with the tools of a test run, while the attempt is `running`, its lease holds and its operation is open, for exactly the items of the ticket (`agent_hub.runplace.store.opens_item`).
   The target asks only after the hub's one `go`, so an attempt that was only placed or accepted gets nothing, and neither does an ended or replaced one.
   The owner's release, its time, the policy, the kinds and the key of the collection are judged as before, and the use is audited as `vault.use` with the target as the device.

Rejected: keeping such a run on the session's device, because rule E-92 allows no such binding; and sealing the opened value into the order, because by section 5 no credential travels.

Deploy order: the hub first.
A source of before this change names no items, so the hub places its runs as before and their items stay refused on another device.
When a ticket of such a source ended before its start and the updated runner tries the operation again with a new ticket that names items, the hub answers `409` (`agent_hub.runplace.store.check_bound`): no command runs and no item is opened.
