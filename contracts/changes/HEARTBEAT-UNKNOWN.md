# HEARTBEAT-UNKNOWN – contract changes

A device that cannot read its own session list says so, instead of naming no session (ADR-371, sixth addendum).

## Heartbeat of a device (additive)

`ws/device/objects.json#/$defs/heartbeat` takes `sessions` null beside the array:

- An array names the device's open sessions, or a part of them when the heartbeat is split.
  Only a complete heartbeat whose frames name no session says that there are none; an empty list in one frame of a split one says nothing by itself.
- Null says that the device could not read them.
  The frame is still contact and carries the capacity and the load measurement, and says nothing of any session.
  Every frame of a split heartbeat then has `sessions` null.

`vms` stays an array: the hub checks that list and does not use it, so a failed read of the VMs stays an empty list.

## The hub

`agent_hub.stream.presence.heartbeat` never counts such a heartbeat as one that left a session out.
No column, no key and no migration.

## Roll-out

The hub first: an older hub refuses a heartbeat with `sessions` null and closes the socket.
An older runner goes on sending an empty list when the read fails, until its next release; no minimum runner version rises.
