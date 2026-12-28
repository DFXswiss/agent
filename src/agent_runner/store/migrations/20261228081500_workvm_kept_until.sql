-- 20261228081500_workvm_kept_until: the device keeps the disk of a placed work VM until the time the hub named (ML-18)
-- requires: 20261227194730_workvm_kept_placement
--
-- The hub decides how long the disk of a stopped placement is kept and names the end in its orders and in its answers
-- to the target's reports. The target stores it as it is, over a restart as well, and deletes the disk by its age only
-- after it. NULL: the hub named no time that holds now, so no age deletes the disk (`agent_runner.workvm.records`,
-- `keep_until`).
--
-- No other column can say this: `stopped_at` is the time of the device's own stop, which the guard of the network
-- boundary and a restart move, and it does not say whether the hub named any time.
--
-- Additive: NULL in every existing row, no rewrite of the table.
ALTER TABLE runner.workvm ADD COLUMN kept_until timestamptz;
ALTER TABLE runner.workvm
    ADD CONSTRAINT workvm_kept_until_check CHECK (kept_until IS NULL OR placement IS NOT NULL);
