-- 0053_hosted_orchestrator: the user's hosted orchestrator (ADR-320; 11-agent-access.md section 11a).
--
-- One row per user names the task in the user's private organization whose main session is the user's hosted
-- orchestrator: exactly one per user (primary key), one user per task (unique). The row is written in the transaction
-- of `POST /v1/tasks` with `orchestrator: true`, before the task row (the reference is checked at the commit); a new
-- one replaces the row only once the old task is closed.
--
-- Every change is additive: the previous hub code starts on this schema and never reads the new table.

CREATE TABLE hub.hosted_orchestrator (
  user_id uuid PRIMARY KEY,
  task_id uuid NOT NULL UNIQUE REFERENCES hub.task (id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  created_at timestamptz NOT NULL
);
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.hosted_orchestrator TO {writer};
