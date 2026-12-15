-- 20261215032233_runner_usage: the per-person runner usage of the capacity charts kept per work entity and per two-hour bucket by the rollup pass, so a request reads rows per person and bucket
-- requires: 20261214230136_device_capacity_step
--
-- `GET /v1/monitoring/runner-usage` (08-monitoring.md section 6.3) read every session of the caller's workgroups and
-- looked up each one's samples: its cost grew with every session of the workgroups (Review 2 of #1234, defect 1).
-- These four tables let it read rows per person and bucket instead (`agent_hub.monitoring.capacity.measured`):
--
-- `runner_usage_entity`: one row per session or work VM that measured CPU, with the session it counts for, that
-- session's owner and workgroup (fixed with the session) and the first and the last 5-minute bucket in which its rollup
-- holds a CPU value. How many sessions and work VMs of a person measured CPU in a window follows from these two times
-- (and, only for one that measured before and after the window, a look at its rollups inside it).
--
-- `runner_usage_2h`: per workgroup, two-hour bucket (a multiple of 7200 s since the epoch), owner and kind the sums of
-- `metric_rollup_2h.cpu_core_seconds` (numeric, exact) and `cpu_seconds` of its sessions and work VMs, so a window
-- summed from here equals the same window summed per entity.
--
-- The rollup pass (`agent_hub.monitoring.rollup.roll_up`) keeps all four in the same transaction as the rollups, for every
-- bucket a received sample touches, and back-fills the history in bounded steps backwards
-- (`metric_rollup_cursor.usage_before`: null before the first step, then the start of the oldest back-filled two-hour
-- bucket, the epoch once nothing older is left); a reader uses them only from that bound on (derived, rule E-66 class
-- 3c). No job deletes a row.

CREATE TABLE hub.runner_usage_entity (
  entity_kind text        NOT NULL CHECK (entity_kind IN ('session', 'workvm')),
  entity_id   text        NOT NULL,
  session_id  uuid        NOT NULL,
  owner_id    uuid        NOT NULL,
  wg_id       uuid        NOT NULL,
  first_at    timestamptz NOT NULL,
  last_at     timestamptz NOT NULL,
  PRIMARY KEY (entity_kind, entity_id),
  CHECK (first_at <= last_at)
);
CREATE INDEX runner_usage_entity_window ON hub.runner_usage_entity (wg_id, last_at)
  INCLUDE (first_at, owner_id, entity_kind);
CREATE INDEX runner_usage_entity_first ON hub.runner_usage_entity (wg_id, first_at) INCLUDE (owner_id, entity_kind);
CREATE INDEX runner_usage_entity_session ON hub.runner_usage_entity (session_id);

REVOKE ALL ON hub.runner_usage_entity FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.runner_usage_entity TO {writer};

-- `runner_usage_last`: per workgroup, UTC day, owner and kind how many entities of `runner_usage_entity` have their
-- last measured bucket on that day (moved with it by the pass, so a row may hold 0): how many measured since a moment
-- is the sum over the days after it and the entities of its own day.
CREATE TABLE hub.runner_usage_last (
  wg_id       uuid    NOT NULL,
  day         date    NOT NULL,
  owner_id    uuid    NOT NULL,
  entity_kind text    NOT NULL CHECK (entity_kind IN ('session', 'workvm')),
  entities    integer NOT NULL,
  PRIMARY KEY (wg_id, day, owner_id, entity_kind)
);

REVOKE ALL ON hub.runner_usage_last FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.runner_usage_last TO {writer};

CREATE TABLE hub.runner_usage_2h (
  wg_id        uuid        NOT NULL,
  ts           timestamptz NOT NULL CHECK (extract(epoch FROM ts) % 7200 = 0),
  owner_id     uuid        NOT NULL,
  entity_kind  text        NOT NULL CHECK (entity_kind IN ('session', 'workvm')),
  core_seconds numeric     NULL,
  cpu_seconds  bigint      NOT NULL,
  PRIMARY KEY (wg_id, ts, owner_id, entity_kind)
);
-- the rows of a day, which the pass sums into `runner_usage_day`
CREATE INDEX runner_usage_2h_ts ON hub.runner_usage_2h (ts);

REVOKE ALL ON hub.runner_usage_2h FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.runner_usage_2h TO {writer};

-- `runner_usage_day`: the same sums per UTC day, recomputed from the twelve two-hour rows of the day whenever one of
-- them changes, so a long window reads a row per person and day and the two-hour rows only at its edges.
CREATE TABLE hub.runner_usage_day (
  wg_id        uuid    NOT NULL,
  day          date    NOT NULL,
  owner_id     uuid    NOT NULL,
  entity_kind  text    NOT NULL CHECK (entity_kind IN ('session', 'workvm')),
  core_seconds numeric NULL,
  cpu_seconds  bigint  NOT NULL,
  PRIMARY KEY (wg_id, day, owner_id, entity_kind)
);

REVOKE ALL ON hub.runner_usage_day FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.runner_usage_day TO {writer};

-- the rows of a two-hour bucket, which the pass sums per person when a sample touches it
CREATE INDEX metric_rollup_2h_ts ON hub.metric_rollup_2h (ts);

ALTER TABLE hub.metric_rollup_cursor ADD COLUMN usage_before timestamptz NULL;
