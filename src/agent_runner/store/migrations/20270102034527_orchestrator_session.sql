-- 20270102034527_orchestrator_session: a session that was the main orchestrator stays known as one
-- requires: 0031_orchestrator
--
-- `orchestrator_session` (05-runner.md section 17.6, `agent_runner.orchestrator.store.mark`): one row per session of
-- this device that is or was the user's main orchestrator. The row of `runner.orchestrator` goes once the session ended
-- or its pairing moved on; this one stays, so nothing that arrives later makes a context checkpoint of the session due.
-- It goes only with the rows of its task (`agent_runner.taskwipe`). Never a person, a name or content.
--
-- The sessions that have a row now are taken over; one whose row is gone already is not known here any more. Additive:
-- the runner before does not read the table.
CREATE TABLE runner.orchestrator_session (
    session_id uuid PRIMARY KEY,
    marked_at timestamptz NOT NULL
);
INSERT INTO runner.orchestrator_session (session_id, marked_at)
  SELECT session_id, registered_at FROM runner.orchestrator;
