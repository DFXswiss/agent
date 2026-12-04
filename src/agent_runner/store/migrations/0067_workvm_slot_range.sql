-- The range of the work VM slot accounts grows from 100 to 250 (`firewall.MAX_SLOTS`; owner, 2026-12-03: the only
-- limit of the work VMs is the real host). The number of accounts follows what the device's admission could admit
-- (`accounts.slot_count`: the RAM above the reserve times the bounded overcommit), 123 standard VMs on a 512 GiB
-- device; the old checks stopped at 100.
ALTER TABLE runner.workvm DROP CONSTRAINT workvm_slot_check;
ALTER TABLE runner.workvm ADD CONSTRAINT workvm_slot_check CHECK (slot >= 0 AND slot < 250);
ALTER TABLE runner.workvm_pool DROP CONSTRAINT workvm_pool_slot_check;
ALTER TABLE runner.workvm_pool ADD CONSTRAINT workvm_pool_slot_check CHECK (slot >= 0 AND slot < 250);
ALTER TABLE runner.workvm_wait DROP CONSTRAINT workvm_wait_slot_check;
ALTER TABLE runner.workvm_wait ADD CONSTRAINT workvm_wait_slot_check CHECK (slot >= 0 AND slot < 250);
