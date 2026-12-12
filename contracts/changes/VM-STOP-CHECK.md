# VM-STOP-CHECK – the hold `session_active` also names an agent that still runs at the stop

ADR-027 section 3 (additive, text only), ADR-093 addendum of 2026-12-04.
No schema, enum, vector or fixture changes:
`common.json#/$defs/vm_upgrade_hold` keeps its fields and its reasons; only its description says what `session_active`
may now also mean.
The guest validates no part of `vm_upgrade_hold` (`scripts/guest_version.py`), so its version stays.

- `common.json#/$defs/vm_upgrade_hold`: `session_active` is also reported at the last check before the golden switch
  stops a running VM (`vm.golden_switch.GoldenSwitch._still_free`): for a paused session whose agent unit still runs
  in the VM (with its `session_id`), and - without `session_id`, which the schema already allows - for a VM whose
  agent units cannot be read (at most `MAX_UNREAD` passes in a row).

Roll-out: none needed.
A hub and a web client of any version already accept and show `session_active` with or without
`session_id`.
