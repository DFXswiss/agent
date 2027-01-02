-- 20270102160500_host_cpu_split: what a device's CPU went to (08-monitoring.md section 1, 02-data-model.md section 2.8,
-- contracts/changes/HOST-CPU-SPLIT.md).
-- requires: 20261214164822_narrow_archives
-- requires: 20261219200000_disk_series
--
-- A device sample names, beside the CPU of the whole host (`cpu_ratio`), two parts of it measured on the host since the
-- previous sampling round, 1.0 = one core each:
--
-- - `cpu_vm_ratio`: the processes that run its VMs, of every account;
-- - `cpu_platform_ratio`: the runner's own processes beside the VMs.
--
-- NULL is a part that was not measured: a runner before this change, the first round of a runner, a source that gave
-- nothing, every entity but a device. The platform overview reads both from the newest raw sample, so no rollup and no
-- newest row carries them; the removal archive (E-66) takes the same columns.
--
-- Online: one `ALTER TABLE` per table - nullable columns without a default (no rewrite, catalog only) and their CHECKs
-- `NOT VALID` (no scan: every existing row has NULL there, which satisfies them; every new and changed row is checked).

ALTER TABLE hub.metric_sample
  ADD COLUMN cpu_vm_ratio real NULL,
  ADD COLUMN cpu_platform_ratio real NULL,
  ADD CONSTRAINT metric_sample_cpu_vm_ratio_check CHECK (cpu_vm_ratio >= 0) NOT VALID,
  ADD CONSTRAINT metric_sample_cpu_platform_ratio_check CHECK (cpu_platform_ratio >= 0) NOT VALID;

ALTER TABLE hub.metric_sample_removed
  ADD COLUMN cpu_vm_ratio real NULL,
  ADD COLUMN cpu_platform_ratio real NULL;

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
  INSERT INTO hub.metric_sample_removed (entity_kind, entity_id, ts, device_id, cpu_ratio, mem_used_bytes, mem_limit_bytes, disk_used_bytes, disk_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state, free_vm_slots, free_mem_bytes, received_at, session_id, cpus, guest_mem_total_bytes, guest_mem_available_bytes, mem_reserve_bytes, swap_total_bytes, mem_psi_some_avg10, mem_psi_some_avg60, mem_psi_full_avg10, mem_psi_full_avg60, oom_kills, mem_state, mem_alarms, cpu_busy_ratio, cpu_job_busy_ratio, cpu_psi_some_avg10, cpu_psi_some_total_usec, load1, cpu_probe, disk_host_probe, disk_guest_probe, disk_avail_bytes, host_work_total_bytes, host_work_used_bytes, host_work_avail_bytes, guest_root_total_bytes, guest_root_used_bytes, guest_root_avail_bytes, guest_root_inodes_free, guest_task_total_bytes, guest_task_used_bytes, guest_task_avail_bytes, guest_task_inodes_free, cpu_vm_ratio, cpu_platform_ratio)
    VALUES (OLD.entity_kind, OLD.entity_id, OLD.ts, OLD.device_id, OLD.cpu_ratio, OLD.mem_used_bytes, OLD.mem_limit_bytes, OLD.disk_used_bytes, OLD.disk_limit_bytes, OLD.net_rx_bytes, OLD.net_tx_bytes, OLD.uptime_seconds, OLD.reachable, OLD.state, OLD.free_vm_slots, OLD.free_mem_bytes, OLD.received_at, OLD.session_id, OLD.cpus, OLD.guest_mem_total_bytes, OLD.guest_mem_available_bytes, OLD.mem_reserve_bytes, OLD.swap_total_bytes, OLD.mem_psi_some_avg10, OLD.mem_psi_some_avg60, OLD.mem_psi_full_avg10, OLD.mem_psi_full_avg60, OLD.oom_kills, OLD.mem_state, OLD.mem_alarms, OLD.cpu_busy_ratio, OLD.cpu_job_busy_ratio, OLD.cpu_psi_some_avg10, OLD.cpu_psi_some_total_usec, OLD.load1, OLD.cpu_probe, OLD.disk_host_probe, OLD.disk_guest_probe, OLD.disk_avail_bytes, OLD.host_work_total_bytes, OLD.host_work_used_bytes, OLD.host_work_avail_bytes, OLD.guest_root_total_bytes, OLD.guest_root_used_bytes, OLD.guest_root_avail_bytes, OLD.guest_root_inodes_free, OLD.guest_task_total_bytes, OLD.guest_task_used_bytes, OLD.guest_task_avail_bytes, OLD.guest_task_inodes_free, OLD.cpu_vm_ratio, OLD.cpu_platform_ratio);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.metric_sample_removed() FROM PUBLIC;
