-- 20261214230136_device_capacity_step: the averaged CPU and memory of every device per step of the capacity chart, computed once from its 5-minute rollups by the rollup pass
-- requires: 20261214200254_metric_rollup_2h
--
-- `device_capacity_step`: one row per device, step length and step (a multiple of the length since the epoch) in which
-- the device has 5-minute rollups, for the steps of the free capacity chart that are read from the rollups: 300 s
-- (`24h`), 1800 s (`7d`) and 21600 s (`90d`); `30d` reads the two-hour rollups. A row holds the device's `cpu_ratio`,
-- `mem_used_bytes` and `mem_limit_bytes` averaged over the step exactly as the chart computes them from the 5-minute
-- rollups (the sum of each average times its samples over the samples, in `numeric`, then `float8`;
-- `agent_hub.monitoring.capacity`), so a step read from here equals the step computed there, bit for bit.
--
-- The rollup pass (`agent_hub.monitoring.rollup.roll_up`) recomputes in the same transaction every step that a sample
-- received since its cursor touches; a row is replaced only by its own recomputation while all its 5-minute rollups are
-- in the live table (derived, rule E-66 class 3c). The history before this migration is back-filled by the same pass
-- in bounded steps backwards (`metric_rollup_cursor.steps_before`: null before the first step, then the start of the
-- oldest back-filled 21600-s step, the epoch once nothing older is left); a reader uses these rows only from that bound
-- on. No job deletes a row.

CREATE TABLE hub.device_capacity_step (
  device_id       uuid             NOT NULL,
  step            integer          NOT NULL CHECK (step IN (300, 1800, 21600)),
  ts              timestamptz      NOT NULL CHECK (extract(epoch FROM ts) % step = 0),
  cpu_ratio       double precision NULL,
  mem_used_bytes  double precision NULL,
  mem_limit_bytes double precision NULL,
  PRIMARY KEY (device_id, step, ts)
);

REVOKE ALL ON hub.device_capacity_step FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.device_capacity_step TO {writer};

ALTER TABLE hub.metric_rollup_cursor ADD COLUMN steps_before timestamptz NULL;
