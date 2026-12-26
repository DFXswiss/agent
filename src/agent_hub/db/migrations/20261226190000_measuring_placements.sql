-- 20261226190000_measuring_placements: the placement of the VMs of a measuring run on runner devices (ADR-2852)
-- requires: 20261226132000_measuring_job_kinds
--
-- `hub.measuring_setting` is what an administrator of an organization sets for its measuring runs: `task_id`, the fixed
-- task the VMs belong to and are billed to (16-ci-runners.md, D-12; no session of it has to run), and `free_percent`,
-- the share of each device's VM memory the measuring VMs leave to the work of people.
--
-- `hub.measuring_job`: `attempts` numbers the placements and has no upper bound any more, because a device that refuses
-- a VM before it exists costs no repetition; `losses` counts the VMs the platform lost, of which the first is repeated.
-- `refused` are the devices that refused the VM, held out until some time after `refused_at`. `claim` is the ID the
-- device gave its start of the VM, `started_at` its time: a second start with another ID is a runner that restarted and
-- lost the VM. `waits_since` is when the job last began to wait for a device.
--
-- `hub.measuring_file` holds the two list files of a run with its results entered by the repository's own scripts, until
-- the hub writes them into the pull request. They are the values of exactly the two lists of the exception to E-67
-- (ADR-2784 point 6), and no other file is kept.
--
-- Additive: every new column has a default, so the previous hub code still inserts its rows.

CREATE TABLE hub.measuring_setting (
  org_id        uuid        PRIMARY KEY,
  task_id       uuid        NOT NULL REFERENCES hub.task (id),
  free_percent  integer     NOT NULL CHECK (free_percent BETWEEN 0 AND 90),
  set_by        uuid        NOT NULL,
  set_at        timestamptz NOT NULL
);

ALTER TABLE hub.measuring_job DROP CONSTRAINT measuring_job_attempts_check;
ALTER TABLE hub.measuring_job ADD CONSTRAINT measuring_job_attempts_check CHECK (attempts >= 0);
ALTER TABLE hub.measuring_job
  ADD COLUMN losses      integer     NOT NULL DEFAULT 0 CHECK (losses BETWEEN 0 AND 2),
  ADD COLUMN refused     uuid[]      NOT NULL DEFAULT '{{}}',
  ADD COLUMN refused_at  timestamptz,
  ADD COLUMN claim       uuid,
  ADD COLUMN started_at  timestamptz,
  ADD COLUMN waits_since timestamptz NOT NULL DEFAULT transaction_timestamp(),
  ADD CONSTRAINT measuring_job_started CHECK (num_nonnulls(claim, started_at) IN (0, 2));

CREATE TABLE hub.measuring_file (
  org_id   uuid        NOT NULL,
  run_id   uuid        NOT NULL REFERENCES hub.measuring_run (id),
  list     text        NOT NULL CHECK (list IN ('test-results', 'response-times')),
  csv      text        NOT NULL CHECK (octet_length(csv) BETWEEN 1 AND 1048576),
  at       timestamptz NOT NULL,
  PRIMARY KEY (run_id, list)
);

CREATE TRIGGER measuring_setting_history AFTER UPDATE OR DELETE ON hub.measuring_setting
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id', '', '', '');
CREATE TRIGGER measuring_file_history AFTER UPDATE OR DELETE ON hub.measuring_file
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'run_id,list', '', '', '');

REVOKE ALL ON hub.measuring_setting, hub.measuring_file FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.measuring_setting, hub.measuring_file TO {writer};
