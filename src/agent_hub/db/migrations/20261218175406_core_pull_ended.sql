-- 20261218175406_core_pull_ended: partial indexes of the closed and merged core pull requests by their close and of the open ones by repository and number, for the shadow job of ADR-1661
-- transaction: none
--
-- The shadow job of the hub's pull request orchestration (`agent_hub.prflow.store.candidates`, ADR-1661 step 2) plans a
-- pull request once more within an hour after its close, so the runs of its head are cancelled once. Without this index
-- the candidates' read would walk every closed and merged pull request the hub ever kept (KONZEPT E-66 keeps them) to
-- find the few of the last hour (ADR-1191).
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_ended;
CREATE INDEX CONCURRENTLY core_pull_ended ON hub.core_pull (closed_at, repo_id, number) WHERE state <> 'open';

-- The open pull requests in the order of their repository and number, for the paged read of the open candidates: the
-- unique key (`repo_id`, `number`) alone would step through every closed and merged row below the position, a set
-- that only grows (KONZEPT E-66).
DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_open_number;
CREATE INDEX CONCURRENTLY core_pull_open_number ON hub.core_pull (repo_id, number) WHERE state = 'open';
