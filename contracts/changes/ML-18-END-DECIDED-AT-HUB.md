# ML-18 – the hub decides the end of a kept disk

Spec: `docs/platform/spec/13-work-vm.md` section 12.2d, `docs/platform/spec/03-api.md` section 6.1.

- `POST /v1/device/work-placements/report` accepts one more `event`, `ending`, with the forms of the others.
  A target sends it when it can serve the VM of a placement no more: the VM ran when its runner restarted, or it stood idle and stopped for the device's whole keep time.
  A running placement ends `ended` with the report's reason, decided under the lock a stop and a resume of its source take.
  A stopped one answers `stopped`, a start that goes on its state, and an ended one its end; none of them changes.
- The answer `stopped` of the same endpoint carries `kept_until`, the time until which the target keeps the disk.
  It is left out only for a report of an older attempt while the newer one runs.
- The target deletes a kept disk only after the hub confirmed the end of the placement, or once the last `kept_until` it heard is over.
  Neither its own keep time, nor a lack of disk room, nor the end of the task on the device, nor the loss of a slot that was not retired deletes one before.
  After a restart of its runner no stored time counts before the hub's `stopped` of the placement was stored with its time, so while the hub stays unreachable then the disk stays.
- The target stores why a disk may go, and one guard asks for that proof before every deletion: the hub ended the placement, no `started` was sent for the VM, its instance is gone, or the last `kept_until` is over.
  A word of the hub that could not be stored, or a lookup that failed, leaves the disk for the next list.
- An order `placed` or `accepted` brings no `kept_until` back to a disk that has none: it may be from before a start whose answer was lost.
  The hub's `stopped` names the time again, in its answer to the refused start or in the next list.
- `workvm_disk_reclaim_mib` of the heartbeat leaves out the disks kept that way, because no start takes them back.
- A desired state without the section `work_placements` ends no placement on the target; an empty list ends all, as before.
- **Deploy order: the hub first, then the runners.**
  - A new runner at a hub of before: `ending` is refused with 400, so after a restart the disk stays until the lease ran out and the placement is listed no more; an answer `stopped` names no time, so the next list does.
    A VM that stood idle for the device's whole keep time is still served, so its lease goes on: its disk stays until the source stops or releases it, its session or task ends, or the hub is updated, and the device asks again with every report interval.
  - A hub of this change with a runner of before: the runner ignores `kept_until`, never sends `ending` and reports `ended` after it deleted the disk, which the hub accepts as before; the two gaps this change closes stay open on that device until its runner is updated.
  - A runner rolled back and updated again: the older one resumes a disk without clearing `kept_until`, so the newer one lets no such time count before it stored the hub's `stopped` of that placement.
    It does not know `disk_proof` either: a restart of the newer one forgets `unstarted`, and `ended` and `gone` stay true.
  - The switch `work_vm_anywhere` waits for no runner, because the hub enforces the version (`agent_hub.device.runner_version.KEPT_DISK_VERSION`).
    A device whose runner is below version 141, the one of `runner_raises/PR-3683.json`, or unknown gets no placed work VM, neither a new one nor a resumed one, and its own sessions start their work VMs on it as with the switch off.
    A device that falls below 141 keeps the running and stopped placements it has: the hub still lists them and takes its reports, and a stopped one is resumed only after the update, answered `stopped` with `device_outdated` until then.
    A placement that does not run yet does not start on it any more, also when it was delivered or accepted before: a first start ends `cancelled` with `withdrawn` and is judged anew, a resume is `stopped` again with `device_outdated` and its first `kept_until`.
    What the older runner does to a disk that lies on it already the hub cannot prevent.
- **The runner version rises by two, `MINIMUM` does not** (`runner_raises/PR-3644.json` and, for the disk figure and the guard, `runner_raises/PR-3683.json`, both of the kind `rule`): there is no new order to a runner.
- `runner.workvm` gains `kept_until` (runner migration `20261228081500_workvm_kept_until`), and `disk_proof` and `started_attempt` (runner migration `20261228101500_workvm_disk_proof`), NULL for every row that exists; the hub's tables stay as they are.
