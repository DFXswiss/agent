-- 20261231121500_task_standstill: What the hub does next with a task, and since when it stands still (ADR-4783)
-- requires: 0021_task_attention
--
-- `hub.task_attention`:
-- - `hub_next`: one word for what the hub does next with the task (`agent_hub.attention.derive.HUB_NEXT`), derived with
--   the record and stored with it. NULL for a closed task and for a record not derived since this migration; the job
--   `attention.standstill` derives the open ones of those once;
-- - `stands_since`: since when nothing of the task has worked, the beginning of the whole standstill. NULL while
--   something works, for a closed task and for a record not derived since this migration;
-- - `cause_since`: since when, within that standstill, the reason has said why the task stands, or has not; the job
--   counts by it. NULL exactly where `stands_since` is;
-- - `standstill_since`: the `cause_since` the job `attention.standstill` counted last (the audit row
--   `task.standstill`), so each is counted once. NULL while none was.
--
-- `task_attention_standing` holds the standing records alone, for the search of that job. The column is new and NULL in
-- every row, so the index is empty when it is built.
--
-- Additive: no row is rewritten, and the previous hub code names its columns and runs on this schema.

ALTER TABLE hub.task_attention
  ADD COLUMN hub_next text NULL,
  ADD COLUMN stands_since timestamptz NULL,
  ADD COLUMN cause_since timestamptz NULL,
  ADD COLUMN standstill_since timestamptz NULL;

CREATE INDEX task_attention_standing ON hub.task_attention (cause_since, task_id) WHERE cause_since IS NOT NULL;
