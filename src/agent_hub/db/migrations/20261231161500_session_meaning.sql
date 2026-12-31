-- 20261231161500_session_meaning: what a session does, stored where its task is derived (ADR-4759)
--
-- `hub.session.meaning` is an object with `kind` (`work`, `wait`, `rest`, `end` or `unknown`) and, for a wait and an
-- unknown, `cause` and `since` (`agent_hub.sessions.work`). `agent_hub.sessions.taskstate` writes it in the statement
-- that stores the waits of the task. The column is NULL for every existing row and for one a hub of the version before
-- writes; such a row is served as resting or ended by its state and as unknown in every other state, so nothing is
-- backfilled. The check is added NOT VALID: no existing row has a value, and adding it reads no table.

ALTER TABLE hub.session ADD COLUMN meaning jsonb NULL;
ALTER TABLE hub.session ADD CONSTRAINT session_meaning_check CHECK (
  meaning IS NULL OR meaning ->> 'kind' IN ('work', 'wait', 'rest', 'end', 'unknown'))
  NOT VALID;
