-- 0078_task_model: the model chosen for a task (KONZEPT E-57, ADR-641 section 1; 02-data-model.md section 2.4).
--
-- `task.model_id` is the model a person chose for the task when creating it (`model_id` of `POST /v1/tasks`) or later
-- (`PUT /v1/tasks/<task>/model`); its main session and every subagent that names no model of its own run on it as a
-- required model (`model_id_pref` with `model_required` of `GET /v1/device/state`). NULL: the owner's default
-- (`user_settings.model_id`), as for every task before. The form is that of a model ID (`contracts/common.json`
-- `model_id`); whether the catalog allows it is checked by the hub when it is written.
--
-- Additive: the previous hub code starts on this schema and ignores the new column (a nullable column without a
-- default rewrites nothing).

ALTER TABLE hub.task
  ADD COLUMN model_id text NULL CHECK (model_id ~ '^[A-Za-z0-9][A-Za-z0-9._:/@+-]{{0,127}}$');
