-- 20270102052000_former_orchestrators: a session that may have been the main orchestrator before the mark counts as one
-- requires: 20261214134542_checkpoint_request_seq
-- requires: 20270101120500_terminal_attaches
-- requires: 20270102034527_orchestrator_session
--
-- The main orchestrator is never checkpointed (05-runner.md section 17.6), also once its row of `runner.orchestrator`
-- is gone: `runner.orchestrator_session` marks it for good. 20270102034527_orchestrator_session took over the sessions
-- that had a row at that update; one whose row was gone already has no mark there.
--
-- The runner before that migration kept no mark, and its request rows do not tell a former orchestrator apart: an
-- export from before the pairing may have ended after a turn of the orchestrator and left its `git` behind, and a
-- request from before it may still be due when the pairing moved on. That runner deleted the row only of a session that
-- ended. So only a session that had ended when that migration was applied can lack a mark it needs: one that ended
-- later had its row taken over or was marked when it became the orchestrator, and without a mark it is an ordinary
-- session, whose last checkpoint stays due.
--
-- Which of the two came first no stored time tells: the clock of a device can be set back or forward. The order of the
-- transactions does (`xmin`). The end of a session writes its row, and the row of a migration in
-- `runner.schema_version` is written once, when it is applied. So an ended session whose row is the older of the two
-- had ended before. A row written again after the mark came proves nothing, and its session stays an ordinary one.
--
-- What tells those of before apart is the log of the organization, which the runner stores only after it verified it
-- (`orgs.book`): a session of an organization that is not private never got the keys of an orchestrator
-- (`orchestrator.work`, `orgs.book.private_refusal`), and only the first entry of the log says whether it is private.
-- Nor did a session on a device of an organization itself, whatever its organization (`orchestrator.work`): only the
-- enrolment of such a device stores keys of the source `package` (`enroll.org.store_enrollment`), together with the
-- first rows of its store, and a platform device never has one.
-- So such a session stays an ordinary one with its last checkpoint still due. Each other session that ended before the
-- mark was kept counts as a former orchestrator, also one whose log this device does not hold.
--
-- 02-data-model.md lists every kind of session this can meet and what becomes of it (`runner.orchestrator_session`).
INSERT INTO runner.orchestrator_session (session_id, marked_at)
  SELECT s.id, COALESCE(s.ended_at, now()) FROM runner.session s
  WHERE s.depth = 0 AND s.state IN ('stopped', 'failed')
    AND age(s.xmin) > (SELECT age(v.xmin) FROM runner.schema_version v WHERE v.version = 20270102034527)
    AND NOT EXISTS (SELECT 1 FROM runner.scope_key k WHERE k.source = 'package')
    AND NOT EXISTS (
      SELECT 1 FROM runner.log_entry g
      WHERE g.org_id = s.org_id AND g.seq = 0 AND g.entry_text::jsonb #>> '{body,private}' = 'false'
    )
  ON CONFLICT (session_id) DO NOTHING;
-- What could still ask for a checkpoint of them ends, as in `orchestrator.store.mark` and `forget`. A request left due
-- would never be carried out and would keep its VM and its task for ever. The checkpoints taken before stay, also one
-- that is still to be uploaded: the next session of the task continues from the newest one and from the messages of the
-- task.
UPDATE runner.context_session c
  SET due_at = NULL, next_at = NULL, attempts = 0, due_seq = c.due_seq + 1, terminal_open = false,
    checkpoint_state = NULLIF(c.checkpoint_state, 'dropped'),
    workspace_state = CASE WHEN NOT c.terminal_open THEN c.workspace_state END,
    rest_reported = CASE WHEN NOT c.terminal_open THEN c.rest_reported END
  FROM runner.session s
  WHERE s.id = c.session_id AND s.state IN ('stopped', 'failed')
    AND EXISTS (SELECT 1 FROM runner.orchestrator_session o WHERE o.session_id = s.id);
-- An ended session without a mark may still have been the orchestrator where its row was written again since. The runner
-- before asked no ended session again for a request it had dropped; the one of this update does, every hour while the VM
-- runs (`contexts.store.mark_unanswered`). So a request dropped before this update is not asked again wherever an
-- orchestrator is possible. An empty state holds the VM as `dropped` does (`contexts.store._hold`).
UPDATE runner.context_session c SET checkpoint_state = NULL
  FROM runner.session s
  WHERE s.id = c.session_id AND s.depth = 0 AND s.state IN ('stopped', 'failed') AND c.checkpoint_state = 'dropped'
    AND NOT EXISTS (SELECT 1 FROM runner.scope_key k WHERE k.source = 'package')
    AND NOT EXISTS (
      SELECT 1 FROM runner.log_entry g
      WHERE g.org_id = s.org_id AND g.seq = 0 AND g.entry_text::jsonb #>> '{body,private}' = 'false'
    );
