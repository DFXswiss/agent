-- 20261223013000_metric_latest_values: The newest sample of every entity also keeps the six figures the density order of the device state reads (V1, rule E-87)
-- requires: 20261219175412_metric_latest
--
-- `GET /v1/device/state` names the order of the device's running session VMs (`agent_hub.placement.density`,
-- ADR-1872). Its statement read the newest sample of every running VM and of every session on them from
-- `hub.metric_sample`: `metric_latest` gave the key, and the figures came from the raw row by its primary key. Those
-- rows lie each on a page of its own in the largest table of the hub, so the first device state after the pages left
-- the buffer cache read one page per session: 1,224 pages and 33.1 ms of 38.1 ms for 40 VMs with 600 sessions
-- (`EXPLAIN (ANALYZE, BUFFERS)` on a fresh connection, a work VM with 1 core, 2026-12-23), and the whole request took
-- 101.9 and 113.9 ms (violation V1 of docs/platform/hub-call-inventory/).
--
-- `metric_latest` now keeps the figures of the newest sample with its key: `mem_used_bytes` (a session's use),
-- `guest_mem_available_bytes`, `mem_reserve_bytes`, `load1`, `mem_psi_some_avg60` and `mem_psi_full_avg60` (a VM's
-- room, load and pressure), with the types of `hub.metric_sample`. The outbox handler of `metrics` writes them in the
-- same upsert as the key (`agent_hub.outbox.handlers_metrics.LATEST`), and an older sample replaces none of them, as it
-- replaces no key. The density statement reads only `metric_latest` (small, one row per entity) and no raw sample.
-- The new columns are in no index, so no index grows.
--
-- Back-fill: the figures of the stored newest sample of every row whose sample the raw table still holds (raw
-- retention 7 h), one join by the primary key of `metric_sample`; a row whose sample is gone keeps NULL figures, which
-- every reader judges as unmeasured, as it judged the missing raw row before. The hub is stopped while it migrates
-- (runbooks/platform-release.md steps 4 and 5), so no request waits for this statement.

ALTER TABLE hub.metric_latest
  ADD COLUMN mem_used_bytes            bigint NULL,
  ADD COLUMN guest_mem_available_bytes bigint NULL,
  ADD COLUMN mem_reserve_bytes         bigint NULL,
  ADD COLUMN load1                     real   NULL,
  ADD COLUMN mem_psi_some_avg60        real   NULL,
  ADD COLUMN mem_psi_full_avg60        real   NULL;

UPDATE hub.metric_latest l
  SET mem_used_bytes = m.mem_used_bytes,
      guest_mem_available_bytes = m.guest_mem_available_bytes,
      mem_reserve_bytes = m.mem_reserve_bytes,
      load1 = m.load1,
      mem_psi_some_avg60 = m.mem_psi_some_avg60,
      mem_psi_full_avg60 = m.mem_psi_full_avg60
  FROM hub.metric_sample m
  WHERE m.entity_kind = l.entity_kind AND m.entity_id = l.entity_id AND m.ts = l.ts;
