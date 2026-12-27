# ML-18, seventh part – a stopped placed work VM keeps its disk

Spec: `docs/platform/spec/03-api.md` section 6.1, `docs/platform/spec/13-work-vm.md` section 12.2d.

All changes are additive; this part is the hub's, and no runner sends or receives any of it yet.

- `POST /v1/device/work-placements/cancel` takes a third body, `{placement_id, action}` with `stop` or `resume`, from the placement's source.
  The answer is `{state, kept_until, reason}`.
  The two other bodies and their answers stay as they are.
- The new state `stopped` of a placement: its VM is stopped and its target keeps the disk until `kept_until`.
  It appears in the answers of the report, of the stop and the resume, in `placement_state` of the work start's answer and in `work_placements` of the desired state.
- `kept_until` is the stop plus the target's `decisions.idle.workvm_keep_stopped_s`, 24 hours by default.
- `work_placements` lists a stopped placement with `kept_until`: the target ends the VM and keeps the disk.
  A `placed` or `accepted` placement with `kept_until` is a resume: the target starts the kept disk and never makes a new one.
- A resume that is refused, or whose target falls silent before the VM runs, is `stopped` again with the reason and the first `kept_until`.
  A target that is not online is answered at once with `stopped` and the reason `device_offline`.
- The reason `keep_expired` of a placement `cancelled` because its time ran out.
- The source names a stopped placement in its list `{held}` like a running one.
- The table `hub.work_placement` gains `kept_until` and `resumed_at` (migration `20261227192456_work_placement_stopped`).
