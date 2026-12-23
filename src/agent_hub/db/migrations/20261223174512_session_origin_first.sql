-- 20261223174512_session_origin_first: the child lookup of a repeated registration reads an index of first children only (ADR-1191, #2307)
-- requires: 20261223114939_session_origin_operation
-- requires: 20261215151500_session_retry_of
-- transaction: none
--
-- `agent_hub.operations.children.child_of` answers the first child of an accepted `subagent.request`: `SELECT id FROM
-- hub.session WHERE origin_operation_id = %s AND retry_of IS NULL`. The index `session_origin_operation` of
-- `20261223114939_session_origin_operation` holds every session with an `origin_operation_id`, also each next attempt
-- of a refused child (`agent_hub.sessions.child_retry.start` copies the operation and sets `retry_of`), so its header's
-- "at most one entry" held only for operations without a retry; the result was right because the filter drops the
-- attempts. This partial index holds the first child alone (`agent_hub.operations.children.create_child` writes one
-- per accepted operation), so the lookup reads at most one entry.
--
-- This file only builds the new index; `20261223174513_session_origin_operation_drop` drops the old one afterwards.
-- `agent-hub migrate` commits each statement of such a file on its own and records the version after the last one
-- (`agent_hub.db.migrate`), so a rerun after an interruption runs every statement again: the drop at the start here
-- then removes only an invalid or complete `session_origin_first` while `session_origin_operation` still serves the
-- lookup, and the old index is dropped only once this version is recorded.
--
-- `hub.session` grows with the platform's history, so the build reads every row. `CREATE INDEX CONCURRENTLY` does not
-- block the writers of the table and cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time. An index holds no data of its own: dropping one
-- removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_origin_first;
CREATE INDEX CONCURRENTLY session_origin_first ON hub.session (origin_operation_id)
  WHERE origin_operation_id IS NOT NULL AND retry_of IS NULL;
