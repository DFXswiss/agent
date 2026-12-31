# STEP-WAKE – the end or the loss of a step wakes its task exactly once

[ADR-4685](../../docs/platform/adr/4685-the-end-or-the-loss-of-a-step-wakes-its-task-once.md), without a feature switch.
All changes are additive (ADR-027 section 3).

## Attention
- New reason `wake_undelivered` of the category `blocked` (`contracts/enums/attention.json`): a step the task waited for ended, and the hub could not wake its agent for it.
- A client that does not know the reason shows the generic text of its category, as for every added reason.

## Audit
- New actions of the group `session`: `session.wake {step, step_id, cause, attempt, attempts}` and `session.wake_undelivered {step, step_id, reason, attempts}`, both by the hub.

## Device
- The section `pings` of `GET /v1/device/state` now also lists pings of the kinds `operation.finished` and `subagent.finished`, which its schema already allowed, with `level` null.
- The ping of an operation of the session itself has the ID the runner gives its own ping for that end.
- The outbox item `ping.delivered` of these kinds marks the row of the hub delivered when there is one, and is audited without a row as before.
- No runner needs a new version.
