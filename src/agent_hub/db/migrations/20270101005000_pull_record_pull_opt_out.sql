-- 20270101005000_pull_record_pull_opt_out: the pull requests outside the core repositories held for a link set `off`, by
-- their task
-- requires: 20261224121328_pull_record_pull_merge
--
-- A person's setting that ends the last `off` of a link ends the hold in the same transaction, under the global audit
-- lock (`agent_hub.merging.requests.RELEASE_LINK`). A link without a name finds the held rows by its task: without this
-- index that walks the whole table. Partial, so it holds the few held rows alone and no other write of a row pays for it.
-- Additive: the previous hub code starts on this schema and never needs the index.

CREATE INDEX pull_record_pull_opt_out ON hub.pull_record_pull (task_id, id)
  WHERE state = 'open' AND merge_failure = 'held:opt_out';
