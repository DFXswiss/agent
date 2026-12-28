# ML-18 – the runner stops and resumes a placed work VM

Spec: `docs/platform/spec/13-work-vm.md` sections 8 and 12.2d, `docs/platform/spec/02-data-model.md`.

The runner uses what the hub's part (pull request #3455) adds; two answers of the hub change here, in no contract file's form.

- The session's device sends `POST /v1/device/work-placements/cancel` with `{placement_id, action}` (`stop`, `resume`) for the VM of a session or task.
  A hub from before that part answers 400: the device then ends the placement with the body it sent until now, so nothing changes against such a hub.
- The target reads `stopped` and `kept_until` in `work_placements`, and `stopped` in the answer to its reports.
- Both devices name the attempt: the target repeats the `resumed_at` of its order in every report, and the session's device names the newest one it knows in every stop and resume.
  A resume without an answer is repeated with the same value before the VM is stopped.
- `POST /v1/device/work-start`: the `poll` of a closed ticket whose VM started on a placement answers `placed` with that placement for every session that has not ended.
  Until now it answered `closed` for a suspended session, so another session of the task that resumed the VM never read that it runs.
  Only the session's own device reads it, with that session and its ticket; a session or task that is over still gets `closed`.
- `POST /v1/device/work-placements/cancel`: a stop from `kept_until` on answers `cancelled` with `keep_expired`, also when it is repeated before the job `workplace.kept` ran.
  Until now it answered `stopped` with the time that had passed.
- The target starts no attempt in a VM that still runs from before: it stops the VM first, and reports `refused` with `workvm_unavailable` while its end is not confirmed.
- It reports `refused` for a kept disk that did not start, and `ended` with the reason `disk_gone` for one it no longer has.
- This part is released only after the hub's part runs everywhere: an older hub leaves a stopped placement out of `work_placements`, and the target then deletes its disk.
- `runner.workvm` gains `placement` and `remote_resumed_at` (runner migration `20261227194730_workvm_kept_placement`).
- No runner announces `work.placed` yet, so nothing changes for the work VMs of today.
