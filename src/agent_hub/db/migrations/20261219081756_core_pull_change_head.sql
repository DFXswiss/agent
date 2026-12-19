-- 20261219081756_core_pull_change_head: a partial index of the head changes of a core pull request, for the heads the view left of ADR-1661 section 8
-- requires: 20261214110324_core_pulls
-- transaction: none
--
-- The shadow job of the hub's pull request orchestration (`agent_hub.prflow.store.read_pull`, ADR-1661 section 8)
-- reads the heads a pull request left from the reader's change feed `hub.core_pull_change`: its `head` rows, whose
-- `from_value` is the head the pull request left, in the order the reader recorded them. The planner gives a head the
-- branch returns to and leaves again a new cancel from them (`View.left`). The index `core_pull_change_pull`
-- (repo_id, number, at, id) would walk every change of the pull request - its CI, comment and review rows among them -
-- to find these few, and `core_pull_change_cycle` holds only the reopened and draft rows (ADR-1191).
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_change_head;
CREATE INDEX CONCURRENTLY core_pull_change_head ON hub.core_pull_change (repo_id, number, at, id)
  INCLUDE (from_value) WHERE kind = 'head';
