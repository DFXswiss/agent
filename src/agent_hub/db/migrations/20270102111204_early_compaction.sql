-- 20270102111204_early_compaction: the choice of earlier context compaction of a task, what applies to it, and the own order of a subagent
-- requires: 20261231053644_task_agent_program
-- requires: 20261212092241_task_handling
--
-- A session compacts its conversation earlier than its model's window by default (ADR-5798). Whoever opens a task may
-- switch that off, and the order of a subagent may name its own choice.
--
-- - `hub.task.early_compaction`: the choice made when the task was opened. Every existing task gets the default, true.
--   PostgreSQL keeps a constant default of a new column in the catalog, so no row is rewritten. A task whose main
--   session is an orchestrator holds the choice as well: it counts for its subagents.
-- - `hub.task.compaction`: what the task row of the API shows, `{chosen, early, tokens, reason}`, kept and not derived
--   on asking (KONZEPT E-101). The hub writes it by its one rule (`agent_hub.sessions.compaction.decide`) in the
--   transaction that changes an input of it (`agent_hub.sessions.compaction_kept`). The default is the answer for an
--   ordinary task of a model with a larger window; the previous hub code writes it for its new tasks.
-- - `hub.task.compaction_decided`: whether the hub's rule has decided that value. False, the default, marks a row that
--   holds the default of its column: every task of before this migration, and every new one of the previous hub code.
--   The value of a closed task is frozen once it is decided, so the job writes a closed task only while this is false.
-- - `hub.session.early_compaction`: what the `subagent.request` of a child named; NULL, the default, follows the task.
--
-- Backfill. The default holds for every existing task but those the rule keeps off. The update writes the reason of the
-- open ones among them: the hosted orchestrator, the handling `orchestrator`, the working mode `coordinator` and the
-- agent program without a setting, in the order of the rule. It touches no other row, so the lock of this migration is
-- held for the open orchestrators alone. The closed ones, and the tasks whose model has a window not larger than the
-- threshold, which only the hub's model catalog knows, are written by the first pass of the job `tasks.compaction`
-- right after the start of the hub, each in a transaction of its own. That pass also marks every row as decided, also
-- the ones this update writes: until then the previous hub code may still change their inputs.
--
-- The overwritten value needs no version of its own (rule E-66): it follows from the task, its mode, its combination and
-- its sessions, which keep theirs. No history trigger of `hub.task` watches the columns.
--
-- Additive: the previous hub code starts on this schema, never names the columns, and its writes get the defaults; the
-- job corrects what it changed meanwhile.

ALTER TABLE hub.task ADD COLUMN early_compaction boolean NOT NULL DEFAULT true;
ALTER TABLE hub.task ADD COLUMN compaction jsonb NOT NULL
  DEFAULT '{"chosen": true, "early": true, "tokens": 217000, "reason": null}';
ALTER TABLE hub.task ADD COLUMN compaction_decided boolean NOT NULL DEFAULT false;
ALTER TABLE hub.session ADD COLUMN early_compaction boolean;

UPDATE hub.task t
  SET compaction = jsonb_build_object('chosen', true, 'early', false, 'tokens', NULL, 'reason', k.reason)
  FROM (
    SELECT o.id, CASE
      WHEN o.agent_profile->>'name' = 'orchestrator' THEN 'hosted'
      WHEN o.handling = 'orchestrator' THEN 'handling'
      WHEN EXISTS (SELECT 1 FROM hub.task_mode m WHERE m.task_id = o.id AND m.mode = 'coordinator' AND m.state = 'on')
        THEN 'mode'
      WHEN o.agent_program = 'antigravity-cli' THEN 'program'
    END AS reason
    FROM hub.task o WHERE o.state <> 'closed'
  ) k
  WHERE k.id = t.id AND k.reason IS NOT NULL;
