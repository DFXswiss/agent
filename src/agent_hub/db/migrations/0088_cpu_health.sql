-- 0088_cpu_health: CPU health of every VM and the memory and CPU timeline of every job of a work VM (CPU-HEALTH,
-- JOB-TIMELINE; agent docs/platform/spec/08-monitoring.md sections 1, 4 and 4.1, 02-data-model.md section 2.8).
--
-- Samples of a workgroup VM or work VM carry what the runner measured inside the guest: the busy share of its vCPUs
-- (`cpu_busy_ratio`, 0..1, NULL on the first sample of a VM), for a work VM the busy share of its job limit
-- (`cpu_job_busy_ratio`, 0..1: vCPUs - 1, #374), the CPU pressure (PSI `some` line: `avg10` in percent 0..100 and its
-- stall time in microseconds as a counter), the 1-minute load and `cpu_probe` (`ok`, or `unavailable` when the VM did
-- not answer in time: every CPU value is then NULL). The 5-minute rollups keep the gauges as average and maximum and
-- the counter as its newest value, like the existing columns.
--
-- The memory inside a VM or work VM (`0072_sample_vm_values`, 08-monitoring.md section 1.1) becomes a series with the
-- rollups' retention as well: `guest_mem_total_bytes`, `guest_mem_available_bytes`, `swap_total_bytes` and the four
-- memory pressures `mem_psi_some_avg10`, `mem_psi_full_avg10`, `mem_psi_some_avg60`, `mem_psi_full_avg60` (percent
-- 0..100) as average and maximum, the counter `oom_kills` as its newest value.
--
-- `job_memory`: one row per job of a work VM (a `test.run` or a command of `workvm_exec`) with the memory and CPU
-- timeline its job helper sampled inside the VM from start to end: `samples` is a JSON array of `[offset_ms, job_bytes,
-- available_bytes, psi_some_avg10, psi_full_avg10, job_cpu_usec]` (memory PSI in percent 0..100; all values but the
-- offset NULL: a missed sample), `peak_bytes` the cgroup's `memory.peak`, `oom_kills` its `memory.events oom_kill`.
-- Plaintext metadata (IDs, times, byte counts), no command and no output. Kept 90 days like the rollups (pruned by the
-- rollup pass). The outbox receipts accept the item kind `job_memory`.
--
-- Every change is additive; the previous hub code starts on this schema (the new columns are NULL, the table unused).

ALTER TABLE hub.metric_sample ADD COLUMN cpu_busy_ratio real NULL CHECK (cpu_busy_ratio BETWEEN 0 AND 1);
ALTER TABLE hub.metric_sample ADD COLUMN cpu_job_busy_ratio real NULL CHECK (cpu_job_busy_ratio BETWEEN 0 AND 1);
ALTER TABLE hub.metric_sample ADD COLUMN cpu_psi_some_avg10 real NULL CHECK (cpu_psi_some_avg10 BETWEEN 0 AND 100);
ALTER TABLE hub.metric_sample ADD COLUMN cpu_psi_some_total_usec bigint NULL CHECK (cpu_psi_some_total_usec >= 0);
ALTER TABLE hub.metric_sample ADD COLUMN load1 real NULL CHECK (load1 >= 0);
ALTER TABLE hub.metric_sample ADD COLUMN cpu_probe text NULL CHECK (cpu_probe IN ('ok', 'unavailable'));

ALTER TABLE hub.metric_rollup ADD COLUMN cpu_busy_ratio_avg real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN cpu_busy_ratio_max real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN cpu_job_busy_ratio_avg real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN cpu_job_busy_ratio_max real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN cpu_psi_some_avg10_avg real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN cpu_psi_some_avg10_max real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN load1_avg real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN load1_max real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN cpu_psi_some_total_usec bigint NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN guest_mem_total_bytes_avg bigint NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN guest_mem_total_bytes_max bigint NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN guest_mem_available_bytes_avg bigint NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN guest_mem_available_bytes_max bigint NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN swap_total_bytes_avg bigint NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN swap_total_bytes_max bigint NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_psi_some_avg10_avg real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_psi_some_avg10_max real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_psi_full_avg10_avg real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_psi_full_avg10_max real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_psi_some_avg60_avg real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_psi_some_avg60_max real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_psi_full_avg60_avg real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_psi_full_avg60_max real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN oom_kills bigint NULL;

CREATE TABLE hub.job_memory (
  device_id    uuid        NOT NULL,
  job_id       text        NOT NULL CHECK (job_id ~ '^j-[0-9a-f]{{12}}$'),
  run_id       text        NULL CHECK (run_id ~ '^tr-[0-9a-f]{{12}}$'),
  workvm_id    text        NOT NULL CHECK (workvm_id ~ '^wvm-[0-9a-f]{{8}}$'),
  session_id   uuid        NOT NULL,
  started_at   timestamptz NOT NULL,
  ended_at     timestamptz NOT NULL CHECK (ended_at >= started_at),
  interval_ms  integer     NOT NULL CHECK (interval_ms >= 1),
  step_ms      integer     NOT NULL CHECK (step_ms >= interval_ms),
  peak_bytes   bigint      NULL CHECK (peak_bytes >= 0),
  oom_kills    bigint      NULL CHECK (oom_kills >= 0),
  samples      jsonb       NOT NULL CHECK (jsonb_typeof(samples) = 'array'),
  received_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (device_id, job_id)
);
CREATE INDEX job_memory_job ON hub.job_memory (job_id);
CREATE INDEX job_memory_run ON hub.job_memory (run_id) WHERE run_id IS NOT NULL;
CREATE INDEX job_memory_ended ON hub.job_memory (ended_at);

ALTER TABLE hub.outbox_receipt DROP CONSTRAINT outbox_receipt_item_kind_check;
ALTER TABLE hub.outbox_receipt ADD CONSTRAINT outbox_receipt_item_kind_check CHECK (item_kind IN (
  'event', 'session_transition', 'vm_state', 'operation_transition', 'usage', 'quota', 'metrics', 'audit', 'wrap',
  'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage', 'session_wait',
  'session_release', 'child_prompt', 'job_memory'));

REVOKE ALL ON hub.job_memory FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.job_memory TO {writer};
