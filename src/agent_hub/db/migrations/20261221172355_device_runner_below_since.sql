-- 20261221172355_device_runner_below_since: the time since which a device's runner is below the minimum runner version
-- requires: 20261215141500_device_runner_version
--
-- contracts/changes/RUNNER-NOT-UPDATED.md, ADR-1299 amendment of 2026-12-21: a resting session on a device whose runner
-- is below the minimum stays there for `agent_hub.failover.outdated.GRACE` and resumes in place once the runner is
-- updated. The grace counts from the first connection the hub judged below the minimum
-- (`agent_hub.device.runner_version.record`), not from the latest one: a device that reconnects with the same old
-- runner does not restart it. NULL: the device meets the minimum, or no connection of this release judged it yet - the
-- sweep then moves nothing for it until it connects. Additive: an older hub never reads the column.

ALTER TABLE hub.device ADD COLUMN runner_below_since timestamptz NULL;
