-- 20261212110636_subagent_model: the model of a person's subagents and the model a child session took from it (ADR-1032)
--
-- `hub.user_settings.subagent_model_id` is a plaintext preference like `model_id` (02-data-model.md section 2.1): the
-- model of the child sessions of `subagent.request` of the person's tasks that name no model themselves. NULL: like
-- the main agent, the value of everybody who never set it. Written with `PUT /v1/me/settings` (`subagent_model_id`,
-- optional: without it the stored value stays) and stored centrally (KONZEPT E-50).
--
-- `hub.session.subagent_setting_model` is the model the hub took from that setting when it created a child session
-- (`agent_hub.operations.children.create_child`): the hub decides the access of the child for it as a required model,
-- before the task's model (`agent_hub.models.access.DECIDED_MODEL`). NULL for every main session, for a child whose
-- request named a model (`requested_model`) and for a child created while the setting was null.
--
-- Both changes are additive: the previous hub code inserts and updates both tables without naming the columns, so a
-- new row takes NULL and an updated row keeps its value. An overwritten setting stays in `hub.row_history` through
-- the table's existing trigger (rule E-66).

ALTER TABLE hub.user_settings ADD COLUMN subagent_model_id text NULL
  CONSTRAINT user_settings_subagent_model_id_check CHECK (char_length(subagent_model_id) BETWEEN 1 AND 128);

ALTER TABLE hub.session ADD COLUMN subagent_setting_model text NULL
  CONSTRAINT session_subagent_setting_model_check CHECK (char_length(subagent_setting_model) BETWEEN 1 AND 128);
