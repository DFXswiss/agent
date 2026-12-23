-- 20261223182610_subscription_use_pool: a partial index of the uses in the operator's pool, the indexed access path of the volume bound's pool branch (ADR-1907 section 7a)
-- requires: 0034_subscription_use
-- transaction: none
--
-- The count of the volume bound of an admin's private organization (`agent_hub.subscriptions.shared.CANDIDATES`,
-- ADR-1907 section 7a) reads the uses that put a record into the operator's pool (`pool`), up to one past the bound.
-- The only index of `hub.subscription_use` besides its key is the GIN index of `orgs` (`0034_subscription_use`), so
-- without this one that read scans the whole table whenever fewer uses than the bound are in the pool - the usual case.
-- The partial index holds only the uses in the pool, so the read probes as many entries as there are such uses, at most
-- one past the bound, whatever the number of other uses (REVIEW.md E-87, ADR-1191).
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.subscription_use_pool;
CREATE INDEX CONCURRENTLY subscription_use_pool ON hub.subscription_use (credential_id) WHERE pool;
