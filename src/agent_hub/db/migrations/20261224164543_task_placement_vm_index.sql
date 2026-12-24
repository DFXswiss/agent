-- 20261224164543_task_placement_vm_index: the tasks that chose a VM, by an index (ADR-1191)
-- transaction: none
--
-- A VM that the switch of a device replaced hands its task choices to its successor
-- (`agent_hub.vmswitch.service.apply_report`: `UPDATE hub.task SET placement_vm_id = <new> WHERE placement_vm_id =
-- <old>`), inside a device's push and under the global audit lock (Review 1 of #2562). Without an index that statement
-- read every task while every writer of the hub waited for the lock; with it one probe of the few tasks that chose that
-- VM. Only rows with a choice: most tasks choose none.
CREATE INDEX CONCURRENTLY IF NOT EXISTS task_placement_vm ON hub.task (placement_vm_id) WHERE placement_vm_id IS NOT NULL;
