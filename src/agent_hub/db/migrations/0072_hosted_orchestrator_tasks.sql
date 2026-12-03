-- 0072_hosted_orchestrator_tasks: any number of hosted orchestrators per user (ADR-432 section 7; 11-agent-access.md
-- section 11a).
--
-- One row per hosted orchestrator, keyed by its task, with the `number` that tells the user's open ones apart
-- ("Orchestrator", "Orchestrator 2", ...): the hub gives a new one the smallest number that no open one of the user
-- holds, so a closed one's number is free again. `user_id` has an index for the list of the user's hosted
-- orchestrators, newest first.
--
-- Every change is additive: the table of 0053 (`hub.hosted_orchestrator`, one row per user) stays as it is, and the hub
-- keeps it naming the user's newest hosted orchestrator, so the previous hub code starts on this schema and works as
-- before (it never reads the new table). The hub reads both tables; a row of the old table that is missing here (written
-- by the previous hub code during the rollout) is taken over with a number at the user's next creation. Existing rows
-- (one per user) are copied with the number 1.

CREATE TABLE hub.hosted_orchestrator_task (
  task_id uuid PRIMARY KEY REFERENCES hub.task (id) ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
  user_id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  number integer NOT NULL CHECK (number >= 1)
);
CREATE INDEX hosted_orchestrator_task_user ON hub.hosted_orchestrator_task (user_id, created_at DESC);
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.hosted_orchestrator_task TO {writer};

INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number)
  SELECT task_id, user_id, created_at, 1 FROM hub.hosted_orchestrator;
