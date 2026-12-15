-- 20261215141500_device_runner_version: the runner version a device's runner reported on its last connection
--
-- KONZEPT E-89, ADR-1299 (the owner's rule of 2026-12-15): a device whose running runner is below the minimum version
-- the hub release expects gets no work from the hub. The runner names its version in the header `Agent-Runner-Version`
-- of `GET /v1/device/ws`; the hub stores it on every connection (`agent_hub.device.runner_version.record`). NULL is a
-- runner that named none - one from before this rule - and counts as below every minimum, so every existing device
-- stays NULL until its runner of this release connects.
--
-- `device_presence.runner_reported`: the live channel of this release judged the version on that connection (true,
-- also for a runner that named none). A presence row of a connection made before this migration says false: the
-- failover sweep ends no session of such a device for its version (`agent_hub.failover.outdated`) until the device
-- connects again. Every change is additive.

ALTER TABLE hub.device ADD COLUMN runner_version integer NULL
  CONSTRAINT device_runner_version_check CHECK (runner_version >= 1);

ALTER TABLE hub.device_presence ADD COLUMN runner_reported boolean NOT NULL DEFAULT false;
