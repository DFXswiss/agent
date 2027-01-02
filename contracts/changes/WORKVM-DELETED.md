# WORKVM-DELETED – a work VM that did its work is deleted with its disk

Spec: `docs/platform/spec/13-work-vm.md` sections 6.4, 7 and 12.2d, `docs/platform/spec/03-api.md` section 6.1, [ADR-5898](../../docs/platform/adr/5898-a-vm-leaves-nothing-and-a-session-lies-centrally.md) section 2 (step 3), rule E-112 point 2.

No work VM is kept stopped any more, neither on its session's own device nor as a placed one.
This amends [ML-18-STOPPED-PLACEMENTS](ML-18-STOPPED-PLACEMENTS.md), [ML-18-STOPPED-PLACEMENTS-RUNNER](ML-18-STOPPED-PLACEMENTS-RUNNER.md) and [ML-18-KEPT-OVER-RESTART](ML-18-KEPT-OVER-RESTART.md).

## Placed work VMs

- `POST /v1/device/work-placements/cancel` with `action: stop` ends the placement: `{state: cancelled, reason: stopped}`.
  `work_placements` lists it no more, so its target deletes the VM with its disk, and the next command of the session is a new work start.
- `action: resume` starts nothing any more.
  A placement that is still `stopped` from before ends `cancelled` with the reason `keep_expired`; every other one answers as it stands.
- `POST /v1/device/work-placements/report`: `ending`, and `stopped` of an older runner, end a running placement and answer `ended`.
  The target asks with `ending` and the reason `idle` as soon as its VM is stopped by the idle time the hub names; before, it asked only after the keep time.
- A `placed` or `accepted` placement with `kept_until` is a resume that was under way at the change.
  One that is refused, whose target falls silent, or that takes longer than 5 minutes ends `cancelled` with its reason, and is not `stopped` again.
- The job `workplace.kept` ends every placement that is still `stopped`, whatever its `kept_until`, also when its session or task is gone.
- The state `stopped` and the fields `kept_until` and `resumed_at` stay in the contracts for the answers of an older hub and for what was stored before.

## Decisions

- `decisions.idle.workvm_keep_stopped_s` is no decision any more: nothing can set it, and a runner since this change does not read it.
  The hub still sends the constant 86400, because a runner before this change offers no work VM without the leaf.
  The leaf goes once `runner_version.MINIMUM` has passed the raise `PR-5945`.

## Capacity of a heartbeat (additive)

- `work_vms_stopped`: the work VMs of the device that run no more and are not deleted yet, the stopped ones and those whose deletion failed and is repeated.
- `work_vms_stopped_bytes`: the bytes they hold; one whose files cannot be read counts with its whole disk.

Both are 0 in the normal state.
The hub stores them with the capacity and serves them with every device (`GET /v1/platform/fleet`); they decide nothing.

## Alert

`agent-runner-workvm-stopped` (warning, 5 minutes): `work_vms_stopped` above 0.
`GET /v1/platform/alerts` lists it, and the operator's rule reads the runner's metric `agent_runner_workvm_stopped`, which counts the same work VMs.

## Roll-out

The hub first: an older hub refuses a heartbeat that carries the two counters.
An older runner takes the new answers of the hub as ends: as a source it asks for a new work VM, as a target it deletes the disk.
No migration.
