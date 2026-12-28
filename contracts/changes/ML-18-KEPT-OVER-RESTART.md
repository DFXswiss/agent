# ML-18 – a restart or a refused report deletes no kept disk

Spec: `docs/platform/spec/13-work-vm.md` section 12.2d, `docs/platform/spec/03-api.md` section 6.1.

- `POST /v1/device/work-placements/report` accepts one more `event`, `stopped`, with the forms of the others.
  A target sends it after a restart of its runner for a placement the hub lists `running` whose VM it had stopped itself, as an idle one, and for a resume the hub counted while its answer never reached the target.
  The placement becomes `stopped`, and `kept_until` is now plus the target's `decisions.idle.workvm_keep_stopped_s`, as after a `stop` of its source.
  The answer is `{state: "stopped"}`; for a placement that does not run yet it is 400 `request_invalid`.
- The session's device reads `stopped` from its poll of a VM it counts as running, stops it on its side too, and resumes it at the next call under a new call key.
  A runner of before does so with its own idle stop.
- After a restart of its runner the target deletes no VM whose row names a placement before the hub's list decides: it stops the VM and keeps the disk.
  Listed `stopped` the disk stays, listed `running` a VM that ran at the restart ends with `restart` as before, and not listed it goes.
- A refusal of a report ends a placement only as `not_found`.
  Until now every refusal but 429 did, so one 401 or 403 during a resume deleted the kept disk.
- **Deploy order: the hub first, then the runners.**
  A hub of before refuses `stopped` with 400: the disk stays on the target until the lease ran out and the placement is listed no more.
- No table, migration or column changes, no new order to a runner, and so no raise of the runner version.
