-- A workgroup VM closed for new sessions by an operator (`agent-runner vm cordon VM_ID`): the placement passes it over
-- for every new session (`passed_over=<vm>:cordoned`) while the sessions on it stay and drain; `vm uncordon` removes
-- the row, and it ends by itself once the VM is deleted or replaced (the pool task removes the rows of VMs that are no
-- longer live). A requested replacement (`runner.vm_replace_request`) closes its VM the same way while it waits.
CREATE TABLE runner.vm_cordon (
    vm_id text PRIMARY KEY CHECK (vm_id ~ '^vm-[0-9a-f]{8}$'),
    cordoned_at timestamptz NOT NULL
);
