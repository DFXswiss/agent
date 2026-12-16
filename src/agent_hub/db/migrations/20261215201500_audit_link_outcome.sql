-- 20261215201500_audit_link_outcome: the partial index of the pull request outcomes of hub.audit under a name of no pull request, built concurrently
-- requires: 20261214164819_routing_indexes
-- transaction: none
--
-- Migration `20261214164819_routing_indexes` built the partial index of the audit rows `pr.outcome` (the outcomes of
-- a task's links, `agent_hub.tasks.completion._WATCHED`) as `audit_pr_outcome`. No table, column or index of the hub
-- carries a name of a pull request (KOR-33: a link is an opaque tag, `tests/platform/hub/test_schema.py`), so the same
-- index is built as `audit_link_outcome` and the old one dropped. A file outside a transaction builds and drops indexes
-- only (`agent_hub.db.migration_files`), so the index is built anew instead of renamed; the reads use either index
-- while both exist, and the old one is dropped only after the new one is valid.
--
-- The file is safe to run again after an interruption (`agent_hub.db.migrate`): an interrupted build leaves an invalid
-- `audit_link_outcome`, which the first statement drops; a dropped `audit_pr_outcome` stays dropped. On a fresh
-- database `20261214164819_routing_indexes` runs first (version order), builds `audit_pr_outcome`, and this file
-- replaces it. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_link_outcome;
CREATE INDEX CONCURRENTLY audit_link_outcome ON hub.audit (task_id, target_id) WHERE action = 'pr.outcome';

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_pr_outcome;
