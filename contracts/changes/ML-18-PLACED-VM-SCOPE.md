# ML-18 – a placed start keeps whether it is a test VM or an ordinary work VM

Spec: `docs/platform/spec/13-work-vm.md` sections 12.0a and 12.2d, `docs/platform/spec/03-api.md` section 6.1, `docs/platform/spec/02-data-model.md` (`work_placement`).

Follow-up of contracts/changes/ML-18-PLACED-TEST-VM-CORES.md (#4329).
That change let a placed test VM keep its cores, and with it the last check that held an ordinary placed work VM to the one-core cap went: a start whose size the cap forbade after its ticket began to wait could still be placed and started above one core.
The hub exempted every start of a session while one of its `test.run` operations ran, and a target sampled a placed test VM with the purpose `work`.

## Fields

- `POST /v1/device/work-start` (`contracts/api/device-work-start.request.json`): a start of the kind `work` may name `scope`, one of `task`, `session`, `browser` and `run`.
  `run` is the test VM of one `test.run`, every other scope an ordinary work VM; the hub refuses `scope` on another kind (`request_invalid`).
- Device state (`contracts/api/device-state.response.json`): `work_start_scope` (always true) says that the hub takes `scope` and names it in its orders.
  A runner names `scope` only while the device state carries it, and asks once more without it when a hub refuses the field (Behaviour).
- `work_placements`: an order may name `scope`, the scope of the request that placed it.
- Hub migration `20261229121500_work_placement_scope`: the column `hub.work_placement.scope`, NULL where none was named (a placement of the previous hub code; a start without `scope` is no longer placed).

## Behaviour

- The hub lifts the one-core rule (`agent_hub.capacity.starts._exempt`) only for a start whose source names it `run`, and only while the session's `test.run` runs (`_test_running`); neither alone lifts it.
- A start without `scope`, from any runner version, is one of an older runner: it is judged by `_test_running` alone, as before, and never placed on another device or through a placement (`dispatch`); its own device holds its ordinary starts to the cap at each try.
  A ticket the hub placed earlier whose poll names no scope is settled as one of a caller without `work.placed` (`_foreign`): its unstarted placement is withdrawn and the ticket judged anew, a running one is answered on.
  The worker judges a waiting ticket with the `unready` and the `scope` of its newest poll (`agent_hub.capacity.later.queue`).
- The session's device holds a start of a hub ticket to the hub's cap of its scope again before each poll and after it recorded a placement whose VM does not run yet (`WorkVms._central_start`, `placed_source.take`).
  A cap that came while the ticket waited ends the start with `vm_size_invalid`; the ticket closes, and a recorded placement, the first one included, is ended by the source itself (`cancel`), also when its VM started meanwhile.
  A placed VM that runs already is held as one of the device that booted when the cap came: it takes no new job above the cap (`WorkVms.drained`).
- A hub that refuses a request naming `scope` with `400 request_invalid` (a hub before this change) is asked the same once more without it; the ticket names no scope from then on, and a refusal of that request ends the start (`WorkVms._ask_hub`, `service.HubLink.start_request`).
- The target holds an ordinary placed VM to the cap (`vm_size_invalid`) and to the bound of its work VMs (`limit_exceeded`), and a placed test VM to the bound of its test VMs (`WorkVms.placed_within`), by its order's own scope: before it is obtained, at every try of the admission, right before the boot and at every resume of its kept disk.
  It reports a VM that does not pass `refused` with that reason; a refused resume keeps the disk, and a test VM keeps its cores.
  An order without `scope` from a hub that sends `work_start_scope` is an ordinary work VM; from a hub before it the VM keeps the bound of the test VMs alone, as since #4329.
- The target samples a placed VM with the purpose of its order's scope from its first row on (`WorkVms.placed_scopes`, `agent_runner.metrics.workvm.purpose_of`), after a restart of the runner by the scope of the order the hub lists (`WorkVms.placed_orders`), so a placed test VM is sampled `test_run`, recorded in `hub.test_vm` and counted as a test VM.

## Versions

- **The runner version rises by one, `MINIMUM` does not** (`runner_raises/PR-4367.json`, of the kind `rule`), and `agent_hub.device.runner_version.KEPT_DISK_VERSION` rises from 179 to 181, the number of that raise file in develop's merge order.
  - A device whose runner is below 181 or unknown gets no placed work VM, new or resumed, and the hub places nothing for its sessions: they start their work VMs on their own device as with the switch `work_vm_anywhere` off, the test VM of a `test.run` with its cores.
  - Where the switch is on (its environments: `src/agent_hub/features.json`), such a device keeps its running and stopped placements until its runner is updated, as contracts/changes/ML-18-END-DECIDED-AT-HUB.md describes.
  - A placement that has not started there yet is withdrawn and judged anew, so its start goes on elsewhere or on the session's own device.
  - A stopped one is resumed only after the update: until then the hub answers its resume `stopped` with `device_outdated`, the call that needed the VM is refused with that reason, and the disk stays.
- **Deploy order: the hub first, then the runners**, as for every release that raises the runner version and not `MINIMUM` (`docs/platform/runbooks/platform-release.md` section 1.2, ADR-1299 section 6).

## Mixed versions

- New hub, older runners: no placement for or on them; their starts are judged as before, the test VM of a `test.run` with its cores.
  The placements they hold behave as described under "Versions".
- New hub, new runners: every start names its scope; the hub, the source and the target hold an ordinary work VM to the cap and let only a test VM of a running `test.run` keep its cores.
- Older hub, new runner as the source: the device state carries no `work_start_scope`, so the runner names no scope, and the older hub judges as before; the runner still holds a waiting start to the cap of its scope again before each poll and before it takes a placement.
- Older hub, new runner as the target: an order without `scope` from a hub without `work_start_scope` keeps the bound of the test VMs alone, as since #4329, so a test VM that hub places with its cores still starts.
- Each request names the scope anew from the device state the runner holds at that moment (none once the hub refused it for the ticket), and the hub keeps no scope with the ticket, so a ticket that waits through a restart of the hub keeps its word.
- A runner of 181 that still holds the device state of an older hub names no scope to the new hub: its start is judged as one of an older runner, a test VM of a running `test.run` keeps its cores, and nothing of it is placed.
- A hub that goes back to a version before this change refuses a request that still names `scope` (`request_invalid`); the runner asks the same ticket once more without it and goes on as with an older hub, so no start is lost.
- No disk is lost: a migration adds only a column that may be NULL, and a stopped placement keeps its disk on every path above.
