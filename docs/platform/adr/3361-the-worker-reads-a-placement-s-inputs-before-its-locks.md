# ADR-3361: The worker reads a placement's inputs before it takes the locks

Status: Accepted (2026-12-27).

- [KONZEPT](../KONZEPT.md): [E-71](../KONZEPT.md#e-71), [E-87](../KONZEPT.md#e-87)
- Deviates from DESIGN.md: no
- Summary: Right before a waiting session's turn the scheduler's worker reads, without a lock, which devices open a subscription of the session and the access inputs for its probable device.
  Under the locks it reads only what another placement or a person can change, checks that no list moved, and makes the decision there.

(Numbered after its pull request, `adr/README.md`.)

## Context

- [ADR-2431](2431-multi-session-routes-place-after-the-answer.md) took the placement of a main session out of the request, and [ADR-1963](1963-the-access-decision-reads-a-prepared-candidate-list.md) prepared the lists the access decision reads.
- The worker's transaction still held the placement lock from the first read to the commit, and until [ADR-2964](2964-a-placement-never-waits-for-the-audit-lock.md) the global audit lock with it.
  At 1,000 candidates of one organization it held them for up to 145 ms, and every waiter spends that time in one statement ([ADR-1191](1191-every-hub-api-call-answers-within-100-ms.md): no statement over 100 ms).
- ADR-2964 took the audit lock out of the placement but shortened no hold: a request that places work still holds the audit lock while it waits for the placement lock.
- The commit was no part of it (0.7 ms on average): the time went into reading and judging the candidates, most of which no other placement changes.

## Decision

1. **A plan per session, right before its turn** (`agent_hub.scheduler.ahead`).
   In a transaction of its own that takes no lock, the worker applies the filters of the turn, asks every usable device whether it opens a subscription the session may run on, picks the device the turn will probably take, and looks at the access decision on it.
2. **The turn decides under its locks as before.**
   It reads again the candidates, their occupancy, reservations and pending sessions, the task's device, model and program, the placements on each subscription, and every limit.
   The plan is never a decision: a device that left, or a session that got one meanwhile, is seen by the turn.
3. **The organization's subscriptions are taken only while their lists stand.**
   One statement compares the versions of every list read (`candidate_rows.versions_now`: the log heads, and the number and newest time of the uses).
   When one moved, everything is read again under the locks.
4. **Drafts and figures are taken only for the same device and the same limits.**
   Another device or a new limit has them made again from the lists of the plan.
5. **What may be as old as the plan** is a reading, a need mark, whether a device opens an owner's record, and which devices open a subscription.
   A change of these that commits in the few milliseconds after the plan does to this session what it does when it commits right after the decision, which was always possible.
   The runner checks the record it is ordered to use in either case.
6. **Without a plan the turn reads everything itself**, as before: a candidate that became usable since, a hub without the key of the prepared lists.
   A session another transaction held is planned again in the next round of ADR-2964.

## Consequences

- The lock is held for the reads that must be fresh, the choice and the writes.
  The measured holds before and after are in [V7](../hub-call-inventory/V7.md) and [V6](../hub-call-inventory/V6.md).
- The worker's whole work per session grows by the reads made twice (the candidates, their occupancy and the task's filters); no request waits for them.
- The order of the locks does not change, and no lock is added.
- `tests/platform/hub/models/test_access_ahead.py` holds that a decision with a plan is the one without it; `tests/platform/hub/scheduler/test_reschedule_ahead.py` holds that the plan takes no lock and that the turn decides on what holds under its own.

## Alternatives considered

- **Only taking the audit lock out of the placement** (ADR-2964, merged beside this decision): it separates the placements from the audited writers, but shortens no hold.
- **Taking the plan's decision when nothing moved**: the versions cover the lists, not the occupancy or the placements on a subscription, so two sessions could be placed on the same last place.
- **Keeping the lists in the process between sessions**: the hub would need to invalidate them on every write; the version check per session costs one statement and needs nothing kept.
