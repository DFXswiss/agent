-- 20261227194730_workvm_kept_placement: the VM the hub placed on this device names its placement (ML-18)
-- requires: 20261226000101_placed_workvm
--
-- The hub may have the session's device stop a placed work VM and keep its disk on this device for a day. The disk
-- outlives the daemon, so the row of scope `placed` names the hub's placement: a restarted daemon finds the disk of a
-- placement again, and deletes every one no placement keeps (`agent_runner.workvm.placed_target`). Set before the hub
-- hears `accepted`. Additive: every existing row has none, no rewrite of the table.
ALTER TABLE runner.workvm ADD COLUMN placement uuid;
ALTER TABLE runner.workvm
    ADD CONSTRAINT workvm_placement_check CHECK (placement IS NULL OR scope = 'placed');
CREATE INDEX workvm_placement ON runner.workvm (placement) WHERE placement IS NOT NULL AND state <> 'deleted';
