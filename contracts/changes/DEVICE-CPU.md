# DEVICE-CPU – the device card shows RAM and CPU, the capacity warning names its reason

ADR-027 section 3 (additive), the CPU and free-memory part of ADR-364 step F1. An older hub never sends the new
fields, an older client ignores them. Roll-out: hub first, then runners (an older hub closes a heartbeat with an
unknown capacity counter with 1008).

- `common.json#/$defs/capacity` gains three optional counters a runner reports in its heartbeat:
  - `cpu_load_pct`: the host's 1-minute load average per core in percent (100 = every core busy);
  - `cpu_load_max_pct`: the admission's bound for that load in percent (`CPU_LOAD_MAX_PERCENT`, else about 1-2 cores
    stay free, `vm.capacity.host_cpu_ratio`);
  - `memory_free_mib`: the RAM a new VM may still take now (the room of `vm.capacity.compute` before the CPU cut).
