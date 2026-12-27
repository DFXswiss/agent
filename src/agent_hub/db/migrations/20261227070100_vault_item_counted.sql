-- 20261227070100_vault_item_counted: the figures of a vault collection from an index alone
-- requires: 20261210225037_vault_items
-- transaction: none
--
-- `GET /v1/vault/items` (`agent_hub.vault.store.items_of`) names on every page how many items the collection holds and
-- how many of them are revoked. `vault_item_collection` does not hold `revoked_at`, so the count read the row of every
-- item, each with its sealed content. This index holds all the count reads: its cost follows the entries of the
-- collection in the index and not their rows, so the figures stay exact without a bound.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table while it reads it, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version
-- unrecorded; the next run drops the index and builds it again. An index holds no data of its own: dropping one
-- removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.vault_item_counted;
CREATE INDEX CONCURRENTLY vault_item_counted ON hub.vault_item (scope, scope_id, revoked_at);
