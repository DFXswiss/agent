-- 20261230130300_measuring_bounds_hold: the bounds of the measuring VMs hold across settings and losses (ADR-2852)
-- requires: 20261230110000_measuring_capacity_bound
--
-- measuring_setting: the VMs of an organization never have more cores together than its `total_cores`, also a single one
-- (`agent_hub.measuring.place`), so a value below the largest size of a VM (16 cores) would leave the rows of such a VM
-- unmeasured for ever. A lower one is raised to 16, the least the hub takes since (`agent_hub.measuring.settings`), and
-- the trigger of the table's history keeps the value it had.
--
-- measuring_job: `lost_started_at` is when a device started the VM of the job the platform lost first; the repetition
-- empties `started_at`. A job that waits for its turn is not given up while a VM of its organization started a short
-- time ago (`agent_hub.measuring.store.give_up`), also when that VM was lost later. Empty for a loss of before. The
-- history trigger of the table watches every column. The table holds one row per measuring VM, so the build of
-- measuring_job_lost holds its writers for a moment only.
--
-- The previous hub code neither reads nor needs the new column. No released hub writes `total_cores` yet: its INSERT
-- gets the default 24.

ALTER TABLE hub.measuring_job ADD COLUMN lost_started_at timestamptz;
CREATE INDEX measuring_job_lost ON hub.measuring_job (org_id, lost_started_at) WHERE lost_started_at IS NOT NULL;

UPDATE hub.measuring_setting SET total_cores = 16 WHERE total_cores < 16;
ALTER TABLE hub.measuring_setting DROP CONSTRAINT measuring_setting_total_cores_check;
ALTER TABLE hub.measuring_setting
  ADD CONSTRAINT measuring_setting_total_cores_check CHECK (total_cores BETWEEN 16 AND 64);
