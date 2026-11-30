-- A workgroup VM replaced on an operator's request (HOT-38): `agent-runner vm replace VM_ID` stores the request, the
-- daemon's pool task carries it out like the switch to the newest golden (idle sessions paused, final checkpoints,
-- stop, a fresh VM of the newest golden, then the old one deleted) and never while a session on the VM works; the row
-- goes once the VM is deleted.
CREATE TABLE runner.vm_replace_request (
    vm_id text PRIMARY KEY CHECK (vm_id ~ '^vm-[0-9a-f]{8}$'),
    requested_at timestamptz NOT NULL
);
