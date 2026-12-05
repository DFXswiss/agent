-- Instructions of a child that runs on another device than its parent (ADR-631 section 7, implementation step 4;
-- `agent_hub.operations.remote`): one row per `subagent.request` (written with the child), `subagent.instruct` or
-- `subagent.stop` the parent's device routed through the hub (outbox item `child_prompt`, step `routed`), with the time
-- the child's device accepted it (step `accepted`; a stop is accepted by the hub when it stops the child) or the code
-- with which it refused it for good (step `refused`). The rows go with their operation or session.
--
-- Additive: the previous hub code starts on this schema and never reads the tables; it refuses the item kind.
CREATE TABLE hub.child_prompt (
  operation_id uuid PRIMARY KEY REFERENCES hub.operation (id) ON DELETE CASCADE,
  session_id uuid NOT NULL REFERENCES hub.session (id) ON DELETE CASCADE,
  routed_at timestamptz NOT NULL,
  accepted_at timestamptz NULL,
  refusal text NULL CHECK (refusal ~ '^[a-z][a-z0-9_]*$' AND length(refusal) <= 64),
  CHECK (accepted_at IS NULL OR refusal IS NULL)
);
CREATE INDEX child_prompt_session ON hub.child_prompt (session_id, routed_at);
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.child_prompt TO {writer};

-- A child on another device whose device reports a job running in one of its work VMs (`jobs` of its
-- `session_transition`, ADR-631 section 5): one row while it runs. Such a child keeps its task on its device even
-- while it is idle (`agent_hub.operations.remote.busy`).
CREATE TABLE hub.child_jobs (
  session_id uuid PRIMARY KEY REFERENCES hub.session (id) ON DELETE CASCADE,
  reported_at timestamptz NOT NULL
);
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.child_jobs TO {writer};

ALTER TABLE hub.outbox_receipt DROP CONSTRAINT outbox_receipt_item_kind_check;
ALTER TABLE hub.outbox_receipt ADD CONSTRAINT outbox_receipt_item_kind_check CHECK (item_kind IN (
  'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics', 'audit', 'wrap',
  'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage', 'session_wait',
  'session_release', 'child_prompt'));
