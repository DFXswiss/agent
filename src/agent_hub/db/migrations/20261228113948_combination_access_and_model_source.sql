-- 20261228113948_combination_access_and_model_source: the access a task's agent program was chosen for, and whether the task's model came from its workgroup's default
-- requires: 20261227164828_combination_chosen_by_hub
--
-- ADR-1027 section 5. `access_key` is the key of the subscription or API key that won the choice of the program
-- (`agent_hub.agents.choice`; the keys of `hub.access_limit`): until the task's first session is placed the next choices
-- count the task on that access, so tasks created one after another share equal subscriptions. NULL when the hub
-- compared nothing. `model_by_default` says that the task's model came from the workgroup's admin-set default and not
-- from the request: a repeated `POST /v1/tasks` that names no model is then the same request, whatever the default says
-- by now. NULL for the rows there are: nobody can say it of them, and they are compared with the default as before.
--
-- Both are facts of the creation, so the trigger `task_combination_fixed` refuses a change of them like one of the
-- program. Only additive for the previous hub code: it writes the table without the new columns and reads neither.

ALTER TABLE hub.task_combination ADD COLUMN access_key text, ADD COLUMN model_by_default boolean;

CREATE OR REPLACE FUNCTION hub.task_combination_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.agent_program IS DISTINCT FROM OLD.agent_program
     OR NEW.provider_family IS DISTINCT FROM OLD.provider_family
     OR NEW.access_kind IS DISTINCT FROM OLD.access_kind
     OR NEW.by_hub IS DISTINCT FROM OLD.by_hub
     OR NEW.access_key IS DISTINCT FROM OLD.access_key
     OR NEW.model_by_default IS DISTINCT FROM OLD.model_by_default
     OR NEW.task_id IS DISTINCT FROM OLD.task_id THEN
    RAISE EXCEPTION 'the combination of task % never changes', OLD.task_id;
  END IF;
  RETURN NEW;
END
$$;
