-- 20270101185100_session_rest_checks: what the device compared before it called a session's files saved
-- requires: 20270101120600_session_terminal_hold
--
-- ADR-4681 section 8. `rest_checks`: the `checks` of the newest report of the session at rest (`session.rest`,
-- `agent_hub.contexts.outbox`). 1: the contents and modes of the files, and that a branch at GitHub names each commit.
-- NULL: no report, or one of a runner that does not compare all of it; its `git` proves nothing then, so the hub
-- closes no task on it (`agent_hub.tasks.pending`).
--
-- Additive: the previous hub code reads and writes the table without the column.
ALTER TABLE hub.session ADD COLUMN rest_checks integer NULL;
