-- 20261211035859_vault_vm_release: the owner's release of a vault item into the work and test VMs of one task for at most 8 hours (ADR-904 decision 3, S1c)
-- requires: 20261210225037_vault_items
--
-- ADR-904 decision 3 amends ADR-101 decision 2, E-37 and E-08 for the items the owner names: an item may reach a work
-- or test VM of a task - as a masked environment variable or as a file for a tool that reads only a credential file -
-- only while its owner released it for exactly that task, for at most 8 hours, and only in a workgroup in which the
-- owner is the only writer (ADR-904 decision 13). One release per item (`vm_task_id`, `vm_until`, `vm_set_by`, all set
-- or all NULL), set and ended by the owner; `vm_set_at` is the last change. The hub checks the release again at each
-- use (`agent_hub.vault.store.refusal`, reason `vm`). Every change keeps the old values in `hub.row_history` through
-- the trigger of `20261210225037_vault_items`.

ALTER TABLE hub.vault_item
  ADD COLUMN vm_task_id uuid        NULL,
  ADD COLUMN vm_until   timestamptz NULL,
  ADD COLUMN vm_set_at  timestamptz NULL,
  ADD COLUMN vm_set_by  uuid        NULL,
  ADD CONSTRAINT vault_item_vm_release
    CHECK ((vm_task_id IS NULL) = (vm_until IS NULL) AND (vm_task_id IS NULL) = (vm_set_by IS NULL));
