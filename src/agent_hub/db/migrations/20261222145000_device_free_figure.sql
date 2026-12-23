-- 20261222145000_device_free_figure: the free capacity of every device with each load measurement (ADR-2020 D-2020-15)
-- requires: 20261210092700_device_load
--
-- The owner's change of E-71 of 2026-12-22: the Agent API knows how free every device is, the disk included. With
-- every heartbeat that carries a load measurement the hub computes, in the transaction of the score
-- (`agent_hub.stream.presence.record_load`, `agent_hub.scheduler.core.free_share`), the smallest of three free shares
-- of the whole device, each clamped to 0..1 and kept in thousandths: CPU `1 - cpu_use_pct / 100`, memory
-- `1 - memory_use_pct / 100`, and disk the room a new session VM may still be promised in the container (measured free
-- space less the growth of every disk less the hub's reservations on the device) divided by the container's size the
-- device reports (`disk_container_size_mib`).
--
-- `hub.device_load` gets the figure (`free_milli`), the resource that binds it (`free_binding`: cpu, memory or disk)
-- and the three shares; `hub.device` the copy of the newest one (`free_milli`, `free_binding`), written with
-- `load_score` and `load_measured_at`. All are nullable: the rows from before this migration have no figure, and a
-- device that reports no disk figures or no container size has none (the disk share and the figure NULL); the hub never
-- falls back to another figure.
--
-- The history stays append-only (E-66): its triggers and grants are unchanged and no existing row is written. Its
-- checks are added NOT VALID, as in 0010: every existing row holds NULL in the new columns and so satisfies them, new
-- rows are checked, and the history, which grows by one row per device and 15 seconds, is not scanned under the lock
-- of the change. A new nullable column without a default changes no row.

ALTER TABLE hub.device_load
  ADD COLUMN free_milli        smallint,
  ADD COLUMN free_binding      text,
  ADD COLUMN free_cpu_milli    smallint,
  ADD COLUMN free_memory_milli smallint,
  ADD COLUMN free_disk_milli   smallint;

ALTER TABLE hub.device_load
  ADD CONSTRAINT device_load_free_milli CHECK (free_milli BETWEEN 0 AND 1000) NOT VALID,
  ADD CONSTRAINT device_load_free_binding CHECK (free_binding IN ('cpu', 'memory', 'disk')) NOT VALID,
  ADD CONSTRAINT device_load_free_shares CHECK (free_cpu_milli BETWEEN 0 AND 1000
    AND free_memory_milli BETWEEN 0 AND 1000 AND free_disk_milli BETWEEN 0 AND 1000) NOT VALID,
  ADD CONSTRAINT device_load_free_known CHECK ((free_milli IS NULL) = (free_binding IS NULL)
    AND (free_milli IS NULL) = (free_disk_milli IS NULL)
    AND (free_cpu_milli IS NULL) = (free_memory_milli IS NULL)
    AND (free_disk_milli IS NULL OR free_cpu_milli IS NOT NULL)) NOT VALID;

ALTER TABLE hub.device
  ADD COLUMN free_milli   smallint CHECK (free_milli BETWEEN 0 AND 1000),
  ADD COLUMN free_binding text CHECK (free_binding IN ('cpu', 'memory', 'disk')),
  ADD CHECK ((free_milli IS NULL) = (free_binding IS NULL));
