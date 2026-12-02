-- 0067_cpu_health: CPU health of every VM and the load of every runner device (CPU-HEALTH, DEVICE-LOAD; agent
-- docs/platform/spec/08-monitoring.md sections 1, 4 and 6, 02-data-model.md section 2.8).
--
-- Samples of a workgroup VM or work VM carry what the runner measured inside the guest: the busy share of its vCPUs
-- (`cpu_busy_ratio`, 0..1, NULL on the first sample of a VM), the CPU pressure (PSI `some` line: `avg10` as a ratio and
-- its stall time in microseconds as a counter), the 1-minute load, the vCPUs and `cpu_probe` (`ok`, or `unavailable`
-- when the VM did not answer in time: every CPU value is then NULL); and what the VM holds on the device
-- (`host_mem_bytes`, `host_cpu_ratio`); a work VM sample what runs in it now (`job_id` of a command, `job_kind`,
-- `job_started_at`; no command text). A device sample carries `device_load`: the split of its RAM and cores (a JSON
-- object of numbers, `contracts/outbox/objects.json#/$defs/device_load`). The 5-minute rollups keep the gauges as
-- average and maximum and the counter as its newest value; the device load and the host values are read from the raw
-- samples only (the device load page shows the newest sample).
--
-- Every change is additive; the previous hub code starts on this schema (the new columns are NULL).

ALTER TABLE hub.metric_sample ADD COLUMN cpu_busy_ratio real NULL CHECK (cpu_busy_ratio BETWEEN 0 AND 1);
ALTER TABLE hub.metric_sample ADD COLUMN cpu_psi_some_avg10 real NULL CHECK (cpu_psi_some_avg10 BETWEEN 0 AND 1);
ALTER TABLE hub.metric_sample ADD COLUMN cpu_psi_some_total_usec bigint NULL CHECK (cpu_psi_some_total_usec >= 0);
ALTER TABLE hub.metric_sample ADD COLUMN load1 real NULL CHECK (load1 >= 0);
ALTER TABLE hub.metric_sample ADD COLUMN vcpus integer NULL CHECK (vcpus BETWEEN 1 AND 1024);
ALTER TABLE hub.metric_sample ADD COLUMN cpu_probe text NULL CHECK (cpu_probe IN ('ok', 'unavailable'));
ALTER TABLE hub.metric_sample ADD COLUMN host_mem_bytes bigint NULL CHECK (host_mem_bytes >= 0);
ALTER TABLE hub.metric_sample ADD COLUMN host_cpu_ratio real NULL CHECK (host_cpu_ratio >= 0);
ALTER TABLE hub.metric_sample ADD COLUMN device_load jsonb NULL CHECK (jsonb_typeof(device_load) = 'object');
ALTER TABLE hub.metric_sample ADD COLUMN job_id text NULL CHECK (job_id ~ '^j-[0-9a-f]{{12}}$');
ALTER TABLE hub.metric_sample ADD COLUMN job_kind text NULL CHECK (job_kind IN ('exec', 'browse', 'test', 'ci', 'unknown'));
ALTER TABLE hub.metric_sample ADD COLUMN job_started_at timestamptz NULL;

ALTER TABLE hub.metric_rollup ADD COLUMN cpu_busy_ratio_avg real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN cpu_busy_ratio_max real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN cpu_psi_some_avg10_avg real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN cpu_psi_some_avg10_max real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN load1_avg real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN load1_max real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN vcpus_avg real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN vcpus_max real NULL;
ALTER TABLE hub.metric_rollup ADD COLUMN cpu_psi_some_total_usec bigint NULL;
