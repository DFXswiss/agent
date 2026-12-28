# ML-18 – a restart or a refused report deletes no kept disk

Spec: `docs/platform/spec/13-work-vm.md` section 12.2d, `docs/platform/spec/03-api.md` section 6.1.

- `POST /v1/device/work-placements/report` accepts one more `event`, `stopped`, with the forms of the others.
  A target sends it after a restart of its runner for a placement the hub lists `running` whose VM it had stopped itself, as an idle one, and for a resume the hub counted while its answer never reached the target.
  The placement becomes `stopped`, and `kept_until` is now plus the target's `decisions.idle.workvm_keep_stopped_s`, as after a `stop` of its source.
  The answer is `{state: "stopped"}`; for a placement that does not run yet it is 400 `request_invalid`.
- The session's device reads `stopped` from its poll of a VM it counts as running, stops it on its side too, and resumes it at the next call under a new call key.
  A command before that pass does not run: it fails `unavailable`, mostly because the volume of the VM cannot be opened, and its message says to try again.
  Of a job the target gave no word on, `workvm_output` and `workvm_kill` say that it is not known whether it finished, as after any other end of a placed VM whose device does not answer.
  A runner of before does not follow the stop: its commands fail that way until the VM is released, stopped for another reason or its kept time ends.
- After a restart of its runner the target deletes no VM whose row names a placement before the hub's list decides: it stops the VM and keeps the disk.
  Listed `stopped` the disk stays, listed `running` a VM that ran at the restart ends with `restart` as before, and not listed it goes.
- A refusal of a report ends a resume, or a placement that runs, only as `not_found`; a first start whose `accepted` or `started` is refused ends as before.
  Until now every refusal but 429 did, so one 401 or 403 during a resume deleted the kept disk.
- While Lima cannot end the VM of such a kept disk, the target reports neither `stopped` nor `ended`: it renews the lease with `alive`, serves no call and asks for the end again with every list.
  That ends with the confirmed end, with a list that names the placement no more, or after the device's own keep time since the stop, when the placement ends with `restart` and the disk goes.
- A placement that was stopped before the hub confirmed `started` keeps the time of its VM's own stop, so a resume that fails never renews the keep time of the disk; a later `kept_until` of the hub's list still moves it on.
- The 60 s after which the target refuses a start of a job count from the arrival of the call, before its files are opened, and the start itself then has 60 s at most.
  The limits are those of before.
- **Deploy order: the hub first, then the runners.**
  A hub of before refuses `stopped` with 400: the disk stays on the target until the lease ran out and the placement is listed no more.
  The switch `work_vm_anywhere` waits for no runner: the hub keeps out every device whose runner is below version 141 or unknown ([ML-18-END-DECIDED-AT-HUB.md](ML-18-END-DECIDED-AT-HUB.md)).
- **The runner version rises by one, `MINIMUM` does not** (`runner_raises/PR-3629.json`, kind `rule`): there is no new order to a runner.
- No table, migration or column changes.
