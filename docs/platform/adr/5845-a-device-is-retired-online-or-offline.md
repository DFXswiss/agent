# ADR-5845: A device is retired online or offline

Status: Accepted (2027-01-02).
Amends [ADR-1006](1006-retiring-a-device-that-will-not-return.md) (§2 and C2, C8, C9, C10 and C11 of its contract) and [ADR-2964](2964-a-placement-never-waits-for-the-audit-lock.md) (§5).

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
From the commit on the hub refuses everything signed with the device's key, in three forms:

- a signed HTTP request is `401 key_revoked`;
- the upgrade of a new WebSocket is refused with HTTP 403, which carries no error code;
- an open socket is closed with code 1008, by the hint `decertified` after the commit.

A connection whose presence was stored but whose socket was not registered yet when that hint was sent reads the device's state again after it is registered and closes itself with 1008 (`agent_hub.stream.service.run_device`).
A registration of an operation that the signature gate let in before the commit reads the retirement again under the audit lock and is `401 key_revoked`.

The guest links of the device's VMs have a key and a lifetime of their own, so the refusal of the device's key does not reach them.
They count as ended with the retirement: a report is `401 key_revoked`, an unused code `404 not_found` (`agent_hub.guestlink.store`).
Both read the device's mark in the statement they run anyway, so nothing is written to the links.

A refused request writes no audit row and the one log line of every request, bounded by the rate limit of its key.

The end is announced once with the signal `device.presence`, as every end of a connection, before `device.retired`.
Some areas follow only that signal, such as the operations page, which shows the change at once by it.
The authors of prompts pending at the device are not told that these wait for it, because a retired device never returns; the sweep settles their tasks (§4).

The open pages learn of it by the frame `device_retired` with the device's ID alone (E-105).
It goes to the organizations whose device list shows the device and to the people who read the platform overview, as the frame `device_waiting` does.
None of the existing frames fits: `device_waiting` carries a figure of the device, and `platform_operations` stands for the operations page.
The page reads its lists again with its own rights.

The audit rows of a retirement are written with one append, so the time the global audit lock is held does not grow with one append per failed device request.
Everything the answer and the hints only read is read before that lock is taken, so it is held for the append and the commit.

### 4. The work on the device

The signal `device.retired` runs the device-failure sweep right after the answer (ADR-1006 C4), and the sweep's own job is the safety net (E-105).
Each task moves to another device, with a successor session and the repeated instruction; without another device its sessions end.
Every session there ends `stopped` with `device_failed`, which `GET /v1/tasks/{task}` shows, so no task is lost silently.
The sweep runs outside the request, because its length grows with the number of sessions.

The answer and the audit row `device.retire` count what was there at the commit: `sessions`, the sessions that had not ended, resting ones included, and `vms`, the VM rows marked deleted.
A repeat answers 0 for both.

No work is placed on a retired device, and no session stays there unseen (`agent_hub.scheduler.occupancy`, "A device that is retired meanwhile"):

- The placements without the global audit lock - a waiting session, a CI check, a work start - hold the row of the chosen device in share mode to their commit.
  The retirement needs that row: it either waits for the placement and counts its session, or the placement finds the device retired and is decided again.
- A placement that holds the global audit lock reads under it which candidates are still active.
  The retirement takes that lock before its commit, so such a placement either sees the retirement or has committed before it; the sweep after the commit then sees its session.
  The counts of the answer can miss a session that is placed this way between the count and the commit.

A CI check, a test run or a work VM that was placed on the device before is not ended by the sweep: it ends or is placed anew by the same bounds as on a device that stays offline.
The retirement takes no placement lock: it would hold it together with the device row and make every placement wait.

**The overlap window.**
The runner confirms the refusal of its key for at least 60 seconds before it tears down its VMs (05-runner.md §3.5).
Its reconcile runs, which ask the hub, are 30 seconds apart, so the teardown begins about 60 to 90 seconds after the retirement, and later when the runner was not running or could not reach the hub.
Until then a VM of the retired device may still run there, while the task may already go on elsewhere.
In that window:

- the hub takes nothing signed with the device's key and no report of its guest links;
- work already started outside the hub goes on and is not undone: a command in the VM, or a call the VM or the runner already made to another service;
- an operation the hub accepted before the retirement may still be carried out by the runner, and the hub does not take its result.

This is the same as after a decertification, except for the guest links, which a decertification leaves as they are.

### 5. The runner stops asking

After the teardown of a revoked device the tasks `sync` and `ws` end for good (`agent_runner.sync.tasks.until_revoked`).
Before, they asked the hub again every 30 seconds for ever, although it refuses the key for good and the reconcile run halts already.
The runner decides nothing new: it follows the confirmed refusal by which it also deletes its VMs and keys.
A refused upgrade carries no reason, so it is not final by itself: the WebSocket tries again with its backoff until the probe of the failed reconcile runs (`GET /v1/device/state`, `401 key_revoked`) is confirmed, and then the attempts end with the push.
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
