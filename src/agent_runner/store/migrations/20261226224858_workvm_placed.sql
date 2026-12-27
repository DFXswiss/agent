-- 20261226101500_workvm_placed: a work VM the hub placed on another device is recorded with its placement and target (ML-18)
--
-- The session's device keeps the record of its work VM wherever the VM runs (ADR-1774, ADR-2020 D-2020-13): the hub's
-- placement, the device that holds the VM, the ticket whose polls answer the placement, and the call key of the
-- placement, sealed with the storage key (`crypto.storage` purpose `work_call_key`), so a restarted runner finds the VM
-- and its key again. Such a VM holds no slot of this device: exactly the rows without a slot name a placement. The key
-- goes with the VM's deletion. Additive; every existing row has a slot and no placement, no rewrite of the table.
ALTER TABLE runner.workvm ALTER COLUMN slot DROP NOT NULL;
ALTER TABLE runner.workvm
    ADD COLUMN remote_placement uuid,
    ADD COLUMN remote_target uuid,
    ADD COLUMN remote_ticket text,
    ADD COLUMN remote_key bytea;
ALTER TABLE runner.workvm
    ADD CONSTRAINT workvm_placed_check CHECK (
        (slot IS NULL) = (remote_placement IS NOT NULL)
        AND (remote_placement IS NULL) = (remote_target IS NULL)
        AND (remote_placement IS NULL) = (remote_ticket IS NULL)
        AND (remote_key IS NULL OR remote_placement IS NOT NULL)
    );
