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
-- `session_id` is the session a placement was made for, the newest main session of the organization's task at that
-- moment: the device serves its workgroup, and the VM is billed to it, also when the setting changes afterwards.
--
-- `hub.measuring_run.lists` are the blob IDs of the two lists at `head`, so that the run is planned from the lists of
-- its own commit. `hub.core_branch.lists_sha` is the head the pull reader read together with the blob IDs of
-- `hub.core_list`: a push moves `head_sha` alone, before the reader has seen the lists of the new head.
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
  ADD COLUMN session_id  uuid,
  ADD COLUMN waits_since timestamptz NOT NULL DEFAULT transaction_timestamp(),
  ADD CONSTRAINT measuring_job_started CHECK (num_nonnulls(claim, started_at) IN (0, 2));

ALTER TABLE hub.measuring_run ADD COLUMN lists text[] NOT NULL DEFAULT '{{}}';
ALTER TABLE hub.core_branch ADD COLUMN lists_sha text;

CREATE TRIGGER measuring_setting_history AFTER UPDATE OR DELETE ON hub.measuring_setting
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id', '', '', '');
REVOKE ALL ON hub.measuring_setting FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.measuring_setting TO {writer};
