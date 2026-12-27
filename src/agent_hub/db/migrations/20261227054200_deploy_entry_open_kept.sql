-- 20261227054200_deploy_entry_open_kept: the index of the previous hub code's look for open deploy requests again (ADR-1191, #3192)
-- requires: 20261227041500_deploy_entry_open_target
-- transaction: none
--
-- `20261227041500_deploy_entry_open_target` replaced `deploy_entry_open`. The previous hub code reads every proposal that
-- has not expired in one statement; it still runs between the migration and the start of the new hub, and again after a
-- step back. On `deploy_entry_open_target` that statement visits the table in the order of the targets, no longer in
-- that of the rows: up to 152.6 ms with an empty page cache, over the bound of 100 ms, and at most 45.9 ms with both
-- indexes. So `deploy_entry_open` stays beside the new index until no hub runs or can go back to code before #3162.
--
-- Built as `20261227041500_deploy_entry_open_target` builds its index: without blocking the writers of
-- `hub.deploy_entry`, and a rerun after an interruption begins anew.

DROP INDEX CONCURRENTLY IF EXISTS hub.deploy_entry_open;
CREATE INDEX CONCURRENTLY deploy_entry_open ON hub.deploy_entry (not_after) WHERE kind = 'proposal';
