# TASK-MODEL-PLACEMENT – a chosen model waits for a device that runs it, not for every device of the organization

ADR-641 section 2 as amended on 2026-12-12 (bug fix ordered by the owner): choosing the model of a task
(`POST /v1/tasks` `model_id`, `PUT /v1/tasks/{task}/model`) no longer answers `409 peer_outdated` while an active
device of the organization has not announced the device feature `task.model`. One outdated device held back the choice
of a model for the whole organization. Instead the hub places a task whose model is chosen - its new main session, a
follow-up, a resume after a failure, a move off a failed or full device and a child placed elsewhere - only on a
device that announced `task.model` (`agent_hub.scheduler.load.with_model`). No vector changes and no device feature
changes; the runner is unchanged.

## Added

- `enums/task-states.json`: the scheduling reason `device_outdated`, category `waiting_for_device` - the task's model
  is chosen and no device of the workgroup announced `task.model`, so none runs it. The task starts by itself once a
  device announces it (its next connection after the update), or once its model is cleared.
- `common.json#/$defs/task_waiting_reason`: the value `device_outdated`.

## Changed

- `api/task-model-put.request.json` (description): a chosen model is no longer behind the device feature `task.model`
  (`409 peer_outdated` is no longer answered for it); the task's sessions go only to a device that announced it, and a
  main session placed on a device without it whose start the hub has not seen begin (`requested`) is ended `failed`
  with the existing hub reason `stalled` (the device gets the existing hint `reconcile`) and continued by a successor
  with a new session ID placed for the model. A start the device already began may still run there briefly on the
  access default until the device reconciles; its later reports are refused. No message and no closed code changes.

## Old data

Nothing is stored differently. A task whose model was chosen before keeps it; its next session is placed by the new
rule. A session placed on a device before this change keeps its device.
