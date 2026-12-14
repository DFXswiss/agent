-- 20261214163001_vm_size_class_tables: A VM size is a size of the table of its device's class, up to 16 cores (class M5).
-- requires: 20261214120001_vm_disk
--
-- ADR-1085 D15: every device class has its own size table (`contracts/vm/packages.json`, `agent_runner.vm_size`):
-- class M6 1, 2, 4, 8 and 12 cores, class M5 1, 2, 4, 8 and 16. The CHECKs of `20261214120000_vm_size_cores` bound the
-- cores at 12, so a 16-core VM of class M5 could not be recorded; they become the outer bound 1 to 16. Whether a value
-- is a size of the device's class is checked by the runner against the table, so a change of the table needs no
-- migration. Every change only widens a CHECK.

ALTER TABLE runner.workvm DROP CONSTRAINT workvm_size_cores;
ALTER TABLE runner.workvm ADD CONSTRAINT workvm_size_cores CHECK (size IS NOT NULL OR cpus BETWEEN 1 AND 16);

ALTER TABLE runner.test_run DROP CONSTRAINT test_run_cpus_check;
ALTER TABLE runner.test_run ADD CONSTRAINT test_run_cpus_check CHECK (cpus BETWEEN 1 AND 16);
