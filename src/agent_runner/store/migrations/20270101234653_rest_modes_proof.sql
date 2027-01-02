-- 20270101234653_rest_modes_proof: no answer `git` from before the file modes were compared outlasts the update
-- requires: 20270101120500_terminal_attaches
-- requires: 20270101173843_git_tree_executable
--
-- `context_session.workspace_state` `git` (ADR-4681 section 8) says since 20270101173843_git_tree_executable that the
-- contents and the file modes are the committed ones. A row does not say which runner wrote its answer, and a later
-- check without an answer keeps the stored one, so each `git` ends here. `git_unsaved` stays: it holds either way.
--
-- The next round of the daemon reports each such rest again, now `unknown`. That report follows every one that still
-- waits in the outbox, so a late `git` of the earlier runner is corrected right behind it. Only then is the workspace
-- of an idle or suspended session checked again: the request of the rest counts as dropped 55 minutes ago, and
-- `store.mark_unanswered` repeats a dropped one after an hour. The five minutes let a device with many resting sessions
-- report all of them first. The checkpoints and their `archive_state` stay, and an unchanged one is taken over again.
--
-- A session that ended is not checked again, and its old dropped request is forgotten. It may have been the main
-- orchestrator, which is never checkpointed (05-runner.md section 17.6): once its row of `runner.orchestrator` is
-- deleted nothing says so, also not an answer `git`, which an export from before the pairing may have left after a turn
-- of the orchestrator. Its rest stays `unknown` until its VM is deleted. An idle or suspended orchestrator still has
-- its row, which goes only after the session ended.
UPDATE runner.context_session c SET checkpoint_state = NULL
  FROM runner.session s
  WHERE s.id = c.session_id AND s.state IN ('stopped', 'failed')
    AND c.checkpoint_state = 'dropped';
UPDATE runner.context_session c
  SET due_at = NULL, next_at = NULL, attempts = 0, due_seq = c.due_seq + 1, checkpoint_state = 'dropped',
    last_at = now() - interval '55 minutes', impossible_reason = NULL, impossible_turns = NULL, impossible_vm_id = NULL
  FROM runner.session s JOIN runner.vm v ON v.id = s.vm_id
  WHERE s.id = c.session_id AND c.turn_ended AND c.workspace_state = 'git' AND s.depth = 0
    AND s.state IN ('idle', 'suspended') AND v.state <> 'deleted';
UPDATE runner.context_session SET workspace_state = NULL, rest_reported = NULL WHERE workspace_state = 'git';
