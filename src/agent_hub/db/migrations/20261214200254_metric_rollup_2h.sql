-- 20261214200254_metric_rollup_2h: two-hour rollups of the device, session and work VM samples for the long ranges of the capacity charts (08-monitoring.md section 6.3), filled and back-filled by the rollup pass
-- requires: 0070_task_consumption
--
-- `metric_rollup_2h`: one row per device, session or work VM and two-hour bucket (a multiple of 7200 s since the
-- epoch) that has 5-minute rollups. It holds sums, never averages, so the figures of a window built from these rows
-- equal those built from the 5-minute rollups exactly (`agent_hub.monitoring.capacity`): per gauge the samples that
-- measured it and the sum of each 5-minute average times its samples, in `numeric` (exact, so the order of adding
-- does not matter), and for the runner usage the CPU seconds and core-seconds of ADR-477 section 2 (each 5-minute
-- bucket covers 15 s per sample, at most 300 s). `device_id` is the device of the newest 5-minute rollup, the export
-- key like that of `metric_rollup`.
--
-- The rollup pass (`agent_hub.monitoring.rollup.roll_up`) recomputes in the same transaction every two-hour bucket
-- that a sample received since its cursor touches, from the 5-minute rollups of the bucket; a row is replaced only by
-- its own recomputation (derived, rule E-66 class 3c). The history before this migration is back-filled by the same
-- pass in bounded steps backwards from the bucket after its first run (`metric_rollup_cursor.coarse_before`: null
-- before the first step, then the start of the oldest back-filled bucket, the epoch once nothing older is left); a
-- reader uses these rows only from that bound on. No job deletes a row.

CREATE TABLE hub.metric_rollup_2h (
  entity_kind       text        NOT NULL CHECK (entity_kind IN ('device', 'session', 'workvm')),
  entity_id         text        NOT NULL,
  ts                timestamptz NOT NULL CHECK (extract(epoch FROM ts) % 7200 = 0),
  device_id         uuid        NOT NULL,
  samples           bigint      NOT NULL CHECK (samples >= 1),
  cpu_samples       bigint      NOT NULL CHECK (cpu_samples >= 0),
  cpu_sum           numeric     NULL,
  mem_used_samples  bigint      NOT NULL CHECK (mem_used_samples >= 0),
  mem_used_sum      numeric     NULL,
  mem_limit_samples bigint      NOT NULL CHECK (mem_limit_samples >= 0),
  mem_limit_sum     numeric     NULL,
  cpu_seconds       bigint      NOT NULL CHECK (cpu_seconds >= 0),
  cpu_core_seconds  numeric     NULL,
  PRIMARY KEY (entity_kind, entity_id, ts)
);

REVOKE ALL ON hub.metric_rollup_2h FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.metric_rollup_2h TO {writer};

ALTER TABLE hub.metric_rollup_cursor ADD COLUMN coarse_before timestamptz NULL;
