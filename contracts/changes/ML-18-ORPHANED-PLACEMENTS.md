# ML-18, sixth part – a running placement never outlives its source's record

Spec: `docs/platform/spec/03-api.md` section 6.1, `docs/platform/spec/13-work-vm.md` section 8.

All changes are additive.

- `POST /v1/device/work-placements/cancel` takes a second body, `{held}`: every placement the source still holds, also none, at most 1,000.
  The answer is `{ended}`: the running placements this list ended.
  The body `{placement_id, reason}` and its answer `{state}` stay as they are.
- A running placement of the caller that two lists in a row do not name, at least 45 seconds apart, ends `cancelled` with the new reason `source_forgot`.
  Its target learns it as every other end: the hint `reconcile`, its desired state without the placement, and the answer `cancelled` to its next report.
- One list without a placement, a source that is offline and a runner that sends no list end nothing.
- The table `hub.work_placement` gains `missing_since` (migration `20261227132217_work_placement_missing`).
- A runner sends the list once a minute, one call per device, only while its connection announced `work.placed`.
  An older hub refuses the new body; the runner logs that and goes on.
- No runner announces `work.placed` yet, so no list is sent and nothing changes for the work VMs of today.
