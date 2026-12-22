-- 20261219183000_test_vm: the test VMs the hub knows - the test VM of one test.run and the VM of one CI check - by the purpose their runner names, and the kind test_run of the hourly capacity (ADR-1836)
-- requires: 20261215132200_runner_usage_hour
--
-- `test_vm`: every work VM whose metric sample named the purpose `test_run` (the fresh VM of one `test.run`, scope
-- `run`) or `ci` (the VM of one CI check, scope `ci`), with the device that pushed it, the session the VM belongs to,
-- its configured cores and the time of its first such sample (`agent_hub.outbox.handlers_metrics`). The purpose comes
-- from the scope the runner's own executors set, never from a size, a name or a label of a session. A runner names it
-- only while the device state carries `report_vm_purpose`; an ended test VM gets one sample of state `deleted`, so a
-- run shorter than the sampling interval is recorded as well. One row per VM ID and session, written once (`ON CONFLICT
-- DO NOTHING`): a repeated or replayed sample adds nothing, and a later VM of another session that drew the same random
-- ID is a row of its own (as `ci_vm`). `recorded_at` is the time the hub wrote the row: the rollup pass recomputes every
-- hour of the VM's rollups recorded since its last pass, so a VM whose purpose arrives late moves to its kind. Kept by
-- decision (E-66); a work VM from before this migration has no row and stays `workvm` (no evidence, never inferred).
--
-- `runner_usage_hour` and `runner_usage_hour_kind` take the kind `test_run`: the core-seconds of the test VMs of
-- `test.run`, apart from the ordinary work VMs (`workvm`) and the CI VMs (`ci`), so each VM counts in exactly one kind.

CREATE TABLE hub.test_vm (
  vm_id         text        NOT NULL CHECK (char_length(vm_id) BETWEEN 1 AND 63),
  session_id    uuid        NOT NULL,
  purpose       text        NOT NULL CHECK (purpose IN ('test_run', 'ci')),
  device_id     uuid        NOT NULL,
  cpus          integer     NULL CHECK (cpus BETWEEN 1 AND 1024),
  first_seen_at timestamptz NOT NULL,
  recorded_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (vm_id, session_id)
);
-- the test VMs recorded since the last rollup pass, whose hours the pass recomputes
CREATE INDEX test_vm_recorded ON hub.test_vm (recorded_at);
-- the rows of an organization's sessions (the export); with the VM ID, so a lookup by VM and session is one exact probe
-- whichever of the two indexes the planner takes (many VMs of one session would make a session-only index scan them)
CREATE INDEX test_vm_session ON hub.test_vm (session_id, vm_id);

REVOKE ALL ON hub.test_vm FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.test_vm TO {writer};

ALTER TABLE hub.runner_usage_hour DROP CONSTRAINT runner_usage_hour_kind_check;
ALTER TABLE hub.runner_usage_hour ADD CONSTRAINT runner_usage_hour_kind_check
  CHECK (kind IN ('session', 'workvm', 'ci', 'test_run')) NOT VALID;
ALTER TABLE hub.runner_usage_hour VALIDATE CONSTRAINT runner_usage_hour_kind_check;
ALTER TABLE hub.runner_usage_hour_kind DROP CONSTRAINT runner_usage_hour_kind_kind_check;
ALTER TABLE hub.runner_usage_hour_kind ADD CONSTRAINT runner_usage_hour_kind_kind_check
  CHECK (kind IN ('session', 'workvm', 'ci', 'test_run')) NOT VALID;
ALTER TABLE hub.runner_usage_hour_kind VALIDATE CONSTRAINT runner_usage_hour_kind_kind_check;
