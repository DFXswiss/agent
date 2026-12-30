# ML-18 – a placed start keeps whether it is a test VM or an ordinary work VM

Spec: `docs/platform/spec/13-work-vm.md` sections 12.0a and 12.2d, `docs/platform/spec/03-api.md` section 6.1, `docs/platform/spec/02-data-model.md` (`work_placement`).

Follow-up of contracts/changes/ML-18-PLACED-TEST-VM-CORES.md (#4329).
That change let a placed test VM keep its cores, and with it the last check that held an ordinary placed work VM to the one-core cap went: a start whose size the cap forbade after its ticket began to wait could still be placed and started above one core.
The hub exempted every start of a session while one of its `test.run` operations ran, and a target sampled a placed test VM with the purpose `work`.

## Fields

- `POST /v1/device/work-start` (`contracts/api/device-work-start.request.json`): a start of the kind `work` may name `scope`, one of `task`, `session`, `browser` and `run`.
  `run` is the test VM of one `test.run`, every other scope an ordinary work VM; the hub refuses `scope` on another kind (`request_invalid`).
- Device state (`contracts/api/device-state.response.json`): `work_start_scope` (always true) says that the hub takes `scope` and names it in its orders.
  A runner names `scope` only while the device state carries it, and sends a request once more without it when a hub refuses the field (Behaviour).
- `work_placements`: an order may name `scope`, the scope of the request that placed it.
- Hub migration `20261229121500_work_placement_scope`: the column `hub.work_placement.scope`, NULL where none was named (a placement of the previous hub code; a start without `scope` is no longer placed).

## Behaviour

- The hub lifts the one-core rule (`agent_hub.capacity.starts._exempt`) only for a start whose source names it `run`, and only while the session's `test.run` runs (`_test_running`); neither alone lifts it.
- A start without `scope`, from any runner version, is one of an older runner: it is judged by `_test_running` alone, as before, and never placed on another device or through a placement (`dispatch`); its own device holds its ordinary starts to the cap at each try.
  A ticket the hub placed earlier whose poll names no scope is settled as one of a caller without `work.placed` (`_foreign`): its unstarted placement is withdrawn and the ticket judged anew, a running one is answered on.
  The worker judges a waiting ticket with the `unready` and the `scope` of its newest poll (`agent_hub.capacity.later.queue`).
- A poll that names `unready` and no `scope`, of a caller that takes part in placements (`work.anywhere`: the switch on, `work.placed`, `KEPT_DISK_VERSION` or newer), is neither closed nor judged (`starts._awaits_scope`).
  Its runner lacked `work_start_scope` for that one request, so another device may still take the start once a poll names the scope.
  It answers `waiting` without `poll_after_ms` and opens no ticket; an open ticket keeps its time, and a placed one is answered with its placement (`work.unjudged`).
  The wait ends with the first poll that names the scope, or with the runner's own queue limit, after which the runner closes the ticket.
  A caller below the version, and every caller while the switch is off, keeps the answer `closed`.
- The session's device holds a start of a hub ticket to the hub's cap of its scope again before each poll and after it recorded a placement whose VM does not run yet (`WorkVms._central_start`, `placed_source.take`).
  A cap that came while the ticket waited ends the start with `vm_size_invalid`; the ticket closes, and a recorded placement, the first one included, is ended by the source itself (`cancel`), also when its VM started meanwhile.
  A placed VM that runs already is held as one of the device that booted when the cap came: it takes no new job above the cap (`WorkVms.drained`).
- A hub that refuses a request naming `scope` with `400 request_invalid` (a hub before this change, a rollback) gets that one request once more without it, and that answer or refusal counts (`service.HubLink.start_request`).
  It is the one place every sender of a work start uses: the polls, refusals and closes of `WorkVms`, and the polls of a placed VM's ticket in `placed_source`, of its pass and of a resume.
  The next request names the scope again while the device state carries `work_start_scope`, so a hub upgraded again gets it at once; no request is sent more than twice.
- The target holds an ordinary placed VM to the cap (`vm_size_invalid`) and to the bound of its work VMs (`limit_exceeded`), and a placed test VM to the bound of its test VMs (`WorkVms.placed_within`), by its order's own scope: before it is obtained, at every try of the admission and at every resume of its kept disk.
  The last of these checks is directly before the command that starts the VM, `limactl start` of its first boot and of every resume, and the assignment of a running pool entry, with no await between them (`WorkVms._boots_within`).
  From that command on the VM counts as running, as a VM of the device's own does: a cap that comes later holds it as one that booted before (`WorkVms.drained`), and nothing stops it for the cap.
  A cap that comes during the clone, the queue or the admission is seen by that last check: a first boot ends before the VM starts and its clone goes, and a resume leaves the VM stopped with its disk.
  It reports a VM that does not pass `refused` with that reason; a refused resume keeps the disk, and a test VM keeps its cores.
  An order without `scope` from a hub that sends `work_start_scope` is an ordinary work VM; from a hub before it the VM keeps the bound of the test VMs alone, as since #4329.
- The target samples a placed VM with the purpose of its order's scope from its first row on (`WorkVms.placed_scopes`, `agent_runner.metrics.workvm.purpose_of`), after a restart of the runner by the scope of the order the hub lists (`WorkVms.placed_orders`), so a placed test VM is sampled `test_run`, recorded in `hub.test_vm` and counted as a test VM.
  A placed VM whose scope is known neither way - an order of a hub before this change, or a VM deleted between two samples whose order the hub lists no more after a restart - names no purpose in its samples (the field is optional), never `work`.

## Versions

- **The runner version rises by one, `MINIMUM` does not** (`runner_raises/PR-4367.json`, of the kind `rule`), and `agent_hub.device.runner_version.KEPT_DISK_VERSION` rises from 179 to 182, the number of that raise file in develop's merge order (after `PR-4362.json` as 180 and `PR-4378.json` as 181).
  - A device whose runner is below 182 or unknown gets no placed work VM, new or resumed, and the hub places nothing for its sessions: they start their work VMs on their own device as with the switch `work_vm_anywhere` off, the test VM of a `test.run` with its cores.
  - Where the switch is on (its environments: `src/agent_hub/features.json`), such a device keeps its running and stopped placements until its runner is updated, as contracts/changes/ML-18-END-DECIDED-AT-HUB.md describes.
  - A placement that has not started there yet is withdrawn and judged anew, so its start goes on elsewhere or on the session's own device.
  - A stopped one is resumed only after the update: until then the hub answers its resume `stopped` with `device_outdated`, the call that needed the VM is refused with that reason, and the disk stays.
- **Deploy order: the hub first, then the runners**, as for every release that raises the runner version and not `MINIMUM` (`docs/platform/runbooks/platform-release.md` section 1.2, ADR-1299 section 6).

## Every combination

"New" is this change, "old" the version before it; a runner of 182 or newer is new.
"Fresh" device state is one of the hub that answers the request, "stale" one of the other hub version, read before a release or a rollback reached the runner.
Each request names the scope anew from the device state the runner holds at that moment, and the hub keeps no scope with the ticket, only with a placement.
The target reads the orders and `work_start_scope` from the same device state, so its device state is always fresh for the orders it follows.
A test VM of a `test.run` (scope `run`) is never stopped and resumed: it ends with its stop, so the cells "stopped" and "resume" concern ordinary work VMs alone.

### New hub, old source runner (below 182)

- First start, ready: the source takes no part in placements (`KEPT_DISK_VERSION`); a ready start is judged on its own device, the test VM of a running `test.run` with its cores, an ordinary one held to the cap.
- First start, unready: closed at once, and the runner refuses with its own reason, as with the switch off; nothing is placed, so no cap and no disk is at stake.
- Waiting: as before; no poll names a scope, nothing is placed.
- Placed before the hub's release, not started: withdrawn at the next poll and judged anew on the source's own device (`_foreign`); the target deletes a VM that never served.
- Running: answered on; the VM keeps running on its target until its session or the target's restart ends it.
- Stopped and resume: the disk stays; a resume on a target below 182 is answered `stopped` with `device_outdated` until that target is updated.

### New hub, new source runner, fresh device state

- First start, ready: the scope is named; a test VM of a running `test.run` keeps its cores, an ordinary one is held to the cap at the hub, and the start is granted on its own device or placed.
  Since #4569 a start of the scope `run` is placed only while `placed_test_runs` is on as well (`agent_hub.capacity.starts._held_test_vm`); with it off, ready or unready, it is judged for its own device alone.
- First start, unready: the scope is named; the judgement leaves the source's own device out and places the start elsewhere, or waits, or closes it where no other device could ever take it.
- Waiting: the source holds the start to the cap of its scope before each poll; a cap that comes ends it with `vm_size_invalid` and closes the ticket.
- Placed, not started, target new: the target checks the order's scope before the admission, at each try and last directly before `limactl start`; a cap that comes during the clone ends the start before the VM boots, and the source ends the placement (`take` with `held`).
- Placed, target old: no such placement, since a target below 182 is not eligible.
- Running: a later cap holds the VM as one that booted before (`drained`); it takes no new job above the cap, and nothing of it is lost.
- Stopped: the target keeps the disk; the polls of the source's pass name the scope and hear the hub's word.
- Resume: the target checks the order's scope again, last directly before `limactl start`; a refusal leaves the VM stopped with its disk, and the source's polls hear that it runs or why not.

### New hub, new source runner, stale device state (of an old hub)

- First start, ready: no scope is named; the start is judged as one of an old runner, on its own device, and never placed; the next request after the device state is refreshed names the scope.
- First start, unready: no scope is named; the hub neither closes nor judges the poll, and it waits until a poll names the scope, which the next device state brings (`_awaits_scope`); then it is placed as above.
- Waiting, unready: the ticket keeps its time and is not judged without the scope.
- Waiting, ready: judged on the source's own device as one of an old runner; no test VM loses its cores (`_test_running`), and the source's own device holds an ordinary VM to the cap at each try (`within_cap`).
- Placed, the poll names no scope and the device is ready: an unstarted placement is withdrawn and judged anew (`_foreign`), its VM never served; a running one is answered on.
- Placed, the poll names no scope and the device is unready: the placement is answered and renewed (`work.unjudged`), never withdrawn.
- Running, stopped and resume: the polls of the pass and of a resume read the placement of the closed ticket without the scope as before; the target acts on its own fresh orders.

### Old hub (a rollback), new source runner

- Fresh device state: no scope is named; the old hub judges and places as before; the source still holds a waiting start to the cap of its scope before each poll and before it takes a placement.
- Stale device state: each request names the scope, the old hub refuses it `400 request_invalid`, and that one request is sent once more without it, also the polls of the pass and of a resume; nothing is lost, and the hub's word on a placement is heard.
- The hub is upgraded again within a ticket: the next request names the scope again, and the new hub can place the start.
- New target of the old hub: the order and the device state carry no scope, so the VM keeps the bound of the test VMs alone, as since #4329, and a test VM placed with its cores starts; its samples name no purpose.
- Old target of the old hub: unchanged.

### Old hub, old source runner

- Unchanged by this change.

### Placements across a release or a rollback of the hub

- A placement the old hub made has no scope (the column is NULL): a new target reads its order as an ordinary work VM once the new hub lists it, which concerns a resume, and a test VM is never resumed.
- A test VM the old hub placed that has not started when the new hub lists it is refused above the cap by the new target; the new hub judges the ticket anew, the source's next poll names `run`, and the test VM is placed again with its cores.
- A running test VM the old hub placed runs on; its order names no scope, also when the new hub lists it, so its samples name no purpose until it ends, never `work` (`purpose_of`, `WorkVms.placed_orders` takes only a scope the order names itself).
  It is no VM above the cap either: `WorkVms.drained` holds only the scopes of the hub's cap (`task`, `session`, `browser`), never a placed VM, and stops no VM in any case, so its test run goes on.
- An order without a scope that a new target obtains or resumes under the new hub is held to the cap as an ordinary work VM, and its samples name no purpose all the same (`WorkVms.placed_unnamed`).

### What no cell loses

- No test run: a test VM is held to the bound of the test VMs alone, the hub exempts it while its `test.run` runs, and a start that lacks its scope waits for it or is judged on its own device instead of being closed.
- No disk: the migration adds only a column that may be NULL, a refused resume keeps the disk, and a first boot that is refused goes before it served.
- No cap: the hub, the source before each poll and placement, and the target last directly before the VM starts hold an ordinary work VM to it.
