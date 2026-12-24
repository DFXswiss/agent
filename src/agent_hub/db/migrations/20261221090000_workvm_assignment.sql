-- 20261221090000_workvm_assignment: what each work VM is assigned to now, as its runner reports it (FLEET-ASSIGNMENT)
-- requires: 20261219175412_metric_latest
--
-- `GET /v1/platform/fleet` (`agent_hub.platform.fleet`) names per work, CI and test VM its role, its work image, whether
-- a job runs in it now and, for the VM of a CI check, the check it carries (contracts/changes/FLEET-ASSIGNMENT.md). The
-- runner names them in the optional `assignment` of a work VM sample only while the device state carries
-- `report_vm_assignment`; the outbox handler of `metrics` (`agent_hub.outbox.handlers_metrics.ASSIGNMENT`) keeps the
-- newest one per work VM and session here, in the transaction of the samples. An older sample never replaces a newer
-- row (`WHERE workvm_assignment.ts < EXCLUDED.ts`), so a late or replayed sample changes nothing. A work VM of an older
-- runner has no row: the fleet shows its assignment as not known, never as idle.
--
-- The key is the VM ID and the session (as `hub.test_vm`): a later work VM of another session that drew the same random
-- ID is a row of its own. A row is never deleted (KONZEPT E-66): the fleet reads it only for a work VM it lists (sampled
-- within its window and not ended), so the row of a VM that went is never shown. The trigger keeps the old values of
-- every update that changed what the VM carries (`agent_hub.storage.history`); `ts` alone keeps nothing.
--
-- `check_id`, `check_name` and `head_sha` are the runner's opaque check ID, the name of the check in .agent/ci.json and
-- the head commit; the repository and pull request are never taken from the device: the fleet names them only from the
-- hub's own record of an open pull request with that head in the session's organization (`hub.core_pull`, E-93).

CREATE TABLE hub.workvm_assignment (
  vm_id      text        NOT NULL CHECK (char_length(vm_id) BETWEEN 1 AND 63),
  session_id uuid        NOT NULL,
  device_id  uuid        NOT NULL,
  ts         timestamptz NOT NULL,
  role       text        NOT NULL CHECK (role IN ('task', 'session', 'run', 'ci', 'browser', 'login')),
  image      text        NULL CHECK (char_length(image) BETWEEN 1 AND 100),
  executing  boolean     NOT NULL,
  check_id   text        NULL CHECK (char_length(check_id) = 15),
  check_name text        NULL CHECK (char_length(check_name) BETWEEN 1 AND 40),
  head_sha   text        NULL CHECK (char_length(head_sha) IN (40, 64)),
  CHECK ((check_id IS NULL) = (check_name IS NULL)),
  CHECK (check_id IS NULL OR role = 'ci'),
  CHECK (head_sha IS NULL OR check_id IS NOT NULL),
  PRIMARY KEY (vm_id, session_id)
);

CREATE TRIGGER workvm_assignment_history AFTER UPDATE ON hub.workvm_assignment
  FOR EACH ROW
  WHEN (OLD.role IS DISTINCT FROM NEW.role OR OLD.image IS DISTINCT FROM NEW.image
    OR OLD.executing IS DISTINCT FROM NEW.executing OR OLD.check_id IS DISTINCT FROM NEW.check_id
    OR OLD.check_name IS DISTINCT FROM NEW.check_name OR OLD.head_sha IS DISTINCT FROM NEW.head_sha)
  EXECUTE FUNCTION hub.keep_row('device', 'device_id', 'vm_id,session_id', '',
    'role,image,executing,check_id,check_name,head_sha', '');

REVOKE ALL ON hub.workvm_assignment FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.workvm_assignment TO {writer};
