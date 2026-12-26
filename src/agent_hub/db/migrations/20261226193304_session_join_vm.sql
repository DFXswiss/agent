-- 20261226193304_session_join_vm: The session VM the hub named for a session it placed (ADR-3028)
--
-- A new session goes into a running session VM of its program first, and only a session that needs a new VM is charged
-- one. The hub names the VM when it writes the session's device (`agent_hub.scheduler.sessionvms`), in the same
-- transaction: `hub.session.join_vm_id`, the ID of a VM of `hub.vm`, NULL for a session that needs a new or a restarted
-- VM, for one that waits for a device and for every session placed before this migration. It is written once with the
-- placement and stays; the VM the session runs on is `vm_id`, as the runner reports it. No foreign key: like
-- `hub.session.vm_id`, whose VM the device reports in its own order. No back-fill: a session placed before counts as
-- one that needs a VM until its VM is known. The previous hub code neither writes nor reads the column.

ALTER TABLE hub.session ADD COLUMN join_vm_id text NULL;
