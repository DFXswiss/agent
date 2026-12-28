# ML-18, seventh part – a stopped placed work VM keeps its disk

Spec: `docs/platform/spec/03-api.md` section 6.1, `docs/platform/spec/13-work-vm.md` section 12.2d.

All changes are additive; this part is the hub's, the runner's is [ML-18-STOPPED-PLACEMENTS-RUNNER.md](ML-18-STOPPED-PLACEMENTS-RUNNER.md).

- `POST /v1/device/work-placements/cancel` takes a third body, `{placement_id, action}` with `stop` or `resume`, from the placement's source.
  The answer is `{state, kept_until, reason, resumed_at}`.
  The two other bodies and their answers stay as they are.
- The new state `stopped` of a placement: its VM is stopped and its target keeps the disk until `kept_until`.
  It appears in the answers of the report, of the stop and the resume, in `placement_state` of the work start's answer and in `work_placements` of the desired state.
- `kept_until` is the stop plus the target's `decisions.idle.workvm_keep_stopped_s`, 24 hours by default.
- `work_placements` lists a stopped placement with `kept_until`: the target ends the VM and keeps the disk.
  A `placed` or `accepted` placement with `kept_until` is a resume: the target starts the kept disk and never makes a new one.
- A resume that is refused, whose target falls silent before the VM runs (`device_lost`) or whose VM does not run within 5 minutes (`start_timeout`) is `stopped` again with the reason and the first `kept_until`.
  A target that is not online is answered at once with `stopped` and the reason `device_offline`; one whose runner is below version 141 or unknown, or no longer announces `work.placed`, with `device_outdated`.
  A resume whose target's runner falls below that version, or is unknown, before the VM runs is `stopped` again with `device_outdated` and the first `kept_until`, and `work_placements` lists it `stopped` at once.
- `resumed_at` names the attempt: absent or null for the first start, then the time of the newest resume, which never repeats.
  `work_placements` and the answers of a stop and a resume carry it, and the report, the stop and the resume take it as an optional field.
  A report of an older attempt changes nothing and answers `stopped` until the placement ended; a stop or a resume of an older attempt changes nothing and answers the placement as it is.
  A source that got no answer to its resume repeats it with the same value until it has one, and only then stops the VM.
  A repeated stop moves the value on without a resume (contracts/changes/ML-18-ANNOUNCED.md).
- A resume never moves to another device, although a start may take any: the disk is on this one.
- The runner's part is released only after every hub runs this one: an older hub leaves a stopped placement out of `work_placements`, so the target would delete its disk.
  A return to such a hub after that loses the kept disks.
- The reason `keep_expired` of a placement `cancelled` because its time ran out.
- The source names a stopped placement in its list `{held}` like a running one.
- The table `hub.work_placement` gains `kept_until` and `resumed_at` (migration `20261227192456_work_placement_stopped`).
