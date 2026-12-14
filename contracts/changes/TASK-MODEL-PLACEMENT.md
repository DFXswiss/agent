# TASK-MODEL-PLACEMENT – a chosen model waits for a device that runs it, not for every device of the organization

ADR-641 section 2 as amended on 2026-12-12 (bug fix ordered by the owner): choosing the model of a task
(`POST /v1/tasks` `model_id`, `PUT /v1/tasks/{task}/model`) no longer answers `409 peer_outdated` while an active
device of the organization has not announced the device feature `task.model`.
One outdated device held back the choice
of a model for the whole organization.
Instead the hub places a task whose model is chosen - its new main session, a
follow-up, a resume after a failure, a move off a failed or full device and a child placed on another device than its
parent (only for a parent whose device runs the model) - only on a device that announced `task.model` (`agent_hub.scheduler.load.with_model`).
No vector changes and no device feature
changes; the runner's behaviour is unchanged (its copy of the closed list of session failure reasons gains the new
code, which it never meets: the hub sets it and lists no ended session in a device state).

## Added

- `enums/task-states.json`: the scheduling reason `device_outdated`, category `waiting_for_device` - the task's model
  is chosen and no device of the workgroup announced `task.model`, so none of them runs it (a device a platform
  operator chose for the task is only a preference, KONZEPT E-78 point 6).
  The task starts by itself once such a
  device announces it (its next connection after the update) or once its model is cleared; it names no waiting
  action.
- `common.json#/$defs/task_waiting_reason`: the value `device_outdated`.
- `enums/session-failure-reasons.json` and `common.json#/$defs/session_failure_reason`: `model_outdated` - the hub
  ended a main session that still waited to start (`requested`) on a device without `task.model` when the task's model
  was chosen (`agent_hub.models.choice.replace_outdated`); the task continues by itself in a new session on a device
  that runs the model (a successor with a new session ID, also for a start without a prompt); only when a person
  interrupted the waiting start and no instruction was waiting does it continue with the next prompt (a start a
  person stopped is never ended for the model: it is already `stopping` and ends `stopped`).
  A subagent accepted before the model
  was chosen that still waits to start on such a device is ended with the same reason (`failed` at the hub) and not
  continued; what its parent sees depends on where the child was placed.
  A child on the parent's own device: that
  device stops it at its next reconcile, at the earliest 60 s after the child was created
  (`agent_runner.subagents.controller.FRESH_S`; a start the device already began may run there on the access default
  until then), and the parent reads it `stopped` (from its device's store).
  A child placed on another device (ADR-631
  section 7, with `AGENT_HUB_CAPACITY_MOVE` on): the parent's device holds only its remote record, which takes the
  hub's `failed`, so the parent's waiting `subagent.request` fails with `upstream_error` and a read of the child
  answers `failed` (`agent_runner.subagents.remote`).
  Either way the parent may ask again.
  It is no
  start failure of the device (`agent_hub.scheduler.health` does not count it)
  and no failure the platform answers with an automatic attempt (`agent_hub.sessions.recovery`).
  The guest's contracts
  reference the list, so the guest gets a contract change file (`src/agent_guest/contract_changes/MODEL-OUTDATED.json`);
  the guest never writes the reason.
- `api/objects.json#/$defs/session_row`: the optional boolean `model_outdated` - with `failover_of`, the session named
  there ended `model_outdated`, so this one continues it on a device that runs the model, not after a device failure
  (like `cut` for a move).
  Absent from older hubs; only the value true counts.

## Changed

- `api/task-model-put.request.json` (description): a chosen model is no longer behind the device feature `task.model`
  (`409 peer_outdated` is no longer answered for it); the task's sessions go only to a device that announced it, and a
  main session placed on a device without it whose start the hub has not seen begin (`requested`) is ended `failed`
  with `model_outdated` (the device gets the existing hint `reconcile`) and continued by a successor with a new session
  ID placed for the model - also a start without a prompt (`start: true`) that nobody interrupted.
  The successor's
  first transition `requested` and its audit `session.requested` carry the reason `model_outdated`, not
  `device_failed`; like the successor after a device failure it takes over the prompts the ended start did not
  deliver, and it acts for the author of the first prompt it takes, else for the person the ended start was for
  (`triggered_by`).
  When the ended start itself continued an earlier session (the successor of a session lost with its
  device, `failover_of` set), the successor takes over its `failover_of` and pinned checkpoint: it continues that
  session, is listed in the device state's `failovers` with `from_session` = it, and its `session_row` says
  `model_outdated: false` with that session's `cut`.
  A start the device already began may still run there briefly on the access default until
  the device reconciles; its later reports are refused.

## Unchanged codes, a new use

- `enums/operation-error-codes.json` `model_not_allowed`: a `subagent.request` is also `denied` with it when the task's
  model is chosen and the requesting session's device has not announced `task.model`: a subagent of such a parent is
  refused until the device is updated or the model cleared.
  No child is created - not on the parent's device and not
  on another one -, whatever `AGENT_HUB_CAPACITY_MOVE` says: such a runner predates the remote-child machinery of
  ADR-631 section 7 (its decision parser refuses `child_elsewhere`).
  An existing code, and the answer is
  `{state: "denied", error_code}` alone, so the older runner of that device reads it (its copy of the list refuses a
  code it does not know, its parser a field it does not know).

## Old data

Nothing is stored differently.
A task whose model was chosen before keeps it; its next session is placed by the new
rule.
A session placed on a device before this change keeps its device.
