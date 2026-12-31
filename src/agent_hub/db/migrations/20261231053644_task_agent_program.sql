-- 20261231053644_task_agent_program: the agent program a task runs kept in its row, so no read derives it
-- requires: 20261212110500_agent_combinations
-- requires: 20261229073033_combination_chosen_again
--
-- Every task row of the API names the agent program the task runs (contracts/changes/TASK-AGENT-PROGRAM.md): the one
-- of its combination (`hub.task_combination`, ADR-1027), else the first program, which the hub runs a task without a
-- combination with (`agent_hub.scheduler.sessionvms.program_sql` of a session without a combination of its own).
-- KONZEPT E-101 wants what a page shows kept, not derived on asking. `hub.task.agent_program` holds it.
--
-- - A new task gets the first program by the column's default, in the insert of the task itself.
-- - The trigger `task_combination_program` writes the program of a combination into the row of its task: after the
--   insert of the combination, which happens in the transaction that creates the task (`agent_hub.agents.pinning.store`)
--   or when the hub chooses again for a task without one (`agent_hub.sessions.rechoice`), and after an update of its
--   program (the same choice for a task with one; the trigger `task_combination_fixed` refuses every other change).
--   It holds for every writer, also the previous hub code and a restore, and writes nothing where the value is the same.
-- - The hub never deletes a combination; it goes only with its task (`ON DELETE CASCADE`).
-- - No task is created an artificial combination for: a task without one stays without one.
--
-- Backfill. Every existing task, whatever its state, has the first program by the default: the program every task
-- without a combination has run since the first migration. PostgreSQL keeps a constant default of a new column in the
-- catalog, so no row is rewritten for it. The update then writes the program of the tasks whose combination names
-- another one, the only rows it touches. It changes no column a history trigger of `hub.task` watches and none of
-- state, status or urgency, so it keeps no version and marks no count.
--
-- The overwritten value needs no version of its own (rule E-66): it follows from the combination, whose overwritten
-- program `task_combination_history` keeps, and a task without one had the default.
--
-- Additive: the previous hub code starts on this schema, never names the column, and its writes keep it current
-- through the default and the trigger.

ALTER TABLE hub.task ADD COLUMN agent_program text NOT NULL DEFAULT 'claude-code';

CREATE FUNCTION hub.task_combination_program() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  UPDATE hub.task SET agent_program = NEW.agent_program
    WHERE id = NEW.task_id AND agent_program IS DISTINCT FROM NEW.agent_program;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.task_combination_program() FROM PUBLIC;

CREATE TRIGGER task_combination_program AFTER INSERT OR UPDATE OF agent_program ON hub.task_combination
  FOR EACH ROW EXECUTE FUNCTION hub.task_combination_program();

UPDATE hub.task t SET agent_program = c.agent_program FROM hub.task_combination c
  WHERE c.task_id = t.id AND c.agent_program IS DISTINCT FROM t.agent_program;
