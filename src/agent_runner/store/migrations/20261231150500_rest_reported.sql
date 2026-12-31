-- 20261231150500_rest_reported: what the runner told the hub last about a main session at rest
-- requires: 20261214122509_checkpoint_turn_ended
--
-- `context_session.rest_reported` (ADR-4681 section 8, `agent_runner.contexts.rest`): the last report of the session's
-- present rest - `git`, `git_unsaved` or `unknown`, with `+terminal` while a terminal was attached. NULL: nothing was
-- reported since its turn ended. Never a path, a name or content. Additive: the runner before does not read it.
--
-- `context_session.workspace_state`: the newest answer of the present rest to whether git holds the workspace, `git` or
-- `git_unsaved`. NULL: none yet. `checkpoint_state` says how the newest request ended, also when that request answered
-- nothing (the conversation could not be saved, the VM was gone), so it cannot keep this answer. A session that rests
-- while the runner is updated takes it from its newest checkpoint.
ALTER TABLE runner.context_session ADD COLUMN rest_reported text;
ALTER TABLE runner.context_session ADD COLUMN workspace_state text;
UPDATE runner.context_session SET workspace_state = checkpoint_state
  WHERE turn_ended AND due_at IS NULL AND checkpoint_state IN ('git', 'git_unsaved');
