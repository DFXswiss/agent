# STORAGE-NOTICE – the platform overview and `doctor` name what fills a device's disk

Additive change (ADR-027 section 3).
A stopped outdated workgroup VM keeps its disk and its golden until its last hold ends (ADR-093 section 1).
Until this change nothing said that such VMs had been held for days, nor that a device's disk took no further VM.

- `common.json`: `$defs/device_storage_notice` `{held_vms, low_disk}`.
  `held_vms` names the stopped VMs a cause has held for longer than `after_seconds`: `count`, `bytes`, and per cause its number of VMs and its oldest `since`.
  The causes are `$defs/vm_upgrade_hold_reason`, which `vm_upgrade_hold` uses as well; its values are the ones `vm_upgrade_hold` had before.
  `low_disk` names a disk that does not hold the larger of two needs: `need` is `start` for one more VM start, or `build` for the build of the next image where a start still fits.
  Beside it stand the free bytes of the volume that binds and the bytes that need takes of it, its reserve included.
  Both needs are figures the hub places by already: the charge of a start (`diskroom.START_MIB`), and the whole disk of a build VM of the default size, at least the clone base the device reports.
  `build` counts only on a device the hub places image builds on: a platform device that announced `vm.image_build`, while the switch `central_images` is on.
  An answer stored before `need` came has no `need` and names a start.
- `api/platform-fleet.response.json`: optional `storage_notice` per device, null for a device with neither; an older hub does not send it.
- `api/device-state.response.json`: optional `decisions.vm_held_warn_s`, the hub's bound for a hold (`agent_hub.vmswitch.held.HELD_SECONDS`, one day), the same for every device.
  `agent-runner doctor` judges `stopped_vms` by it and has no figure of its own (rule E-76).
- The hub computes the notice while its background pass builds the overview, from the holds, the samples and the capacity the devices report already.
  No new route, report field, error code or migration; the read of the workgroup VMs takes one more column of `hub.vm`.
- The notice is no state of a device and no reason of one; no placement reads it, and nothing is deleted by it.
- Fixtures: `fixtures/api/platform-fleet.response/{valid/basic.json,invalid/storage-notice-unknown-reason.json}`, `fixtures/api/device-state.response/valid/default-models.json`.

Compatibility: an older runner reads past `vm_held_warn_s`.
A newer runner beside an older hub reports the missing leaf once (`runner.alert decision_missing`), refuses no work for it, and its doctor says `after_unknown` for held VMs.

Rollout: the hub first, then the runners.
