-- 20261230110000_measuring_capacity_bound: the bounds of the measuring VMs, and the CI checks that wait (ADR-2852)
-- requires: 20261222190103_ci_placement
-- requires: 20261226190000_measuring_placements
--
-- measuring_setting: how many measuring VMs may run at the same time and how many cores they may have together, on one
-- device and in all (`agent_hub.measuring.settings`). Every row, also one written before this migration, gets the
-- defaults; the checks keep every setting far below the capacity of the devices. The trigger of the table's history
-- watches every column, so it keeps an overwritten bound without a change.
--
-- ci_wait: a CI check that found no device with room stays with the CI controller of its device, which asks the hub for
-- room again and again (`POST /v1/device/ci-placements/room`). The hub keeps when it last answered such a question with
-- no, one row per controller's device, workgroup and size of the VM: while the row is young, no measuring VM is placed
-- on a device that could run the check (`agent_hub.measuring.precedence`). IDs, a number and a time only.
--
-- measuring_job: `left_devices`, `left_placements` and `left_starts` name the started VMs of a job the hub gave up (a
-- stop, a device offline), the newest first, while their devices may still run them: each counts within the bounds until
-- its device's `ci.job` row says that it ended (`agent_hub.measuring.place`). A job loses at most two VMs, so the lists
-- stay that short. Its history trigger watches every column as well.
-- measuring_job_begun: whether a device started a VM of an organization a short time ago
-- (`agent_hub.measuring.store.give_up`). The table holds one row per measuring VM, so the builds hold its writers for a
-- moment only.
--
-- Additive: the previous hub code neither reads nor needs any of it, and its INSERT into measuring_setting gets the
-- defaults.

ALTER TABLE hub.measuring_setting
  ADD COLUMN device_vms integer NOT NULL DEFAULT 2 CHECK (device_vms BETWEEN 1 AND 4),
  ADD COLUMN device_cores integer NOT NULL DEFAULT 4 CHECK (device_cores BETWEEN 1 AND 6),
  ADD COLUMN total_vms integer NOT NULL DEFAULT 8 CHECK (total_vms BETWEEN 1 AND 32),
  ADD COLUMN total_cores integer NOT NULL DEFAULT 24 CHECK (total_cores BETWEEN 1 AND 64);

CREATE TABLE hub.ci_wait (
  source_id uuid        NOT NULL REFERENCES hub.device (id) ON DELETE CASCADE,
  wg_id     uuid        NOT NULL,
  cpus      integer     NOT NULL CHECK (cpus BETWEEN 1 AND 64),
  asked_at  timestamptz NOT NULL,
  PRIMARY KEY (source_id, wg_id, cpus)
);
REVOKE ALL ON hub.ci_wait FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.ci_wait TO {writer};

ALTER TABLE hub.measuring_job
  ADD COLUMN left_devices uuid[] NOT NULL DEFAULT '{}',
  ADD COLUMN left_placements integer[] NOT NULL DEFAULT '{}',
  ADD COLUMN left_starts timestamptz[] NOT NULL DEFAULT '{}',
  ADD CONSTRAINT measuring_job_left CHECK (cardinality(left_devices) = cardinality(left_starts)
    AND cardinality(left_placements) = cardinality(left_starts));
CREATE INDEX measuring_job_begun ON hub.measuring_job (org_id, started_at) WHERE started_at IS NOT NULL;
CREATE INDEX measuring_job_given_up ON hub.measuring_job ((left_starts[1])) WHERE left_starts[1] IS NOT NULL;
