-- 20261224093002_device_vm_queue_task: the VM start queues by the tasks of their entries (ADR-1191, #2046)
-- requires: 0068_device_vm_queue
-- transaction: none
--
-- The batched read of the needs of the tasks a move books (`agent_hub.capacity.room.NEED_QUEUES`, in
-- `room.need_many`) looks for the devices whose newest VM start queue holds a start of one of those tasks (`... WHERE
-- q.entries @> ANY(...)`, one array `[{"task_id": <task>}]` per task). Without an index it expanded the entries of
-- every device's queue, at most 100 each, also of devices that hold no start of those tasks. This GIN index
-- (`jsonb_path_ops`, which serves exactly `@>`) holds the entries' values by path, so that read examines only the
-- queues that name one of the tasks. The table holds one row per device, rewritten with each newer sample of its queue.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.device_vm_queue` and cannot run in a transaction
-- block: it scans the table twice (the build, then the validation of the rows written meanwhile) and waits before each
-- phase, and before it ends, for the transactions that could still use an older view of the table, so a long
-- transaction delays it. `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time, and a rerun after an interruption runs every statement again, so the drop at the start removes
-- only an invalid or complete `device_vm_queue_task`. An index holds no data of its own: dropping one removes no row
-- (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.device_vm_queue_task;
CREATE INDEX CONCURRENTLY device_vm_queue_task ON hub.device_vm_queue USING gin (entries jsonb_path_ops);
