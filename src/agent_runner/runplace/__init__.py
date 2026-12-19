"""Placed VM runs: a VM the hub places on another device than its session's (rule E-92, ADR-1774, ADR-1776).

- `seal`: the sealed formats between the session's device (the source) and the device the hub placed the VM on (the
  target): the order, the parts of the exported workspace and the result. The hub carries them and opens none.
- `relay`: the runner's client of the hub's stream relay (`/v1/device/run-placements/...`), which never stores a byte.
- `source`: the session's side of a placed `test.run` (export, order, upload, result).
- `target`: the placed side (the order of the desired state, the VM, the job, the result).
"""
