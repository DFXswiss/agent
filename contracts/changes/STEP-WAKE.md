# STEP-WAKE – the end or the loss of a step wakes its task exactly once

[ADR-4685](../../docs/platform/adr/4685-the-end-or-the-loss-of-a-step-wakes-its-task-once.md), without a feature switch.
All changes are additive (ADR-027 section 3).

## Attention
- New reason `wake_undelivered` of the category `blocked` (`contracts/enums/attention.json`): a step the task waited for ended, and the hub could not wake its agent for it.
- New reasons `wake_pending` and `wake_unknown` of the category `blocked`: a step the task waited for ended, and the hub is waking its agent; `wake_unknown` while the agent's device is offline or retired, so whether the agent works is unknown.
  Both have the state word and the situation `paused`, the main session as reference and the end of the step as `since`; neither sends a notification.
- A client that does not know a reason shows the generic text of its category, as for every added reason; the state word and the situation come from the hub.

## Audit
- New actions of the group `session`: `session.wake {step, step_id, cause, attempt, attempts}` and `session.wake_undelivered {step, step_id, reason, attempts}`, both by the hub.

## Device
- The section `pings` of `GET /v1/device/state` now also lists pings of the kinds `operation.finished` and `subagent.finished`, which its schema already allowed, with `level` null.
- The ping of an operation of the session itself has the ID the runner gives its own ping for that end.
- The outbox item `ping.delivered` of these kinds marks the row of the hub delivered when there is one, and is audited without a row as before.
- The outbox item `operation_transition` with `succeeded` or `failed` is accepted for an operation the hub itself ended `expired` with `timeout`, and replaces that state; before, it was refused.
  Not for `mac.request`, and not for an operation a device reported `expired`.
- The ping of a subagent's turn end the hub found itself has an ID the runner does not derive; a current runner keeps one ping for that end and sends `ping.delivered` for both IDs, an older one keeps two pings.
- Before the hub gives up a wake it also reads what every runner reports already: a `session_transition` `working` with the reason `platform_prompt` and the audit `read.session.get_operation` or `read.session.get_subagent_result` of that step.
  After such a turn without that read it lists one more ping of the same end under another ID.
- No runner needs a new version.
