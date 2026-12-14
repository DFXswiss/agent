-- 20261214120000_vm_size_cores: A VM size is its number of cores; new work VM and test run rows name no size name.
--
-- The sizes in cores (owner rule of 2026-12-14, `agent_runner.vm_size`): every VM has N cores, N a size of the table
-- of its device's class (contracts/vm/packages.json), with the RAM and disk of that row, and the size names
-- `standard`, `large` and `xlarge` are no input any more. The CHECKs here bound the cores at 12, the largest size of
-- the class sold; `20261214163001_vm_size_class_tables` widens them to 16 for class M5.
--
-- `workvm.size`: NULL for every new row, whose `cpus`, `memory_mib` and `disk_gib` are its size; a row from before
-- keeps its name (the CHECK of `0012_workvm` lets NULL pass, so only the NOT NULL goes). A row without a name has the
-- cores of a package size.
--
-- `test_run.size`: NULL for every new run; `test_run.cpus`: the cores of the run's VM (NULL for a run from before,
-- whose name `vm_size.history_cpus` reads as the cores its VM really had: standard 4, large 8, xlarge 16). Every run
-- names one of the two.

ALTER TABLE runner.workvm ALTER COLUMN size DROP NOT NULL;
ALTER TABLE runner.workvm ADD CONSTRAINT workvm_size_cores CHECK (size IS NOT NULL OR cpus BETWEEN 1 AND 12);

ALTER TABLE runner.test_run ALTER COLUMN size DROP NOT NULL;
ALTER TABLE runner.test_run ADD COLUMN cpus integer CHECK (cpus BETWEEN 1 AND 12);
ALTER TABLE runner.test_run ADD CONSTRAINT test_run_size_or_cpus CHECK (size IS NOT NULL OR cpus IS NOT NULL);
