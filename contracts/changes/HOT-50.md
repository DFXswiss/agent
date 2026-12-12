# HOT-50 – contract changes

ADR-027 section 3: no schema changes and no new or changed vectors.
Every message that was valid stays valid; what
changes is what a current runner (ADR-364) puts into the existing counters of `common.json#/$defs/capacity`
(heartbeat, enrollment body):

- `vm_memory_used_mib`: the memory the host really uses (`vm_stat`: active + wired + compressor; since ADR-953 anonymous less purgeable + wired + compressor), no longer the sum of
  what the VMs were given.
  A runner that cannot read it reports the promise as before.
- `vm_slots_total`, `vm_slots_free`: no count of their own any more.
  They say how many VMs of the runner's default size
  (`VM_MEMORY_MIB`) the RAM above the host reserve holds, and how many fit into the memory that is really free now
  within the bounded promise (idle work VMs that give way included); `vm_slots_free` is 0 while the host's CPU is over
  its bound (ended by E-71, ADR-819 section 8: the free slots follow the RAM only).

Consumers: the hub's scheduler (ranking, a new VM needs `vm_slots_free + pool_ready > 0`) and its `capacity_low`
(`vm_slots_free < 10 % of vm_slots_total`), which now says that the host is really short; the web client, which no
longer shows VM slots but memory used of memory available (device list) and memory free (monitoring).
An older hub
reads the same fields with the same rules, so the roll-out has no order.
Byte-valued fields for the promise, the free
memory, the CPU load and the runner's own `capacity_low` follow as an additive change (ADR-364 step F1).
