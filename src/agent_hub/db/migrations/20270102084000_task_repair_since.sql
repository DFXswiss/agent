-- 20270102084000_task_repair_since: since when a task waits for a place to repair an ignored row (ADR-5456, ADR-1191)
-- requires: 20261231121500_task_standstill
-- requires: 20270101060003_task_attention_lock_order
--
-- `hub.task_attention.repair_since`: the beginning of that wait, as the job `tasks.repair_starts` decided it in its
-- last pass; NULL for every other task. The record itself (`reason`, `since`) cannot keep it: a stronger reason, such
-- as the person a task is assigned to, takes its place for a time, and the wait goes on behind it. A refresh of the
-- record reads the column and works nothing out, so its cost does not grow with the assignments of a task.
--
-- `task_attention_repair` holds the waiting tasks alone, for that job: those with a stored beginning, and those whose
-- record says the wait without one. The previous hub code writes such records, before this migration and as long as it
-- runs beside the new one. A refresh keeps their `since` as the beginning, and the first pass of the job stores it, so
-- nothing is filled in here: that would miss every record written later.
--
-- Additive: no row is rewritten, the index reads the table once, one row per task, and the previous hub code names its
-- columns and runs on this schema.
--
-- Both statements lock `task_attention` alone, which 20270101060003_task_attention_lock_order took together with the
-- other tables of this release. The index on `entry_repair` is built outside that transaction
-- (20270102084100_entry_repair_task), so the two tables are never held together.

ALTER TABLE hub.task_attention ADD COLUMN repair_since timestamptz NULL;

CREATE INDEX task_attention_repair ON hub.task_attention (task_id)
  WHERE repair_since IS NOT NULL OR reason = 'repair_place';
