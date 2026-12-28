-- 20261227194730_workvm_kept_placement: both devices of a placed work VM find it again after a stop (ML-18)
-- requires: 20261226000101_placed_workvm
-- requires: 20261226224858_workvm_placed
--
-- The hub may have the session's device stop a placed work VM and keep its disk on this device for a day. The disk
-- outlives the daemon, so the row of scope `placed` names the hub's placement: a restarted daemon finds the disk of a
-- placement again, and deletes every one no placement keeps (`agent_runner.workvm.placed_target`). Set before the hub
-- hears `accepted`.
--
-- The session's device keeps the newest resume the hub named for its VM on another device, in the hub's own form: its
-- stops and resumes name it, so one that arrives late changes nothing (`agent_runner.workvm.placed_source`).
--
-- Additive: every existing row has neither, no rewrite of the table.
ALTER TABLE runner.workvm
    ADD COLUMN placement uuid,
    ADD COLUMN remote_resumed_at text;
ALTER TABLE runner.workvm
    ADD CONSTRAINT workvm_placement_check CHECK (placement IS NULL OR scope = 'placed'),
    ADD CONSTRAINT workvm_resumed_check CHECK (remote_resumed_at IS NULL OR remote_placement IS NOT NULL);
CREATE INDEX workvm_placement ON runner.workvm (placement) WHERE placement IS NOT NULL AND state <> 'deleted';
