# ADR-2964: The placement of a waiting session never waits for the audit lock

Status: Accepted (2026-12-26, the owner's rule that the placement gets a short lock of its own and that no attempt is lost silently).
Amends [ADR-1452](1452-all-work-symmetric-across-eligible-runners.md) section 3, under which the placement of a waiting session took the global audit lock before the placement lock, and [ADR-2431](2431-multi-session-routes-place-after-the-answer.md), whose scheduler's worker was one thread for the placements and for work that writes audit rows.

- [KONZEPT](../KONZEPT.md): [E-71](../KONZEPT.md#e-71), [E-87](../KONZEPT.md#e-87), [E-92](../KONZEPT.md#e-92)
- Deviates from DESIGN.md: no
- Summary: The automatic placements count one after another under a lock of their own, `occupancy.LOCK` (#2805).
  The placement of a waiting session takes that lock first and the global audit lock nowhere, so waiting subagents are placed while another transaction holds the audit lock, however long.
  A booking that writes audit rows takes the audit lock first and the placement lock second.
  A session whose turn meets a held lock is taken up again in the same pass and named in the log after the last round.

(Numbered after its pull request, `adr/README.md`.)

## Context

Every audited write of the hub holds the global audit lock (`agent_hub.audit.chain.AUDIT_LOCK`) from its first audit row to its commit.
In production on 2026-12-26 that lock was held in 95, 97 and 99 of 100 samples, with 2.2 transactions waiting on average.
The placement lock was the same lock then, and a waiting subagent only tried it.
PostgreSQL hands a released lock to the next transaction that waits, so a try almost never finds it free: 21,062 tries of 74 sessions failed in about 8 minutes while devices had room.

#2805 gave the placements a lock of their own and took the audit lock out of the judgement of a work start.
The placement of a waiting session still took both: a waiting child stood in the queue of the audit lock for at most 80 ms per pass, and a main session without a bound.

The placement of a waiting session writes no audit row.
It sets the session's device, decides its model access (`hub.access_decision`) and writes the task's state, its attention row and notices; the session's `session.requested` row stands since its creation.
It needed the audit lock for two other reasons: to count after every other booking, and to keep the state of a child's `subagent.request` from the read to the commit.

## Decision

### 1. The placement lock alone

`agent_hub.scheduler.occupancy.LOCK` is a transaction lock of the placements alone (#2805).
Three kinds of transactions take it, each in one order (`agent_hub.scheduler.occupancy`, "Lock order"):

1. A writer that appends audit rows and chooses a device: a registration, a new or moved session, an image build, a placed CI check.
   It takes the audit lock, then its rows, then the placement lock (`occupancy.lock`; `occupancy.try_lock` for a job that waits for nothing), then the access lock.
2. The judgement of a work start (#2805), which takes the placement lock alone.
3. The placement of a waiting session (`agent_hub.scheduler.reschedule`), new with this decision.
   It takes the placement lock while it holds nothing (`occupancy.lock_alone`), then the task row, the session row and the row of a first child's request, each with `NOWAIT`, then what it writes.

The second and the third kind run inside `audit.chain.without_audit_lock`: the functions they share with the first kind take no audit lock there, and an append raises `AuditNeeded` instead of waiting.

### 2. No circle

A transaction of the first kind may wait for the placement lock while it holds rows and the audit lock.
The placement of a waiting session never answers with a wait of its own: the rows are only tried, and every other lock wait of its transaction ends after 50 ms (`occupancy.TRY_WAIT_MS`, `lock_timeout`).
PostgreSQL looks for a deadlock after 1 s, so the placement gives way first and no other writer is ever chosen as the victim.
At most one transaction of the first kind can wait for the placement lock at a time, since it holds the audit lock then; so a placement that waits in the queue gets its turn between two of them.

### 3. The child's request

For a first child the placement holds the row of its `subagent.request` in share mode to its commit (`reschedule._request_held`).
Every writer of an operation's state locks that row for its change, so either the placement finds it held and gives way, or the writer waits and then sees the child on its device.

The attention row a placement writes may also record an event of a watched task (`agent_hub.orchestration.events.record`).
A pass of an orchestrator therefore takes only the very events it read, so one a placement records in between stays open for the next pass.

### 4. Endings stay under the audit lock

A first child whose request ended, or that waited too long, is ended with audit rows.
The placement's transaction is rolled back before its first write and the ending gets a transaction that takes the audit lock first and waits in its queue for at most 80 ms (`brief_audit_lock`).
Once a round found that lock held, its other endings wait for the next round, so they hold up no placement.

### 5. Nothing is dropped silently

A session whose turn met a held lock is rolled back and taken up again in the next of three rounds of the same pass (`ROUNDS`), 50 ms apart.
After the last round the log names it with the lock: `reschedule.held session=<id> lock=placement|row|audit`.
The session keeps the waiting reason its task and its first transition name, and the next pass takes it again.

### 6. Two threads

The scheduler's worker has one thread for placements and one for work that writes audit rows: the failover sweep after a retirement and the attempts after a stored model credential.
The job `scheduler.reschedule` places first; it hands those attempts to the second thread and ends leftovers afterwards.
*Amended 2026-12-31 by #4724: a third thread places the sessions a request left for the worker (`sessions.waiting`), so a start somebody asked for does not stand behind the passes the devices' capacity reports and the membership logs ask for.
An automatic attempt whose time is now asks for the same thread: one the watchdog creates without a wait, and one whose wait a person ends by writing in the task.
A fourth thread runs the failover sweep after a retirement, which goes through every failed device, so the attempts after a stored model credential do not stand behind it.
The placement lock still orders the placements of all threads, each for one short transaction.*
So no wait for the audit lock stands in front of a placement.

## Alternatives

- **A brief wait in the audit lock's queue before each placement.**
  It gives a turn while the lock changes hands quickly, and none while one transaction holds it.
  It also adds every waiting session to the queue that is the congestion.
- **Audit rows of the placement in a durable outbox, chained later.**
  Not needed, since the placement writes none; `AuditNeeded` keeps a later change from losing one.
- **The placement lock before the audit lock everywhere.**
  A writer holds the audit lock from its first event on and learns only later that it books, so the order cannot hold.

## Consequences

- Waiting subagents and main sessions are placed whatever the audit lock does.
- The audit chain is unchanged: one lock, no gap, the same verification.
- A request that books in its own transaction still waits for the audit lock.
- While hub processes of a release before #2805 run beside new ones, the old ones take only the audit lock for a booking; a placement may then count one booking too few until the last old process ends.
  The next heartbeat and the device's own refusal for lack of capacity correct it.

## Amendment (2026-12-31, #4773): a placed CI check

A placed CI check moves from the first kind of section 1 to the third: its decision (`agent_hub.ciplace.jobs.step`) appends no audit row, so it takes the placement lock alone (`occupancy.lock_alone`) and then its row with `SKIP LOCKED`.
Until then the job tried the audit lock, and on 2026-12-31 the checks of the hub's own queue waited an hour while devices had room.
A step that gets no lock is no judgement of the devices any more: the check run names the reason a check waits for (spec 16 §18.1c).

## Amendment (2027-01-02, #5918): the workgroups take turns

The third thread of section 6 finished the pass of one workgroup before it began the next, so a start stood behind the whole queue of another workgroup.
It now places one waiting session and then gives the next workgroup its turn (`agent_hub.scheduler.signals`).
A start waits there for at most one session of each other workgroup, and the pause between two rounds of a pass holds up no other pass.

A pass over several workgroups, after a device's signal or by the job, still takes the most urgent tasks first.
Within one urgency the workgroups take turns as well (`reschedule.in_turn`), and each keeps its own order by age.
When room is scarce, it is therefore shared between the workgroups instead of going to the oldest sessions of one of them.

Not chosen: a thread per workgroup.
The placement lock orders all placements anyway, so more threads would only wait for it, each with a connection of the pool.
