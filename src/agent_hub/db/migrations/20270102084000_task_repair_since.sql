-- 20270102084000_task_repair_since: since when a task waits for a place to repair an ignored row (ADR-5456, ADR-1191)
-- requires: 20261231121500_task_standstill
-- requires: 20270101060005_task_attention_lock_order
--
-- `hub.task_attention.repair_since`: the beginning of that wait, as the job `tasks.repair_starts` decided it in its
-- last pass; NULL for every other task. The record itself (`reason`, `since`) cannot keep it: a stronger reason, such
-- as the person a task is assigned to, takes its place for a time, and the wait goes on behind it. A refresh of the
-- record reads the column and works nothing out, so its cost does not grow with the assignments of a task.
--
-- `task_attention_repair` holds the waiting tasks alone, for that job. The column is new and NULL in every row, so the
-- index is empty when it is built.
--
-- Additive: no row is rewritten, and the previous hub code names its columns and runs on this schema. A wait that code
-- wrote into the record is taken over by the first pass.
--
-- Both statements lock `task_attention` alone, which 20270101060005_task_attention_lock_order took together with the
-- other tables of this release. The index on `entry_repair` is built outside that transaction
-- (20270102084100_entry_repair_task), so the two tables are never held together.

ALTER TABLE hub.task_attention ADD COLUMN repair_since timestamptz NULL;

CREATE INDEX task_attention_repair ON hub.task_attention (task_id) WHERE repair_since IS NOT NULL;
