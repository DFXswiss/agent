-- 20270102111204_early_compaction: the choice of earlier context compaction of a task and the own order of a subagent
-- requires: 20261231053644_task_agent_program
--
-- A session compacts its conversation earlier than its model's window by default (ADR-5798). Whoever opens a task may
-- switch that off, and the order of a subagent may name its own choice.
--
-- - `hub.task.early_compaction`: the choice made when the task was opened. Every existing task gets the default, true.
--   PostgreSQL keeps a constant default of a new column in the catalog, so no row is rewritten. A task whose main
--   session is an orchestrator holds the choice as well: it counts for its subagents, and the hub's one rule
--   (`agent_hub.sessions.compaction.decide`) keeps the main session off, so no row is changed for it.
-- - `hub.session.early_compaction`: what the `subagent.request` of a child named; NULL, the default, follows the task.
--
-- Additive: the previous hub code starts on this schema, never names the columns, and its writes get the defaults.

ALTER TABLE hub.task ADD COLUMN early_compaction boolean NOT NULL DEFAULT true;
ALTER TABLE hub.session ADD COLUMN early_compaction boolean;
