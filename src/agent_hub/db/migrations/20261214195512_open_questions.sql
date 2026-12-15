-- 20261214195512_open_questions: a bounded read and a cut-off for the open question of a task (ADR-076)
--
-- ADR-076 addendum of 2026-12-14 (`agent_hub.attention.store`, rule 3a): every refresh of a task's attention record
-- reads the newest `human.question` / `human.approval` of the task that succeeded, and the newest turn a person typed
-- into the pane of one of its main sessions (`typed_prompt`). Both reads run under the global audit lock; without these
-- partial indexes a task without an open question walked every operation of the task and every transition of its main
-- sessions. The two indexes hold only those rows, a few per task.
--
-- `hub.task_attention.asked_since`: the time this migration ran, for every task that had a record then. Rule 3a takes
-- no question asked before it except the one the record still shows, so the deploy re-opens no question the earlier
-- rule had already closed: no new `task.attention`, no failed task turned from `blocked` to a question. A record created
-- later has none, and every question of its task counts. The previous hub code inserts and updates records without
-- the column, so it runs on this schema unchanged; nothing is deleted (KONZEPT E-66).

CREATE INDEX operation_task_asked ON hub.operation (task_id, created_at DESC, id DESC)
  WHERE state = 'succeeded' AND type IN ('human.approval', 'human.question');

CREATE INDEX session_transition_typed ON hub.session_transition (session_id, received_at)
  WHERE state = 'working' AND reason = 'typed_prompt';

ALTER TABLE hub.task_attention ADD COLUMN asked_since timestamptz NULL DEFAULT now();
ALTER TABLE hub.task_attention ALTER COLUMN asked_since DROP DEFAULT;
