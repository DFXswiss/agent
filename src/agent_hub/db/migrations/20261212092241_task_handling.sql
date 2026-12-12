-- 20261212092241_task_handling: How a task is handled (todo, session, orchestrator) and the organization's role models (ADR-1012)
-- requires: 20261210092540_row_history
--
-- `hub.task.handling` is the person's choice of how the task is handled (ADR-1012 section 1): `todo` (only the task,
-- nothing starts), `session` (one session works on it) or `orchestrator` (its main session works with the computed
-- built-in profile `task_orchestrator`, which writes no code itself, section 2). A task that never had a session is a
-- captured task (ADR-107) and becomes `todo`; every other task `session`. The previous hub code ignores the column and
-- writes its default `session`. `hub.task.model_by_role` marks a task's model that the hub stored as the role model of
-- its handling (ADR-1012 section 4), not a person: a change between `session` and `orchestrator` replaces only such a
-- model by the new role's; a person's choice of a model clears the mark. Such a model is a preference, not a choice
-- (ADR-1012 section 4): the hub places the task like one without a model and does not require it.
-- `hub.session.requested_by_role` marks a `requested_model` the hub chose for a subagent of an orchestrator task at
-- any depth whose request named no model (the organization's executor model), a preference too; a model the
-- `subagent.request` named leaves it false, and a subagent below such one follows it, unless a person chose the
-- task's model, which it then runs on.
--
-- `hub.org_task_handling` is the organization's setting (ADR-1012 section 4): the models of the three roles and the
-- handling the clients preselect. No row exists by default (the hub then applies DFX's defaults); an admin's change
-- overwrites the row, and the trigger keeps the old one in `hub.row_history` (rule E-66). The hub deletes no row.

ALTER TABLE hub.task ADD COLUMN handling text NOT NULL DEFAULT 'session'
  CHECK (handling IN ('todo', 'session', 'orchestrator'));
ALTER TABLE hub.task ADD COLUMN model_by_role boolean NOT NULL DEFAULT false;
ALTER TABLE hub.session ADD COLUMN requested_by_role boolean NOT NULL DEFAULT false;
UPDATE hub.task t SET handling = 'todo' WHERE NOT EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = t.id);

CREATE TABLE hub.org_task_handling (
  org_id             uuid        PRIMARY KEY,
  orchestrator_model text        NOT NULL CHECK (char_length(orchestrator_model) BETWEEN 1 AND 128),
  executor_model     text        NOT NULL CHECK (char_length(executor_model) BETWEEN 1 AND 128),
  session_model      text        NOT NULL CHECK (char_length(session_model) BETWEEN 1 AND 128),
  default_handling   text        NOT NULL CHECK (default_handling IN ('todo', 'session', 'orchestrator')),
  set_by             uuid        NOT NULL,
  set_at             timestamptz NOT NULL
);

CREATE TRIGGER org_task_handling_history AFTER UPDATE OR DELETE ON hub.org_task_handling
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id', '', '', '');

REVOKE ALL ON hub.org_task_handling FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.org_task_handling TO {writer};
