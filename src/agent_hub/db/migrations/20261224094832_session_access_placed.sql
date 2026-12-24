-- 20261224094832_session_access_placed: the placements on a subscription since a reading, by an index from that time on
-- requires: 20261210100509_access_decisions
-- transaction: none
--
-- The access decision counts the other sessions placed on a candidate since its reading (`agent_hub.models.access`,
-- ADR-818 section 4). It read the order of every session ever placed on the organization's subscriptions: an ended
-- session's order stays in `hub.session_access` for good (E-66), so the read grew with the history of every
-- subscription and was timed in every pass of the job `models.access_review` (ADR-1191). It now reads the live sessions
-- from `session_live` (`access.PLACED`) and counts the others after each reading by this index (`access.PLACED_SINCE`):
-- the subscription and the time of the placement, `COALESCE(placed_at, decided_at)` as the decision counts it.
--
-- It replaces `session_access_key` (migration 20261210100509_access_decisions): its first column is the same key under
-- the same condition, so the read of the orders whose own key is one of some accesses (`limits._SESSIONS`) is served
-- by it as before. With both in place the planner took `session_access_key` for the count, whose estimate of a time
-- bound that is a column of the outer row is the same fraction of every order of the key, and read every order of the
-- key with its session (100,000 sessions: 37 to 46 ms; with this index alone 0.8 ms, custom and generic plans).
--
-- As in 20261224093005_task_counts_wg_xid_index: `CREATE INDEX CONCURRENTLY` does not block the writers of a table,
-- runs outside a transaction block (`agent_hub.db.migrate`), and an interrupted build is dropped and built again by the
-- next run; the old index is dropped only after the new one is built. An index holds no data of its own: dropping one
-- removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_access_placed;
CREATE INDEX CONCURRENTLY session_access_placed ON hub.session_access (key, (COALESCE(placed_at, decided_at)))
  WHERE key IS NOT NULL AND applied;

DROP INDEX CONCURRENTLY IF EXISTS hub.session_access_key;
