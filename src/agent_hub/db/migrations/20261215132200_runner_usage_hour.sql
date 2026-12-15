-- 20261215132200_runner_usage_hour: the measured runner capacity per hour, person and kind (Claude sessions, Ubuntu VMs, CI) for the hourly charts of the device capacity, and the CI VMs the hub knows
-- requires: 20261215032233_runner_usage
--
-- The two hourly bar charts of the used device capacity (08-monitoring.md section 6.3a, ADR-1291) read
-- `GET /v1/monitoring/runner-hours`: per hour the measured core-seconds of the sessions and work VMs of the caller's
-- workgroups, split per person and per kind. Read per entity and 5-minute rollup, a 90-day window would read every
-- rollup row of the organization; these tables let the route read one row per workgroup, hour, person and kind.
--
-- `ci_vm`: every work VM the hub knows to be a CI VM (16-ci-runners.md section 17): the runner samples a CI VM as a
-- work VM (`entity_kind` `workvm`, the session that created the pull request), and only its `runtime` items name it a
-- CI VM (`vm_kind` `ci`, every `TICK_S` of the meter). The handler of `runtime` adds the VM here at its first such item,
-- with the session that bore it - the session that created the pull request, by which the export of an org takes the
-- row (`agent_hub.consumption.outbox.record_reservation`). Back-fill: every VM `reservation_counter` holds with
-- `vm_kind` `ci` - the same items, recorded before this migration (`seen_at` NULL: the time of that first item is not
-- kept).
--
-- `runner_usage_hour`: per workgroup, UTC hour (a multiple of 3600 s since the epoch), owner and kind (`session`, a
-- work VM `workvm`, a CI VM `ci`) the sum of the core-seconds of the 5-minute rollups (`metric_rollup`, the term
-- `cpu_core_seconds` of `agent_hub.monitoring.rollup.COARSE_TERMS`, numeric and exact), with the owner and workgroup of
-- each entity from `runner_usage_entity`; so an hour sums exactly what the two-hour sums of `runner_usage_2h` hold for
-- it. The rollup pass recomputes every hour a received sample touches in the transaction of the rollups; a row whose
-- entity left the hour or changed its kind (a CI VM known after its first samples) keeps its key with 0, so no row is
-- deleted (E-66). It back-fills the history in bounded steps backwards (`metric_rollup_cursor.hours_before`: null
-- before the first step, then the start of the oldest back-filled hour, the epoch once nothing older is left), never
-- below the bound the entities are complete from (`usage_before`); a reader uses the rows only from that bound on.

CREATE TABLE hub.ci_vm (
  vm_id      text        PRIMARY KEY CHECK (char_length(vm_id) BETWEEN 1 AND 63),
  session_id uuid        NULL,
  seen_at    timestamptz NULL
);
CREATE INDEX ci_vm_session ON hub.ci_vm (session_id);

INSERT INTO hub.ci_vm (vm_id, session_id)
  SELECT DISTINCT ON (vm_id) vm_id, session_id FROM hub.reservation_counter WHERE vm_kind = 'ci'
  ORDER BY vm_id, session_id
  ON CONFLICT (vm_id) DO NOTHING;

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

-- `runner_usage_hour_kind`: the same sums per workgroup, UTC hour and kind, summed over the people of
-- `runner_usage_hour` whenever the pass recomputes an hour, so the split by kind and the hours' totals read a row per
-- workgroup, hour and kind, whatever the number of people.
CREATE TABLE hub.runner_usage_hour_kind (
  wg_id        uuid        NOT NULL,
  ts           timestamptz NOT NULL CHECK (extract(epoch FROM ts) % 3600 = 0),
  kind         text        NOT NULL CHECK (kind IN ('session', 'workvm', 'ci')),
  core_seconds numeric     NOT NULL,
  PRIMARY KEY (wg_id, ts, kind)
);

REVOKE ALL ON hub.runner_usage_hour_kind FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.runner_usage_hour_kind TO {writer};

ALTER TABLE hub.metric_rollup_cursor ADD COLUMN hours_before timestamptz NULL;
