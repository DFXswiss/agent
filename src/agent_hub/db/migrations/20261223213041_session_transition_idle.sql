-- 20261223213041_session_transition_idle: the partial index of a session's idle transitions by device time, built concurrently
-- transaction: none
--
-- Pull request #2335 (Review 2 of #2310, finding 3): the outbox write of `session.stopped_early` binds the report to
-- the session's `idle` transition of exactly the reported device time (`agent_hub.earlystop.store._TURN_END`) and
-- stores no case when two `idle` transitions of the session share that millisecond. The read judges every `idle`
-- transition of the session, not only its newest, so it needs an index by session and time: this one holds only the
-- `idle` transitions, and the read is a range of one millisecond of it (ADR-1191).
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it, and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version unrecorded; the next
-- run drops the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_transition_idle;
CREATE INDEX CONCURRENTLY session_transition_idle ON hub.session_transition (session_id, at) WHERE state = 'idle';
