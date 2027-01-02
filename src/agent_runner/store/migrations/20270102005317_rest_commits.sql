-- 20270102005317_rest_commits: a commit no branch names is unsaved work of a session at rest
-- requires: 20270101120500_terminal_attaches
-- requires: 20270101173843_git_tree_executable
--
-- ADR-4681 section 8. The runner before recorded every checkout as pushed, also one of a commit by its ID that the
-- session had made and never pushed (`agent_runner.contexts.gittree.record_checkout`). Those rows are corrected: no
-- branch, made by a `github.commit` of this device, and never the commit of a `github.push`.
UPDATE runner.git_tree SET pushed = false
  WHERE pushed AND branch IS NULL
    AND commit_sha IN (SELECT o.result->>'commit_sha' FROM runner.operation o
      WHERE o.type = 'github.commit' AND o.state = 'succeeded' AND o.result->>'commit_sha' IS NOT NULL)
    AND commit_sha NOT IN (SELECT o.result->>'sha' FROM runner.operation o
      WHERE o.type = 'github.push' AND o.state = 'succeeded' AND o.result->>'sha' IS NOT NULL);
-- It also called a workspace saved without a look at its commits. Of a session whose VM is gone nothing can be checked
-- again, so its answer is corrected from what is recorded: the newest commit of a directory is not pushed.
UPDATE runner.context_session c SET workspace_state = 'git_unsaved'
  WHERE c.turn_ended AND COALESCE(c.workspace_state, c.checkpoint_state) = 'git'
    AND EXISTS (SELECT 1 FROM (SELECT DISTINCT ON (t.dir) t.pushed FROM runner.git_tree t
      WHERE t.session_id = c.session_id ORDER BY t.dir, t.updated_at DESC, t.pushed) n WHERE NOT n.pushed);
-- It marked no rest of a main session it ended itself in the middle of a turn, when no record of the guest followed:
-- the session rests, and nothing is known of its workspace (`agent_runner.contexts.store.turn_cut`).
UPDATE runner.context_session c SET turn_ended = true, workspace_state = NULL, checkpoint_state = 'dropped'
  FROM runner.session s
  WHERE s.id = c.session_id AND s.depth = 0 AND s.state IN ('stopped', 'failed') AND NOT c.turn_ended;
-- Each resting session whose VM still has files is checked again before its next report, as after a terminal
-- (`20270101120500_terminal_attaches`), and each of the others is reported again.
UPDATE runner.context_session SET rest_reported = NULL WHERE turn_ended;
UPDATE runner.context_session c SET terminal_open = true
  FROM runner.session s JOIN runner.vm v ON v.id = s.vm_id
  WHERE s.id = c.session_id AND c.turn_ended AND v.state <> 'deleted'
    AND (c.due_at IS NOT NULL OR s.state NOT IN ('stopped', 'failed') OR v.state = 'running');
-- One that ended and whose VM does not run is not asked now: nothing starts a VM for it, and a due request would keep
-- the VM from being replaced (`agent_runner.contexts.store._NOT_ASKED`). Its answer is unknown until the VM runs, when
-- it is asked as one whose request was dropped (`mark_unanswered`, which needs a time), or until the VM is deleted.
UPDATE runner.context_session c
  SET workspace_state = NULL, checkpoint_state = 'dropped', last_at = COALESCE(c.last_at, now())
  FROM runner.session s JOIN runner.vm v ON v.id = s.vm_id
  WHERE s.id = c.session_id AND c.turn_ended AND c.due_at IS NULL
    AND s.state IN ('stopped', 'failed') AND v.state NOT IN ('running', 'deleted');
