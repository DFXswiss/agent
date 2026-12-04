-- 0079_task_cost_warning: a warning to the task owner when a task gets expensive (03-api.md section 4.11b,
-- 02-data-model.md sections 2.6 and 2.8).
--
-- Additive: a new table, a new notification kind and an index; an older hub ignores them.
--
-- - `org_cost_warning`: the thresholds of one organization, set by an admin (`PUT /v1/orgs/<org>/cost-warning`). NULL
--   is the platform's default (150 USD of equivalent, 2,000 model requests, `agent_hub.consumption.warning`); an
--   organization without a row has both defaults.
-- - The notification kind `task.cost`: to the task owner when the task's USD equivalent or its model requests reach a
--   threshold, once per task, measure and threshold (`ref` = `usd:<micro-USD>` or `requests:<count>`).
-- - `usage_counter_updated`: the job reads the tasks whose counters changed lately.

CREATE TABLE hub.org_cost_warning (
  org_id     uuid        PRIMARY KEY REFERENCES hub.org (id) ON DELETE CASCADE,
  usd_micro  bigint      NULL CHECK (usd_micro > 0 AND usd_micro <= 1000000000000),
  requests   bigint      NULL CHECK (requests > 0 AND requests <= 1000000000),
  updated_at timestamptz NOT NULL,
  updated_by uuid        NOT NULL
);

ALTER TABLE hub.notification DROP CONSTRAINT notification_kind_check;
ALTER TABLE hub.notification ADD CONSTRAINT notification_kind_check CHECK (kind IN (
  'whiteboard.entry', 'task.idle', 'task.failed', 'task.attention', 'invite.accepted', 'rotation.required',
  'agent.account_change', 'org.admitted', 'operator.request', 'device.needed', 'model.switched',
  'prompt.waiting_for_device', 'support.release', 'support.access', 'support.people', 'subscription.attention',
  'task.reply', 'task.cost'))
  NOT VALID;

CREATE INDEX usage_counter_updated ON hub.usage_counter (updated_at);

REVOKE ALL ON hub.org_cost_warning FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.org_cost_warning TO {writer};
