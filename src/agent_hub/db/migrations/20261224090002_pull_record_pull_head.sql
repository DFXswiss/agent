-- 20261224090002_pull_record_pull_head: the pull requests outside the core repositories by their head, for the device's read of the review facts of a head (docs/platform/pull-request-records.md, "Order of the work", last step)
-- requires: 20261223213000_pull_record_pull
--
-- `GET /v1/device/core-reviews/{owner}/{name}/{head}` without a number answers, outside the listed coordinated core
-- repositories and while the switch `pull_records_all_repositories` is on, for the row of `hub.pull_record_pull` whose
-- head is the asked one (`agent_hub.records.outside.BY_HEAD`, at most two rows per organization of the device). The key
-- `pull_record_pull_key` names the number, not the head, so the read takes one range of this index: the rows of one
-- organization, repository and head. While the switch is off nothing reads it; the table holds no row before then.

CREATE INDEX pull_record_pull_head ON hub.pull_record_pull (org_id, repo, head_sha);
