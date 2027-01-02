# ADR-5802: Every wait for the audit lock stays within the maximum

Status: Accepted (2027-01-02), to repair a violation of the response times of the device calls.

- [KONZEPT](../KONZEPT.md): [E-58](../KONZEPT.md#e-58)
- Deviates from DESIGN.md: no
- Summary: The writers of the audit chain go to its lock in one line of two per process, a push ends its part once it held the lock for a set time, and a registration that waits longer is answered `queued` and asked for again.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The audit chain has one lock for the whole hub, held to the commit of its writer ([ADR-063](063-audit-completeness-and-volume.md)).
  A statement that asks for it waits for every writer ahead of it.
- Every request and every statement stays within its maximum, 500 ms unless the endpoint names another one ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md), [ADR-4525](4525-every-endpoint-has-its-own-maximum-response-time.md)).
- Measured in the hub's process with twelve devices that work off 360 items each (`docs/platform/measurements/audit-lock`), before this decision:
  - beside one thread that computes, a push held the lock for 0.46 s in the median and 0.73 s at most; in an idle process for 0.04 s;
  - a registration waited up to 1.8 s in one statement and 3.7 s in all, a statement of a push up to 1.3 s;
  - beside two such threads a statement waited up to 4.1 s.
- Three causes add up.
  - Up to ten device calls stood in the database for the lock at once (`agent_hub.audit.turns`), so the last one waited for nine transactions.
  - A part of a push ran some 440 statements under the lock.
    After each one its thread waits for its turn in the process, so the time of a hold grows with everything else the process computes.
  - The first registration and the first push of a process looked through every area for the fields of the answer and the hooks of new events while they held the lock: 0.2 to 1 s, once per process.
- No setting of the database changes either: it hands the lock on in the order of the asks, and its own work for a hold is a few milliseconds.

## Decision

1. **One line per process.**
   The pushes, the registrations and the other device calls that take the lock share one line (`agent_hub.audit.turns.LINE`).
   Two of them have a place: the writer that holds the lock and the next one.
   All others wait without a thread, a connection or a lock request.
   The second one does what comes before the lock and then waits in the process for the first one's commit (`next_writer`), for at most 1 s, not in a statement.
   A registration goes first, and after three of them one of the others has its place.
2. **A hold has a time, not only a number of items** (`agent_hub.outbox.holds`).
   A part of a push ends before its next report once its reports held the lock for 0.15 s, and the whole hold is meant to take at most 0.25 s, half of a statement's maximum.
   A longer hold gives the next part, of any device, fewer reports in proportion, a short full one gives it one more: at least one and at most the sixteen of before.
   The rule also covers a part of steps without an event, which had no bound.
   What a part leaves comes with the next one; nothing is refused or lost.
3. **A registration is accepted and answered later.**
   A runner that names `later` in `POST /v1/device/operations` gets `{"queued": <operation>}` when the decision is not there within 0.1 s.
   It asks with `POST /v1/device/operations/answer`, which waits at most 0.2 s, first after 0.25 s and then after pauses that double up to 1 s.
   The decision is made once, by the same work that would have answered; nothing else about it changes.
   A runner does so only toward a hub whose device state names `operation_answers_later`, and the registration of an older runner is answered as before.
   A hub that restarts forgets what it had not decided: the runner registers the same operation again, which is a repetition by the rule that exists.
4. **A job waits for the lock in short rounds.**
   No wait of a job's round lasts longer than 400 ms in the database.
   A step that was refused several times waits for a place in the same line instead, without a lock request ([ADR-4716](4716-the-mirror-runs-in-a-process-of-its-own.md) section 7).
   That covers the guard of the open pull requests.
5. **The summary of the events appends all its rows at once** (`agent_hub.audit.eventbatch`), not one after the other under the lock.
6. **What a writer looks up under the lock is discovered at the start of the hub** (`agent_hub.app.configure_registries`).

## Who else can wait the same way

The line bounds the device calls and the jobs named above.
Whoever takes the lock outside it stands in the database's queue behind at most one writer of the line and the others from outside.
Every hold of a push is short now, so its wait is short as well; it has no bound of its own.

- **Calls**: every write that appends its audit row itself, listed in [`waits.md`](../measurements/audit-lock/waits.md).
  Not among them are the calls whose row waits in `hub.audit_read_wait` while the lock is held (`agent_hub.audit.readwait`), and the reads.
  The involvement in a pull request, its link, its watch, its outcome and the commit of a context (`agent_hub.http.timing.WRITER_ROUTES`) can wait as well, and take a place in the line.
- **The signal worker of the notifications** (`signal notifications`, `agent_hub.notifications.rules`).
- **Jobs that wait in the lock's queue without a round**:
  - `stream.presence_expire`, `audit.event_batch`, `ops.log_access`, `ops.collect` and `ops.alerts`;
  - `agents.unclaimed_purge` and `agents.restore_bound`;
  - the steps of `agent_hub.attention.signals`, `agent_hub.attention.standstill`, `agent_hub.cistart.store` and `agent_hub.coordinator.hubleads`;
  - those of `agent_hub.mergepolicy.constraints`, `agent_hub.models.access`, `agent_hub.records.outside_write` and `agent_hub.records.outside_merge`;
  - those of `agent_hub.sessions.model_retry` and `agent_hub.sessions.signals`.
- **Jobs that wait in rounds**, each bounded since this decision:
  - the open-pulls guard (`agent_hub.openpulls`), `agent_hub.attention.store`, `agent_hub.contexts`, `agent_hub.monitor` and `agent_hub.redrepair`;
  - the merge obligations, `agent_hub.models.pending`, `agent_hub.stream.backlog` and `agent_hub.sessions.first_start`.

  Before it their later rounds waited up to several seconds in one statement.

## Consequences

- While the process is busy a push stores fewer items in a part, and its device sends more pushes.
- A registration that would have waited seconds in one request now takes several short ones.
  The pauses between the asks can add up to 1 s to the time until the session has its decision.
- The time a push itself takes grows with the parts it runs.
  Its request is answered before the work by [ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md) section 4 with #5783, not here.
- The line is one per process: during a rollout two hub processes have one each, and a statement then waits for one more writer.

## Alternatives considered

- **Only the line**: a single hold was longer than the maximum, so the next statement in the line was too.
- **Only a smaller fixed number of reports**: what fits beside two computing threads would divide the pushes of an idle hub into four times as many transactions.
- **A bound on the wait of a push in the database**: it would end the statement in time and lose the work that comes before the lock, and the next try stands at the end of the queue.
- **A chain per organization**: it would divide the lock, but the chain proves the order of the whole hub, and the devices of one organization would still wait for each other.
