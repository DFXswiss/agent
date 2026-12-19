-- 20261219082502_core_pull_intent_org_recorded: an index of an organization's recorded intents by their time, for the read-only view of ADR-1661
-- requires: 20261218175158_pr_flow_intent
-- transaction: none
--
-- `GET /v1/orgs/{org}/pr-intents` (`agent_hub.prflow.view`) reads an organization's newest recorded intents of the
-- hub's pull request orchestration, newest first. `core_pull_intent_recorded (recorded_at, org_id, key)` leads with the
-- time: for an organization with few intents beside one with many, a read along it walks the other organization's
-- newer rows first (KONZEPT E-66 keeps every intent), and `core_pull_intent_key (org_id, key)` holds no order. This
-- index returns exactly the organization's newest rows in the order of the read (ADR-1191).
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.core_pull_intent_org_recorded;
CREATE INDEX CONCURRENTLY core_pull_intent_org_recorded ON hub.core_pull_intent (org_id, recorded_at DESC, id DESC);
