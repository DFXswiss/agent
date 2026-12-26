-- 20261226213000_fleet_steps: the load of every runner device and of the whole platform per step of the fleet's charts, computed once by a background pass (ADR-3035)
-- requires: 20261222145000_device_free_figure
--
-- `fleet_device_step`: one row per device, step length (300, 1800, 7200, 21600 s, the steps of the ranges of the
-- capacity charts) and step (a multiple of the length since the epoch) in which the device reported a load measurement
-- (`hub.device_load`). It holds the sums the series of the device's page divides when it is read: how many
-- measurements and how many of them carried a free figure, the sums of their CPU and memory use in percent, of the use
-- of the disk share (1000 - free_disk_milli) and of the load figure (1000 - free_milli) in thousandths, and the CPU
-- cores the device reported when the step was computed (NULL when it reports none).
--
-- `fleet_platform_step`: one row per step length and step: how many runner devices reported a measurement, how many of
-- them had a figure and known cores (`measured`), their cores, the sum of each measured device's averaged load figure
-- in thousandths times its cores (`use_core_milli`; the load of the platform is that sum over the cores), and the CPU
-- core-seconds the sessions and work VMs measured in the step (`core_seconds`, the term of the runner usage, ADR-477;
-- NULL when none measured CPU). The central executor's hosts are no runner devices and count for neither table.
--
-- The pass (`agent_hub.platform.fleet_steps`, job `monitoring.fleet_steps` every 300 s) recomputes the steps of the
-- last hour each time and back-fills the history in bounded steps backwards (`fleet_step_cursor`). A row is replaced
-- only by its own recomputation from the measurements, which stay in the append-only `hub.device_load` (derived,
-- E-66 class 3c); no job deletes a row.

CREATE TABLE hub.fleet_device_step (
  device_id          uuid        NOT NULL,
  step               integer     NOT NULL CHECK (step IN (300, 1800, 7200, 21600)),
  ts                 timestamptz NOT NULL CHECK (extract(epoch FROM ts) % step = 0),
  measurements       integer     NOT NULL CHECK (measurements > 0),
  figures            integer     NOT NULL CHECK (figures BETWEEN 0 AND measurements),
  cpu_use_sum        bigint      NOT NULL CHECK (cpu_use_sum >= 0),
  memory_use_sum     bigint      NOT NULL CHECK (memory_use_sum >= 0),
  disk_use_milli_sum bigint      NOT NULL CHECK (disk_use_milli_sum >= 0),
  use_milli_sum      bigint      NOT NULL CHECK (use_milli_sum >= 0),
  cores              integer     NULL CHECK (cores > 0),
  PRIMARY KEY (device_id, step, ts)
);

-- the pass sums the longer steps and the platform's from the steps of all devices of a span: by step and time
CREATE INDEX fleet_device_step_ts ON hub.fleet_device_step (step, ts);

REVOKE ALL ON hub.fleet_device_step FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.fleet_device_step TO {writer};

CREATE TABLE hub.fleet_platform_step (
  step           integer     NOT NULL CHECK (step IN (300, 1800, 7200, 21600)),
  ts             timestamptz NOT NULL CHECK (extract(epoch FROM ts) % step = 0),
  devices        integer     NOT NULL CHECK (devices >= 0),
  measured       integer     NOT NULL CHECK (measured BETWEEN 0 AND devices),
  cores          integer     NOT NULL CHECK (cores >= 0),
  use_core_milli numeric     NOT NULL CHECK (use_core_milli >= 0),
  core_seconds   numeric     NULL CHECK (core_seconds >= 0),
  PRIMARY KEY (step, ts)
);

REVOKE ALL ON hub.fleet_platform_step FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.fleet_platform_step TO {writer};

-- `computed_through`: the end of the newest 300-s step the pass computed (NULL before its first pass);
-- `backfill_before`: the start of the oldest step the back-fill computed (NULL before its first step, then moving
-- backwards to the oldest measurement within 90 days, where it stops).
CREATE TABLE hub.fleet_step_cursor (
  id               smallint    PRIMARY KEY CHECK (id = 1),
  computed_through timestamptz NULL,
  backfill_before  timestamptz NULL,
  backfill_done    boolean     NOT NULL DEFAULT false
);

INSERT INTO hub.fleet_step_cursor (id) VALUES (1);

REVOKE ALL ON hub.fleet_step_cursor FROM PUBLIC;
GRANT SELECT, UPDATE ON hub.fleet_step_cursor TO {writer};
