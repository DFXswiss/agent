-- 20261223105019_review2_fallback: The tasks whose Review 2 fell back to the base model, with the reason (ADR-1882 amendment of 2026-12-23)
-- requires: 20261221084416_session_combination
--
-- The owner's decision of 2026-12-23 (ADR-1882, amendment of 2026-12-23): whenever the preferred Review 2 model of a
-- base cannot be used for a task, for whatever reason, Review 2 runs with the base's `review2_model`, and that Review 2
-- counts. `agent_hub.agents.review2_fallback` decides it at a reviewer request (`agent_hub.operations.register`, check
-- H4b and the child's placement) and keeps each decision here: the task, the program and the preferred model that could
-- not be used, the model the reviewer ran on instead, the reason (`REASONS`) and the `subagent.request` it was decided
-- for. The gates read whether a task has one (`for_pulls`), the device state names the newest of each of its tasks
-- (`of_tasks`).
--
-- A row is written once and never changed or removed (KONZEPT E-66): the writer may only read and insert.
-- `review2_fallback_task` serves both reads by task, newest first (ADR-1191).

CREATE TABLE hub.review2_fallback (
  id           uuid        PRIMARY KEY,
  task_id      uuid        NOT NULL,
  program      text        NOT NULL CHECK (program ~ '^[a-z0-9][a-z0-9-]{{0,63}}$'),
  preferred    text        NOT NULL CHECK (preferred ~ '^[a-z0-9][a-z0-9.-]{{0,63}}$'),
  model        text        NOT NULL CHECK (model ~ '^[a-z0-9][a-z0-9.-]{{0,63}}$'),
  reason       text        NOT NULL CHECK (reason IN ('logs_read', 'credential', 'quota', 'start_failed', 'no_device')),
  operation_id uuid,
  created_at   timestamptz NOT NULL,
  CHECK (model <> preferred)
);

CREATE INDEX review2_fallback_task ON hub.review2_fallback (task_id, created_at DESC, id DESC);

REVOKE ALL ON hub.review2_fallback FROM PUBLIC;
GRANT SELECT, INSERT ON hub.review2_fallback TO {writer};
