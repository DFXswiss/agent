"""Placed VM runs: a VM the hub places by itself on any eligible device, the session's own device by the same path
(rule E-92, ADR-1774, ADR-1776).

- `seal`: the sealed formats between the session's device (the source) and the device the hub placed the VM on (the
  target): the order, the parts of the exported workspace and the result. The hub carries them and opens none.
- `stream`: the phases' ends on the daemon's device socket (`Channel`), with fragments and credit flow control; the hub
  hands the frames on and never stores a byte.
- `source`: the session's side of a placed `test.run` (export, order, transfer, result).
- `target`: the placed side (the order of the desired state, the VM, the job, the result).
- `wiring`: both sides from the daemon's identity, its verified logs and its channel; the hub's word in the desired
  state (`served`).
- `reconcile`: the reconcile step `run_placements`.
"""
