-- 20261230102058_measuring_nights: the nights a measured repository got no measuring run, with the reason (ADR-2852)
-- requires: 20261226105500_measuring_runs
--
-- `hub.measuring_night` is one row per measured repository and night (the calendar day in Europe/Zurich). The job
-- `measuring.night` opens the row of the coming night, so that a night in which the hub never ran is found by its open
-- row afterwards, and closes it (`closed_at`) once the window of the night has passed. `reason` is set when the night
-- closes without a run, and only then; `waits` is what the last pass within the window found while no run could start.
--
-- The hub deletes no row (rule E-66) and keeps every overwritten one. Additive: the previous hub code neither reads nor
-- writes the new table.

CREATE TABLE hub.measuring_night (
  id         uuid        PRIMARY KEY,
  org_id     uuid        NOT NULL,
  repo_id    uuid        NOT NULL REFERENCES hub.core_repo (id),
  night      date        NOT NULL,
  waits      text        CHECK (waits IN ('no_task', 'run_under_way', 'not_read', 'lists_not_read', 'lists_moved',
                                          'start_failed', 'no_pass')),
  reason     text        CHECK (reason IN ('no_task', 'run_under_way', 'not_read', 'lists_not_read', 'lists_moved',
                                           'start_failed', 'no_pass')),
  closed_at  timestamptz,
  CONSTRAINT measuring_night_closed CHECK (reason IS NULL OR closed_at IS NOT NULL)
);
CREATE UNIQUE INDEX measuring_night_once ON hub.measuring_night (repo_id, night);
CREATE INDEX measuring_night_open ON hub.measuring_night (repo_id) WHERE closed_at IS NULL;
-- the newest nights without a run of an organization, for its page
CREATE INDEX measuring_night_silent ON hub.measuring_night (org_id, night DESC, id DESC) WHERE reason IS NOT NULL;

CREATE TRIGGER measuring_night_history AFTER UPDATE OR DELETE ON hub.measuring_night
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');

REVOKE ALL ON hub.measuring_night FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.measuring_night TO {writer};
