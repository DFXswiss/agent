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
  (`hub.device_decision`, migration `20261221211500_device_decision`); the most specific value wins.
  The seeded defaults are
  the defaults the runner held in its code, so no device changes its behaviour with the change.
- A leaf without a value is left out; the runner then refuses the work that needs it (`decision_missing <field>`) and applies
  no default of its own.
  A device state without `decisions` (an older hub) leaves running work alone and refuses new work
  (`decision_missing decisions`).
- The fields later work packages send are declared optional now, without their form: `decisions.image` (WP-02),
  `decisions.vm_health` (WP-16) - `decisions` is a closed object, so a later package declares a further field here
  with its provider -; in `sessions[]` `vm` (WP-01), `profile`
  (WP-09), `restore` (WP-11), `credit` (WP-14), `model` (WP-21), `turn_retry` (WP-22).
  Each package sets the form of its
  fields.
- A runner that does not know the field reads past it and keeps its own former defaults, which the seeded platform and
  kind defaults equal; the hub's minimum runner version stays 6 (ADR-1932), the hub is released first.
  A later release
  raises it to 18 (`runner_version.DECISIONS_VERSION`, the raise file `runner_raises/ADR-820.json` of the kind `vm`) once every device runs 18; until then a guard test keeps the
  platform and kind defaults at the former runner defaults.

## The registration answer of an operation

- `api/device-operations.response.json`: the fields later work packages send with the decision of an operation are declared
  optional, without their form: `hold`, `wait`, `workvm`, `acting`, `github_identity`, `merge`, `pages`, `mail`.
  The hub sends
  none of them yet.

## Error code `decision_missing`

- `enums/error-codes.json`: `decision_missing`, client-only (never sent by the hub): the runner's refusal of work whose
  decision the hub has not sent, with the field (`decision_missing <field>`).

## Setting the decisions (Review 1 of #1966)

- `api/platform-decision.{request,response}.json`: `PUT /v1/platform/decisions` (platform:operator) sets a decision as
  the platform default, a kind default or a device override; null withdraws a kind default or an override.
- `api/org-device-operator-root.{request,response}.json`: `PUT /v1/orgs/{org}/devices/{device}/operator-root`
  (org:admin) sets `guest_operator_root` of one device of the organisation.
- `audit/device.decision.json`: the audit row of every change, `{field, scope, kind, value, value_sha256}`.
- `enums/audit-actions.json`: `device.decision` (group `device`).
- A runner of this release reports the former settings its environment still sets once per start as
  `runner.alert {alert: "config_moved", value: <count>, names: "<NAME>,..."}`, so the hub shows the devices whose admin
  sets a value at the hub instead.
- `audit/runner.alert.json` (and its copy in `outbox/objects.json`): the optional `names` (upper-case setting names
  joined by commas, at most 256 characters, absent for every other alert); an older hub refuses the item, and a runner
  of this release needs the hub of this release anyway (`docs/platform/runbooks/platform-release.md` section 0.2).
- `PUT /v1/platform/decisions` refuses a size leaf (`vm_size.cpus`, `workvm.max_size`) that is no size of the class
  table with `400 vm_size_invalid` (pointer `/value`): for a device override a size of the device's class, for a
  platform or kind default a size every class offers.
- `enums/error-codes.json`: `decision_ignored` (409, new; with its web text): a decision runners below version 18 would
  ignore.
  A device override of `PUT /v1/platform/decisions` and `PUT /v1/orgs/{org}/devices/{device}/operator-root`
  for a device whose runner is below 18, with the pointer of the device (`/device_id`, `/device`); and, while the
  minimum runner version is below 18, a platform or kind default of `PUT /v1/platform/decisions` other than the former
  runner default (pointer `/value`) - setting the former default stays allowed.
- `runner.alert {alert: "guest_operator_root_on", value: 1}` and `{alert: "guest_operator_root_off", value: 0}`: a
  former explicit `GUEST_OPERATOR_ROOT=on` or `off`; the push leaves one row of `hub.device_decision_carry` with the
  value, and the job `device.decision_carry` writes the device override `guest_operator_root` once where the value
  differs from the kind default - true for an organisation's device, false for a platform device - while the device has
  no override row, and hints the device (`agent_hub.device.decisions.carry_operator_root`, audit row `device.decision`
  with the device as actor and, for an organisation's device, its organisation); every change of a decision of an
  organisation's device carries `org_id`, so the organisation's audit shows it.
