-- 20261218203050_core_pull_change_cycle: a partial index of the reopened and draft changes of a core pull request, for the open cycle and the shown transition of ADR-1661 section 8
-- requires: 20261214110324_core_pulls
-- transaction: none
--
-- The shadow job of the hub's pull request orchestration (`agent_hub.prflow.store`, ADR-1661 section 8) reads two
-- facts of a pull request from the reader's change feed `hub.core_pull_change`: its open cycle (how often it was
-- reopened: the `reopened` rows) and whether the reader showed the result of the hub's last Ready or draft transition
-- (a `draft` row after that intent). The index `core_pull_change_pull` (repo_id, number, at, id) would walk every
-- change of the pull request - its CI, comment and review rows among them - to find these few (ADR-1191).
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_change_cycle;
CREATE INDEX CONCURRENTLY core_pull_change_cycle ON hub.core_pull_change (repo_id, number, kind, at)
  INCLUDE (to_value) WHERE kind IN ('reopened', 'draft');
