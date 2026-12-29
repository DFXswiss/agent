-- 20261229073033_combination_chosen_again: the hub chooses the agent program of a task again that found no model access and never worked
-- requires: 20261228113948_combination_access_and_model_source
--
-- ADR-1027 section 5, amendment of 2026-12-29. A task created while nobody had an access got the first program, and
-- only a login of that program continued it. The hub's next attempt now chooses again among the accesses of both
-- programs (`agent_hub.sessions.rechoice`), so the trigger `task_combination_fixed` lets the program, the family, the
-- access kind and the access key of a row change while all of this holds: the hub chose the program (`by_hub`), a main
-- session of the task failed for want of a model access, and no session of the task ever worked. Everything else stays
-- refused as before: the combination a person, an admin or a named model decided, the one of a task that worked, and
-- `by_hub`, `model_by_default` and `task_id` of every row. The trigger `task_combination_history` keeps the old values.
--
-- No table, column or row changes. The previous hub code runs on this schema: it never updates these columns.

CREATE OR REPLACE FUNCTION hub.task_combination_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.by_hub IS DISTINCT FROM OLD.by_hub
     OR NEW.model_by_default IS DISTINCT FROM OLD.model_by_default
     OR NEW.task_id IS DISTINCT FROM OLD.task_id THEN
    RAISE EXCEPTION 'the combination of task % never changes', OLD.task_id;
  END IF;
  IF (NEW.agent_program IS DISTINCT FROM OLD.agent_program
      OR NEW.provider_family IS DISTINCT FROM OLD.provider_family
      OR NEW.access_kind IS DISTINCT FROM OLD.access_kind
      OR NEW.access_key IS DISTINCT FROM OLD.access_key)
     AND NOT (OLD.by_hub
       AND EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = OLD.task_id AND s.depth = 0 AND s.state = 'failed'
         AND s.state_reason IN ('model_access_unavailable', 'combination_unavailable'))
       AND NOT EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = OLD.task_id AND s.first_working_at IS NOT NULL)) THEN
    RAISE EXCEPTION 'the combination of task % never changes', OLD.task_id;
  END IF;
  RETURN NEW;
END
$$;
