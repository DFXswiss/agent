-- 20261231150500_rest_reported: what the runner told the hub last about a main session at rest
-- requires: 20261214122509_checkpoint_turn_ended
--
-- `context_session.rest_reported` (ADR-4681 section 8, `agent_runner.contexts.rest`): the last report of the session's
-- present rest - `git`, `git_unsaved` or `unknown`, with `+terminal` while a terminal was attached. NULL: nothing was
-- reported since its turn ended. Never a path, a name or content. Additive: the runner before does not read it.
ALTER TABLE runner.context_session ADD COLUMN rest_reported text;
