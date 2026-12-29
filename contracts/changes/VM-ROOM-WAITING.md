# VM-ROOM-WAITING – contract change (a pending test run names why it waits for its VM)

ADR-027 section 3 (additive).

## MCP (`mcp/objects.json`)

- `operation_waiting.reason` adds `vm_room`: the start of the operation's VM (`test.run`, `workvm.request`, `browser.open`) waits for room.
  `message` starts with the sentence of the hub's last `held_back` (contracts/changes/ML-16-WORK-START-HELD-BACK.md): the reason with the figures of disk, memory and cores.
  For a `test.run` the hub places on a device (ADR-1776) it names the hub's reason and what the run needs, without a device's figures: its cores, and the memory and disk its command declares.
  `until` is the latest time the platform ends the wait when no room came free; until then it asks again by itself.
  While a rollout holds the device closed that time counts anew from each answer, so it moves.
  A wait that ran out ends the operation: the platform does not repeat it by itself.
- The guest's change file is `src/agent_guest/contract_changes/VM-ROOM-WAITING.json` (ADR-491).
  The runner sends this reason only to a guest with that change (`guest_features.VM_ROOM_WAITING`); an older guest gets the `pending` answer without `waiting`, as before.
