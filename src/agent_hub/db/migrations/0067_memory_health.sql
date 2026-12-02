-- 0067_memory_health: memory health of every VM and the memory timeline of every job (MEMORY-HEALTH; agent
-- docs/platform/spec/08-monitoring.md sections 1, 4 and 4.1, 02-data-model.md section 2.8).
--
-- Samples of a workgroup VM or work VM carry what the runner measured inside the guest: MemTotal, MemAvailable, the
-- memory pressure (PSI: `avg10` of the `some` and `full` lines as a ratio, and their stall time in microseconds as
-- counters), the kernel's OOM kills since the VM booted (a counter a restart of the VM resets), and `mem_probe`
-- (`ok`, or `unavailable` when the VM did not answer in time: every memory value is then NULL). The 5-minute rollups
-- keep the gauges as average and maximum and the counters as their newest value, like the existing columns.
--
-- `job_memory`: one row per job of a work VM (a `test.run` or a command of `workvm_exec`) with the memory timeline its
-- job helper sampled inside the VM from start to end: `samples` is a JSON array of `[offset_ms, job_bytes,
-- available_bytes, psi_some_avg10, psi_full_avg10, job_cpu_usec]` (the sixth value from 0068_cpu_health; all values
-- but the offset NULL: a missed sample), `peak_bytes` the cgroup's
-- `memory.peak`, `oom_kills` its `memory.events oom_kill`. Plaintext metadata (IDs, times, byte counts), no command and
-- no output. Kept 90 days like the rollups (pruned by the rollup pass).
--
-- Every change is additive; the previous hub code starts on this schema (the new columns are NULL, the table unused).

ALTER TABLE hub.metric_sample ADD COLUMN mem_total_bytes bigint NULL CHECK (mem_total_bytes >= 0);
ALTER TABLE hub.metric_sample ADD COLUMN mem_available_bytes bigint NULL CHECK (mem_available_bytes >= 0);
ALTER TABLE hub.metric_sample ADD COLUMN mem_psi_some_avg10 real NULL CHECK (mem_psi_some_avg10 BETWEEN 0 AND 1);
ALTER TABLE hub.metric_sample ADD COLUMN mem_psi_full_avg10 real NULL CHECK (mem_psi_full_avg10 BETWEEN 0 AND 1);
ALTER TABLE hub.metric_sample ADD COLUMN mem_psi_some_total_usec bigint NULL CHECK (mem_psi_some_total_usec >= 0);
ALTER TABLE hub.metric_sample ADD COLUMN mem_psi_full_total_usec bigint NULL CHECK (mem_psi_full_total_usec >= 0);
ALTER TABLE hub.metric_sample ADD COLUMN oom_kills_total bigint NULL CHECK (oom_kills_total >= 0);
ALTER TABLE hub.metric_sample ADD COLUMN mem_probe text NULL CHECK (mem_probe IN ('ok', 'unavailable'));

ALTER TABLE hub.metric_rollup ADD COLUMN mem_total_bytes_avg bigint NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_total_bytes_max bigint NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_available_bytes_avg bigint NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_available_bytes_max bigint NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_psi_some_avg10_avg real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_psi_some_avg10_max real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_psi_full_avg10_avg real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_psi_full_avg10_max real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_psi_some_total_usec bigint NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN mem_psi_full_total_usec bigint NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN oom_kills_total bigint NULL;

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
  'runtime', 'operator_quota', 'dfx_key_state', 'dfx_key_issued', 'dfx_key_usage', 'session_wait', 'job_memory'));

REVOKE ALL ON hub.job_memory FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.job_memory TO {writer};
