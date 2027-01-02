# ADR-5845: A device is retired online or offline

Status: Accepted (2027-01-02).
Amends [ADR-1006](1006-retiring-a-device-that-will-not-return.md) (§2 and C2, C8, C9, C10 and C11 of its contract).

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-76](../KONZEPT.md#e-76), [E-91](../KONZEPT.md#e-91), [E-105](../KONZEPT.md#e-105)
- Deviates from DESIGN.md: no
- Summary: `POST /v1/platform/devices/{device}/retire` retires a device whatever its presence, and no step on the device is needed.
  A platform operator retires every device, an admin of an organization the devices that organization owns.
  The transaction that retires the device also ends its connection; the answer and the audit row count the sessions and VMs the retirement ends.
  A runner whose key the hub refused for good ends its push and its connection instead of asking for ever.

(Numbered after its pull request, `adr/README.md`.)

## Context

ADR-1006 retires a device that will not return, and only while it is offline.
To take a running device out for good, somebody had to stop its runner first, on the device itself, or wait until it was away.
Everything the retirement does is the hub's alone, so the device's presence decides nothing about it.

## Decision

### 1. No condition on the device's state

The check for an online device and its refusal `409 conflict` `device_online` are gone.
The device is not asked and takes no step (E-76).

### 2. Who may retire

The platform role `operator` for every device, and an active admin of the organization that owns an org device for that device (`agent_hub.platform.retire.allowed`).
Anybody else gets `403 forbidden`.
So does an admin of an organization for a platform device, for another organization's device and for an unknown one: the refusal does not say whether such a device exists.
The founder of an organization is one of its admins; the membership log knows no further role of an owner.

The existing route takes both rights, as other routes of the hub do.
One route keeps one command, one action of [agent-parity.md](../agent-parity.md) (E-91), one contract and one place where a device is retired.

### 3. The connection ends with the retirement

The transaction ends the presence row that has not ended, sets the device's offline time and audits `device.disconnect` (`agent_hub.stream.presence.end`).
So no reader sees a retired device online, and no heartbeat of the old connection counts any more.
After the commit the hint `decertified` closes the socket with code 1008.
Every later request of the device is `401 key_revoked`, and every new connection is refused.
A refused request writes no audit row and the one log line of every request, bounded by the rate limit of its key.

The end is announced once with the signal `device.presence`, as every end of a connection, before `device.retired`.
Some areas follow only that signal, such as the operations page, which shows the change at once by it.
The authors of prompts pending at the device are not told that these wait for it, because a retired device never returns; the sweep settles their tasks (§4).

The audit rows of a retirement are written with one append, so the time the global audit lock is held does not grow with one append per failed device request.

### 4. The work on the device

The signal `device.retired` runs the device-failure sweep right after the answer (ADR-1006 C4), and the sweep's own job is the safety net (E-105).
Each task moves to another device, with a successor session and the repeated instruction; without another device its sessions end.
Every session there ends `stopped` with `device_failed`, which `GET /v1/tasks/{task}` shows, so no task is lost silently.
The sweep runs outside the request, because its length grows with the number of sessions.

The answer and the audit row `device.retire` count what was there at the commit: `sessions`, the sessions that had not ended, resting ones included, and `vms`, the VM rows marked deleted.
A repeat answers 0 for both.

The runner confirms the refusal of its key for 60 seconds before it tears down its VMs (05-runner.md §3.5).
Until then a VM of the retired device may still run there, while the hub takes nothing of it any more and the task may already go on elsewhere.
This is the same as after a decertification.

### 5. The runner stops asking

After the teardown of a revoked device the tasks `sync` and `ws` end for good (`agent_runner.sync.tasks.until_revoked`).
Before, they asked the hub again every 30 seconds for ever, although it refuses the key for good and the reconcile run halts already.
The runner decides nothing new: it follows the confirmed refusal by which it also deletes its VMs and keys.
The raise file `ADR-5845` names what an older runner does instead; the minimum runner version does not rise for it (ADR-1932).

## Rejected alternatives

- **A route of its own below the organization.**
  It would retire a device in a second place, with a second command and a second contract, for the same effect.
- **Waiting until the device carries no work.**
  A device whose work never ends could not be retired; whoever wants the work to end there first pauses the device.
- **Ending the sessions inside the request.**
  The time of the request would grow with the work on the device.
- **A hint that tells the runner to shut down.**
  The refusal of its key already says it, also to a runner that was away when the hint was sent.

## Consequences

- A running device is taken out for good with one call, without access to it.
- The log entries only a key holder can sign stay owed as before (`owed`, ADR-1006 §4).
- A hub from before this decision refuses an online device and an admin who is no operator; the command shows that refusal as it is.
