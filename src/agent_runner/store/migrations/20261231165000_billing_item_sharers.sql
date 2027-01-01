-- 20261231165000_billing_item_sharers: how many sessions shared the VM of an item that still grows
-- requires: 20261231130500_billing_item
--
-- `runner.billing_item.sharers`: the number of sessions the VM's time was split between while the item grew, 0 for a VM no
-- session held (`agent_runner.billing.meter`, ADR-062 section 3). An interval joins an item only with the same number, so
-- the runtime of an item is spread evenly over its interval. -1 for an item kept since before this migration: nothing
-- joins it, and it is written as it is.
ALTER TABLE runner.billing_item ADD COLUMN sharers integer NOT NULL DEFAULT -1;
