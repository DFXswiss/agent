-- 20270102042221_ended_session_terminal: an ended session has no open terminal and no request made from one
-- requires: 20270101120500_terminal_attaches
--
-- `20270101120500_terminal_attaches` set `terminal_open` for every session at rest whose VM has files, also for one
-- that had ended (`stopped`, `failed`). The next round of the daemon took that terminal for gone and made a checkpoint
-- of the session due (`agent_runner.contexts.rest`). An ended session may have been the main orchestrator, which is
-- never checkpointed (05-runner.md section 17.6), and once its row of `runner.orchestrator` is deleted nothing says so.
--
-- A device that ran that step in an earlier update may hold such a request still: on a VM that does not run it waits.
-- It is one that became due after that step, of a session that had ended before it. A due time is never moved to a
-- later one (`contexts.store.mark_due`), so a request from before that step is an older one and stays, and so does each
-- request of a session that ended later. A real request made that late looks the same (a guest that reported the end
-- late, an upload the hub expired) and ends too: the session keeps its earlier checkpoint, and its rest is `unknown`.
-- Whether the terminal is noted as open does not count here, since a later step may have noted it again.
--
-- Nothing known of the workspace outlasts either step, and the export of an earlier request answers nothing (the next
-- `due_seq`), so the rest is reported as `unknown`. Without a `checkpoint_state` of `dropped` no later round makes the
-- request again. Data only: the checkpoints and their `archive_state` stay.
UPDATE runner.context_session c
  SET due_at = NULL, next_at = NULL, attempts = 0, due_seq = c.due_seq + 1, terminal_open = false,
    workspace_state = NULL, rest_reported = NULL, checkpoint_state = NULLIF(c.checkpoint_state, 'dropped')
  FROM runner.session s, runner.schema_version v
  WHERE s.id = c.session_id AND v.version = 20270101120500 AND c.turn_ended AND s.state IN ('stopped', 'failed')
    AND s.ended_at < v.applied_at AND c.due_at >= v.applied_at;
-- The terminal no round has looked at yet: no request was made from it, so one that is due is a real one and stays.
UPDATE runner.context_session c
  SET due_seq = c.due_seq + 1, terminal_open = false,
    workspace_state = NULL, rest_reported = NULL, checkpoint_state = NULLIF(c.checkpoint_state, 'dropped')
  FROM runner.session s
  WHERE s.id = c.session_id AND c.terminal_open AND s.state IN ('stopped', 'failed');
