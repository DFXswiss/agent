-- 20261210092700_device_load: the load measurements of the devices and the current load score of each device
-- (ADR-819, rule E-71; 02-data-model.md sections 2.1 and 2.8, 03-api.md section 4.6.2).
--
-- Every heartbeat that carries a measurement (`cpu_use_pct` and `memory_use_pct` of its capacity) adds one row to
-- `hub.device_load`, stamped with the hub's clock at the receipt: the CPU use and the RAM use of the whole device in
-- whole percent and the score the hub computed from them (`agent_hub.scheduler.core.score`, the larger of the two).
-- The history is append-only (E-66): the grants hold neither UPDATE nor DELETE, the triggers refuse both and
-- TRUNCATE, no job prunes or rolls up a row, and the foreign key has no ON DELETE CASCADE. It starts empty: no row is
-- invented for the time before, because the order it replaces (ADR-626) stored no figure.
--
-- `hub.device.load_score` and `hub.device.load_measured_at` are a copy of the device's newest row, written in the
-- same transaction, so a placement reads no history; NULL for a device that never reported a measurement.

CREATE TABLE hub.device_load (
  device_id      uuid        NOT NULL REFERENCES hub.device (id),
  measured_at    timestamptz NOT NULL,
  cpu_use_pct    smallint    NOT NULL CHECK (cpu_use_pct BETWEEN 0 AND 100),
  memory_use_pct smallint    NOT NULL CHECK (memory_use_pct BETWEEN 0 AND 100),
  score          smallint    NOT NULL CHECK (score BETWEEN 0 AND 100),
  PRIMARY KEY (device_id, measured_at)
);

CREATE TRIGGER device_load_no_change BEFORE UPDATE OR DELETE ON hub.device_load
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER device_load_no_truncate BEFORE TRUNCATE ON hub.device_load
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.device_load ENABLE ALWAYS TRIGGER device_load_no_change;
ALTER TABLE hub.device_load ENABLE ALWAYS TRIGGER device_load_no_truncate;

REVOKE ALL ON hub.device_load FROM PUBLIC;
GRANT SELECT, INSERT ON hub.device_load TO {writer};

ALTER TABLE hub.device
  ADD COLUMN load_score       smallint    CHECK (load_score BETWEEN 0 AND 100),
  ADD COLUMN load_measured_at timestamptz,
  ADD CHECK ((load_score IS NULL) = (load_measured_at IS NULL));
