-- 20261227041500_deploy_entry_open_target: the proposals that have not expired, in the order the job reads them (ADR-1191, #3162)
-- requires: 20261221150000_deploy_attention
-- transaction: none
--
-- The job `deploy.attention` looks every minute for the targets with a proposal that has not expired
-- (`agent_hub.deploy.attention.due`). `deploy_entry_open` holds only `not_after`, so the look read all of them in one
-- statement and visited the table once per proposal for its target: 10,009 pages for 10,440 proposals, 151.8 ms in a
-- test run. This index holds the target beside the expiry, so the job reads the proposals page by page in the order
-- `(not_after, target_id)`, also where many expire at the same moment. It replaces `deploy_entry_open`, whose order it
-- begins with: the previous hub code's look for `not_after` runs on it as well.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.deploy_entry` and cannot run in a transaction block:
-- see `20261226121500_task_wg_closed` for its two scans, its waits and a rerun after an interruption. The first drop
-- removes only an invalid or complete `deploy_entry_open_target`; an index holds no data of its own (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.deploy_entry_open_target;
CREATE INDEX CONCURRENTLY deploy_entry_open_target ON hub.deploy_entry (not_after, target_id) WHERE kind = 'proposal';
DROP INDEX CONCURRENTLY IF EXISTS hub.deploy_entry_open;
