# HOT-34 – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).
A stopped workgroup VM whose restart failed is
set aside and replaced (05-runner.md section 3.3): its sessions move to a new VM and continue from their checkpoints,
the VM keeps its disk for the analysis and gets no session any more.

## Enums

- `enums/session-failure-reasons.json` (and `common.json#/$defs/session_failure_reason`): `vm_set_aside` - the runner set
  the workgroup's VM aside after a failed restart and could not make a replacement either (the clone failed).
  A
  replacement that only lacks a slot or a ready golden still ends `capacity_exhausted` and waits.
- `enums/attention.json`: reason `vm_set_aside` in the category `blocked` (a task whose main session failed with
  `vm_set_aside`; "Try again" is offered, the next attempt makes the replacement again).

Guest version 0.14.0 (0.13.0 is DBG-01): the contracts the guest bundles change (its journal record `failed` names the reason through
`common.json#/$defs/session_failure_reason`).
The guest itself never writes `vm_set_aside`, so an older guest is not
affected; the version only records the new digest (HOT-23).
The golden changes anyway: the boot hardening's sudoers
rule allows the Lima user the two reads Lima's host agent runs at every start (05-runner.md section 3.3).

Producer of the session reason: the runner; consumers: the hub (session transitions, audit `session.failed`, the
attention record) and the web client (error text, situation view).
An older hub refuses a transition with an
unknown reason, so the roll-out is hub first, then the runners (like `device_failed`, KOR-58).
