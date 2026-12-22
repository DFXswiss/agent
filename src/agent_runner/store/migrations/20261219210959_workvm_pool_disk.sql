-- 20261219210959_workvm_pool_disk: a warm pool entry records the disk its clone really got, so its assignment books exactly that disk
--
-- 15 GiB per vCPU (owner decision of 2026-12-19): a pool entry was assigned with the disk the runner would give a new
-- clone at the time of the assignment (`WorkVms._from_pool`), not with the disk the entry's clone really got - an entry
-- cloned before the upgrade, from a larger base of an older build, or with another disk per core, would be booked at
-- the wrong size. The entry now keeps its disk from its clone; an entry without one (made before this migration) is
-- never assigned and the pool's rotation replaces it (`WorkVms.pool_pass`). Additive, nullable, no rewrite of the table.
ALTER TABLE runner.workvm_pool ADD COLUMN disk_gib integer CHECK (disk_gib > 0);
