-- 20261214134542_checkpoint_request_seq: Number every checkpoint request of a session, so a take clears only the request it read and one marked during its export stays due (ADR-072 section 4).
-- requires: 20261214122509_checkpoint_turn_ended
--
-- `context_session.due_seq`: the number of the session's newest checkpoint request. Every mark (`mark_due`,
-- `mark_periodic`, `mark_vm_due` of `agent_runner.contexts.store`) adds one, also when it keeps the earlier due time
-- of a request that is already due; `taken` and `drop_due` clear `due_at` only while `due_seq` is still the number
-- they read before the export. Before, they cleared every request due at or before the time they read, so the end of
-- a turn marked while the periodic export of the same session ran was cleared with it. 0 for every existing row: a
-- request due at the update is read with 0 and taken like any other.

ALTER TABLE runner.context_session ADD COLUMN due_seq bigint NOT NULL DEFAULT 0;
