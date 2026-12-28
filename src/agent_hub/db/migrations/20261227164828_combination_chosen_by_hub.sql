-- 20261227164828_combination_chosen_by_hub: whether the hub chose a task's agent program, and the own combination of a subagent the hub chose it for
-- requires: 20261212110500_agent_combinations
-- requires: 20261221084416_session_combination
--
-- ADR-1027 section 5: a task that names no combination in a workgroup without an admin's default gets its agent program
-- from the hub, which chooses among the subscriptions of both programs (`agent_hub.agents.choice`). `by_hub` keeps that
-- with the task's pin: the subagents of such a task that name no model take part in the same choice, while the
-- subagents of a task whose program a person or an admin named keep it. Every row there is gets `false`, so no task that
-- exists changes. The trigger `task_combination_fixed` refuses a change of it like one of the program.
--
-- A subagent the hub chooses the other program for has its own combination (`hub.session_combination`), also one of the
-- first program, and names no model: `model_id` may be null, and the check admits the first program's subscription and
-- API key. Only additive for the previous hub code: it writes both tables without the new column and reads no null.

ALTER TABLE hub.task_combination ADD COLUMN by_hub boolean NOT NULL DEFAULT false;

CREATE OR REPLACE FUNCTION hub.task_combination_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.agent_program IS DISTINCT FROM OLD.agent_program
     OR NEW.provider_family IS DISTINCT FROM OLD.provider_family
     OR NEW.access_kind IS DISTINCT FROM OLD.access_kind
     OR NEW.by_hub IS DISTINCT FROM OLD.by_hub
     OR NEW.task_id IS DISTINCT FROM OLD.task_id THEN
    RAISE EXCEPTION 'the combination of task % never changes', OLD.task_id;
  END IF;
  RETURN NEW;
END
$$;

ALTER TABLE hub.session_combination ALTER COLUMN model_id DROP NOT NULL;
ALTER TABLE hub.session_combination DROP CONSTRAINT session_combination_allowed;
ALTER TABLE hub.session_combination ADD CONSTRAINT session_combination_allowed
  CHECK ((agent_program, provider_family, access_kind) IN (
    ('claude-code', 'claude', 'subscription'), ('claude-code', 'claude', 'api_key'),
    ('codex-app-server', 'openai', 'subscription'), ('codex-app-server', 'openai', 'api_key')));
