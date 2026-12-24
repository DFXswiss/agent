-- 20261224093006_device_release_pause: a production rollout closes a device for one release request, and the release commit its runner names
-- requires: 0091_device_placement_pause
--
-- ADR-075 addendum 12, 02-data-model.md section 2.1.
--
-- `placement_paused_release` is the ID of the release request (64 lower-case hex) the platform closed the device for
-- (`agent-hub release pause`). A closed device names either the platform operator who closed it
-- (`placement_paused_by`) or that request, never both and never neither; an open device names nothing. The check
-- `device_placement_pause` is replaced by one that says so; every stored row fits it, because every pause so far names
-- its operator.
--
-- `runner_commit` is the release commit the device's runner named on its newest connection (header
-- `Agent-Runner-Commit` of `GET /v1/device/ws`, `agent_hub.device.runner_version.record`); NULL for a runner that
-- named none.
--
-- The table holds one row per device, so the check reads few rows. Both columns are additive.

ALTER TABLE hub.device ADD COLUMN placement_paused_release text NULL
  CONSTRAINT device_placement_paused_release_check CHECK (placement_paused_release ~ '^[0-9a-f]{64}$');
ALTER TABLE hub.device ADD COLUMN runner_commit text NULL
  CONSTRAINT device_runner_commit_check CHECK (runner_commit ~ '^[0-9a-f]{40}$');

ALTER TABLE hub.device DROP CONSTRAINT device_placement_pause;
ALTER TABLE hub.device ADD CONSTRAINT device_placement_pause CHECK (
    (
      placement_paused_at IS NULL AND placement_paused_by IS NULL AND placement_paused_release IS NULL
      AND placement_pause_reason IS NULL
    )
    OR (
      placement_paused_at IS NOT NULL AND placement_pause_reason IS NOT NULL
      AND num_nonnulls(placement_paused_by, placement_paused_release) = 1
      AND char_length(placement_pause_reason) BETWEEN 1 AND 200
    )
  );
