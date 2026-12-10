-- 0104_child_prompts: instructions and running jobs of children on another device than their parent
-- Instructions of a child that runs on another device than its parent (ADR-631 section 7, implementation step 4;
-- `agent_hub.operations.remote`): one row per `subagent.request` (written with the child), `subagent.instruct` or
-- `subagent.stop` the parent's device routed through the hub (outbox item `child_prompt`, step `routed`), with the time
-- the child's device accepted it (step `accepted`; a stop is accepted by the hub when it stops the child) or the code
-- with which it refused it for good (step `refused`). The hub deletes no row (E-66): the first answer is kept, and the
-- rows go only by the cascade of their operation or session.
--
-- Additive: the previous hub code starts on this schema and never reads the tables (the item kind's receipts come
-- with `0086_child_prompt_item`).
CREATE TABLE hub.child_prompt (
  operation_id uuid PRIMARY KEY REFERENCES hub.operation (id) ON DELETE CASCADE,
  session_id uuid NOT NULL REFERENCES hub.session (id) ON DELETE CASCADE,
  routed_at timestamptz NOT NULL,
  accepted_at timestamptz NULL,
  refusal text NULL CHECK (refusal ~ '^[a-z][a-z0-9_]*$' AND length(refusal) <= 64),
  CHECK (accepted_at IS NULL OR refusal IS NULL)
);
CREATE INDEX child_prompt_session ON hub.child_prompt (session_id, routed_at);
GRANT SELECT, INSERT, UPDATE ON hub.child_prompt TO {writer};

-- The jobs of a child on another device whose device reports a job running in one of its work VMs (`jobs` of its
-- `session_transition`, ADR-631 section 5): one row per run, from the first report that a job runs (`reported_at`,
-- kept) to the report that none runs any more (`ended_at`). The hub deletes no row (E-66): an ended run stays stored,
-- and a new running report after an end opens a new row. A child that has not ended with an open row (`ended_at IS
-- NULL`, at most one) keeps its task on its device even while it is idle (`agent_hub.operations.remote.busy`).
CREATE TABLE hub.child_jobs (
  id uuid PRIMARY KEY,
  session_id uuid NOT NULL REFERENCES hub.session (id) ON DELETE CASCADE,
  reported_at timestamptz NOT NULL,
  ended_at timestamptz NULL
);
CREATE UNIQUE INDEX child_jobs_running ON hub.child_jobs (session_id) WHERE ended_at IS NULL;
CREATE INDEX child_jobs_session ON hub.child_jobs (session_id, reported_at);
GRANT SELECT, INSERT, UPDATE ON hub.child_jobs TO {writer};
