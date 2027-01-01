-- 20261231233500_core_pull_wait_reference: the wait of a pull request names its row without a foreign key, so the guard of open pull requests holds no lock a review waits for (ADR-1517 section 10)
-- requires: 20261231071500_core_pull_order_limit
--
-- The guard writes `hub.core_pull_wait` at the beginning of its transaction (`agent_hub.openpulls.wakes.seen`) and may
-- then wait for the audit lock. The first row of a pull request made PostgreSQL check the foreign key, which takes a
-- FOR KEY SHARE lock on the row of `hub.core_pull` to the end of that transaction. The registration of a review record
-- takes the same two locks the other way round: first the audit lock (`agent_hub.operations.register._store_params`),
-- then the row of the pull request FOR UPDATE (`agent_hub.pulls.records.PULL`), which waits for FOR KEY SHARE. Each could
-- wait for the other, a deadlock.
--
-- The reference proves nothing the writer does not: the guard writes the ID it has just read from `hub.core_pull`, and
-- the hub deletes no row of it (E-66). No row changes. The previous hub code runs unchanged on this schema.

ALTER TABLE hub.core_pull_wait DROP CONSTRAINT core_pull_wait_pull_id_fkey;
