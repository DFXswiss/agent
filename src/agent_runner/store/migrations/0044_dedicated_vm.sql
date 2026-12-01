-- A VM of its own per task of a test workgroup (HOT-38, ADR-325).
--
-- - `runner.vm.dedicated_task_id`: the task a workgroup VM was made for when the hub marked its session `vm_dedicated`
--   (the workgroup is a test workgroup: a fresh VM of the current golden per task). Only sessions of that task run
--   on it, no other session chooses it, the golden switch leaves it alone, and it is deleted once no session on it
--   lives any more. NULL: a shared workgroup VM as before.
ALTER TABLE runner.vm ADD COLUMN dedicated_task_id uuid;
