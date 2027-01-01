# ADR-4674: Data between two devices passes a process of the hub of its own

Status: Accepted (owner decision of 2026-12-31); amends decision D-2020-13 of [ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) and section 4 of [ADR-1776](1776-placed-test-runs.md).

- [KONZEPT](../KONZEPT.md): [E-67](../KONZEPT.md#e-67), [E-87](../KONZEPT.md#e-87), [E-92](../KONZEPT.md#e-92)
- Deviates from DESIGN.md: no
- Summary: The workspace, the results and the calls between a session's device and the device of its VM pass the relay, a process of the hub of its own.
  The main process still admits every end and records every stream, and it carries none of their bytes.

(Numbered after its pull request, `adr/README.md`.)

## The defect

Since work VMs run on any device, their data passed the main process of the hub as text frames on the device sockets.
Each fragment was read as JSON, checked, copied and sent again on the one event loop that also answers every call and takes every report of a device.
Under load that loop was full, so the reports of the devices came minutes late, the hub took working devices for silent ones, and starts of sessions ended as `stalled`.
Faster handling of a frame moves that point but does not remove it, because the data still competes with the coordination for one processor core.

## Decision

1. **The relay is a part of the hub and a process of its own.**
   It is the module `agent_hub.relay.server` of the hub's image, started as `python -m agent_hub.relay.server`, with a processor limit of its own.
   A release of the hub does not restart it: the environment names the commit it runs on its own, and changes it only when the relay itself changed.
   It is one way for data between two devices, not a second hub: it has no database, no file, no secret and no route of the Agent API.
2. **Each end opens a connection of its own.**
   An end connects outward with WebSocket to `GET /v1/relay` of the relay's origin, so no device and no VM opens a listener.
   The relay pairs the two roles of one placement and phase and hands each binary message of one end to the other unread.
3. **The hub decides who may join, the relay only checks its signature.**
   The hub admits an end exactly as before and then signs a ticket with its signing key for one device, placement, phase and role (`agent_hub.relay.ticket`).
   The relay knows the public key alone.
   A ticket opens an end for 60 seconds and lets it run for five minutes.
4. **Every stream renews its tickets.**
   Its ends ask the hub with `run.renew` every minute, the hub admits them again, and the end hands the fresh ticket to the relay.
   A refusal ends the stream at once: the end closes its connection and hands out nothing that still waited.
   A ticket that runs out ends it as well, so the hub may be away for about four minutes before the open streams end.
   This takes the place of the hub's own hourly check on this way, and of the hour after which a transfer of a run ends.
   A device that is decertified gets no further ticket, and the hub tells the other end of each of its streams at once, which leaves, whether the device is connected or not.
   A device that may no longer be used for another reason is found by its next heartbeat or connection, and its streams end the same way, also when the signature check already refuses that connection.
5. **A receiver sets the pace.**
   The credit of ADR-1776 stays between the two ends, a grant beyond the window ends the stream as before, and the relay reads no more from an end than its peer takes, so it holds a few messages per end and never a record.
   A receiver that takes nothing for about 40 seconds no longer answers the relay's ping and loses its connection.
6. **Both ends take the same way, chosen by the hub.**
   They use the relay when the hub knows its address (`AGENT_HUB_RELAY_ORIGIN`) and both devices announced `run.relay` on their present connection.
   With an older runner at one end both stay on the device sockets, which work as before.
   A relay that cannot be reached breaks the stream, and the caller begins again; there is no silent second way.
7. **The hub still records each stream.**
   `run_stream.connect` is written when the source reports that the relay paired the stream (`run.began`), because an end that holds its ticket may still never reach the relay, and `run_stream.close` with the reason, the seconds and the bytes when the source reports `run.ended`.
8. **No feature switch.**
   The address of the relay is a property of the environment.

## Addendum of 2026-12-31: an end waits behind no other device call

The two ends of a stream of calls are admitted one after the other, because the target opens its end only when the hub has admitted the source.
Each admission took a thread of the device calls and held up every later frame and heartbeat of its device socket, so with a crowded device lane the two waits added up.

- The hub judges the ends that wait, of all devices, together: one thread and one connection of the general lane at a time.
  When that fails each end is judged alone, so an error of one end ends no other device's socket.
- The end of a device that may no longer be used is refused with the admission itself, because the heartbeat that ends its socket may still wait.
- A device socket handles different streams and its heartbeats side by side, and the frames of one stream in their order.
- A heartbeat that waits keeps the time it arrived at and what its own frame named.
  The end of its socket waits for no heartbeat: one without a load measurement that has not begun by then is dropped, every other one is still recorded.
  Until the end of the connection is recorded in the database such a heartbeat counts in full; after it only its load measurement does.
  Such a measurement gets a free figure only when its disk figures are those of the capacity the hub holds, because the hub's reservations are counted against that one.
  Whether a measurement makes the score of its device fresh again is judged when it is recorded, not when it arrived.
- That the hub is reachable shows the arrival of a heartbeat, not its record, so a late record hides no gap in which the hub served nobody.
- While too many audit rows wait, only the sockets whose frames wrote such rows are read no further.
- The audit rows of the streams are written in their order by one task, soon after the frame and with the frame's time.
  It waits 80 ms for the audit lock, lets the connection go and tries again with a longer wait, at most 320 ms, so it gets its turn also while other writers queue for the lock, as long as that queue takes less than 320 ms.
  While it takes longer, the rows go on waiting.
- Rows that wait are lost when the process is killed; an orderly stop writes them, and names in the log what it could not write.
- No connection is added to either pool.

## Why this is safe

- Every record stays sealed for the peer device and signed by its sender (ADR-1776 section 5), so the relay reads and changes nothing, like the hub before.
- A ticket opens one end of one stream for 60 seconds, also again after its stream ended; the end then waits for a peer that holds a ticket of its own.
  The relay adds 30 seconds for a difference of the clocks, so these are 90 seconds when its clock agrees with the hub's and at most 120 when it is behind.
- A stolen ticket opens no more than that, and a role that is taken is given only to a newer ticket of the same device, never to a copy; the content stays sealed all the same.
- A decertified device loses its open streams at once while the other device is connected to the hub, and any device that may no longer be used after five minutes at the latest.
- The relay bounds the ends of one device (160) and of all devices (1024), the size of a message (64 KiB) and the time an end waits for its peer (60 seconds).
- The device takes the relay's address only from its hub and only as `wss`; `ws` counts only for a device whose hub is itself reached without TLS, as in tests.

## The new open connection

`GET /v1/relay` stays open for as long as its stream runs, which makes it a live channel of the kinds of section 5 of [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md).
The owner decided on 2026-12-31 that the hub gets it.
It is no call of the Agent API and runs on no event loop that answers one.

## Rejected

- Only faster handling of the frames in the main process: the data keeps competing with the coordination.
- A connection straight between two devices: it needs a listener on a device, which D-2020-7 and D-2020-13 rule out.
- A separate machine for the relay: the processor limit of its own already keeps the two apart, and one stack is easier to operate.
- A shared secret between hub and relay: a signature needs none.

## Measured

One machine on 2026-12-31, two devices in a process of their own exchanging records of 1 MiB for 12 seconds, and calls of `GET /v1/device/state` meanwhile.
The figures compare the two ways on that machine; they say nothing about the hardware of an environment.

| Way | Main process, share of one core | Data | Median of the calls | p95 of the calls |
|---|---|---|---|---|
| No data | 4 % | - | 4.5 ms | 5.4 ms |
| Device sockets | 98 % | 31 MB/s | 11.5 ms | 16.3 ms |
| Relay | 5 % | 1092 MB/s | 4.1 ms | 5.6 ms |

## Compatibility and rollback

- The order is: the relay runs and is reachable, then the hub gets its address; the runners may come before or after.
- Contract: the frames `run.relay`, `run.renew`, `run.began` and `run.ended` and the feature `run.relay` (`contracts/changes/ADR-4674.md`), additive.
- No migration and no stored form changes.
- Rollback: take `AGENT_HUB_RELAY_ORIGIN` from the hub's settings, and every new stream passes the device sockets again.

## Limits

- The relay may run an older or newer commit than the hub, so a change to the ticket or to the messages between the ends must be understood by both.
- A restart of the relay ends every stream on it; the callers open them again, as after a restart of the hub before.
- A restart of the main process ends no stream on the relay, but it forgets which ones were open: the `run_stream.close` of a stream that ends before its next renewal is then missing from the audit log, as is that of a stream whose source was revoked, while the relay's own log line has its reason, duration and size.
  When it restarts after it gave out the tickets and before it heard `run.began`, the `run_stream.connect` of that stream is missing.
- The reason `broken` of `run_stream.close` says that the end of the source failed, not why; the logs of the runner and of the relay do.
- After a rollback of the hub to a release without the relay, a runner with an open stream has its device socket closed twice; it then renews no more, and the stream ends with its ticket.
  Once the relay is back, its reports are sent, except those of a phase that has opened again meanwhile.
- The seconds and bytes of `run_stream.close` are the source device's own count.
