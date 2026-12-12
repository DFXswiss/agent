-- 20261212110500_agent_combinations: the agent program, provider family and access kind of a task and the default of a workgroup (ADR-1027)
-- requires: 20261210092540_row_history
--
-- `task_combination` is the combination a task was created with (`agent_hub.agents.pinning`): one row per task,
-- written once in the transaction that creates the task while the feature `multi_agent` is on, and never changed -
-- the trigger `task_combination_fixed` refuses a change of the program, the family or the kind, like
-- `session_binding_fixed` refuses a change of a session's binding (ADR-791). The task's model stays `task.model_id`
-- (ADR-641), which the task's model route changes only inside the pinned family and access kind. A task without
-- a row - created before this migration or while the feature was off - runs as before (the first agent program with
-- the owner's access settings): this migration writes no row for an existing task, so nothing changes for one.
--
-- `wg_agent_default` is the default combination of a workgroup, which a new task takes at its creation and keeps
-- (the owner's decision 7 of 2026-12-12); an admin of the workgroup's organization changes it (the workgroup's
-- `agent-default` route, audit `workgroup.agent_default`). `model_id` null is the program's default model.
--
-- **No backfill** (ADR-1027 section 5): a workgroup without a row has the migrated default - the first agent program
-- with the creator's current access, which the hub resolves for each new task at its creation with the rules of
-- ADR-818 section 2 and stores with the task (`agent_hub.agents.defaults.current_access`). One access kind per
-- workgroup would take from a member the access they run on today (their own API key, DFX access); so this migration
-- writes no row, and only an admin's default names an explicit access kind.
--
-- Both tables are new and additive: the previous hub code starts on this schema and ignores them. The hub deletes no
-- row (rule E-66); an overwritten default stays in `hub.row_history`.

CREATE TABLE hub.task_combination (
  task_id         uuid        PRIMARY KEY REFERENCES hub.task (id) ON DELETE CASCADE,
  agent_program   text        NOT NULL,
  provider_family text        NOT NULL,
  access_kind     text        NOT NULL,
  created_at      timestamptz NOT NULL,
  CONSTRAINT task_combination_allowed CHECK ((agent_program, provider_family, access_kind) IN (
    ('claude-code', 'claude', 'subscription'), ('claude-code', 'claude', 'api_key'),
    ('claude-code', 'openrouter', 'platform'), ('codex-app-server', 'openai', 'subscription'),
    ('codex-app-server', 'openai', 'api_key'), ('antigravity-cli', 'google', 'subscription'),
    ('antigravity-cli', 'google', 'api_key')))
);

CREATE FUNCTION hub.task_combination_fixed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.agent_program IS DISTINCT FROM OLD.agent_program
     OR NEW.provider_family IS DISTINCT FROM OLD.provider_family
     OR NEW.access_kind IS DISTINCT FROM OLD.access_kind
     OR NEW.task_id IS DISTINCT FROM OLD.task_id THEN
    RAISE EXCEPTION 'the combination of task % never changes', OLD.task_id;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.task_combination_fixed() FROM PUBLIC;

CREATE TRIGGER task_combination_fixed BEFORE UPDATE ON hub.task_combination
  FOR EACH ROW EXECUTE FUNCTION hub.task_combination_fixed();

CREATE TABLE hub.wg_agent_default (
  wg_id           uuid        PRIMARY KEY,
  org_id          uuid        NOT NULL,
  agent_program   text        NOT NULL,
  provider_family text        NOT NULL,
  access_kind     text        NOT NULL,
  model_id        text        NULL CHECK (model_id ~ '^[A-Za-z0-9][A-Za-z0-9._:/@+-]{{0,127}}$'),
  set_by          uuid        NULL,
  set_at          timestamptz NOT NULL,
  CONSTRAINT wg_agent_default_allowed CHECK ((agent_program, provider_family, access_kind) IN (
    ('claude-code', 'claude', 'subscription'), ('claude-code', 'claude', 'api_key'),
    ('claude-code', 'openrouter', 'platform'), ('codex-app-server', 'openai', 'subscription'),
    ('codex-app-server', 'openai', 'api_key'), ('antigravity-cli', 'google', 'subscription'),
    ('antigravity-cli', 'google', 'api_key')))
);
CREATE INDEX wg_agent_default_org ON hub.wg_agent_default (org_id);

CREATE TRIGGER task_combination_history AFTER UPDATE OR DELETE ON hub.task_combination
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'task_id', 'task_id', '', '', '');
CREATE TRIGGER wg_agent_default_history AFTER UPDATE OR DELETE ON hub.wg_agent_default
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('wg', 'wg_id', 'wg_id', '', '', '');

REVOKE ALL ON hub.task_combination, hub.wg_agent_default FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.task_combination, hub.wg_agent_default TO {writer};
