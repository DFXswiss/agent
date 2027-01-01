# ADR-4716: The webhook mirror and the reconciliation run in a process of their own

Status: Accepted (2026-12-31).
It amends [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md): the reconciliation leaves the job `pulls.read`.
It amends [ADR-1914](1914-every-github-quota-wait-is-a-defect.md) (section 2b): a pass of the fold repeats its steps.
It builds on [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) and [ADR-2939](2939-the-facts-of-a-merge-are-built-by-the-event.md) and changes none of their conditions.

- [KONZEPT](../KONZEPT.md): [E-66](../KONZEPT.md#e-66), [E-83](../KONZEPT.md#e-83), [E-87](../KONZEPT.md#e-87), [E-105](../KONZEPT.md#e-105)
- Deviates from DESIGN.md: no
- Summary: The jobs a build of merge facts depends on run in a process of their own, the hub runs them itself while there is none, and no job holds a thread while it waits for a lock.

(Numbered after its pull request, `adr/README.md`.)

## 1. Context

The mirror answers a build of merge facts instead of GitHub only while it is current: its projector has applied every delivery stored before the build, waited for at most 2 seconds (`hubfacts.PROJECTED_S`), and the repository was reconciled at most 120 seconds ago.
Production's figures of 2026-12-31:

- No build was answered by the mirror since 2026-12-29.
  Of 123,146 requests of builds counted in 24 hours, 37 % were sent for the reason `projecting` and 20 % for `not_reconciled`; the reason `gap` (44 %) is the work of #4715.
- The projector's position stood still for at least 139 seconds while deliveries kept arriving (3,100 to 5,000 an hour); another time it caught up 65 deliveries in about 5 seconds and then stood still for more than 30.
- The eight coordinated repositories were reconciled 170 to 218 seconds ago, at an interval of 60.
- 37,828 reports of the executors waited for their fold, the oldest for about 11 hours; the fold took 16 in the 40 seconds in which about 36 arrived.
- About 100 jobs share at most 5 threads.
  In 15 minutes the slow statements of jobs took 1,122 seconds, 1,041 of them waiting for an advisory lock, and 5 to 11 of the 22 database sessions waited for one in each of 20 samples.
- Requests waited for a thread for 709 ms in the median and 3,336 ms at the 95th percentile, in one Python process with 99 threads that used about 1.45 of its 2 cores.

How much of the standstill came from the waits for locks and how much from the busy process is not proven.
So this decision removes both.

## 2. Two processes, and a lane for each job

1. **The lane jobs** are `ghmirror.project`, `ghmirror.compare`, `deliveryledger.compare`, `pulls.reconcile` and `github_budgets.fold` (`agent_hub.mirror.LANE_JOBS`).
   The first four are what a build depends on; the comparison and the fold are there because they work on the same tables or must not wait behind other jobs either.
2. **A lane is one thread for one job** (`agent_hub.mirror.lane`), with connections from a pool no other job and no request uses.
   So a slow pass of one of the five delays no other.
3. **The mirror process** `python -m agent_hub.mirror.server` runs the lanes from the hub's image with the hub's environment, under a processor limit of its own.
   It serves `GET /health` alone and writes `agent_hub_mirror.prom`.
4. **The reconciliation is a job of its own**, `pulls.reconcile` (`agent_hub.pulls.reconciler`).
   As a step of `pulls.read` it waited for every build and every queued read of that pass, which more threads or another process would not have changed.
   The job `pulls.read` stays in the hub with the reads an event asks for, and so do the builds (`pulls.ready`).
5. **What stays in the hub** is all that answers a request, holds a stream or decides: the mirror process decides nothing about a pull request.

## 3. Who runs the lanes: a duty per job

1. Each process that can run the lanes keeps one connection of its own with session advisory locks: one per job (the duty) and one, shared, that says that a mirror process is ready (`agent_hub.mirror.duty`).
   The locks end with the process, however it ends, so no lease has to run out after a crash.
2. A mirror process takes the shared lock once it can read GitHub, then every duty that is free.
   A second one waits beside it as the standby and takes the duties the moment the first one ends.
3. **While no mirror process is ready the hub runs the lanes itself** (`agent_hub.mirror.standin`), on threads and connections of their own.
   So the first release of the hub needs no service, and stopping the service is the way back.
   Nothing is configured for it, and no switch exists.
4. When a mirror process becomes ready, the hub begins no further pass and gives each duty back after that job's running pass.
   It looks twice a second, so a takeover in either direction takes about a second (measured in section 8).
5. A process that loses its connection stops its lanes, and a frozen one loses its session after 15 seconds (`idle_session_timeout`).
   Every look asks the database which locks the session holds, so a process that holds everything and has nothing to take is never idle that long, and a lock that is gone shows at once.
   A pass that runs at that moment ends by itself, possibly beside the first pass of the next holder.
   Every lane job allows that by itself, so no pass has to be ended from outside:
   - the projector and the comparison of the mirror each step under a lock of their transaction and move their position in it;
   - the comparison of the ledger holds its lease per webhook and proves it in every transaction, also in the one before each request that asks GitHub for a delivery again;
   - the fold skips the reports another step holds and deletes what it folded in the transaction that counted it;
   - the reconciliation reads GitHub's list once more, its earlier first page writes nothing over a later one, and each pull request is read by one of the two (section 4).
6. **No work is lost** by a crash, a stop or a takeover, because a job finds its work in the database: the stored deliveries after the position, the reports not folded, the repositories whose reconciliation is due.
   A pass cut in the middle rolls its transaction back.
7. A pass beyond its bound (120 seconds for the projector and the fold, 600 for the jobs that wait for GitHub) cannot be ended from outside its thread, so the mirror process ends itself and is started again.

## 4. What the two processes share

Each part that lived in the memory of one process, and its form between two:

- **The rate guard.**
  Each process keeps its guard per installation and tells the other every reading and every hold, at most twice a second (`agent_hub.mirror.quota`).
  A word is taken by the guard's own rule for an answer, the lowest remaining of a window and the latest end of a hold, so a late or doubled word changes nothing.
  The guard pauses at 200 remaining points, more than the other process spends in half a second.
- **The reader's client and the current reader.**
  The reconciliation has its own reader, client and queue.
  In one process it uses the guard of the hub's reader; between two the guards are exchanged as above.
- **No read twice.**
  What the reconciliation finds is read in the pass that found it; no time is waited for its event.
  A reader owns the read of a pull request at the database while it runs (a session lock on a connection of its pool, so a crash frees it).
  The other reader does not wait for it: it goes on, and the pull request comes back in its next pass; after 60 seconds it reads it all the same, for an owner that stands still.
  With the read in hand a reader looks again whether it is answered: by a read that began when the reason arose or later, and for what the reconciliation found also by a row that no longer differs from what GitHub listed.
  Only the reader that read it last asks again for a merge state GitHub still computes, and an answer older than the stored one is not written.
- **A change without an event.**
  What the reconciliation writes and no delivery had brought is a defect of the event path, logged as `metric pulls_reconcile_lost` with the repository and the pull request or branch.
  A moved branch is judged 5 seconds after it was found, since GitHub does not say when it moved: it is lost when no push of it was delivered until then (`hub.core_branch.pushed_sha`).
  A pull request's change younger than 5 seconds at GitHub is only noted, since its delivery may still be on its way, and a merge state GitHub computed or a changed rule of the hub is no such change, since no delivery says it.
  A change the hub's reader had an event for and did not reach in time counts too: that path was too slow.
- **No older answer over a newer one.**
  Two reconciliations of one repository can overlap: at a takeover, and when an event asks the hub's reader for a page while the lane reads one.
  What each writes of the repository, its branches and its lists is ordered by the time its read began (`hub.core_repo.read_at`): under the lock of the repository's row, a first page whose read began before that of the stored one writes nothing, and that reconciliation ends there without a mark, because the later one covers it (`store.superseded`).
  The later one can still fail or be held after its first page, so the lane looks in each following pass how it ended (`store.covered`).
  Complete, it has read everything the dropped one would have, and GitHub is not asked again.
  When a read of the repository failed since or GitHub refused the repository, the lane reconciles it again at once.
  When the row says neither, the later one is slow or was given up, and no time tells the two apart: its mark comes only after every pull request it found is written.
  So each reader holds a lock of every repository it reconciles (`agent_hub.pulls.underway`): a session advisory lock, shared, since two readers may reconcile one repository at once.
  It takes the lock before it asks GitHub, and after each reconciliation and each pass it holds exactly those it still has to finish, so a hold, a failure or a full queue leaves none behind.
  The locks go when its lane halts, and with the session when its process ends.
  From 30 seconds after the drop on the lane asks in each pass for the same lock exclusively.
  Not granted, somebody still reconciles the repository, and the dropped one waits, however long that takes.
  Granted, nobody does: the lane looks at the row once more, since a mark is written before its lock is given back, and reconciles again at once if there is still none.
  The 30 seconds decide nothing by themselves; they give a reader that could not take its lock, or one of an older release, time to complete.
  A reader that gets no connection or no lock in time, or whose session broke, reads on without it and takes it again after that reconciliation or pass; until then it can look given up, which costs one request and never leaves a repository unread.
  A process that stands still without ending keeps its locks; the lane's own next reconciliation, due one period after the dropped one, asks for no lock and bounds that wait.
  A repeat that is dropped as well waits its period, so two readers never drive each other.
  The read errors and the recorded failures follow the same rule, each by the start of its own read: a failure after the first page of the same reconciliation is recorded.
  Nothing waits for the other reader, only for the row during its short write.
  The proofs of the default branch's ancestry keep their own rule: an older answer never confirms anything, and a break it shows still counts, which is the safe side.
  The times are those of the hub's clock; both processes run on one host.
- **The repositories an installation reaches** come from `hub.installation_reach`, which the hub keeps, so the second process does not list them again.
- **The changed pull requests** (`pulls.told`, and with it the wake of `pulls.ready`) and the request to decide again (`heads.decide_again`) go over PostgreSQL's `NOTIFY` on the channel `hub_mirror` (`agent_hub.mirror.link`), so an event the reconciliation finds still begins a build at once.
  The hub's interval stays the safety net for a lost notification, and after each connect the hub looks at everything once.
- **Frames for browsers** go over the live bus the hub processes have already (`agent_hub.stream.bus`).
- **The counters of GitHub requests** (`github_calls`) and the meter of the budgets are counted in the process that sends.
  The meter is written to the database by each; the counters stand in `agent_hub_mirror.prom` with the label `process="mirror"`.

**The quota.**
Of two readers that want the same pull request one asks.
An unchanged repository whose list has one page costs one list request per interval, as before.
Where two reconciliations of it overlap, each has sent its own, two in that interval: as many as the one reader sent before when an event asked for the page beside the interval, or when a restarted hub read every repository anew.
The dropped one is not repeated when the later one completed, nor while it is still under way, also when it completes after more than 30 seconds.
Only where the later one failed, was refused or was given up is the list read one more time, and where its lock could not be held.
Apart from that, moving the reconciliation sends no other request than before.
A second process adds these, stated so that nobody has to find them:

- One token per installation and hour.
- The verification of the one App every 480 seconds, counted against the App and not against an installation.
- For an installation other than the main one, whose repositories the hub does not keep in the database, its listing 7 to 8 times an hour.
- After a takeover the ledger's own bound of 2,040 requests in 60 minutes begins anew, as after a restart of the hub before.

The exchanged guards bound the sum: both processes pause at the same reading.

**The connections.**

- The hub: 10 for devices, 10 general, 1 of the live bus, 1 of the duty and at most 8 of the lanes, 30.
  The reader's ownership of a read takes one of the general ones while it reads, and the locks of its reconciliations one more while one that an event asked for is under way.
  The general pool does not grow for it: at its limit the reader waits 1 second for that connection and then reads without the lock.
- The mirror process: at most 8 of the lanes (a job each, the ownership of a read, the locks of the reconciliations under way and the messages) and 1 of the duty, 9, and 18 while two of them run during a release.
- The relay process of #4674: none.

That is at most 48 of the 97 the database gives (`max_connections` 100, 3 reserved).
While a mirror process runs the lanes, the hub's lane pool rests at one connection.

## 5. The fold catches up

A pass folded once a second and at most three reports of production's shape, and each pass waited for the audit lock without a bound, so its rate was that of the lock's queue.

- A pass repeats its steps until no report is left, for at most 5 seconds.
  Each step stays as small as before, one transaction with the audit rows last, so it holds the audit lock no longer than before.
- A step waits for a lock at most 80 to 320 ms, and a pass ends after three refused steps (section 7).
- The backlog of 40,000 reports needs more than 11.1 reports a second beside the 1.2 that arrive.
  Section 8 names what was measured.

## 6. A standstill shows by itself

Three ages are read from the database by the hub's textfile, whichever process works and also while none does ([08-monitoring.md](../spec/08-monitoring.md)):

- `agent_hub_github_mirror_lag_seconds`, the oldest delivery the projector has not applied: `agent-hub-mirror-projector-late` above 30 seconds for 2 minutes.
- `agent_hub_github_reconciled_age_seconds` per repository: `agent-hub-mirror-reconciliation-late` above 120 seconds for 2 minutes.
- `agent_hub_github_budget_report_age_seconds`, the oldest report not folded: `agent-hub-github-reports-unfolded` above 60 seconds for 2 minutes.

`agent_hub_mirror_duty` names the process that runs the lanes, and `agent-hub-mirror-process-gone` fires when a mirror process ran within a day and does not now.
The hub's stand-in is silent by design, so without that alarm nobody would see it.

## 7. No thread held while waiting for a lock

**Which lock.**
`pulls.merge_obligations`, `attention.recheck`, `models.access_pending`, `models.access_review` and `monitor.sweep` all waited for the one global audit lock (`audit.chain.AUDIT_LOCK`).
`pulls.merge_obligations` also has a lock of its own, which only another pass of the same job holds.

**Who holds it.**
Every transaction that appends to the audit chain or locks a task takes it and keeps it to its commit, since the chain has one order: the requests that change a task, the outbox of the devices, the fold and most jobs.

**Why that long.**
The lock is held over every statement between it and the commit, and between two statements the Python thread waits for the interpreter it shares with 98 others.
So a transaction of a few milliseconds of database work holds it for as long as its thread waits for its turns.
The jobs took the lock first and then looked whether there was anything to do, once per merge, task, session or monitored run, and mostly there was nothing.
This is read from the code and from the sum of the waits; who held the lock in a given second was not recorded.

**What changed.**

1. **Look first, without a lock.**
   A step takes the lock only when a read before it says that it would write; what it then writes it decides again under the lock.
   So a pass over many tasks without a change takes no lock, which is also what shortens the queue for everybody else.
2. **Wait briefly.**
   Each step is a transaction whose waits for a lock are bounded to 80 ms, 160 and 320 after refusals (`agent_hub.jobs.turns`, PostgreSQL's `lock_timeout`).
   A refused step is rolled back whole.
3. **End early, come back soon.**
   A pass ends after three refused steps and runs again after 1 second, doubled up to 8 while passes in a row leave something over.
4. **Nobody starves, nothing is lost.**
   The refused steps come first in the next pass with a longer wait, and PostgreSQL grants a lock in the order of the waits.
   The order is kept in memory alone; what is due every pass reads from the database, so a restart loses no work.

The hold of the other writers is not shortened here.
Fewer threads and jobs in the hub's process shorten it too, which the metrics of the lock waits show after the release.

## 8. Measured

The figures of the load test (`tests/platform/hub/monitoring/test_mirror_load.py`) stand here once it ran.

## 9. The rollout

1. The hub's release comes first.
   From its start it runs the lanes itself, on threads and connections of their own, so the release alone ends the waits behind other jobs.
2. The new service of the same image is added in the stack repository; it takes the lanes over by itself ([runbook](../runbooks/hub-operation.md#31-the-mirror-process-adr-4716)).
3. At later releases the hub is replaced as always and the mirror process after it, the new one started before the old one stops where the stack allows it; otherwise the hub steps in for the seconds between.

A service started before the hub's release would do the same work beside an older hub, which knows no duty: the locks of the jobs keep it correct, and it would only read GitHub twice.
The order avoids that.

## 10. Consequences

- There is a second service to run, watch and release with the hub.
- The hub's textfile no longer counts the requests of the lanes while the mirror process runs them; a sum over both leaves out the label `process`.
- A pull request only the reconciliation finds is read in the pass that finds it, as before, its build starts at once, and the log names it as lost by the event path.
- A job that is to run apart is added to `LANE_JOBS`; one that shares state in memory with the hub needs its form in section 4 first.

## 11. Rejected

- More threads or a larger pool in the hub: the interpreter runs one of them at a time, and a thread that waits for a lock would fill them as before.
- The whole pull reader in the new process: the builds and the event's reads share the queue the webhook route fills in memory, and the merge decision reads their state in the hub.
- A time after which a reconciliation counts as given up, or a sign of life in the repository's row with such a time: a slow read looks like an ended one, and the repeat costs the quota a request.
- A setting that says which process runs the jobs: a wrong value would leave them undone or done twice, and the locks say it without one.
- A lease in a table: it has to be renewed in time by the very process whose lateness is the problem, and after a crash the work waits until it runs out.
- The other jobs in the new process as well: they write the audit chain and decide, and their waits would move with them.
- A lock per organization instead of the one audit lock: the chain has one order for all, and changing it is a decision of its own.
