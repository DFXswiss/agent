-- 20261214120001_vm_disk: Every workgroup VM row names its disk, so the disks a device hands out never add up to more than it has.
-- requires: 20261214120000_vm_size_cores
--
-- ADR-1085 D3: the disk follows the cores (15 GiB per core) and is never overbooked: the disks of every VM of a device
-- that is not deleted, also of a stopped one, fit the VM volume less the host reserve (`vm.capacity.disk_room_gib`).
-- A work VM row names its disk since `0012_workvm`; `vm.disk_gib` is the disk of a workgroup VM, written with every new
-- row (`vm.records.insert`). A row from before keeps NULL and counts with the former default of 20 GiB
-- (`vm.capacity.LEGACY_VM_DISK_GIB`).

ALTER TABLE runner.vm ADD COLUMN disk_gib integer CHECK (disk_gib > 0);
