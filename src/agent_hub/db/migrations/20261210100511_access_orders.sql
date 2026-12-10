-- 20261210100511_access_orders: what the protocol of the access order needs (KONZEPT E-73, ADR-818 sections 5 and 6, step 3 of
-- section 14; 02-data-model.md section 2.4, contracts/changes/ADR-818.md).
-- requires: 20261210100510_access_limits
--
-- `hub.session.requested_model` is the model a subagent asked for (`child_model` of the registration of its
-- `subagent.request`): the hub decides the access of the child for that model, as a required model. NULL for every
-- main session and for a child whose request named none.
--
-- `hub.access_limit.reason` is the reason a runner gave when its own check refused an access order (the outbox item
-- `access_refused`, kind `runner_refused`); NULL for every other kind of limit.
--
-- The outbox receipts accept the item kind `access_refused`. Every change is additive: the previous hub code starts
-- on this schema and never reads the new columns.

ALTER TABLE hub.session ADD COLUMN requested_model text NULL
  CHECK (char_length(requested_model) BETWEEN 1 AND 128);

ALTER TABLE hub.access_limit ADD COLUMN reason text NULL CHECK (reason ~ '^[a-z][a-z_]{{0,31}}$');
ALTER TABLE hub.access_limit ADD CONSTRAINT access_limit_reason_kind_check
  CHECK (reason IS NULL OR kind = 'runner_refused');

ALTER TABLE hub.outbox_receipt DROP CONSTRAINT outbox_receipt_item_kind_check;
ALTER TABLE hub.outbox_receipt ADD CONSTRAINT outbox_receipt_item_kind_check CHECK (item_kind IN (
  'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics', 'audit', 'wrap',
  'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage', 'session_wait',
  'session_release', 'child_prompt', 'job_memory', 'access_observation', 'access_refused'));
