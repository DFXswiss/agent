-- 20270102075500_context_object_counted: the stored contexts an organization's limit counts (ADR-072, ADR-1191)
-- transaction: none
--
-- Every stored piece of a context adds up the sizes of its organization's contexts under the organization's lock
-- (`agent_hub.contexts.store.USED_SQL`). By `context_object_org` it read every object of the organization, also each
-- stored log, which the limit does not count. This index holds the contexts alone, with their sizes.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block.
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time, and a
-- rerun after an interruption runs every statement again, so the drop in front of the index removes only an invalid or
-- complete index of this file, never a row (KONZEPT E-66). Additive: the previous hub code does not need it.

DROP INDEX CONCURRENTLY IF EXISTS hub.context_object_counted;
CREATE INDEX CONCURRENTLY context_object_counted ON hub.context_object (org_id) INCLUDE (size)
  WHERE kind = 'context';
