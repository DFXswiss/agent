-- 20261226100731_orchestrator_claim_and_leads: who runs the passes of a user's orchestrators, who leads a task or a pull request, and the tasks they watch
-- requires: 20261210092540_row_history
--
-- A user may work with several orchestrators at once: local sessions of the agent tool and the hosted orchestrator.
-- `agent_hub.orchestration` keeps them from doing the same work twice or against each other:
-- - `orchestrator_claim`: the one holder of the user's passes, until `expires_at`;
-- - `orchestrator_lead`: who leads a task or a pull request, until `until`;
-- - `orchestrator_watch`: the tasks the passes watch.
-- A holder is an agent of the user and the name its session declared, or the hosted orchestrator: its agent changes with
-- a replaced session, so it has the fixed name `hosted` and no agent. Clear facts only: no title, text or reason.
-- One row per user, target or task; the hub never deletes one (rule E-66): it ends (`ended_at`), and every change keeps
-- the old values in `hub.row_history`. A renewal that moves the end of a claim alone keeps no row.
-- Additive: the previous hub code starts on this schema and ignores the tables.

CREATE TABLE hub.orchestrator_claim (
  user_id      uuid        PRIMARY KEY,
  holder_agent uuid,
  holder_name  text        NOT NULL CHECK (holder_name ~ '^[a-z][a-z0-9-]{{0,31}}$'),
  since        timestamptz NOT NULL,
  expires_at   timestamptz NOT NULL CHECK (expires_at > since),
  way          text        NOT NULL CHECK (way IN ('taken', 'handed_over')),
  ended_at     timestamptz,
  CHECK ((holder_agent IS NULL) = (holder_name = 'hosted'))
);

CREATE TABLE hub.orchestrator_lead (
  user_id      uuid        NOT NULL,
  -- the task's ID, or `owner/name#number` in lower case
  target       text        NOT NULL,
  task_id      uuid,
  repo         text        CHECK (repo ~ '^[a-z0-9][a-z0-9-]{{0,38}}/[a-z0-9._-]{{1,100}}$'),
  number       integer     CHECK (number > 0),
  holder_agent uuid,
  holder_name  text        NOT NULL CHECK (holder_name ~ '^[a-z][a-z0-9-]{{0,31}}$'),
  since        timestamptz NOT NULL,
  until        timestamptz NOT NULL CHECK (until > since),
  way          text        NOT NULL CHECK (way IN ('set', 'handed_over')),
  ended_at     timestamptz,
  PRIMARY KEY (user_id, target),
  CHECK ((holder_agent IS NULL) = (holder_name = 'hosted')),
  CHECK (CASE WHEN task_id IS NULL THEN repo IS NOT NULL AND number IS NOT NULL AND target = repo || '#' || number
              ELSE repo IS NULL AND number IS NULL AND target = task_id::text END)
);
-- the user's live leads, the one that ends first at the top
CREATE INDEX orchestrator_lead_live ON hub.orchestrator_lead (user_id, until, target) WHERE ended_at IS NULL;

CREATE TABLE hub.orchestrator_watch (
  user_id  uuid        NOT NULL,
  task_id  uuid        NOT NULL,
  since    timestamptz NOT NULL,
  ended_at timestamptz,
  PRIMARY KEY (user_id, task_id)
);
-- the user's watched tasks, the newest first
CREATE INDEX orchestrator_watch_live ON hub.orchestrator_watch (user_id, since DESC, task_id) WHERE ended_at IS NULL;

CREATE TRIGGER orchestrator_claim_history AFTER UPDATE OR DELETE ON hub.orchestrator_claim
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'user_id', '', '', '', 'expires_at');
CREATE TRIGGER orchestrator_lead_history AFTER UPDATE OR DELETE ON hub.orchestrator_lead
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'user_id,target', '', '', '');
CREATE TRIGGER orchestrator_watch_history AFTER UPDATE OR DELETE ON hub.orchestrator_watch
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('user', 'user_id', 'user_id,task_id', '', '', '');

REVOKE ALL ON hub.orchestrator_claim, hub.orchestrator_lead, hub.orchestrator_watch FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.orchestrator_claim, hub.orchestrator_lead, hub.orchestrator_watch TO {writer};
