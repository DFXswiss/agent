-- 20261219200000_disk_series: the disk of every device and every VM beside its CPU and RAM (owner order of
-- 2026-12-19, #1865; 08-monitoring.md section 1, 02-data-model.md section 2.8, contracts/changes/DISK-SERIES.md).
-- requires: 20261219132049_wg_merge_constraints
-- requires: 20261214164822_narrow_archives
--
-- 2026-12-19: no work VM sample since 2 December carried `disk_used_bytes` (2,037,845 samples of 44,935 work VMs). The
-- runner read a work VM's disk only from the host (`stat` of its disk file), which lies in a slot account's home of
-- mode 0700, so every read failed and was reported as nothing; a device without a Lima home read nothing either. A
-- sample now names what each source gave and why one gave nothing, and carries what the volumes and the guest's own
-- file systems hold:
--
-- - `disk_host_probe`: the host's read of the entity's disk (`disk_used_bytes`): `ok`, `no_permission`, `not_running`,
--   `failed`;
-- - `disk_avail_bytes` (device): what can still be written on the volume of the VM storage, beside its used and total
--   bytes (`disk_used_bytes`, `disk_limit_bytes`); `host_work_*` (device): the work VMs' volume while it has a limit of
--   its own (a legacy APFS quota), apart and never added to the container's figures;
-- - `disk_guest_probe`: the read inside the guest (one bounded `stat -f`, no file content, no scan): `ok`,
--   `task_unreadable` (the root was read, the task volume a work VM must have was not), `not_running`, `timeout`,
--   `failed`, `no_channel`;
-- - `guest_root_*`, `guest_task_*`: total, used and available bytes and the free inodes of the guest's root and task
--   volume (never the root counted twice, never a bind mount again).
--
-- A NULL with a status other than `ok` is an explicit gap with its reason; a sample of an older runner has no status
-- and counts as missing. The 5-minute rollups keep the peak used and the lowest available bytes and inodes (`_max`,
-- `_min`) and the coverage of the bucket (`disk_probed`, `disk_missing`), so peaks, low watermarks and gaps survive
-- compaction. The removal archives (E-66) take the same columns.
--
-- Online: each table gets one `ALTER TABLE` - nullable columns without a default (no rewrite, catalog only) and their
-- CHECKs `NOT VALID` (no scan: every existing row has NULL there, which satisfies them; every new and changed row is
-- checked), so the ACCESS EXCLUSIVE lock is taken once per table and held only for the catalog change, under the
-- migration's `lock_timeout` (`agent_hub.db.migrate`). Measured on a copy of production's scale in the work VM (the
-- pull request names the figures).

ALTER TABLE hub.metric_sample
  ADD COLUMN disk_host_probe text NULL,
  ADD COLUMN disk_guest_probe text NULL,
  ADD COLUMN disk_avail_bytes bigint NULL,
  ADD COLUMN host_work_total_bytes bigint NULL,
  ADD COLUMN host_work_used_bytes bigint NULL,
  ADD COLUMN host_work_avail_bytes bigint NULL,
  ADD COLUMN guest_root_total_bytes bigint NULL,
  ADD COLUMN guest_root_used_bytes bigint NULL,
  ADD COLUMN guest_root_avail_bytes bigint NULL,
  ADD COLUMN guest_root_inodes_free bigint NULL,
  ADD COLUMN guest_task_total_bytes bigint NULL,
  ADD COLUMN guest_task_used_bytes bigint NULL,
  ADD COLUMN guest_task_avail_bytes bigint NULL,
  ADD COLUMN guest_task_inodes_free bigint NULL,
  ADD CONSTRAINT metric_sample_disk_host_probe_check CHECK (disk_host_probe IN ('ok', 'no_permission', 'not_running', 'failed')) NOT VALID,
  ADD CONSTRAINT metric_sample_disk_guest_probe_check CHECK (disk_guest_probe IN ('ok', 'task_unreadable', 'not_running', 'timeout', 'failed', 'no_channel')) NOT VALID,
  ADD CONSTRAINT metric_sample_disk_avail_bytes_check CHECK (disk_avail_bytes >= 0) NOT VALID,
  ADD CONSTRAINT metric_sample_host_work_total_bytes_check CHECK (host_work_total_bytes >= 0) NOT VALID,
  ADD CONSTRAINT metric_sample_host_work_used_bytes_check CHECK (host_work_used_bytes >= 0) NOT VALID,
  ADD CONSTRAINT metric_sample_host_work_avail_bytes_check CHECK (host_work_avail_bytes >= 0) NOT VALID,
  ADD CONSTRAINT metric_sample_guest_root_total_bytes_check CHECK (guest_root_total_bytes >= 0) NOT VALID,
  ADD CONSTRAINT metric_sample_guest_root_used_bytes_check CHECK (guest_root_used_bytes >= 0) NOT VALID,
  ADD CONSTRAINT metric_sample_guest_root_avail_bytes_check CHECK (guest_root_avail_bytes >= 0) NOT VALID,
  ADD CONSTRAINT metric_sample_guest_root_inodes_free_check CHECK (guest_root_inodes_free >= 0) NOT VALID,
  ADD CONSTRAINT metric_sample_guest_task_total_bytes_check CHECK (guest_task_total_bytes >= 0) NOT VALID,
  ADD CONSTRAINT metric_sample_guest_task_used_bytes_check CHECK (guest_task_used_bytes >= 0) NOT VALID,
  ADD CONSTRAINT metric_sample_guest_task_avail_bytes_check CHECK (guest_task_avail_bytes >= 0) NOT VALID,
  ADD CONSTRAINT metric_sample_guest_task_inodes_free_check CHECK (guest_task_inodes_free >= 0) NOT VALID;

ALTER TABLE hub.metric_rollup
  ADD COLUMN guest_root_used_bytes_max bigint NULL,
  ADD COLUMN guest_root_avail_bytes_min bigint NULL,
  ADD COLUMN guest_task_used_bytes_max bigint NULL,
  ADD COLUMN guest_task_avail_bytes_min bigint NULL,
  ADD COLUMN guest_root_inodes_free_min bigint NULL,
  ADD COLUMN guest_task_inodes_free_min bigint NULL,
  ADD COLUMN disk_avail_bytes_min bigint NULL,
  ADD COLUMN host_work_avail_bytes_min bigint NULL,
  ADD COLUMN disk_probed integer NULL,
  ADD COLUMN disk_missing integer NULL,
  ADD CONSTRAINT metric_rollup_disk_probed_check CHECK (disk_probed >= 0) NOT VALID,
  ADD CONSTRAINT metric_rollup_disk_missing_check CHECK (disk_missing >= 0) NOT VALID;

ALTER TABLE hub.metric_sample_removed
  ADD COLUMN disk_host_probe text NULL,
  ADD COLUMN disk_guest_probe text NULL,
  ADD COLUMN disk_avail_bytes bigint NULL,
  ADD COLUMN host_work_total_bytes bigint NULL,
  ADD COLUMN host_work_used_bytes bigint NULL,
  ADD COLUMN host_work_avail_bytes bigint NULL,
  ADD COLUMN guest_root_total_bytes bigint NULL,
  ADD COLUMN guest_root_used_bytes bigint NULL,
  ADD COLUMN guest_root_avail_bytes bigint NULL,
  ADD COLUMN guest_root_inodes_free bigint NULL,
  ADD COLUMN guest_task_total_bytes bigint NULL,
  ADD COLUMN guest_task_used_bytes bigint NULL,
  ADD COLUMN guest_task_avail_bytes bigint NULL,
  ADD COLUMN guest_task_inodes_free bigint NULL;

ALTER TABLE hub.metric_rollup_removed
  ADD COLUMN guest_root_used_bytes_max bigint NULL,
  ADD COLUMN guest_root_avail_bytes_min bigint NULL,
  ADD COLUMN guest_task_used_bytes_max bigint NULL,
  ADD COLUMN guest_task_avail_bytes_min bigint NULL,
  ADD COLUMN guest_root_inodes_free_min bigint NULL,
  ADD COLUMN guest_task_inodes_free_min bigint NULL,
  ADD COLUMN disk_avail_bytes_min bigint NULL,
  ADD COLUMN host_work_avail_bytes_min bigint NULL,
  ADD COLUMN disk_probed integer NULL,
  ADD COLUMN disk_missing integer NULL;

CREATE OR REPLACE FUNCTION hub.metric_sample_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF (OLD.entity_kind <> 'workvm' OR OLD.state IS NULL OR OLD.state IN ('starting', 'running'))
      AND EXISTS (SELECT 1 FROM hub.metric_rollup r WHERE r.entity_kind = OLD.entity_kind
        AND r.entity_id = OLD.entity_id
        AND r.ts = pg_catalog.to_timestamp(pg_catalog.floor(EXTRACT(epoch FROM OLD.ts) / 300) * 300)
        AND OLD.received_at <= r.received_through) THEN
    RETURN NULL;
  END IF;
  INSERT INTO hub.metric_sample_removed (entity_kind, entity_id, ts, device_id, cpu_ratio, mem_used_bytes, mem_limit_bytes, disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state, free_vm_slots, free_mem_bytes, received_at, session_id, cpus, guest_mem_total_bytes, guest_mem_available_bytes, mem_reserve_bytes, swap_total_bytes, mem_psi_some_avg10, mem_psi_some_avg60, mem_psi_full_avg10, mem_psi_full_avg60, oom_kills, mem_state, mem_alarms, cpu_busy_ratio, cpu_job_busy_ratio, cpu_psi_some_avg10, cpu_psi_some_total_usec, load1, cpu_probe, disk_host_probe, disk_guest_probe, disk_avail_bytes, host_work_total_bytes, host_work_used_bytes, host_work_avail_bytes, guest_root_total_bytes, guest_root_used_bytes, guest_root_avail_bytes, guest_root_inodes_free, guest_task_total_bytes, guest_task_used_bytes, guest_task_avail_bytes, guest_task_inodes_free)
    VALUES (OLD.entity_kind, OLD.entity_id, OLD.ts, OLD.device_id, OLD.cpu_ratio, OLD.mem_used_bytes, OLD.mem_limit_bytes, OLD.disk_used_bytes, OLD.disk_limit_bytes, OLD.net_rx_bytes, OLD.net_tx_bytes, OLD.uptime_seconds, OLD.reachable, OLD.state, OLD.free_vm_slots, OLD.free_mem_bytes, OLD.received_at, OLD.session_id, OLD.cpus, OLD.guest_mem_total_bytes, OLD.guest_mem_available_bytes, OLD.mem_reserve_bytes, OLD.swap_total_bytes, OLD.mem_psi_some_avg10, OLD.mem_psi_some_avg60, OLD.mem_psi_full_avg10, OLD.mem_psi_full_avg60, OLD.oom_kills, OLD.mem_state, OLD.mem_alarms, OLD.cpu_busy_ratio, OLD.cpu_job_busy_ratio, OLD.cpu_psi_some_avg10, OLD.cpu_psi_some_total_usec, OLD.load1, OLD.cpu_probe, OLD.disk_host_probe, OLD.disk_guest_probe, OLD.disk_avail_bytes, OLD.host_work_total_bytes, OLD.host_work_used_bytes, OLD.host_work_avail_bytes, OLD.guest_root_total_bytes, OLD.guest_root_used_bytes, OLD.guest_root_avail_bytes, OLD.guest_root_inodes_free, OLD.guest_task_total_bytes, OLD.guest_task_used_bytes, OLD.guest_task_avail_bytes, OLD.guest_task_inodes_free);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.metric_sample_removed() FROM PUBLIC;

CREATE OR REPLACE FUNCTION hub.metric_rollup_removed() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.metric_rollup_removed (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg, cpu_ratio_max, mem_used_bytes_avg, mem_used_bytes_max, mem_limit_bytes_avg, mem_limit_bytes_max, disk_used_bytes_avg, disk_used_bytes_max, disk_limit_bytes_avg, disk_limit_bytes_max, free_vm_slots_avg, free_vm_slots_max, free_mem_bytes_avg, free_mem_bytes_max, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state, cpu_busy_ratio_avg, cpu_busy_ratio_max, cpu_job_busy_ratio_avg, cpu_job_busy_ratio_max, cpu_psi_some_avg10_avg, cpu_psi_some_avg10_max, load1_avg, load1_max, cpu_psi_some_total_usec, guest_mem_total_bytes_avg, guest_mem_total_bytes_max, guest_mem_available_bytes_avg, guest_mem_available_bytes_max, swap_total_bytes_avg, swap_total_bytes_max, mem_psi_some_avg10_avg, mem_psi_some_avg10_max, mem_psi_full_avg10_avg, mem_psi_full_avg10_max, mem_psi_some_avg60_avg, mem_psi_some_avg60_max, mem_psi_full_avg60_avg, mem_psi_full_avg60_max, oom_kills, received_through, guest_root_used_bytes_max, guest_root_avail_bytes_min, guest_task_used_bytes_max, guest_task_avail_bytes_min, guest_root_inodes_free_min, guest_task_inodes_free_min, disk_avail_bytes_min, host_work_avail_bytes_min, disk_probed, disk_missing)
    VALUES (OLD.entity_kind, OLD.entity_id, OLD.ts, OLD.device_id, OLD.samples, OLD.cpu_ratio_avg, OLD.cpu_ratio_max, OLD.mem_used_bytes_avg, OLD.mem_used_bytes_max, OLD.mem_limit_bytes_avg, OLD.mem_limit_bytes_max, OLD.disk_used_bytes_avg, OLD.disk_used_bytes_max, OLD.disk_limit_bytes_avg, OLD.disk_limit_bytes_max, OLD.free_vm_slots_avg, OLD.free_vm_slots_max, OLD.free_mem_bytes_avg, OLD.free_mem_bytes_max, OLD.net_rx_bytes, OLD.net_tx_bytes, OLD.uptime_seconds, OLD.reachable, OLD.state, OLD.cpu_busy_ratio_avg, OLD.cpu_busy_ratio_max, OLD.cpu_job_busy_ratio_avg, OLD.cpu_job_busy_ratio_max, OLD.cpu_psi_some_avg10_avg, OLD.cpu_psi_some_avg10_max, OLD.load1_avg, OLD.load1_max, OLD.cpu_psi_some_total_usec, OLD.guest_mem_total_bytes_avg, OLD.guest_mem_total_bytes_max, OLD.guest_mem_available_bytes_avg, OLD.guest_mem_available_bytes_max, OLD.swap_total_bytes_avg, OLD.swap_total_bytes_max, OLD.mem_psi_some_avg10_avg, OLD.mem_psi_some_avg10_max, OLD.mem_psi_full_avg10_avg, OLD.mem_psi_full_avg10_max, OLD.mem_psi_some_avg60_avg, OLD.mem_psi_some_avg60_max, OLD.mem_psi_full_avg60_avg, OLD.mem_psi_full_avg60_max, OLD.oom_kills, OLD.received_through, OLD.guest_root_used_bytes_max, OLD.guest_root_avail_bytes_min, OLD.guest_task_used_bytes_max, OLD.guest_task_avail_bytes_min, OLD.guest_root_inodes_free_min, OLD.guest_task_inodes_free_min, OLD.disk_avail_bytes_min, OLD.host_work_avail_bytes_min, OLD.disk_probed, OLD.disk_missing);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.metric_rollup_removed() FROM PUBLIC;
