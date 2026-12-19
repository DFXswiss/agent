# ADR-1774 section 1.4: a central build's VM the device refused is placed on another device

Pull request #1847 (rule E-92) closes the refusal path of the build VM's placement for central image builds.
It changes no executor selection, no central record, no credential and no build policy, and gap V7 (the build's executor and its credentials come from one device's secrets socket) stays open.

## Changed

- `POST /v1/device/central-builds/reports`: `reason` also takes `refused`, and the new optional field `placement` (1 to 4) comes with `refused` and only with it (`device-central-builds-reports-post.request.json`).
  `refused` says that the device refused the build's VM before it existed (`agent_runner.workvm.manager.PLACED_REFUSED`: the device's one physical check of a VM the hub placed found no room, or a move of its task held it before any look): no VM, no command.
  The hub puts the build back to `placing` with the reason `refused` and keeps the refusing device in the row.
  Every placement of the head leaves out each device that refused it within the hub's refusal hold (`agent_hub.centralbuilds.store.refusing`: `AGENT_HUB_REFUSAL_HOLD_SECONDS`, at least two intervals of the build loop), the fourth refusal included; the hub cannot see why a device refused, so no reported figure brings it back earlier.
  While no eligible device can take the build, it waits `placing`; the fourth refused placement ends it `error` with `refused`, and the next poll judges the same head again (`loop.judged_again`), because that last placement ran nothing.
  A `refused` of another placement than the build's current one (late, repeated, sent again after a lost answer) changes nothing: it answers the build's state, or `404 not_found` from a device the build no longer names.
  A device sends a kept `refused` again only while the order still names `replace_refused`; for an order without it (a hub rolled back) it sends `error`.
- `GET /v1/device/state`: every order of `central_builds` names `replace_refused: true` (optional in the schema).
  A runner reports `refused` only for an order that names it; for an order without it (an older hub, which refuses the reason) it reports `error` as before.
- The audit details `central_build.state` and `ci.job` name the reason `refused` in their descriptions; their patterns are unchanged.

## Compatibility

- Additive in both directions: an older runner never reports `refused` and ignores the new field; a newer runner reports `error` to an older hub.
  No minimum runner version changes.
- A refusal for the organization's credit, rights or size, a failed head download, a lost VM, a failed transfer or start of the command and every end after the VM existed stay `error` or their own reason and end the build as before.
