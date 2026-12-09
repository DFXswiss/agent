-- 0105_handed_runs: test runs and CI checks on a device with room (ADR-631 section 8; implementation step 5).
--
-- The object kind `workspace`: the sealed copy of the workspace a `test.run` is handed over with, or the sealed head
-- archive and check of a CI check (`agent_hub.handover`). It is never a checkpoint and never a log. The hub never
-- deletes it (KONZEPT E-66): `released_at` is the time no run or check used it any more (the run or check ended, or no
-- open one ever named it); a released object is no longer readable and no longer counts against the log quota.
--
-- On a `test.run` the hub handed to another device: `handed_to`, the device with room it chose; `handed_object`, the
-- workspace object it runs from; `handed_mib`, the RAM of the run's VM the runner named. The run is booked on
-- `handed_to` while the operation is `accepted` and, once it started, until a heartbeat or connect of `handed_to` came
-- 15 s after `started_at` (ADR-631 section 1 and addendum point 6).
--
-- `hub.ci_handover`: a CI check a short device handed to a device with room. `state` `booked` (listed to the target,
-- counted on it), `running` (still counted until a heartbeat or connect of the target came 15 s after `started_at`), `ended` (the target reported the result) or `gone` (the target lost it in a restart, or cannot read its copy now: `restore_failed`, `context_unavailable`);
-- `cancel` is the controller's reason once the source asked to cancel it; `outcome` the result the target reported (the
-- metadata of a CI result: state, exit code, times, counts, log object and work VM; no output); `started_at` the time
-- the target reported `running` (a check that ran is never taken back by its source, D-14). A row is kept after the
-- check ended (KONZEPT E-66): the writer may not delete it, and no device or session delete takes it along (`RESTRICT`).
--
-- Additive: the previous hub code starts on this schema and never reads the columns or the table.

ALTER TABLE hub.context_object DROP CONSTRAINT context_object_kind_check;
ALTER TABLE hub.context_object ADD CONSTRAINT context_object_kind_check
  CHECK (kind IN ('context', 'log', 'workspace'));
ALTER TABLE hub.context_object ADD COLUMN released_at timestamptz NULL;
CREATE INDEX context_object_workspace_unreleased ON hub.context_object (org_id)
  WHERE kind = 'workspace' AND released_at IS NULL;

ALTER TABLE hub.operation
  ADD COLUMN handed_to uuid NULL REFERENCES hub.device (id) ON DELETE RESTRICT,
  ADD COLUMN handed_object uuid NULL,
  ADD COLUMN handed_mib integer NULL CHECK (handed_mib > 0);
CREATE INDEX operation_handed ON hub.operation (handed_to) WHERE handed_to IS NOT NULL;

CREATE TABLE hub.ci_handover (
  id uuid PRIMARY KEY,
  org_id uuid NOT NULL,
  wg_id uuid NOT NULL,
  task_id uuid NOT NULL,
  session_id uuid NOT NULL REFERENCES hub.session (id) ON DELETE RESTRICT,
  source_id uuid NOT NULL REFERENCES hub.device (id) ON DELETE RESTRICT,
  target_id uuid NOT NULL REFERENCES hub.device (id) ON DELETE RESTRICT,
  object_id uuid NOT NULL,
  memory_mib integer NOT NULL CHECK (memory_mib > 0),
  state text NOT NULL CHECK (state IN ('booked', 'running', 'ended', 'gone')),
  cancel text NULL CHECK (cancel IN ('superseded', 'closed', 'stopped')),
  outcome jsonb NULL,
  started_at timestamptz NULL,
  created_at timestamptz NOT NULL,
  updated_at timestamptz NOT NULL
);
CREATE INDEX ci_handover_target ON hub.ci_handover (target_id) WHERE state IN ('booked', 'running');
GRANT SELECT, INSERT, UPDATE ON hub.ci_handover TO {writer};
