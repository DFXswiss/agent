-- 20261214120000_checkpoint_turn_ended: Mark a session whose turn ended, so only the prompt that opens its next turn restarts the periodic checkpoint interval (ADR-072 section 4).
-- requires: 20261212201800_checkpoint_references
--
-- `context_session.turn_ended`: true from the session's `idle`, `suspended`, `stopped` or `failed` until its next
-- accepted prompt (`agent_runner.contexts.store.turn_ended`, `working_since`). Only a prompt accepted while it is true
-- opens a turn and moves `last_at` to the turn's start; a prompt accepted inside an open turn (text typed into the pane
-- while the session works) leaves the periodic interval alone. false for every existing row: a session that is idle
-- now gets the interval of the release before at its next turn once, never a later checkpoint than before.

ALTER TABLE runner.context_session ADD COLUMN turn_ended boolean NOT NULL DEFAULT false;
