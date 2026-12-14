# HOT-46 – decisions (sessions learn the results of their calls)

Observed on 2026-12-01 from about 14:00 to at least 15:57 UTC: `get_operation` stayed `pending` while `runner.operation`
and `hub.operation` had the final state for minutes; `list_operations`, `workvm_status`, `workvm_exec` and
`get_subagent_result` ran into `timeout`, also against a new work VM; writes were executed.
New agents needed minutes
until `tools_ready` (HOT-42).

## Where the answer stayed

The operation ID is the guest's UUIDv7 at the call (`request_operation`), so `hub.operation.created_at` is the time the
session asked; `finished_at` is the runner's end.
By the report, `runner.operation` shows each of these operations
finished 2 to 3 s after the runner recorded it.
For the operations of the report (and two that call nothing outside):

| operation | type | asked (guest) | finished (runner) |
|---|---|---|---|
| 01a2321f-cb6d | `workvm.request` | 15:01:14 | 15:08:31 |
| 01a23224-8b43 | `github.create_branch` | 15:06:25 | 15:14:56 |
| 01a2323f-63b1 | `workvm.release` | 15:35:44 | 15:42:57 |
| 01a23241-5d1e | `github.list_pull_requests` | 15:37:54 | 15:43:57 |
| 01a2321e-cdcc | `github.list_identities` | 15:00:09 | 15:06:32 |
| 01a23219-0bc5 | `task.set_title` | 14:53:51 | 14:55:58 |

So 2 to 8 minutes passed **before** the runner recorded the request: the record waited in the VM's guest journal.
Every
call a session waits for is a journal record (`operation.request`, `platform.query`, `workvm.call`, `hub.relay`), and the
journal loop (`sessions.consume.VmJournal`) handles a VM's records strictly in order, part by part, each part one store
transaction that writes its outbox items under the device-wide outbox lock.
A read waited for every output, tool, hook,
terminal and usage record of every session of its VM before it; the guest gave up after 10 s (plus `wait_seconds`) and
`get_operation` turned that into the `pending` of `agent_guest/mcp_tools/get_operation.py` - the stale `pending` comes
from the guest, not from the runner or the hub.
The same path explains the work VM tools (a new work VM does not help:
the call never left the session's VM journal), the late `tools_ready` (also a journal record) and why writes "worked":
they ran when the loop reached them, minutes late.
A second, smaller wait: an answered read first wrote its audit and
event, which take the outbox lock as well (HOT-40 kept reads off the writers' connections, not off that lock).

Measured with the HOT-40 rig (`tests/platform/runner/storepool/test_read_lane.py`: real handlers, the daemon's pools,
nine more journals and the outbox push beside it; 4 cores): 20 reads spread over a backlog of 2 000 journal records of
30 sessions waited up to 13.0 s (median 10.7 s) - the time the loop needed for the backlog, above the guest's 10 s - and
0.5 to 1.1 s (median 0.15 to 0.26 s) with the priority lane, while the loop handled the same backlog.
The load test of
HOT-40 measured its reads with `spawn_query` directly, past the journal, and so never saw this wait.

## Decisions

1. **A priority lane per VM journal** (`sessions.lookahead.Lookahead`, started by `VmJournal.run` with
   `lookahead=True`, the wiring of `SessionService`).
   It reads the same guest journal ahead of the loop with a cursor
   of its own (never acknowledged) and hands every record of `FAST_KINDS` at once to the handler of its kind, in a short
   transaction on the store's read lane, bounded by 5 s. No guest change: it works with every golden.
2. **The loop stays the durable path.**
   It hands the same record to the same handler later; the handlers take a
   pending call once and record an operation once, so nothing is answered or recorded twice, and a record the lane
   could not hand over (error, time limit, restart) is handled by the loop as before.
3. **Turn order is kept.**
   The handlers stamp the acting user of the turn (`acting.stamp`), which `session.state`
   records set.
   A call behind a `session.state` record of its session that the loop has not committed waits for that
   commit (`deferred`, at most 1 024).
   Only the first calls of a turn can wait so; every later call of the turn and
   every call of another session goes at once.
4. **A read never waits more than 0.25 s for its audit** (`Subagents._recorded`, `RECORD_WAIT_S`): then it is answered and
   the audit and event are written when the lock comes (`query_audit_late`); a failed write stays
   `query_audit_failed`.
5. **Alarm above 30 s** (`sessions.readwatch`): pickup (record time to the runner taking it, in the lane or the loop)
   and answer of a read (less its `wait_seconds`).
   Fact line `runner.alert read_slow`, counter
   `agent_runner_device_reads_slow_total` with the Grafana rule `agent-runner-reads-slow`, and once per session in
   10 minutes the audit `runner.alert {alert: read_slow, value: <s>}` with the session as target, written in the
   background.
   The record time is the guest's clock; a malformed or future time counts as 0.
6. **`get_operation` needs no change of its own:** it answers from the runner's store, which has the final state 2 to
   3 s after the request; the stale `pending` was the guest's timeout of a read that never reached the runner in time.

## Open

- The loop's own throughput (about 150 records/s per VM in the rig, I/O bound: about eight store round trips per
  record) decides how late output and transitions reach the hub, and how long the first calls of a new turn wait
  (decision 3).
  The alarm and the pickup of the loop now show it; splitting the loop per session is the next step if
  it stays behind.
- The read lane of the store (4 connections, HOT-40) now also carries the lane's hand-overs, and an audit that waits
  for the outbox lock keeps its read connection while it waits.
  A hand-over that gets no connection within 5 s is left
  to the loop (and the alarm shows it); if that happens, the read lane needs more connections or the audits their own.
