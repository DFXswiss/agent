-- 20261226224500_job_disk: what the disks of a work VM did during a job (JOB-DISK)
-- requires: 20261210090918_cpu_health
--
-- `hub.job_memory.disk` is the disk record the job helper took inside the VM beside the memory timeline (agent
-- docs/platform/spec/08-monitoring.md section 4.1): an object with `flushes`, `writes`, `slow_seconds`, `stall_ms` and
-- `stall_at_ms`, where `flushes` and `writes` hold `count`, `total_ms`, `slowest_ms` and `slowest_at_ms`, numbers or
-- null only. NULL for a job of an older helper, for one that was lost, for one whose record was not whole and for every
-- row before this migration.
--
-- Additive: a column without a default rewrites no row, and the check is added `NOT VALID`, so no stored row is read
-- while the table is locked; every row from before is NULL and passes, and every new row is checked. The previous hub
-- code runs on this schema unchanged. The writer's rights on the table (read and insert) hold for the column.

ALTER TABLE hub.job_memory
  ADD COLUMN disk jsonb NULL,
  ADD CONSTRAINT job_memory_disk_check CHECK (jsonb_typeof(disk) = 'object') NOT VALID;
