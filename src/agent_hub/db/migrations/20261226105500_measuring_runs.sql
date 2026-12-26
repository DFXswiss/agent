-- 20261226105500_measuring_runs: the measuring runs of develop, their VMs and the rows they renew (ADR-2852)
-- requires: 20261210092540_row_history
-- requires: 20261214110324_core_pulls
--
-- `hub.measuring_run` is one run of a core repository: every test run and every endpoint of its two lists, measured at
-- one fixed commit of develop (`head`). `night` is the calendar night in Europe/Zurich the hub's clock started it for,
-- `started_by` the person who started it by hand; exactly one of them. `measuring_run_active` holds at most one run
-- that has not ended per repository, `measuring_run_night` at most one per repository and night, whatever becomes of
-- it. `commit_sha` and `number` are the commit and the pull request the hub wrote for it.
--
-- `hub.measuring_job` is one VM of a run: `list` reads the two lists at the commit, `test` starts one test run, `time`
-- measures endpoints, `enter` enters the results with the repository's own scripts. `attempts` counts its placements:
-- a VM the platform lost is placed once more, a second loss leaves the job `unfinished`. `seconds` is the time the list
-- names for it (the longest is placed first).
--
-- `hub.measuring_row` is one row of a list the run renews. `report` is the line the repository's own script printed
-- for it, kept as soon as it is there, so a restart of the hub loses no finished row; `verdict` is `fail` for a red
-- test run and for an endpoint over 100 ms. A row without a report when the run ends was not finished.
--
-- The hub deletes no row (rule E-66) and keeps every overwritten one. Additive: the previous hub code neither reads nor
-- writes the new tables.

CREATE TABLE hub.measuring_run (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  repo_id     uuid        NOT NULL REFERENCES hub.core_repo (id),
  head        text        NOT NULL CHECK (head ~ '^[0-9a-f]{{40}}$'),
  night       date,
  started_by  uuid,
  state       text        NOT NULL CHECK (state IN ('listing', 'measuring', 'entering', 'publishing', 'done', 'failed',
                                                    'stopped')),
  reason      text        CHECK (reason ~ '^[a-z][a-z0-9_]{{0,63}}$'),
  stopped_by  uuid,
  commit_sha  text        CHECK (commit_sha ~ '^[0-9a-f]{{40}}$'),
  number      integer     CHECK (number > 0),
  created_at  timestamptz NOT NULL,
  ended_at    timestamptz,
  CONSTRAINT measuring_run_cause CHECK (num_nonnulls(night, started_by) = 1),
  CONSTRAINT measuring_run_ended CHECK ((state IN ('done', 'failed', 'stopped')) = (ended_at IS NOT NULL)),
  CONSTRAINT measuring_run_stopped CHECK ((state = 'stopped') = (stopped_by IS NOT NULL)),
  CONSTRAINT measuring_run_written CHECK (state <> 'done' OR num_nonnulls(commit_sha, number) = 2)
);
CREATE UNIQUE INDEX measuring_run_active ON hub.measuring_run (repo_id) WHERE ended_at IS NULL;
CREATE UNIQUE INDEX measuring_run_night ON hub.measuring_run (repo_id, night) WHERE night IS NOT NULL;
-- the newest runs of an organization, for its page
CREATE INDEX measuring_run_newest ON hub.measuring_run (org_id, created_at DESC, id DESC);

CREATE TABLE hub.measuring_job (
  id         uuid             PRIMARY KEY,
  org_id     uuid             NOT NULL,
  run_id     uuid             NOT NULL REFERENCES hub.measuring_run (id),
  kind       text             NOT NULL CHECK (kind IN ('list', 'test', 'time', 'enter')),
  state      text             NOT NULL CHECK (state IN ('waiting', 'placed', 'done', 'unfinished')),
  attempts   integer          NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 2),
  cores      integer          NOT NULL CHECK (cores BETWEEN 1 AND 64),
  seconds    double precision NOT NULL CHECK (seconds >= 0),
  device_id  uuid,
  reason     text             CHECK (reason ~ '^[a-z][a-z0-9_]{{0,63}}$'),
  placed_at  timestamptz,
  ended_at   timestamptz,
  CONSTRAINT measuring_job_ended CHECK ((state IN ('done', 'unfinished')) = (ended_at IS NOT NULL)),
  CONSTRAINT measuring_job_placed CHECK (state <> 'placed' OR num_nonnulls(device_id, placed_at) = 2)
);
CREATE INDEX measuring_job_run ON hub.measuring_job (run_id);
-- the jobs the hub places next, the longest first
CREATE INDEX measuring_job_waiting ON hub.measuring_job (seconds DESC, id) WHERE state = 'waiting';
CREATE INDEX measuring_job_device ON hub.measuring_job (device_id) WHERE state = 'placed';

CREATE TABLE hub.measuring_row (
  org_id   uuid NOT NULL,
  run_id   uuid NOT NULL REFERENCES hub.measuring_run (id),
  list     text NOT NULL CHECK (list IN ('test-results', 'response-times')),
  entry    text NOT NULL CHECK (octet_length(entry) BETWEEN 1 AND 1024),
  job_id   uuid NOT NULL REFERENCES hub.measuring_job (id),
  report   text CHECK (octet_length(report) BETWEEN 1 AND 4096),
  verdict  text CHECK (verdict IN ('pass', 'fail')),
  at       timestamptz,
  PRIMARY KEY (run_id, list, entry),
  CONSTRAINT measuring_row_whole CHECK (num_nonnulls(report, verdict, at) IN (0, 3))
);
CREATE INDEX measuring_row_job ON hub.measuring_row (job_id);

CREATE TRIGGER measuring_run_history AFTER UPDATE OR DELETE ON hub.measuring_run
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER measuring_job_history AFTER UPDATE OR DELETE ON hub.measuring_job
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER measuring_row_history AFTER UPDATE OR DELETE ON hub.measuring_row
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'run_id,list,entry', '', '', '');

REVOKE ALL ON hub.measuring_run, hub.measuring_job, hub.measuring_row FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.measuring_run, hub.measuring_job, hub.measuring_row TO {writer};
