-- 0064_sample_vm_values: the size of a VM or work VM and the memory inside it (02-data-model.md section 2.8,
-- 03-api.md section 4.11, 08-monitoring.md section 1.1).
--
-- `metric_sample.cpus` holds the configured vCPUs a runner reports with the sample of a workgroup VM or a work VM; the
-- platform overview (`GET /v1/platform/fleet`) shows them as the size of a work VM, which has no other row at the hub.
--
-- The memory inside a VM, which the host value (the footprint of the VZ process) cannot show: `guest_mem_total_bytes`
-- and `guest_mem_available_bytes` (MemTotal and MemAvailable inside the VM), `mem_reserve_bytes` (what the VM keeps
-- free, the placement's reserve), `swap_total_bytes`, the memory pressure (PSI `some`/`full`, averaged over 10 and 60 s,
-- percent), `oom_kills` (processes the VM's kernel ended for lack of memory since boot), the light `mem_state`
-- (`ok`, `tight`, `full`) and `mem_alarms` (`reserve`, `pressure`, `oom`).
--
-- NULL for every other entity and for a runner that does not send them. Additive: the previous hub code starts on this
-- schema and ignores the new columns (nullable columns without a default rewrite nothing).

ALTER TABLE hub.metric_sample
  ADD COLUMN cpus smallint NULL CHECK (cpus > 0),
  ADD COLUMN guest_mem_total_bytes bigint NULL CHECK (guest_mem_total_bytes >= 0),
  ADD COLUMN guest_mem_available_bytes bigint NULL CHECK (guest_mem_available_bytes >= 0),
  ADD COLUMN mem_reserve_bytes bigint NULL CHECK (mem_reserve_bytes >= 0),
  ADD COLUMN swap_total_bytes bigint NULL CHECK (swap_total_bytes >= 0),
  ADD COLUMN mem_psi_some_avg10 real NULL CHECK (mem_psi_some_avg10 BETWEEN 0 AND 100),
  ADD COLUMN mem_psi_some_avg60 real NULL CHECK (mem_psi_some_avg60 BETWEEN 0 AND 100),
  ADD COLUMN mem_psi_full_avg10 real NULL CHECK (mem_psi_full_avg10 BETWEEN 0 AND 100),
  ADD COLUMN mem_psi_full_avg60 real NULL CHECK (mem_psi_full_avg60 BETWEEN 0 AND 100),
  ADD COLUMN oom_kills bigint NULL CHECK (oom_kills >= 0),
  ADD COLUMN mem_state text NULL CHECK (mem_state IN ('ok', 'tight', 'full')),
  ADD COLUMN mem_alarms text[] NULL CHECK (mem_alarms <@ ARRAY['reserve', 'pressure', 'oom']::text[]);
