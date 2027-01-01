-- 20270101120500_terminal_attaches: the terminals of a session outlast a restart of the runner
-- requires: 20261231150500_rest_reported
--
-- `context_session.terminal_attaches` (ADR-4681 section 8, `agent_runner.contexts.store.terminal_attached`): how many
-- terminals of a person were granted on the session. The runner names the number to the hub when it joins the tunnel,
-- and again in the report of the rest that covers it. `terminal_open`: one was granted and the runner has not seen yet
-- that it is gone. Never a person, a name or content.
--
-- No terminal outlasts the restart that runs this migration, and the runner before kept them in memory only, where a
-- short one could be forgotten. So each resting session whose VM still has files is checked again before its next
-- report, and each of the others is reported again. Additive: the runner before does not read the columns.
ALTER TABLE runner.context_session ADD COLUMN terminal_attaches integer NOT NULL DEFAULT 0;
ALTER TABLE runner.context_session ADD COLUMN terminal_open boolean NOT NULL DEFAULT false;
UPDATE runner.context_session SET rest_reported = NULL WHERE turn_ended;
UPDATE runner.context_session c SET terminal_open = true
  FROM runner.session s JOIN runner.vm v ON v.id = s.vm_id
  WHERE s.id = c.session_id AND c.turn_ended AND v.state <> 'deleted';
