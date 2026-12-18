-- 20261218193541_core_pull_intent_recorded: an index of the recorded intents by their time, for the live job of ADR-1661 step 5
-- requires: 20261218175158_pr_flow_intent
-- transaction: none
--
-- The live job of the hub's pull request orchestration (`agent_hub.prflow.live`, ADR-1661 step 5) reads the GitHub
-- writes recorded within the last `LIVE_WINDOW` that have no run yet. Without this index the read would walk every
-- intent the hub ever recorded (KONZEPT E-66 keeps them) to find the few of the window (ADR-1191).
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_intent_recorded;
CREATE INDEX CONCURRENTLY core_pull_intent_recorded ON hub.core_pull_intent (recorded_at, org_id, key);
