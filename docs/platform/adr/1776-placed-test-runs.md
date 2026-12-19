# ADR-1776: Placed test runs - the hub places a test run's VM by itself, and the workspace streams in flight

Status: Accepted (2026-12-19); the implementation of rule [E-92](../KONZEPT.md#e-92) ([ADR-1774](1774-every-vm-is-self-contained-and-placed-independently.md)) for `test.run`: it closes the gaps V2 and V3 of ADR-1774 section 5 and carries the acceptance of its section 6 (V9) for test runs; the gaps V1 and V4 to V8 stay open (section 9).

- [KONZEPT](../KONZEPT.md): [E-92](../KONZEPT.md#e-92), [E-67](../KONZEPT.md#e-67), [E-76](../KONZEPT.md#e-76), [E-78](../KONZEPT.md#e-78), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: The hub places every `test.run` on the least loaded eligible device of the task's workgroup, the session's own device judged like every other, and reassigns only that run when its device refuses or goes silent before the start; the session never moves.
  The order, the exported workspace and the result travel sealed end to end between the two devices through a paired WebSocket at the hub that holds one record in flight and keeps nothing; the run starts exactly once per operation, by the hub's authorization.
  One device or two makes no difference: a run placed on the session's own device takes the same path.

(Numbered after its pull request, `adr/README.md`.)

## Context

Pull request #4234 of a DFX repository met the built state: two work VMs of 50 GiB filled the 100 GiB quota of the session's device, fresh test VMs of 1 and 2 cores did not fit there, and a test run had no way to another device but moving the whole session (ADR-631).
The ADR-631 addendum of 2026-12-12 had withdrawn the handover of test runs through a workspace copy at the hub, and named a relay that stores nothing as the way back (its option 3).
Rule E-92 decided it: the binding is not accepted, a test run moves without a copy at the hub, and moving a task is no way to place one of its VMs.

## Decision

### 1. One path for every device

A runner that announces `run.placed` never obtains a test run's VM itself.
It asks the hub with a work start of kind `run` (`POST /v1/device/work-start`), and the hub answers `placed` with an attempt on a device - on another device or on the session's own, by the same path - or `unplaced` with its reason.
There is no local fallback: where the source cannot take part now (no hub connection, no identity) the run fails retryable, and a caller without the keys or the feature confers no local permission; its ticket waits `ineligible`.

### 2. Independent placement (gap V3)

The hub judges every device of the task's workgroup that may take a placed run - an active certified platform device that announced `run.placed` - with the same checks, in the order of ADR-1452: the size in the device's own class, no other open grant, not strained, the disk of the size now, and the reported RAM against the size and everything booked on it.
The bookings of every ranked device are read at once (`agent_hub.capacity.room.booked_many`), so no device is left unweighed; the source's class, cores limit and image decide nothing.
The first that passes gets the attempt: the ticket's grant names it and books its RAM.
A device that refuses or goes silent before the start loses only that attempt and is held back for that ticket for 60 s (never for good); the next poll places the run again.
Nothing eligible: the ticket waits with its reason (`ineligible`, `disk`, `busy`) and is judged again every retry, bounded by the backstop of WORK-START.

### 3. One authorization per operation

The ticket is bound to the actual `test.run` (type, session, task, device, accepted or executing) before anything is placed or a duplicate is answered, and to its cores for good.
At most one live attempt of an operation and at most one that ever started (two unique indexes of `hub.run_placement`); a duplicate ticket gets the existing attempt.
The target starts the command only after `started` with a fresh token answers `go: true`, which the hub gives once per operation and again to the same token (a lost answer).
A lease that runs out after the start ends the attempt `lost`, and the run is never started again.

### 4. The stream keeps nothing (rule E-67)

Each phase of an attempt (`workspace`, `result`) is a pair of WebSockets, `GET /v1/device/run-placements/{placement}/stream/{phase}/{role}`, paired by the hub's tunnel of VNC and terminal sessions (`agent_hub.vnc.relay.Tunnels`).
Each end names its role, which the hub checks against the attempt's recorded device, state and lease; the order of arrival decides nothing.
The hub copies one record at a time from one end to the other and awaits its send; it never retains, buffers or queues a workspace, encrypted or not.

### 5. Sealed end to end

The order and the workspace parts are sealed to the target's certified X25519 key (HPKE of RFC 9180 for the order and its data key, AES-256-GCM per part of at most 1 MiB), the result to the source's key; each side signs with its Ed25519 device key.
Each runner reads its peer's keys only from its own verified platform log, never from the hub.
No credential travels: vault items named by the run are opened by the target through the platform's per-task release, as on the session's device.

### 6. Durable handover, exactly once

The session's device records the run's result before it acknowledges it; the target keeps the sealed result in its store until then, offers it again after its own restart, and deletes it once taken or after 30 minutes.
The source bounds every wait: a transfer begun five times without success ends the run `transfer_failed`, an attempt running 300 s past its time limit ends it `vm_lost`, a result not taken within 300 s ends it `result_lost`.
A restart of the session's device ends its placed run `error` (`restart`), as every run, and cancels the attempt at the hub.
The target needs no session row and nothing from the source to run: it makes the task's key for its own scratch files in its own store on first use (`agent_runner.taskkeys`), and its existing wipe sweep asks the hub about every task it holds a key of (`agent_runner.taskwipe.wipe.Wiper.sweep`), so the task's wipe reaches it as well.
Its kept result is sealed to the source's key, which the target does not hold; it goes once taken or at the latest after 30 minutes, not with the wipe.

### 7. The same run on one device and on two (V9)

The target runs the job with the same code as the session's device (`TestRuns._execute_job` and `TestRuns.conclude`): the workspace mirrored with its files and execute bits, the time limit, the output mirror, the cancel.
The run's row and events stay on the session's device; the VM on the target belongs to the session and task (its billing key) and is deleted with the run.

### 8. Timing (rule E-87, ADR-1191)

Every new request is a few indexed statements; the WebSocket is timed to its accept.
Measured at production volume (hub call inventory, entry M59): every call well under 100 ms, the slowest single request 19.4 ms.

## 9. Required and verified

Verified on a work VM (PostgreSQL 16), no production device involved:

- the hub's placement, binding, authorization and stream against PostgreSQL (`tests/platform/hub/capacity/test_run_placement.py`, `tests/platform/hub/stream/test_run_stream.py`) and their timing at production volume (`test_run_placement_timing.py`);
- the two runners end to end with their own stores, fakes of Lima and the job helper, real sealing, framing and `TestRuns` (`tests/platform/runner/workvm/test_placed_run.py`); the hub there is an in-memory stand-in of its protocol.

Required and not verified here: a run between two physical devices with real VMs through a deployed hub, and the platform's own CI on the pull request.

Open gaps of ADR-1774 section 5, each its own change: V1 (the development work VM), V4 (the browser VM), V5 (a subagent's binding to its parent), V6 (CI checks on their controller), V7 (the credentials of an image build), V8 (checkpoints above the hub's bound and runner-local state).
For V2 and V3 an own device of an organization (no keys in the platform log) takes no placed run: its runs wait `ineligible` if its runner announces `run.placed`.

## Consequences

- Deploy order: the hub first, then the runners (contracts/changes/ADR-1776.md).
- The record `hub.run_placement` holds metadata only and is never deleted (E-66); its history is kept in `hub.row_history`.
