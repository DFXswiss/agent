-- 20270102005317_rest_commits: a commit no branch names is unsaved work of a session at rest
-- requires: 20270101120500_terminal_attaches
-- requires: 20270101173843_git_tree_executable
-- requires: 20270101234653_rest_modes_proof
--
-- ADR-4681 section 8. The runner before recorded every checkout as pushed, also one of a commit by its ID that the
-- session had made and never pushed (`agent_runner.contexts.gittree.record_checkout`). Those rows are corrected: no
-- branch, made by a `github.commit` of the session, and never the commit of one of its `github.push`. A commit of another
-- session is that one's to answer for, so it makes no difference on which device it ran (E-92).
UPDATE runner.git_tree t SET pushed = false
  WHERE t.pushed AND t.branch IS NULL
    AND EXISTS (SELECT 1 FROM runner.operation o WHERE o.session_id = t.session_id
      AND o.type = 'github.commit' AND o.state = 'succeeded' AND o.result->>'commit_sha' = t.commit_sha)
    AND NOT EXISTS (SELECT 1 FROM runner.operation o WHERE o.session_id = t.session_id
      AND o.type = 'github.push' AND o.state = 'succeeded' AND o.result->>'sha' = t.commit_sha);
-- It also called a workspace saved without a look at its commits. Of a session whose VM is gone nothing can be checked
-- again, so its answer is corrected from what is recorded: the newest commit of a directory is not pushed.
UPDATE runner.context_session c SET workspace_state = 'git_unsaved'
  WHERE c.turn_ended AND COALESCE(c.workspace_state, c.checkpoint_state) = 'git'
    AND EXISTS (SELECT 1 FROM (SELECT DISTINCT ON (t.dir) t.pushed FROM runner.git_tree t
      WHERE t.session_id = c.session_id ORDER BY t.dir, t.updated_at DESC, t.pushed) n WHERE NOT n.pushed);
-- It marked no rest of a main session it ended itself in the middle of a turn, when no record of the guest followed:
-- the session rests, and nothing is known of its workspace (`agent_runner.contexts.store.turn_cut`).
UPDATE runner.context_session c SET turn_ended = true, workspace_state = NULL, checkpoint_state = NULL
  FROM runner.session s
  WHERE s.id = c.session_id AND s.depth = 0 AND s.state IN ('stopped', 'failed') AND NOT c.turn_ended;
-- Each resting session that did not end and whose VM still has files is checked again before its next report, as after a
-- terminal (`20270101120500_terminal_attaches`), and each of the others is reported again. One whose answer
-- 20270101234653_rest_modes_proof took back (`recheck`) is left to it: its check, which looks at the commits as well,
-- must come behind the report that corrects the answer.
UPDATE runner.context_session SET rest_reported = NULL WHERE turn_ended;
UPDATE runner.context_session c SET terminal_open = true
  FROM runner.session s JOIN runner.vm v ON v.id = s.vm_id
  WHERE s.id = c.session_id AND c.turn_ended AND NOT c.recheck AND v.state <> 'deleted'
    AND (c.due_at IS NOT NULL OR s.state NOT IN ('stopped', 'failed'));
-- One that ended is not asked, whether its VM runs or not, unless its checkpoint was due already. It may have been the
-- main orchestrator, which is never checkpointed (05-runner.md section 17.6), and with the row of `runner.orchestrator`
-- deleted nothing tells it apart any more. Its answer is unknown until its VM is deleted. No later round asks a session
-- that ended either (`agent_runner.contexts.store.mark_unanswered`). A checkpoint due already ends with
-- 20270102052000_former_orchestrators where the session may have been the orchestrator.
UPDATE runner.context_session c SET workspace_state = NULL, checkpoint_state = NULL
  FROM runner.session s JOIN runner.vm v ON v.id = s.vm_id
  WHERE s.id = c.session_id AND c.turn_ended AND c.due_at IS NULL
    AND s.state IN ('stopped', 'failed') AND v.state <> 'deleted';
