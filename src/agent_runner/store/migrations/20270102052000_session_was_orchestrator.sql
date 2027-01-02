-- 20270102052000_session_was_orchestrator: a session that was the main orchestrator stays known as one
-- requires: 20261214134542_checkpoint_request_seq
-- requires: 20270101120500_terminal_attaches
--
-- The main orchestrator is never checkpointed (05-runner.md section 17.6). Its row of `runner.orchestrator` goes once
-- its session ended or its pairing moved on, and a request that was being carried out then can still end afterwards.
-- `was_orchestrator` is set in the transaction that deletes the row (`orchestrator.store.forget`) and never cleared, so
-- no later round, push, upload or terminal asks for a checkpoint of the session again (`agent_runner.contexts.store`).
ALTER TABLE runner.session ADD COLUMN was_orchestrator boolean NOT NULL DEFAULT false;
-- The runner before kept no mark, and nothing it stored tells a former orchestrator apart: an export from before the
-- pairing may have ended after a turn of the orchestrator and left its `git` behind, and a request from before it may
-- still be due when the pairing moved on. That runner deleted the row only of a session that ended. So each session
-- that ended before this update counts as one.
UPDATE runner.session SET was_orchestrator = true WHERE depth = 0 AND state IN ('stopped', 'failed');
-- What could still ask for a checkpoint of them ends, as in `orchestrator.store.forget`. A request left due would never
-- be carried out and would keep its VM and its task for ever. The checkpoints taken before stay: the next session of
-- the task continues from the newest one and from the messages of the task.
UPDATE runner.context_session c
  SET due_at = NULL, next_at = NULL, attempts = 0, due_seq = c.due_seq + 1, terminal_open = false,
    checkpoint_state = NULLIF(c.checkpoint_state, 'dropped'),
    workspace_state = CASE WHEN NOT c.terminal_open THEN c.workspace_state END,
    rest_reported = CASE WHEN NOT c.terminal_open THEN c.rest_reported END
  FROM runner.session s WHERE s.id = c.session_id AND s.was_orchestrator;
