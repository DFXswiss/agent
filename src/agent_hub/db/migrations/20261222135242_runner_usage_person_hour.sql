-- 20261222135242_runner_usage_person_hour: the sums of runner_usage_hour per workgroup, UTC hour and person, which the lines of the people of the runner hours read
-- requires: 20261219183000_test_vm
--
-- `runner_usage_person_hour`: per workgroup, UTC hour and person the sum of the rows of `runner_usage_hour` over its
-- kinds, recomputed from it whenever the rollup pass or its back-fill recomputes an hour of it
-- (`agent_hub.monitoring.rollup.PERSON_HOURS_FILL`, `PERSON_HOURS_RANGE`), as `runner_usage_hour_kind` is per kind; a key
-- kept with 0 there adds 0 here, so no row goes stale and none is deleted (E-66). `GET /v1/monitoring/runner-hours`
-- reads the lines of the people it shows from it, one row per hour instead of one per kind: at 90 days and four kinds
-- that read summed some 26,000 rows per request (release suites run 51039713383, 106.5 ms on staging 5067207e).
--
-- Back-fill: the existing hours are summed here once from `runner_usage_hour`; an hour the pass recomputes later is
-- summed again by the pass. The statement reads every row of `runner_usage_hour`, whose rows are bounded by the history
-- the rollup back-filled: the hours from the oldest 5-minute rollup it reached (the rollup retention, 90 days, before
-- the table began on 2026-12-15) up to the release, one row per workgroup, hour, person and kind with use. It writes a
-- quarter of them or fewer (one row per workgroup, hour and person). Measured on a work VM with 1 core and PostgreSQL 16:
-- 178 to 188 ms for the 174,720 rows of `tests/platform/hub/monitoring/test_test_vm_timing.py` (20 people, 91 days, four
-- kinds), 409 ms for three times its people (524,160 rows). The hub is stopped while the release runs `agent-hub migrate`
-- (runbooks/platform-release.md steps 4 and 5, runbooks/hub-storage.md section 8), so no request waits for this
-- statement, and the table starts equal to the per-person sums of `runner_usage_hour`. The index `runner_usage_person_hour_owner` serves the lines of the few people a chart draws: the caller's
-- workgroups and the people shown both lead it, so the window of each pair is one range of the index (with the person
-- first, the workgroups were only a filter over every workgroup of the person).

CREATE TABLE hub.runner_usage_person_hour (
  wg_id        uuid        NOT NULL,
  ts           timestamptz NOT NULL CHECK (extract(epoch FROM ts) % 3600 = 0),
  owner_id     uuid        NOT NULL,
  core_seconds numeric     NOT NULL,
  PRIMARY KEY (wg_id, ts, owner_id)
);
CREATE INDEX runner_usage_person_hour_owner ON hub.runner_usage_person_hour (wg_id, owner_id, ts) INCLUDE (core_seconds);

INSERT INTO hub.runner_usage_person_hour (wg_id, ts, owner_id, core_seconds)
  SELECT wg_id, ts, owner_id, sum(core_seconds) FROM hub.runner_usage_hour GROUP BY wg_id, ts, owner_id;

REVOKE ALL ON hub.runner_usage_person_hour FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.runner_usage_person_hour TO {writer};
