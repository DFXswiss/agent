-- 20261231180000_operation_test_vm: whether the VM of a test runs its command, as the runner says it (ADR-4759)
--
-- `hub.operation.test_vm` is `waiting` or `running` for a `test.run` whose runner carries it out on its own device and
-- reports it (outbox item `operation_transition`, `agent_hub.outbox.handlers_operation`). NULL: the operation has
-- another type, or its runner does not report it; every existing row is such a row, so nothing is backfilled. The check
-- is added NOT VALID: no existing row has a value, and adding it reads no table. A hub of the version before writes no
-- value and runs on this schema.

ALTER TABLE hub.operation ADD COLUMN test_vm text NULL;
ALTER TABLE hub.operation ADD CONSTRAINT operation_test_vm_check CHECK (test_vm IN ('waiting', 'running'))
  NOT VALID;
