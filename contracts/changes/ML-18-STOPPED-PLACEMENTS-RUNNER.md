# ML-18 – the runner stops and resumes a placed work VM

Spec: `docs/platform/spec/13-work-vm.md` sections 8 and 12.2d, `docs/platform/spec/02-data-model.md`.

The runner uses what the hub's part (pull request #3455) adds; no contract file changes here.

- The session's device sends `POST /v1/device/work-placements/cancel` with `{placement_id, action}` (`stop`, `resume`) for the VM of a session or task.
  A hub from before that part answers 400: the device then ends the placement with the body it sent until now, so nothing changes against such a hub.
- The target reads `stopped` and `kept_until` in `work_placements`, and `stopped` in the answer to its reports.
- Both devices name the attempt: the target repeats the `resumed_at` of its order in every report, and the session's device names the newest one it knows in every stop and resume.
  A resume without an answer is repeated with the same value before the VM is stopped.
- It reports `refused` for a kept disk that did not start, and `ended` with the reason `disk_gone` for one it no longer has.
- This part is released only after the hub's part runs everywhere: an older hub leaves a stopped placement out of `work_placements`, and the target then deletes its disk.
- `runner.workvm` gains `placement` and `remote_resumed_at` (runner migration `20261227194730_workvm_kept_placement`).
- No runner announces `work.placed` yet, so nothing changes for the work VMs of today.
