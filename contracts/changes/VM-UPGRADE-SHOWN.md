# VM-UPGRADE-SHOWN – the numbers of a VM's switch status in every answer

Additive contract change (ADR-027 section 3) without a feature switch.
No field is new: an answer names three optional numbers it left out before.

## Changed
- `api/objects.json#/$defs/vm_upgrade_view`: `holds_total`, `sessions_total` and `without_state_total` stand in every answer, not only in one to `outdated`.
  They are in `api/workgroup-get.response.json` without `outdated` and in `api/workgroup-vm-switch.response.json` as well.

## Hub
- What the hub derives from a VM's reported status (`status`, `without_state` and the three numbers) is stored in `hub.vm.upgrade_shown` when the report is stored.
  A trigger keeps it (KONZEPT E-101, migration `20261229181000_vm_upgrade_shown`), so a read derives and counts none of it.

## Compatibility
- An older client works with a newer hub: it ignores the numbers or shows them, and they are those of the lists beside them.
- A client of an older hub gets no numbers outside `outdated`; the web client then shows the rows without a number.

## Fixtures
- `workgroup-get.response`: `valid/derived.json` names the three numbers.
