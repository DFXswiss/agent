-- 20261231121500_task_standstill: What the hub does next with a task, and which standstills were counted (ADR-4783)
-- requires: 0021_task_attention
--
-- `hub.task_attention`:
-- - `hub_next`: one word for what the hub does next with the task (`agent_hub.attention.derive.HUB_NEXT`), derived with
--   the record and stored with it. NULL for a closed task and for a record not derived since this migration; the job
--   `attention.standstill` derives the open ones of those once;
-- - `standstill_since`: the `since` of the standstill the job `attention.standstill` counted last (the audit row
--   `task.standstill`), so each is counted once. NULL while none was.
--
-- Additive: no row is rewritten, and the previous hub code names its columns and runs on this schema.

ALTER TABLE hub.task_attention
  ADD COLUMN hub_next text NULL,
  ADD COLUMN standstill_since timestamptz NULL;
