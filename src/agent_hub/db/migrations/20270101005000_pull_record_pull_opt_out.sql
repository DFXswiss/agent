-- 20270101005000_pull_record_pull_opt_out: the pull requests outside the core repositories held for a link set `off`, by
-- their organization
-- requires: 20261224121328_pull_record_pull_merge
--
-- A person's setting that ends the last `off` ends the holds in the same transaction, under the global audit lock
-- (`agent_hub.merging.requests.RELEASE`), and so does each pass of the job `records.outside_merge`. Without this index
-- both walk every open row of the organization. Partial, so it holds the few held rows alone and no other write of a row
-- pays for it. Additive: the previous hub code starts on this schema and never needs the index.

CREATE INDEX pull_record_pull_opt_out ON hub.pull_record_pull (org_id, id)
  WHERE state = 'open' AND merge_failure = 'held:opt_out';
