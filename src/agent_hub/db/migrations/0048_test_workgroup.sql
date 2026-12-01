-- 0048_test_workgroup: a test workgroup runs every task in a fresh VM of its own (HOT-38, ADR-112;
-- 02-data-model.md section 2).
--
-- `wg_vm_policy` holds the workgroup's choice "test workgroup: a VM of its own per task" (`vm_per_task`), set with
-- the workgroup's placement route like its default device. Without a row a workgroup shares its VMs as before.
-- Every change is additive: the previous hub code starts on this schema and ignores the new table.

CREATE TABLE hub.wg_vm_policy (
  wg_id       uuid        PRIMARY KEY,
  vm_per_task boolean     NOT NULL,
  set_by      uuid        NOT NULL,
  set_at      timestamptz NOT NULL
);

GRANT SELECT, INSERT, UPDATE, DELETE ON hub.wg_vm_policy TO {writer};
