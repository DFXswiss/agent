-- 20261211055448_vault_ssh_confirm: the owner's optional confirmation per session of an SSH key released into the work VMs of a task (ADR-904 decision 9, S1d)
-- requires: 20261211035859_vault_vm_release
--
-- ADR-904 decision 9: an SSH key of the vault is forwarded into the work VM of a task (stage S1d) under the owner's
-- release of S1c (`vm_task_id`, `vm_until`, `vm_set_by`), with an optional confirmation per session the owner may switch
-- on - never a default (E-11). `vm_confirm` is that switch, set with the release; `vm_sessions` the sessions of the
-- released task the owner confirmed since (at most `agent_hub.vault.store.MAX_VM_SESSIONS`, the newest kept). A new
-- release or its end empties both. The hub refuses the tool `ssh` for a session that is not confirmed while the switch
-- is on (`agent_hub.vault.store.refusal`, reason `confirm`). Every change keeps the old values in `hub.row_history`
-- through the trigger of `20261210225037_vault_items`.

ALTER TABLE hub.vault_item
  ADD COLUMN vm_confirm  boolean NOT NULL DEFAULT false,
  ADD COLUMN vm_sessions uuid[]  NOT NULL DEFAULT ARRAY[]::uuid[],
  ADD CONSTRAINT vault_item_vm_confirm
    CHECK ((NOT vm_confirm AND cardinality(vm_sessions) = 0) OR vm_task_id IS NOT NULL);
