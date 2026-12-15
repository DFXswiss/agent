-- 20261215132200_runner_usage_hour: the measured runner capacity per hour, person and kind (Claude sessions, Ubuntu VMs, CI) for the hourly charts of the device capacity, and the CI VMs the hub knows
-- requires: 20261215032233_runner_usage
--
-- The two hourly bar charts of the used device capacity (08-monitoring.md section 6.3a, ADR-1291) read
-- `GET /v1/monitoring/runner-hours`: per hour the measured core-seconds of the sessions and work VMs of the caller's
-- workgroups, split per person and per kind. Read per entity and 5-minute rollup, a 90-day window would read every
-- rollup row of the organization; these tables let the route read a bounded number of rows per hour.
--
-- `ci_vm`: every work VM the hub knows to be a CI VM (16-ci-runners.md section 17): the runner samples a CI VM as a
-- work VM (`entity_kind` `workvm`, the session that created the pull request), and only its `runtime` items name it a
-- CI VM (`vm_kind` `ci`, every `TICK_S` of the meter), which the handler of `runtime` counts in `reservation_counter`.
-- Each rollup pass adds the CI VMs of that counter it does not know yet (`agent_hub.monitoring.rollup.CI_VMS_FILL`, by
-- the partial index `reservation_counter_ci`), with the session that bore it - the session that created the pull
-- request, by which the export of an org takes the row - and `recorded_at`, the start of that pass: the same pass
-- recomputes every hour of the VM's rollups, so a CI VM known after its samples moves to CI however late its `runtime`
-- item arrives. The handler of `runtime` itself does nothing more. One row per VM ID and session: a VM ID is random, so a
-- later CI VM of another session that drew the ID of an earlier one is recorded as well. Back-fill: every VM and session
-- the counter holds with `vm_kind` `ci` at this migration (`recorded_at` the epoch: the back-fill of the hours below counts them as CI from the start).
--
-- `runner_usage_hour`: per workgroup, UTC hour (a multiple of 3600 s since the epoch), owner and kind (`session`, a
-- work VM `workvm`, a CI VM `ci`) the sum of the core-seconds of the 5-minute rollups (`metric_rollup`, the term
-- `cpu_core_seconds` of `agent_hub.monitoring.rollup.COARSE_TERMS`, numeric and exact), with the owner and workgroup of
-- each entity from `runner_usage_entity`; so an hour sums exactly what the two-hour sums of `runner_usage_2h` hold for
-- it. The rollup pass recomputes every hour a received sample or a newly recorded CI VM touches in the transaction of
-- the rollups; a row whose entity left the hour or changed its kind keeps its key with 0, so no row is deleted (E-66).
-- It back-fills the history in bounded steps backwards (`metric_rollup_cursor.hours_before`: null before the first
-- step, then the start of the oldest back-filled hour, the epoch once nothing older is left), never below the bound the
-- entities are complete from (`usage_before`); a reader uses the rows only from that bound on.
--
-- `runner_usage_hour_kind` and `runner_usage_person_day`: the sums of `runner_usage_hour` per workgroup, hour and kind,
-- and per workgroup, UTC day and person, recomputed from it whenever the pass recomputes an hour of theirs (a key kept
-- with 0 there adds 0 here), so the split by kind, the hours' totals and who used most in a window read a bounded
-- number of rows, whatever the number of people.

CREATE TABLE hub.ci_vm (
  vm_id       text        NOT NULL CHECK (char_length(vm_id) BETWEEN 1 AND 63),
  session_id  uuid        NOT NULL,
  recorded_at timestamptz NOT NULL DEFAULT now(),
  -- a VM ID is random: a later CI VM of another session that drew the same ID is a row of its own
  PRIMARY KEY (vm_id, session_id)
);
CREATE INDEX ci_vm_session ON hub.ci_vm (session_id);
-- the CI VMs recorded since the last pass, whose hours the pass recomputes
CREATE INDEX ci_vm_recorded ON hub.ci_vm (recorded_at);
-- the rows of the CI VMs in the counter, which the pass reads for new CI VMs
CREATE INDEX reservation_counter_ci ON hub.reservation_counter (vm_id) INCLUDE (session_id) WHERE vm_kind = 'ci';

INSERT INTO hub.ci_vm (vm_id, session_id, recorded_at)
  SELECT DISTINCT vm_id, session_id, '1970-01-01T00:00:00Z'::timestamptz FROM hub.reservation_counter
  WHERE vm_kind = 'ci'
  ON CONFLICT (vm_id, session_id) DO NOTHING;

REVOKE ALL ON hub.ci_vm FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.ci_vm TO {writer};

CREATE TABLE hub.runner_usage_hour (
  wg_id        uuid        NOT NULL,
  ts           timestamptz NOT NULL CHECK (extract(epoch FROM ts) % 3600 = 0),
  owner_id     uuid        NOT NULL,
  kind         text        NOT NULL CHECK (kind IN ('session', 'workvm', 'ci')),
  core_seconds numeric     NOT NULL,
  PRIMARY KEY (wg_id, ts, owner_id, kind)
);
-- the rows of an hour, which the pass recomputes when a sample touches it
CREATE INDEX runner_usage_hour_ts ON hub.runner_usage_hour (ts);
-- the hours of the few people a chart draws a line for
CREATE INDEX runner_usage_hour_owner ON hub.runner_usage_hour (owner_id, wg_id, ts) INCLUDE (core_seconds);

REVOKE ALL ON hub.runner_usage_hour FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.runner_usage_hour TO {writer};

CREATE TABLE hub.runner_usage_hour_kind (
  wg_id        uuid        NOT NULL,
  ts           timestamptz NOT NULL CHECK (extract(epoch FROM ts) % 3600 = 0),
  kind         text        NOT NULL CHECK (kind IN ('session', 'workvm', 'ci')),
  core_seconds numeric     NOT NULL,
  PRIMARY KEY (wg_id, ts, kind)
);

REVOKE ALL ON hub.runner_usage_hour_kind FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.runner_usage_hour_kind TO {writer};

CREATE TABLE hub.runner_usage_person_day (
  wg_id        uuid    NOT NULL,
  day          date    NOT NULL,
  owner_id     uuid    NOT NULL,
  core_seconds numeric NOT NULL,
  PRIMARY KEY (wg_id, day, owner_id)
);

REVOKE ALL ON hub.runner_usage_person_day FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.runner_usage_person_day TO {writer};

ALTER TABLE hub.metric_rollup_cursor ADD COLUMN hours_before timestamptz NULL;
