-- 20261231131318_task_waits: the waits of a task and the states and categories of a wait (ADR-4759)
--
-- `hub.task.waits` lists the parts of the task that wait or are unknown, derived and stored with its state
-- (`agent_hub.sessions.taskstate`). The constant default writes no row. The states `pending` and `unknown` and the
-- attention categories of the same names say that nothing of the task works although it goes on by itself.
--
-- The checks are replaced NOT VALID: every existing row has a state and a category of the old lists, and the replacement
-- reads no table. A hub of the version before writes no waits (the default stays) and only the old states, so it runs on
-- this schema.

ALTER TABLE hub.task ADD COLUMN waits jsonb NOT NULL DEFAULT '[]';
ALTER TABLE hub.task DROP CONSTRAINT task_state_check;
ALTER TABLE hub.task ADD CONSTRAINT task_state_check CHECK (state IN (
  'scheduling', 'starting', 'working', 'pending', 'unknown', 'idle', 'failed', 'closed'))
  NOT VALID;
ALTER TABLE hub.task_transition DROP CONSTRAINT task_transition_state_check;
ALTER TABLE hub.task_transition ADD CONSTRAINT task_transition_state_check CHECK (state IN (
  'scheduling', 'starting', 'working', 'pending', 'unknown', 'idle', 'failed', 'closed'))
  NOT VALID;
ALTER TABLE hub.task_attention DROP CONSTRAINT task_attention_category_check;
ALTER TABLE hub.task_attention ADD CONSTRAINT task_attention_category_check CHECK (category IN (
  'needs_decision', 'blocked', 'working', 'pending', 'unknown', 'done'))
  NOT VALID;
