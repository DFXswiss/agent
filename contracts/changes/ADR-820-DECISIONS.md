# ADR-820 – the decisions of the desired state (work package WP-00)

ADR-027 section 3.
[ADR-820](../../docs/platform/adr/820-a-device-decides-nothing.md): a device decides nothing the hub can decide (rule E-76).
Additive.

## The device state's `decisions`

- `api/device-state.response.json`: `decisions`, an object of what a device used to decide from its own settings:
  `vm_size` `{cpus, memory_mib, disk_gib}`, `idle` `{session_s, vm_s, workvm_s, workvm_keep_stopped_s, browser_s, mac_s,
  mac_lost_s}`, `queue` `{workvm_s, mac_s}`, `pool` `{session, workvm}`, `workvm` `{max_size}`, `context` `{interval_s,
  workspace_mib, transcript_mib, wait_s}`, `log_max_mib`, `browser` `{live_max_kbps, search_url}` and
  `guest_operator_root`.
- The hub stores them per field as the platform default, a default per device kind and an override per device
  (`hub.device_decision`, migration `20261221211500_device_decision`); the most specific value wins. The seeded defaults are
  the defaults the runner held in its code, so no device changes its behaviour with the change.
- A leaf without a value is left out; the runner then refuses the work that needs it (`decision_missing <field>`) and applies
  no default of its own. A device state without `decisions` (an older hub) leaves running work alone and refuses new work
  (`decision_missing decisions`).
- The fields later work packages send are declared optional now, without their form: `decisions.image` (WP-02),
  `decisions.vm_health` (WP-16), and further fields of `decisions` (open object); in `sessions[]` `vm` (WP-01), `profile`
  (WP-09), `restore` (WP-11), `credit` (WP-14), `model` (WP-21), `turn_retry` (WP-22). Each package sets the form of its
  fields.
- A runner that does not know the field reads past it and keeps its own settings; the hub's minimum runner version does not
  rise for it (ADR-1932).

## The registration answer of an operation

- `api/device-operations.response.json`: the fields later work packages send with the decision of an operation are declared
  optional, without their form: `hold`, `wait`, `workvm`, `acting`, `github_identity`, `merge`, `pages`, `mail`. The hub sends
  none of them yet.

## Error code `decision_missing`

- `enums/error-codes.json`: `decision_missing`, client-only (never sent by the hub): the runner's refusal of work whose
  decision the hub has not sent, with the field (`decision_missing <field>`).
